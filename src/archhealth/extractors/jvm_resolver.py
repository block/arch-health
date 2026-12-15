"""The `jvm` resolver: Java and Kotlin imports, same-package names and wildcard imports.

Binds a reference to the file that declares the type (`jvm_type`) or Kotlin top-level function or
property (`jvm_member`) it names:

- `jvm:import`: a fully qualified import. Nested classes and members are found by stripping trailing
  name segments from the import until a declaration matches; the longest match wins.
- `jvm:same_package`: an unqualified name used in a file, matched in the file's own package.
- `jvm:wildcard`: an unqualified name matched in a package the file imports with `.*`. When a name
  matches both, the same-package binding wins.

An explicit import is exact. A same-package or wildcard match can be a false positive from a name in a
string or comment, so those score lower and are gated on a build dependency across modules.
"""

from __future__ import annotations

NAME = "jvm"
SOURCES = ("jvm:import", "jvm:wildcard", "jvm:same_package")
REFERENCE_KINDS = frozenset({"import", "import_wildcard", "simple"})
DECLARATION_KINDS = frozenset({"jvm_type", "jvm_member"})

IMPORT_SCORE = 1.0
SAME_PACKAGE_SCORE = 0.9
WILDCARD_SCORE = 0.8

_CANDIDATES = f"""
WITH decl AS (SELECT node, kind, key FROM declarations WHERE kind IN ('jvm_type', 'jvm_member')),
imports AS (
    SELECT src, target, n AS strip,
           array_to_string(list_slice(string_split(target, '.'), 1, len(string_split(target, '.')) - n), '.') AS key
    FROM "references", range(0, 4) t(n)
    WHERE kind = 'import' AND len(string_split(target, '.')) - n >= 2
),
import_hits AS (
    SELECT i.src, i.target, i.strip, d.node AS dst
    FROM imports i JOIN decl d ON d.key = i.key
    WHERE d.kind = 'jvm_type' OR (i.strip = 0 AND d.kind = 'jvm_member')
),
import_best AS (
    SELECT src, target, dst, 'import' AS kind, 'jvm:import' AS source,
           'observed_code' AS confidence, {IMPORT_SCORE}::DOUBLE AS confidence_score, false AS gated
    FROM import_hits
    QUALIFY strip = min(strip) OVER (PARTITION BY src, target)
),
simple AS (SELECT src, target, scope FROM "references" WHERE kind = 'simple'),
wildcards AS (SELECT src, target AS package FROM "references" WHERE kind = 'import_wildcard'),
same_package AS (
    SELECT s.src, s.target, d.node AS dst, 'type_use' AS kind, 'jvm:same_package' AS source,
           'observed_code' AS confidence, {SAME_PACKAGE_SCORE}::DOUBLE AS confidence_score, true AS gated
    FROM simple s JOIN decl d ON d.key = s.scope || '.' || s.target
    WHERE s.scope <> ''
),
wildcard AS (
    SELECT s.src, s.target, d.node AS dst, 'import' AS kind, 'jvm:wildcard' AS source,
           'observed_code' AS confidence, {WILDCARD_SCORE}::DOUBLE AS confidence_score, true AS gated
    FROM simple s JOIN wildcards w ON w.src = s.src
    JOIN decl d ON d.key = w.package || '.' || s.target
),
simple_best AS (
    SELECT * FROM (SELECT * FROM same_package UNION ALL SELECT * FROM wildcard)
    QUALIFY source = min(source) OVER (PARTITION BY src, target)
)
SELECT * FROM import_best UNION ALL SELECT * FROM simple_best
"""

# First-party imports name a package root (the first two segments, such as `com.example`) that
# hand-written Java or Kotlin in the snapshot declares types under, in at least FIRST_PARTY_FILES
# files; the rest are third-party libraries and the JDK. Generated code and .proto files don't count,
# so a vendored `google/protobuf/*.proto` doesn't make `com.google` first-party.
FIRST_PARTY_FILES = 3

_STATS = f"""
WITH generated AS (
    SELECT id FROM nodes WHERE kind = 'file' AND coalesce(json_extract(attrs, '$.is_generated')::BOOLEAN, false)
),
roots AS (
    SELECT array_to_string(list_slice(string_split(key, '.'), 1, 2), '.') AS root
    FROM declarations
    WHERE kind = 'jvm_type' AND node NOT LIKE '%.proto' AND node NOT IN (SELECT id FROM generated)
    GROUP BY root HAVING count(DISTINCT node) >= {FIRST_PARTY_FILES}
),
imports AS (
    SELECT src, target, array_to_string(list_slice(string_split(target, '.'), 1, 2), '.') AS root
    FROM "references" WHERE kind = 'import'
),
first_party AS (SELECT src, target FROM imports WHERE root IN (SELECT root FROM roots)),
resolved_imports AS (SELECT DISTINCT src, target FROM resolved WHERE source = 'jvm:import')
SELECT
  (SELECT count(*) FROM imports) AS imports,
  (SELECT count(*) FROM resolved_imports) AS imports_resolved,
  (SELECT count(*) FROM first_party) AS first_party_imports,
  (SELECT count(*) FROM resolved_imports JOIN first_party USING (src, target)) AS first_party_imports_resolved
"""


def candidates_sql() -> str:
    return _CANDIDATES


def stats(con) -> dict:
    cursor = con.execute(_STATS)
    columns = [column[0] for column in cursor.description]
    return dict(zip(columns, cursor.fetchone(), strict=True))


def summary(stats: dict) -> str:
    share = stats["first_party_imports_resolved"] / max(stats["first_party_imports"], 1)
    return (
        f"{stats['imports_resolved']:,} of {stats['imports']:,} imports resolved to a file in the snapshot; "
        f"{share:.0%} of first-party imports, those under a package root the snapshot declares types in."
    )
