"""Resolvers: the only code that knows how one language's names bind to declarations.

A resolver is a module registered under the entry point group `archhealth.resolvers` with:

- `NAME`: a short name.
- `SOURCES`: the edge `source` values it emits, such as `jvm:import`. The diff command uses them to
  tell linked edges from the ones extractors wrote.
- `REFERENCE_KINDS` and `DECLARATION_KINDS`: the `references.kind` and `declarations.kind` values it
  understands. Kinds are open vocabularies; this is how a store learns which are handled.
- `candidates_sql() -> str`: one SELECT over the `declarations` and `"references"` views that returns
  `CANDIDATE_COLUMNS`, one row per (reference, declaration) pair it considers a match. Choosing among a
  resolver's own alternatives, such as the longest import prefix, happens inside this query.
- optionally `stats(con) -> dict`: coverage numbers read from the temp table `resolved`. The linker
  writes them to `manifests/link.json` under the resolver's `NAME`.
- optionally `summary(stats) -> str`: one sentence about those stats for the report.

The linker unions every resolver's candidates and applies the generic steps: the build-dependency gate,
picking the nearest declaration in the containment tree, and writing edges.
"""

from __future__ import annotations

from importlib.metadata import entry_points
from types import ModuleType

GROUP = "archhealth.resolvers"

# What every candidate row carries.
#   src, target   the referencing file and the reference's text; (src, target, source) is one reference
#   dst           the node whose declaration the reference binds to
#   kind          the edge kind: import, type_use, build_dep, ...
#   source        provenance of the binding, written to `edges.source`
#   confidence    how the edge was established: one of schema.CONFIDENCES
#   confidence_score  0 to 1: how likely the binding is right; metrics filter on it
#   gated         true when the binding is only plausible inside the source's module or across a declared
#                 build dependency, as for names matched by package or wildcard alone
CANDIDATE_COLUMNS = ("src", "target", "dst", "kind", "source", "confidence", "confidence_score", "gated")


def registered() -> dict[str, ModuleType]:
    return {entry.name: entry.load() for entry in entry_points(group=GROUP)}


def link_sources(resolvers: list[ModuleType] | None = None) -> tuple[str, ...]:
    """Every edge `source` the given (default: registered) resolvers emit."""
    resolvers = list(registered().values()) if resolvers is None else resolvers
    return tuple(source for resolver in resolvers for source in resolver.SOURCES)


def unhandled_kinds(references: set[str], declarations: set[str]) -> dict[str, list[str]]:
    """Reference and declaration kinds in a store that no registered resolver handles."""
    modules = registered().values()
    handled_references = {kind for module in modules for kind in module.REFERENCE_KINDS}
    handled_declarations = {kind for module in modules for kind in module.DECLARATION_KINDS}
    return {
        "references": sorted(references - handled_references),
        "declarations": sorted(declarations - handled_declarations),
    }
