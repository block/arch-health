"""Read a repository's files at a commit, without checking it out."""

from __future__ import annotations

import fnmatch
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True)
class RepoSpec:
    """One repository input: `name=path[@rev]`, such as `acme/billing=~/src/billing@HEAD`."""

    name: str
    path: Path
    rev: str = "HEAD"

    @staticmethod
    def parse(text: str) -> RepoSpec:
        name, _, location = text.partition("=")
        if not location:
            raise ValueError(f"expected name=path[@rev], got {text!r}")
        if ":" in name or "__" in name:  # node ids split on `:`, part names on `__`
            raise ValueError(f"a repo name may not contain ':' or '__', got {name!r}")
        path, _, rev = location.partition("@")
        return RepoSpec(name, Path(path).expanduser(), rev or "HEAD")

    @property
    def slug(self) -> str:
        """The name as one path segment: `acme/billing` is `acme__billing`. Unique because `parse`
        rejects names that contain `__`."""
        return self.name.replace("/", "__")


def resolve_sha(repo: RepoSpec) -> str:
    return _git(repo.path, "rev-parse", f"{repo.rev}^{{commit}}").strip()


def commit_time(repo: RepoSpec, sha: str) -> datetime:
    return datetime.fromtimestamp(int(_git(repo.path, "show", "-s", "--format=%ct", sha)), UTC)


def rev_before(repo: RepoSpec, when: datetime) -> str | None:
    """The last first-parent commit of `repo.rev` committed before `when`, if there is one."""
    out = _git(repo.path, "rev-list", "-1", "--first-parent", f"--before={when.isoformat()}", repo.rev)
    return out.strip() or None


def list_files(
    repo: Path, sha: str, keep: Callable[[str], bool], *, prefix: str = ""
) -> list[tuple[str, str]]:
    """(path, blob sha) for every file at `sha` that `keep` accepts."""
    out = _git(repo, "ls-tree", "-r", "-z", "--full-tree", sha, "--", *([prefix] if prefix else []))
    files = []
    for entry in out.split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        _mode, kind, blob = meta.split(" ")
        if kind == "blob" and keep(path):
            files.append((path, blob))
    return files


def read_blobs(repo: Path, blobs: list[tuple[str, str]]) -> Iterator[tuple[str, bytes]]:
    """Stream (path, content) for each (path, blob sha) through one `git cat-file --batch`."""
    proc = subprocess.Popen(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert proc.stdin and proc.stdout
    try:
        for start in range(0, len(blobs), 1000):
            chunk = blobs[start : start + 1000]
            proc.stdin.write("".join(f"{blob}\n" for _, blob in chunk).encode())
            proc.stdin.flush()
            for path, _ in chunk:
                header = proc.stdout.readline().split()
                size = int(header[2])
                content = proc.stdout.read(size)
                proc.stdout.read(1)
                yield path, content
    finally:
        proc.stdin.close()
        proc.wait()


# Directories of vendored third-party code: it is an outside library, not the repo's own code.
VENDORED_DIRS = ("third_party",)


def is_vendored(path: str) -> bool:
    return any(part in VENDORED_DIRS for part in path.split("/")[:-1])


def path_filter(includes: list[str], suffixes: tuple[str, ...]) -> Callable[[str], bool]:
    """Accept paths with one of `suffixes` under any of the `includes` globs or prefixes, outside
    vendored third-party directories."""

    def keep(path: str) -> bool:
        if not path.endswith(suffixes) or is_vendored(path):
            return False
        return not includes or any(matches(path, pattern) for pattern in includes)

    return keep


def changed_files(repo: Path, base: str, head: str) -> list[tuple[str, str]]:
    """(status, path) for each file changed between two commits; renames count as D + A."""
    out = _git(repo, "diff", "--name-status", "--no-renames", "-z", base, head)
    parts = [part for part in out.split("\0") if part]
    return list(zip(parts[0::2], parts[1::2], strict=True))


def matches(path: str, pattern: str) -> bool:
    if any(char in pattern for char in "*?["):
        return fnmatch.fnmatch(path, pattern)
    return path == pattern or path.startswith(pattern.rstrip("/") + "/")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout
