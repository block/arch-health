"""Weekly snapshots: the same metrics at the start of every week, for charts over time.

Each week gets a snapshot, `week-YYYY-MM-DD`, of every repo at its last first-parent commit before
midnight UTC that day. Change history is extracted once, from the newest commits and far enough back
to give the oldest week a full window. Each snapshot's history window then picks its own year of it.

A week that already has results is skipped, so an interrupted run picks up where it stopped.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock
from pathlib import Path

from archhealth import extractors
from archhealth.core.analyze import analyze
from archhealth.gitsource import RepoSpec, commit_time, resolve_sha, rev_before
from archhealth.link import link
from archhealth.pipeline import ExtractOptions, extract, run_extractor
from archhealth.series import build_series
from archhealth.store import HISTORY_EXTENT, HistoryWindow, Snapshot

log = logging.getLogger(__name__)

SNAPSHOT_PREFIX = "week-"
WEEK = timedelta(days=7)


@dataclass
class WeeklyOptions:
    start: date
    end: date
    includes: dict[str, list[str]] = field(default_factory=dict)
    history_days: int = 365
    extractors: tuple[str, ...] | None = None  # None: every registered extractor


def week_starts(start: date, end: date) -> list[date]:
    """`start`, then every 7 days after it, up to and including `end`."""
    weeks = []
    while start <= end:
        weeks.append(start)
        start += WEEK
    return weeks


def week_id(week: date) -> str:
    return f"{SNAPSHOT_PREFIX}{week.isoformat()}"


def run_weekly(store: Path, repos: list[RepoSpec], options: WeeklyOptions) -> list[str]:
    """Build every missing weekly snapshot, then the series table. Returns the snapshots built."""
    weeks = week_starts(options.start, options.end)
    pending = [week for week in weeks if not Snapshot(Path(store), week_id(week)).analyzed()]
    log.info("%d weeks from %s to %s, %d to build", len(weeks), weeks[0], weeks[-1], len(pending))
    if pending:
        _ensure_history(store, repos, pending, options)
    built = []
    for week in pending:
        started = time.monotonic()
        snapshot = _build_week(store, repos, week, options)
        if snapshot:
            built.append(snapshot.id)
            log.info("%s done in %.0fs", snapshot.id, time.monotonic() - started)
    rows = build_series(Path(store))
    log.info("series: %d rows", rows)
    return built


def _build_week(store: Path, repos: list[RepoSpec], week: date, options: WeeklyOptions) -> Snapshot | None:
    as_of = _midnight(week)
    pinned = []
    for repo in repos:
        sha = rev_before(repo, as_of)
        if sha is None:  # the repo didn't exist yet: the week covers the others
            log.warning("%s has no commit before %s; leaving it out of %s", repo.name, as_of, week)
            continue
        pinned.append(replace(repo, rev=sha))
    if not pinned:
        return None
    extract_options = ExtractOptions(
        options.includes,
        extractors.snapshot_extractors(options.extractors),
        week_id(week),
        options.history_days,
        as_of,
    )
    snapshot = extract(store, pinned, extract_options)
    link(snapshot)
    analyze(snapshot)
    return snapshot


def _ensure_history(store: Path, repos: list[RepoSpec], weeks: list[date], options: WeeklyOptions) -> None:
    """Extract history from the repos' heads back to a full window before the oldest week, unless the
    store already covers every week's window for the same repos and paths."""
    since = _midnight(weeks[0]) - timedelta(days=options.history_days)
    until = _midnight(weeks[-1])
    history = Snapshot(Path(store), "history")  # only its history tables are used; it has no directory
    extent_path = history.history_dir / HISTORY_EXTENT
    scope = {repo.name: sorted(options.includes.get(repo.name, [])) for repo in repos}
    if _covers(extent_path, scope, HistoryWindow(since, until)):
        log.info("history already covers %s to %s", since.date(), until.date())
        return
    extent_path.unlink(missing_ok=True)  # written again only once every repo's history is complete
    shas = {repo.name: resolve_sha(repo) for repo in repos}
    head = max(commit_time(repo, shas[repo.name]) for repo in repos)
    for extractor in extractors.history_extractors(options.extractors):
        for repo in repos:
            config = {
                "repo": repo,
                "sha": shas[repo.name],
                "include": scope[repo.name],
                "since": since.isoformat(),
            }
            run_extractor(history, extractor, config, history.history_dir / "manifests")
    extent = {**HistoryWindow(since, max(head, until)).to_json(), "repos": scope}
    extent_path.write_text(json.dumps(extent, indent=2))


def _covers(extent_path: Path, scope: dict[str, list[str]], needed: HistoryWindow) -> bool:
    """Whether the recorded history is for the same repos and paths, and spans the needed window."""
    if not extent_path.exists():
        return False
    extent = json.loads(extent_path.read_text())
    if extent.get("repos") != scope:
        return False
    window = HistoryWindow.from_json(extent)
    return window.since <= needed.since and window.until >= needed.until


def _midnight(day: date) -> datetime:
    return datetime.combine(day, clock(), UTC)
