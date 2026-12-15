"""The `maven` resolver: a module that depends on a Maven artifact, to the module that publishes it.

Build files reference `group:artifact` coordinates and declare the ones a module publishes. The match
is on the coordinate, so it is certain, and it is a declared dependency: the edge is a `build_dep`.
The linker also counts these edges as build dependencies when it gates names matched by package alone.
"""

from __future__ import annotations

NAME = "maven"
SOURCES = ("maven:artifact",)
REFERENCE_KINDS = frozenset({"maven"})
DECLARATION_KINDS = frozenset({"maven"})

ARTIFACT_SCORE = 1.0

_CANDIDATES = f"""
SELECT r.src, r.target, d.node AS dst, 'build_dep' AS kind, 'maven:artifact' AS source,
       'declared' AS confidence, {ARTIFACT_SCORE}::DOUBLE AS confidence_score, false AS gated
FROM "references" r JOIN declarations d ON d.key = r.target AND d.kind = 'maven'
WHERE r.kind = 'maven'
"""


def candidates_sql() -> str:
    return _CANDIDATES
