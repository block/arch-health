"""Rolled-up scores for the tree navigator: each node's metrics summed or combined over everything below it.

Every node in the containment tree (the system, repos, services, modules, packages and files) gets:

- `loc`, `files`: non-test lines and files below it.
- `cycle_loc_share`: the share of those lines in files whose package is in a package cycle.
- `largest_cycle`: the largest package cycle any of its packages is in (1 when none is).
- `sdp_violation_pct`: of the dependencies its packages have, the share on a less stable package.
- `undeclared`: code dependencies on modules the build doesn't declare, summed over its modules.
- `changes_30d`, `authors`: distinct changesets per 30 days, and their distinct authors, that changed a
  non-test file below it, over the snapshot's history window. Changes are counted once per node, so a
  service's count is not the sum of its modules'. Merges and changesets over 50 files are left out,
  as for ownership.
- `findings`, `top_priority`: findings with a member below it, and the highest priority among them.
- `cross_service_share`: for services, repos and the system, the share of tasks that changed more than
  one service.
"""

from __future__ import annotations

import duckdb

from archhealth.core.ownership import DAYS_PER_PERIOD, MAX_FILES_PER_CHANGESET, NO_REPLY_EMAIL
from archhealth.schema import SYSTEM_ID, TREE_LEVELS

COLUMNS = TREE_LEVELS[::-1]  # innermost first
SCORES = (
    "loc",
    "files",
    "cycle_loc_share",
    "largest_cycle",
    "sdp_violation_pct",
    "undeclared",
    "changes_30d",
    "authors",
    "findings",
    "top_priority",
    "cross_service_share",
)
CHILD_LIMIT = 2000


def _ancestry() -> str:
    """(node, ancestor) for every tree node and each node above it, itself and the system included.

    The file tree's columns fall back to the level above when a file has none, so DISTINCT folds them."""
    parts = []
    for i, column in enumerate(COLUMNS):
        for above in COLUMNS[i:]:
            parts.append(f"SELECT {column} AS node, {above} AS id FROM ft")
        parts.append(f"SELECT {column}, '{SYSTEM_ID}' FROM ft")
    parts.append(f"SELECT '{SYSTEM_ID}', '{SYSTEM_ID}'")
    return "CREATE TEMP TABLE up AS SELECT DISTINCT * FROM (" + " UNION ALL ".join(parts) + ")"


_SCORES = f"""
CREATE TEMP TABLE rollup AS
WITH pkg AS (
    SELECT node AS package,
           max(value) FILTER (WHERE metric = 'cycle_size') AS cycle_size,
           max(value) FILTER (WHERE metric = 'sdp_violations') AS sdp,
           max(value) FILTER (WHERE metric = 'fan_out') AS fan_out
    FROM results WHERE level = 'package' AND node2 IS NULL AND node IS NOT NULL GROUP BY 1
), code AS (
    SELECT up.id, sum(f.loc) AS loc, count(*) AS files,
           sum(f.loc) FILTER (WHERE p.cycle_size > 1) / nullif(sum(f.loc), 0) AS cycle_loc_share
    FROM ft f JOIN up ON up.node = f.file LEFT JOIN pkg p ON p.package = f.package
    WHERE NOT f.is_test GROUP BY 1
), packages AS (
    SELECT up.id, max(p.cycle_size) AS largest_cycle, sum(p.sdp) / nullif(sum(p.fan_out), 0) AS sdp_violation_pct
    FROM pkg p JOIN up ON up.node = p.package GROUP BY 1
), modules AS (
    SELECT up.id, sum(r.value) AS undeclared
    FROM results r JOIN up ON up.node = r.node
    WHERE r.metric = 'undeclared_dependency_count' AND r.level = 'module' GROUP BY 1
), usable AS (
    SELECT id, regexp_replace(lower(author), '{NO_REPLY_EMAIL}', '\\1') AS author FROM changesets
    WHERE NOT is_merge AND files_changed <= {MAX_FILES_PER_CHANGESET}
), changes AS (
    SELECT up.id, count(DISTINCT u.id) AS changes, count(DISTINCT u.author) AS authors
    FROM change_items ci
    JOIN usable u ON u.id = ci.changeset_id
    JOIN ft f ON f.file = ci.node_id
    JOIN up ON up.node = f.file
    WHERE NOT f.is_test GROUP BY 1
), found AS (
    SELECT up.id, count(DISTINCT f.id) AS findings, max(f.priority) AS top_priority
    FROM (SELECT id, priority, unnest(members) AS member FROM findings) f
    JOIN up ON up.node = f.member GROUP BY 1
), crossing AS (
    SELECT coalesce(node, scope_node) AS id, value AS cross_service_share FROM results
    WHERE metric = 'cross_service_change_share' AND node2 IS NULL
)
SELECT c.id, c.loc, c.files, coalesce(c.cycle_loc_share, 0) AS cycle_loc_share,
       coalesce(p.largest_cycle, 1) AS largest_cycle, p.sdp_violation_pct, m.undeclared,
       ch.changes * {DAYS_PER_PERIOD} / (SELECT epoch(until - since) / 86400.0 FROM history_window) AS changes_30d,
       ch.authors, coalesce(fd.findings, 0) AS findings, fd.top_priority, x.cross_service_share
FROM code c
LEFT JOIN packages p USING (id)
LEFT JOIN modules m USING (id)
LEFT JOIN changes ch USING (id)
LEFT JOIN found fd USING (id)
LEFT JOIN crossing x USING (id)
"""


class Rollup:
    """The tree navigator's data: a node's children with their rolled-up scores."""

    def __init__(self, con: duckdb.DuckDBPyConnection):
        """`con` is the visualizer's connection, with its `n` (nodes) and `ft` (file tree) tables."""
        self.con = con
        con.execute(_ancestry())
        con.execute(_SCORES)

    def children(self, node_id: str | None) -> dict:
        """The node's own scores and its children's, largest first."""
        node_id = node_id or SYSTEM_ID
        rows = self.con.execute(
            f"""SELECT n.id, n.kind, n.name, (SELECT count(*) FROM n c WHERE c.parent_id = n.id) AS children,
                       {", ".join(f"r.{score}" for score in SCORES)}
                FROM n JOIN rollup r ON r.id = n.id
                WHERE n.parent_id = ? ORDER BY r.loc DESC NULLS LAST, n.name LIMIT {CHILD_LIMIT}""",
            [node_id],
        ).fetchall()
        keys = ("id", "kind", "name", "children", *SCORES)
        return {
            "id": node_id,
            "scores": self._scores(node_id),
            "children": [dict(zip(keys, row, strict=True)) for row in rows],
        }

    def _scores(self, node_id: str) -> dict:
        row = self.con.execute(f"SELECT {', '.join(SCORES)} FROM rollup WHERE id = ?", [node_id]).fetchone()
        return dict(zip(SCORES, row, strict=True)) if row else {}
