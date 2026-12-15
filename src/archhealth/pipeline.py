"""Run extractors into a snapshot, then link and analyze it."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from archhealth import extractors
from archhealth.gitsource import RepoSpec, commit_time, resolve_sha
from archhealth.store import HISTORY_EXTENT, HISTORY_TABLES, HistoryWindow, Snapshot, create_snapshot
from archhealth.writer import TableWriter

log = logging.getLogger(__name__)


@dataclass
class ExtractOptions:
    """Which extractors to run, by name, on which paths of each repo, and the history window.

    The window is the `history_days` before `as_of`; `as_of` defaults to the newest input commit.
    """

    includes: dict[str, list[str]] = field(default_factory=dict)
    extractors: tuple[str, ...] | None = None  # None: every registered extractor
    snapshot_id: str | None = None
    history_days: int = 365
    as_of: datetime | None = None


def extract(store: Path, repos: list[RepoSpec], options: ExtractOptions | None = None) -> Snapshot:
    options = options or ExtractOptions()
    shas = {repo.name: resolve_sha(repo) for repo in repos}
    as_of = options.as_of or max(commit_time(repo, shas[repo.name]) for repo in repos)
    window = HistoryWindow.ending(as_of, options.history_days)
    snapshot = create_snapshot(store, shas, options.snapshot_id, window)
    selected = extractors.select(options.extractors)
    for repo in repos:
        for extractor in selected.values():
            config = {
                "repo": repo,
                "sha": shas[repo.name],
                "include": options.includes.get(repo.name, []),
                "since": window.since.isoformat(),
            }
            run_extractor(snapshot, extractor, config)
    return snapshot


def run_extractor(snapshot: Snapshot, extractor, config: dict, manifest_dir: Path | None = None) -> None:
    repo: RepoSpec = config["repo"]
    part = f"{extractor.NAME}-{repo.slug}"
    if any([snapshot.clear(table, part) for table in HISTORY_TABLES]):
        # The store's history is about to change; what `archhealth weekly` recorded no longer holds.
        (snapshot.history_dir / HISTORY_EXTENT).unlink(missing_ok=True)
    for table in ("nodes", "edges", "declarations", "references", "service_facts"):
        snapshot.clear(table, part)
    started = time.monotonic()
    writer = TableWriter(snapshot.table_dir, part)
    manifest = extractor.extract(config, writer)
    manifest.row_counts.update(writer.close())
    manifest_dir = manifest_dir or snapshot.dir / "manifests"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    (manifest_dir / f"{part}.json").write_text(manifest.to_json())
    log.info(
        "%s on %s: %s in %.1fs", extractor.NAME, repo.name, manifest.row_counts, time.monotonic() - started
    )
