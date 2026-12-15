"""Extractors: the only code that knows about a language or data source.

An extractor is a module registered under the entry point group `archhealth.extractors` with:

- `NAME` and `VERSION`.
- `extract(config, out: TableWriter) -> ExtractorManifest`. `config` has `repo` (a `RepoSpec`),
  `sha`, `include` (path globs or prefixes; empty means the whole repo) and `since` (the start of
  the history window, ISO 8601).
- optionally `SUFFIXES`: the file suffixes it reads, when it reads source files one by one. Such an
  extractor also honours `config["paths"]`, an exact set of paths to read instead of the whole repo,
  so `archhealth diff` can re-read just the files a change touches. `diff` takes the nodes,
  declarations and references it writes; edges it writes itself are kept from the base snapshot. History extractors keep only
  changes to files some extractor reads, so their changes join to file nodes.
- optionally `HISTORY = True`, for an extractor that writes only the history tables. `archhealth
  weekly` runs it once over the whole window rather than once per week.

Every registered extractor runs unless the caller names a subset.
"""

from __future__ import annotations

from importlib.metadata import entry_points
from types import ModuleType

GROUP = "archhealth.extractors"


def registered() -> dict[str, ModuleType]:
    return {entry.name: entry.load() for entry in entry_points(group=GROUP)}


def select(names: tuple[str, ...] | None = None) -> dict[str, ModuleType]:
    """The registered extractors with these names, in order; every one when `names` is None."""
    available = registered()
    if names is None:
        return available
    unknown = [name for name in names if name not in available]
    if unknown:
        raise ValueError(f"unknown extractors {unknown}; registered: {sorted(available)}")
    return {name: available[name] for name in names}


def file_extractors() -> list[ModuleType]:
    """The registered extractors that read source files one by one."""
    return [extractor for extractor in registered().values() if hasattr(extractor, "SUFFIXES")]


def source_suffixes() -> tuple[str, ...]:
    """Every suffix a registered extractor reads."""
    return tuple(sorted({suffix for extractor in file_extractors() for suffix in extractor.SUFFIXES}))


def snapshot_extractors(names: tuple[str, ...] | None = None) -> tuple[str, ...]:
    """The names of the selected extractors that describe one commit, not history."""
    return tuple(
        name for name, extractor in select(names).items() if not getattr(extractor, "HISTORY", False)
    )


def history_extractors(names: tuple[str, ...] | None = None) -> list[ModuleType]:
    """The selected extractors that write history."""
    return [extractor for extractor in select(names).values() if getattr(extractor, "HISTORY", False)]
