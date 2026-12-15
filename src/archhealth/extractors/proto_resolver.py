"""The `proto` resolver: `.proto` imports, and generated code back to its `.proto`.

An `import "a/b.proto"` binds to the file whose import path (`proto_path` declaration) is exactly that.
The path is the whole name, so the match is certain. A Java or Kotlin file Wire or protoc generated
(`proto_generated`, from its header) depends the same way on the `.proto` it was generated from.
"""

from __future__ import annotations

NAME = "proto"
SOURCES = ("proto:import", "proto:generated")
REFERENCE_KINDS = frozenset({"proto_import", "proto_generated"})
DECLARATION_KINDS = frozenset({"proto_path"})

IMPORT_SCORE = 1.0

_CANDIDATES = f"""
SELECT r.src, r.target, d.node AS dst, 'import' AS kind,
       CASE r.kind WHEN 'proto_import' THEN 'proto:import' ELSE 'proto:generated' END AS source,
       'observed_code' AS confidence, {IMPORT_SCORE}::DOUBLE AS confidence_score, false AS gated
FROM "references" r JOIN declarations d ON d.key = r.target AND d.kind = 'proto_path'
WHERE r.kind IN ('proto_import', 'proto_generated')
"""


def candidates_sql() -> str:
    return _CANDIDATES
