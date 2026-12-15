"""The `git` extractor: first-parent history of the default branch as changesets.

One first-parent commit is one changeset, which is one PR in a repo that squash-merges; the PR
number comes from a `(#123)` suffix on the subject. Only paths some registered extractor reads
(its `SUFFIXES`) are kept, so change items join to file nodes, and `files_changed` counts only
those. It follows the commit it is given, not a particular branch.
"""

from __future__ import annotations

import json
import re
import subprocess
from datetime import UTC, datetime

from archhealth import extractors, ids
from archhealth.gitsource import RepoSpec, path_filter, resolve_sha
from archhealth.writer import ExtractorManifest, TableWriter

NAME = "git"
VERSION = "0.2.0"
HISTORY = True
_COMMIT = "\x1e"
_PR = re.compile(r"\(#(\d+)\)\s*$")


def extract(config: dict, out: TableWriter) -> ExtractorManifest:
    repo: RepoSpec = config["repo"]
    sha = config.get("sha") or resolve_sha(repo)
    includes = config.get("include", [])
    keep = path_filter(includes, extractors.source_suffixes())
    since = config.get("since", "12 months ago")  # anything `git log --since` takes
    pathspecs = [f":(glob){prefix.rstrip('/')}/**" for prefix in includes] or ["."]
    log = subprocess.run(
        [
            "git",
            "-C",
            str(repo.path),
            "log",
            sha,
            "--first-parent",
            f"--since={since}",
            "--numstat",
            "--no-renames",
            f"--format={_COMMIT}%H%x1f%ct%x1f%ae%x1f%P%x1f%s",
            "--",
            *pathspecs,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    commits = 0
    for block in log.split(_COMMIT)[1:]:
        header, _, numstat = block.partition("\n")
        items = [item for item in _change_items(repo.name, numstat) if keep(item[0])]
        if items:
            _write_changeset(out, repo.name, header, items)
            commits += 1
    manifest = ExtractorManifest(NAME, VERSION, inputs={repo.name: sha})
    manifest.row_counts["commits_with_source_changes"] = commits
    return manifest


def _change_items(repo: str, numstat: str) -> list[tuple[str, int, int]]:
    items = []
    for line in numstat.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            added, removed, path = parts
            items.append((path, _count(added), _count(removed)))
    return items


def _write_changeset(out: TableWriter, repo: str, header: str, items: list[tuple[str, int, int]]) -> None:
    sha, timestamp, author, parents, subject = header.split("\x1f", 4)
    pr = _PR.search(subject)
    changeset = f"{repo}@{sha}"
    out.write(
        "changesets",
        {
            "id": changeset,
            "repo": repo,
            "commit_sha": sha,
            "time": datetime.fromtimestamp(int(timestamp), UTC),
            "author": author.lower(),
            "keys": json.dumps({"pr": int(pr.group(1)) if pr else None, "merge_sha": sha}),
            "is_merge": len(parents.split()) > 1,
            "files_changed": len(items),
        },
    )
    for path, added, removed in items:
        out.write(
            "change_items",
            {
                "changeset_id": changeset,
                "node_id": ids.file_id(repo, path),
                "lines_added": added,
                "lines_removed": removed,
                "change_kind": "M",
            },
        )


def _count(text: str) -> int:
    return int(text) if text.isdigit() else 0
