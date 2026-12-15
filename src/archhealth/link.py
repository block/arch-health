"""The linker: resolve every extractor's references against every extractor's declarations.

It runs across all repositories in a snapshot, which is how a Kotlin file in one repository gets an
edge to the Java file or .proto file in another that declares what it imports. It knows no
language: each registered resolver (`archhealth.resolvers`) says which declaration a reference may bind
to and how far to trust it. The linker unions those candidates, drops gated ones that have no build
dependency to justify them, and, when a name is declared in several places, keeps the nearest one: same
module, then same service, then same repository, then another repository. Among other repositories it
keeps the one the source repository already depends on most, counting the references only one repository
can satisfy: copies checked into several repos would otherwise bind to whichever sorts first. Generated
code checked into another repository is never a target: it stands for its source (a generated proto class
depends on its `.proto`), so another repository binds to the source when the snapshot has it and treats
the name as an external library when it doesn't. Code in the repository it is checked into still binds to
it, as that is the copy the repository builds.
"""

from __future__ import annotations

import json
from types import ModuleType

import pyarrow.parquet as pq

from archhealth import resolvers as registry
from archhealth.schema import EDGES
from archhealth.store import Snapshot

PART = "link"

# Rank candidates by distance in the containment tree and keep the nearest per reference.
# A gated candidate (a name matched by package or wildcard alone) can only bind to another module the
# source module declares a build dependency on; without that gate, common names such as `toProto` link
# unrelated modules. Build dependencies are the `build_dep` edges extractors wrote and the `build_dep`
# candidates resolvers found.
_NEAREST = """
CREATE TEMP TABLE resolved AS
WITH places AS (
    SELECT node, module, service, repo FROM node_places
),
build_deps AS (
    SELECT src, dst FROM edges WHERE kind = 'build_dep'
    UNION SELECT src, dst FROM candidates WHERE kind = 'build_dep'
),
generated AS (
    SELECT id AS node FROM nodes WHERE kind = 'file' AND json_extract(attrs, '$.is_generated')::BOOLEAN
),
placed AS (
    SELECT c.*, a.module AS src_module, b.module AS dst_module, a.repo AS src_repo, b.repo AS dst_repo,
           CASE WHEN a.module = b.module THEN 0 WHEN a.service = b.service THEN 1
                WHEN a.repo = b.repo THEN 2 WHEN c.dst IN (SELECT node FROM generated) THEN 4
                ELSE 3 END AS distance
    FROM candidates c
    LEFT JOIN places a ON a.node = c.src
    LEFT JOIN places b ON b.node = c.dst
),
gated AS (
    SELECT p.* FROM placed p
    WHERE p.distance < 4 AND (NOT p.gated OR p.distance = 0
       OR EXISTS (SELECT 1 FROM build_deps d WHERE d.src = p.src_module AND d.dst = p.dst_module))
),
counted AS (
    SELECT *, count(*) OVER (PARTITION BY src, target, source) AS candidates FROM gated
),
-- How much each repository already depends on each other one, from references with a single candidate.
affinity AS (
    SELECT src_repo, dst_repo, count(*) AS refs FROM counted WHERE distance >= 3 AND candidates = 1 GROUP BY 1, 2
)
SELECT c.* EXCLUDE (src_module, dst_module, src_repo, dst_repo)
FROM counted c LEFT JOIN affinity f USING (src_repo, dst_repo)
QUALIFY row_number() OVER (PARTITION BY src, target, source ORDER BY distance, coalesce(f.refs, 0) DESC, dst) = 1
"""

_EDGES = """
SELECT src, dst, kind, count(*)::DOUBLE AS weight, source,
       arg_max(confidence, confidence_score) AS confidence,
       max(confidence_score) AS confidence_score,
       to_json({ambiguous_refs: count(*) FILTER (WHERE candidates > 1),
                cross_repo: bool_or(distance >= 3)})::VARCHAR AS attrs
FROM resolved
WHERE src <> dst
GROUP BY src, dst, kind, source
"""

_STATS = """
SELECT
  (SELECT count(*) FROM resolved WHERE distance >= 3) AS cross_repo_refs,
  (SELECT count(*) FROM resolved WHERE candidates > 1) AS ambiguous_refs
"""


def resolve(con, resolvers: list[ModuleType] | None = None) -> None:
    """Create the temp table `resolved`: one row per reference, with the declaration it binds to."""
    resolvers = list(registry.registered().values()) if resolvers is None else resolvers
    con.execute("DROP TABLE IF EXISTS candidates")
    con.execute("DROP TABLE IF EXISTS resolved")
    columns = ", ".join(registry.CANDIDATE_COLUMNS)
    union = " UNION ALL ".join(f"SELECT {columns} FROM ({r.candidates_sql()})" for r in resolvers)
    if not union:
        raise ValueError("no resolvers are registered under the archhealth.resolvers entry point")
    con.execute(f"CREATE TEMP TABLE candidates AS {union}")
    con.execute(_NEAREST)


def linked_edges_sql() -> str:
    """Edges from the `resolved` table, aggregated per file pair, kind and source."""
    return _EDGES


def link(snapshot: Snapshot, resolvers: list[ModuleType] | None = None) -> dict:
    """Write resolved edges as the `link` part of the snapshot's edges; return coverage stats."""
    resolvers = list(registry.registered().values()) if resolvers is None else resolvers
    snapshot.clear("edges", PART)
    con = snapshot.connect()
    resolve(con, resolvers)
    out_dir = snapshot.table_dir("edges")
    out_dir.mkdir(parents=True, exist_ok=True)
    edges = con.sql(_EDGES).to_arrow_table().cast(EDGES)
    pq.write_table(edges, out_dir / f"{PART}-0000.parquet")
    # Each resolver's own coverage numbers sit under its name, so two resolvers can't collide.
    stats = {resolver.NAME: resolver.stats(con) for resolver in resolvers if hasattr(resolver, "stats")}
    cursor = con.execute(_STATS)
    columns = [column[0] for column in cursor.description]
    stats.update(zip(columns, cursor.fetchone(), strict=True))
    (snapshot.dir / "manifests").mkdir(exist_ok=True)
    (snapshot.dir / "manifests" / "link.json").write_text(json.dumps(stats, indent=2))
    return stats
