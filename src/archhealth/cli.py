"""`archhealth` command line."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import date
from pathlib import Path

from archhealth.gitsource import RepoSpec

log = logging.getLogger("archhealth")
EXTRACTORS_HELP = "comma-separated extractor names; default is every registered one"


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    return args.handler(args) or 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="archhealth", description=__doc__)
    commands = parser.add_subparsers(required=True)

    def command(name: str, handler, help_text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("--store", type=Path, required=True, help="store directory")
        sub.set_defaults(handler=handler)
        return sub

    for name, handler, help_text in (
        ("extract", _extract, "run extractors into a new or named snapshot"),
        ("run", _run, "extract, link and analyze"),
    ):
        sub = command(name, handler, help_text)
        sub.add_argument(
            "--repo",
            action="append",
            required=True,
            type=RepoSpec.parse,
            help="name=path[@rev], such as acme/billing=~/src/billing@HEAD",
        )
        sub.add_argument(
            "--include",
            action="append",
            default=[],
            help="name:path-prefix-or-glob to extract only part of a repo; repeatable",
        )
        sub.add_argument("--snapshot", help="snapshot id; default is a timestamp")
        sub.add_argument(
            "--history-days", type=int, default=365, help="history window before the newest input commit"
        )
        sub.add_argument("--extractors", type=_names, help=EXTRACTORS_HELP)

    for name, handler, help_text in (
        ("link", _link, "resolve references across repos into edges"),
        ("analyze", _analyze, "compute cycle metrics and findings"),
        ("report", _report, "write a Markdown report"),
        ("queue", _queue, "print the priority queue of findings"),
        ("export", _export, "write the file-level outcome-study table"),
        ("serve", _serve, "serve the graph visualizer"),
        ("validate", _validate, "check every table against the schema"),
    ):
        sub = command(name, handler, help_text)
        sub.add_argument("--snapshot", help="snapshot id; default is the latest")
        if name == "report":
            sub.add_argument("--out", type=Path)
        if name == "queue":
            sub.add_argument("--top", type=int, default=20)
            sub.add_argument("--json", action="store_true")
        if name == "export":
            sub.add_argument("--out", type=Path, required=True)
        if name == "serve":
            sub.add_argument("--port", type=int, default=8765)

    sub = command("weekly", _weekly, "build one snapshot per week, then the metric series")
    sub.add_argument("--repo", action="append", required=True, type=RepoSpec.parse, help="name=path@branch")
    sub.add_argument("--include", action="append", default=[], help="name:path-prefix-or-glob; repeatable")
    sub.add_argument("--start", required=True, type=date.fromisoformat, help="first week, YYYY-MM-DD")
    sub.add_argument("--end", type=date.fromisoformat, default=date.today(), help="last week; default today")
    sub.add_argument("--history-days", type=int, default=365, help="history window before each week")
    sub.add_argument("--extractors", type=_names, help=EXTRACTORS_HELP)

    command("series", _series, "rebuild the metric series from the store's dated snapshots")

    _import_commands(command)

    sub = command("diff", _diff, "report what a change makes worse, against the base snapshot")
    sub.add_argument("--snapshot", help="base snapshot id; default is the latest")
    sub.add_argument("--repo", required=True, type=RepoSpec.parse, help="the repo the change is in")
    sub.add_argument("--base", required=True)
    sub.add_argument("--head", required=True)
    sub.add_argument("--json", action="store_true")
    return parser


def _import_commands(command):
    sub = command(
        "import-service-edges", _import_service_edges, "replace the external service facts in a snapshot"
    )
    sub.add_argument("--file", type=Path, required=True)
    sub.add_argument("--snapshot", required=True)

    sub = command("service-graph", _service_graph, "export typed service dependencies and metrics as JSON")
    sub.add_argument("--snapshot")
    sub.add_argument("--observed-only", action="store_true")
    sub.add_argument("--exclude-top-topics", type=int, default=0)

    sub = command("import-tasks", _import_tasks, "import logical tasks (which PRs are one piece of work)")
    sub.add_argument("--file", type=Path, required=True, help="CSV with repo, pr and task columns")


def _import_service_edges(args):
    from archhealth.service_import import import_facts
    from archhealth.store import open_snapshot

    import_facts(open_snapshot(args.store, args.snapshot), args.file)


def _service_graph(args):
    from archhealth.core.service_graph import service_report
    from archhealth.store import open_snapshot

    with open_snapshot(args.store, args.snapshot).connect() as con:
        report = service_report(con, args.observed_only, args.exclude_top_topics)
    print(json.dumps(report, sort_keys=True))


def _import_tasks(args):
    from archhealth.tasks import import_pr_tasks

    rows = import_pr_tasks(args.store, args.file)
    log.info("imported %d PRs in shared tasks; re-run analyze to use them", rows)


def _names(text: str) -> tuple[str, ...]:
    """`jvm, build` → ("jvm", "build"); names are checked against the registry when the run starts."""
    names = tuple(name.strip() for name in text.split(",") if name.strip())
    if not names:
        raise argparse.ArgumentTypeError("name at least one extractor")
    return names


def _includes(args) -> dict[str, list[str]]:
    includes: dict[str, list[str]] = {}
    for item in args.include:
        repo, _, prefix = item.rpartition(":")
        includes.setdefault(repo, []).append(prefix)
    return includes


def _extract(args):
    from archhealth.pipeline import ExtractOptions, extract

    options = ExtractOptions(
        _includes(args),
        args.extractors,
        args.snapshot,
        args.history_days,
    )
    args.snapshot = extract(args.store, args.repo, options).id
    print(args.snapshot)


def _run(args):
    _extract(args)
    _link(args)
    _analyze(args)


def _link(args):
    from archhealth.link import link
    from archhealth.store import open_snapshot

    started = time.monotonic()
    stats = link(open_snapshot(args.store, args.snapshot))
    log.info("linked in %.1fs: %s", time.monotonic() - started, json.dumps(stats))


def _analyze(args):
    from archhealth.core.analyze import analyze
    from archhealth.store import open_snapshot

    started = time.monotonic()
    analyses = analyze(open_snapshot(args.store, args.snapshot))
    for level, analysis in analyses.items():
        summary = analysis.summary
        log.info(
            "%-8s nodes=%d edges=%d cycles=%d largest=%d in-cycle=%.1f%% cyclicity=%d",
            level,
            analysis.graph.size,
            analysis.graph.matrix.nnz,
            summary.cycle_count,
            summary.largest,
            100 * summary.node_pct,
            summary.cyclicity,
        )
    log.info("analyzed in %.1fs", time.monotonic() - started)


def _report(args):
    from archhealth.export.report import write_report
    from archhealth.store import open_snapshot

    text = write_report(open_snapshot(args.store, args.snapshot))
    if args.out:
        args.out.write_text(text)
    else:
        sys.stdout.write(text)


def _queue(args):
    from archhealth.core.queue import priority_queue, render_queue
    from archhealth.store import open_snapshot

    items = priority_queue(open_snapshot(args.store, args.snapshot), args.top)
    sys.stdout.write(json.dumps(items, indent=2) if args.json else render_queue(items))


def _export(args):
    from archhealth.export.outcome import export_file_features
    from archhealth.store import open_snapshot

    rows = export_file_features(open_snapshot(args.store, args.snapshot), args.out)
    log.info("wrote %d rows to %s", rows, args.out)


def _serve(args):
    from archhealth.store import open_snapshot
    from archhealth.viz.server import serve

    serve(open_snapshot(args.store, args.snapshot), args.port)


def _validate(args):
    from archhealth.store import open_snapshot
    from archhealth.validate import validate

    problems = validate(open_snapshot(args.store, args.snapshot))
    for problem in problems:
        print(problem)
    return 1 if problems else 0


def _weekly(args):
    from archhealth.weekly import WeeklyOptions, run_weekly

    options = WeeklyOptions(args.start, args.end, _includes(args), args.history_days, args.extractors)
    for snapshot in run_weekly(args.store, args.repo, options):
        print(snapshot)


def _series(args):
    from archhealth.series import build_series

    log.info("series: %d rows", build_series(args.store))


def _diff(args):
    from archhealth.diff import diff, render_diff
    from archhealth.store import open_snapshot

    result = diff(open_snapshot(args.store, args.snapshot), args.repo, args.base, args.head)
    sys.stdout.write(json.dumps(result, indent=2) if args.json else render_diff(result))
    return 1 if result["worse"] else 0


if __name__ == "__main__":
    sys.exit(main())
