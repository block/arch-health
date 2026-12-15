"""The data explorer's queries: walk the containment tree, and read one node's metrics over time.

Two views take size out of the picture, because the code grows (and services move between repos)
whatever happens to its structure: a fixed cohort (the mean over the nodes below a node that already
existed at a start date, week by week), and each metric's rank correlation with size, so a chart can
say when a metric mostly tracks how big things are.

The tree and the latest values come from the served snapshot. Values over time come from the
store's series table (`archhealth weekly` or `archhealth series` writes it).
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from archhealth.schema import SYSTEM_ID, TREE_LEVELS
from archhealth.series import SERIES_PATH

# The level below each node kind, for the per-level sizes children are listed with.
CHILD_LIMIT = 2000
COHORT_LEVELS = TREE_LEVELS[:-1]  # every level that has nodes below it
MIN_CORRELATION_NODES = 20

# Each metric's Spearman correlation with lines of code, across the nodes of one level in the served
# snapshot: `node` rows compare nodes' own values, `scope` rows the graph inside each service or repo.
_SIZE_CORRELATION = f"""
WITH own AS (
    SELECT 'node' AS role, l.metric, l.level, l.value, s.loc
    FROM latest l JOIN node_sizes s ON s.id = l.node
), inside AS (
    SELECT 'scope' AS role, r.metric, r.level, r.value, s.loc
    FROM results r JOIN node_sizes s ON s.id = r.scope_node
    WHERE r.node IS NULL AND r.node2 IS NULL AND (r.scope_node LIKE 'svc:%' OR r.scope_node LIKE 'repo:%')
), ranked AS (
    SELECT role, metric, level,
           rank() OVER (PARTITION BY role, metric, level ORDER BY value) AS value_rank,
           rank() OVER (PARTITION BY role, metric, level ORDER BY loc) AS loc_rank
    FROM (SELECT * FROM own UNION ALL SELECT * FROM inside)
)
SELECT role, metric, level, corr(value_rank, loc_rank), count(*)
FROM ranked GROUP BY ALL HAVING count(*) >= {MIN_CORRELATION_NODES}
"""


class Explorer:
    def __init__(self, con: duckdb.DuckDBPyConnection, store: Path):
        """`con` is the visualizer's connection, with its `n` (nodes) and `ft` (file tree) tables."""
        self.con = con
        self.series_path = store / SERIES_PATH
        self._materialize()

    def _materialize(self) -> None:
        con = self.con
        con.execute(
            "CREATE TABLE child_counts AS SELECT parent_id AS id, count(*) AS children FROM n GROUP BY 1"
        )
        sizes = " UNION ALL ".join(
            f"SELECT {level} AS id, count(*) AS files, sum(loc) AS loc FROM ft WHERE NOT is_test GROUP BY 1"
            for level in TREE_LEVELS
        )
        con.execute(f"CREATE TABLE node_sizes AS {sizes}")
        con.execute("""CREATE TABLE latest AS
            SELECT node, metric, level, value FROM results WHERE node IS NOT NULL AND node2 IS NULL""")

    def tree(self, node_id: str | None) -> dict:
        """A node and its children, each with its size and its latest metric values."""
        node_id = node_id or SYSTEM_ID
        if node_id == SYSTEM_ID:
            node = {"id": SYSTEM_ID, "kind": "system", "name": "all repos", "parent": None}
        else:
            row = self.con.execute(
                "SELECT id, kind, name, parent_id FROM n WHERE id = ?", [node_id]
            ).fetchone()
            if row is None:
                raise KeyError(node_id)
            node = dict(zip(("id", "kind", "name", "parent"), row, strict=True))
        node["path"] = self._path(node_id)
        node["metrics"] = self._latest([node_id]).get(node_id, {})
        node["children"] = self._children(node_id)
        return node

    def series(self, node_id: str) -> dict:
        """Every metric recorded for the node, as `{role, metric, level, points: [[time, value]]}`."""
        if not self.series_path.exists():
            return {"node": node_id, "series": [], "weeks": 0}
        rows = duckdb.connect().execute(
            f"""SELECT role, metric, level, list([epoch_ms(as_of), value] ORDER BY as_of)
                FROM '{self.series_path}' WHERE node = ? GROUP BY ALL ORDER BY role, level, metric""",
            [node_id],
        )
        series = [
            {"role": role, "metric": metric, "level": level, "points": points}
            for role, metric, level, points in rows.fetchall()
        ]
        weeks = max((len(s["points"]) for s in series), default=0)
        return {"node": node_id, "series": series, "weeks": weeks}

    def cohort(self, node_id: str, level: str, since_ms: int | None) -> dict:
        """The mean of each metric over the `level` nodes below `node_id` that existed on the first
        week at or after `since_ms`, week by week from then on. Nodes that later disappear drop out."""
        if level not in COHORT_LEVELS or not self.series_path.exists():
            return {"node": node_id, "level": level, "members": 0, "series": []}
        members = self._descendants(node_id, level)
        series = duckdb.connect()
        series.execute(
            f"CREATE TEMP TABLE s AS SELECT as_of, metric, value, node FROM '{self.series_path}'"
            " WHERE role = 'node' AND level = ? AND node IN (SELECT unnest(?::VARCHAR[]))",
            [level, members],
        )
        start = series.execute(
            "SELECT min(as_of) FROM s WHERE as_of >= coalesce(make_timestamptz(?::BIGINT * 1000), '-infinity')",
            [since_ms],
        ).fetchone()[0]
        series.execute("CREATE TEMP TABLE cohort AS SELECT DISTINCT node FROM s WHERE as_of = ?", [start])
        rows = series.execute(
            """SELECT metric, list([epoch_ms(as_of), value, n] ORDER BY as_of) FROM (
                   SELECT metric, as_of, avg(value) AS value, count(*) AS n
                   FROM s SEMI JOIN cohort USING (node) WHERE as_of >= ? GROUP BY ALL)
               GROUP BY metric ORDER BY metric""",
            [start],
        ).fetchall()
        size = series.execute("SELECT count(*) FROM cohort").fetchone()[0]
        return {
            "node": node_id,
            "level": level,
            "start": int(start.timestamp() * 1000) if start else None,
            "members": size,
            "series": [
                {"role": "cohort", "metric": metric, "level": level, "points": [p[:2] for p in points]}
                for metric, points in rows
            ],
        }

    def size_correlation(self) -> list[dict]:
        """How closely each metric follows lines of code across nodes, as Spearman's rho."""
        rows = self.con.execute(_SIZE_CORRELATION).fetchall()
        keys = ("role", "metric", "level", "rho", "nodes")
        return [dict(zip(keys, row, strict=True)) for row in rows if row[3] is not None]

    def _descendants(self, node_id: str, level: str) -> list[str]:
        """Nodes of kind `level` under `node_id` in the served snapshot."""
        where = "" if node_id == SYSTEM_ID else "WHERE ? IN (repo, service, module)"
        params = [] if node_id == SYSTEM_ID else [node_id]
        rows = self.con.execute(
            f"SELECT DISTINCT {level} FROM ft {where} INTERSECT SELECT id FROM n WHERE kind = '{level}'",
            params,
        ).fetchall()
        return [row[0] for row in rows]

    def _children(self, node_id: str) -> list[dict]:
        rows = self.con.execute(
            f"""SELECT n.id, n.kind, n.name, coalesce(c.children, 0), coalesce(s.files, 0), coalesce(s.loc, 0)
                FROM n LEFT JOIN child_counts c ON c.id = n.id LEFT JOIN node_sizes s ON s.id = n.id
                WHERE n.parent_id = ? ORDER BY s.loc DESC NULLS LAST, n.name LIMIT {CHILD_LIMIT}""",
            [node_id],
        ).fetchall()
        latest = self._latest([row[0] for row in rows])
        keys = ("id", "kind", "name", "children", "files", "loc")
        return [{**dict(zip(keys, row, strict=True)), "metrics": latest.get(row[0], {})} for row in rows]

    def _latest(self, ids: list[str]) -> dict[str, dict[str, float]]:
        """Each node's own metrics (at its own level) in the served snapshot."""
        if not ids:
            return {}
        rows = self.con.execute(
            "SELECT node, metric, value FROM latest WHERE node IN (SELECT unnest(?::VARCHAR[]))", [ids]
        ).fetchall()
        found: dict[str, dict[str, float]] = {}
        for node, metric, value in rows:
            found.setdefault(node, {})[metric] = value
        return found

    def _path(self, node_id: str) -> list[dict]:
        """The node's ancestors, root first, then the node itself."""
        path = []
        current = node_id
        while current and current != SYSTEM_ID:
            row = self.con.execute("SELECT parent_id, kind, name FROM n WHERE id = ?", [current]).fetchone()
            if row is None:
                break
            path.append({"id": current, "kind": row[1], "name": row[2]})
            current = row[0]
        path.append({"id": SYSTEM_ID, "kind": "system", "name": "all repos"})
        return path[::-1]
