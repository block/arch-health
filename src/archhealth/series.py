"""Metric values over time: the results of every dated snapshot in one table, for the explorer.

    <store>/series/results.parquet   as_of, snapshot, metric, level, node, role, value

`as_of` is the end of the snapshot's history window. A row's `role` says what its value is about:

- `node`: the node itself, at its own level, such as a file's `vfi` or a module's `instability`.
- `scope`: the graph at `level` inside the node, such as `cycle_count` at package level for the
  whole system (`node` is the system id) or `cyclicity` at package level inside one service.

Each dated snapshot also adds `loc` and `file_count` (non-test files) for the system, every repo,
service and module, as `node` rows, and `node_count` per level inside each repo and service, as
`scope` rows, so the explorer can divide counts by size.

Rows about a node pair (`node2`) are left out; per-node counts such as `undeclared_dependency_count`
summarise them. The table is sorted by node, so reading one node's series touches only a few row groups.
"""

from __future__ import annotations

import os
from pathlib import Path

import duckdb

from archhealth.schema import SYSTEM_ID
from archhealth.store import Snapshot

SERIES_PATH = Path("series") / "results.parquet"
ROW_GROUP_SIZE = 100_000


def dated_snapshots(store: Path) -> list[tuple[Snapshot, str]]:
    """(snapshot, as_of) for every analyzed snapshot with a history window, oldest first."""
    dated = []
    for directory in sorted((store / "snapshots").iterdir()):
        snapshot = Snapshot(store, directory.name)
        window = snapshot.history_window()
        if window and snapshot.analyzed():
            dated.append((snapshot, window.until.isoformat()))
    return sorted(dated, key=lambda item: item[1])


def build_series(store: Path) -> int:
    """Rewrite the series table from the store's dated snapshots; returns its row count."""
    snapshots = dated_snapshots(store)
    target = store / SERIES_PATH
    if not snapshots:
        target.unlink(missing_ok=True)
        return 0
    target.parent.mkdir(exist_ok=True)
    con = duckdb.connect()
    _collect_sizes(con, snapshots)
    parts = " UNION ALL ".join(_snapshot_rows(snapshot, as_of) for snapshot, as_of in snapshots)
    # Analysis wins where it wrote the same value (the system's node counts).
    parts = (
        f"SELECT * EXCLUDE (derived) FROM (SELECT *, false AS derived FROM ({parts})"
        " UNION ALL SELECT *, true FROM sizes)"
        " QUALIFY row_number() OVER (PARTITION BY as_of, node, metric, level, role ORDER BY derived) = 1"
    )
    # Write beside the target and rename, so a running explorer never reads a half-written file.
    partial = target.with_suffix(".partial")
    con.execute(
        f"COPY (SELECT * FROM ({parts}) ORDER BY node, metric, level, as_of) TO '{partial}'"
        f" (FORMAT parquet, ROW_GROUP_SIZE {ROW_GROUP_SIZE})"
    )
    os.replace(partial, target)
    return con.execute(f"SELECT count(*) FROM '{target}'").fetchone()[0]


def _snapshot_rows(snapshot: Snapshot, as_of: str) -> str:
    results = f"read_parquet('{snapshot.dir}/results/*.parquet', union_by_name = true)"
    head = f"SELECT '{as_of}'::TIMESTAMPTZ AS as_of, '{snapshot.id}' AS snapshot"
    return (
        f"{head}, metric, level, coalesce(node, scope_node) AS node,"
        f" CASE WHEN node IS NULL THEN 'scope' ELSE 'node' END AS role, value"
        f" FROM {results} WHERE node2 IS NULL"
    )


# Non-test lines and files per node, from a snapshot's file tree. The tree's columns fall back to the
# level above when a file has none (a file with no service has its repo as its service), so a level's
# own nodes are the values that differ from the level above.
_SIZES = f"""
WITH f AS (SELECT * FROM file_tree WHERE NOT is_test),
placed AS (
    SELECT 'system' AS level, '{SYSTEM_ID}' AS node, loc FROM f
    UNION ALL SELECT 'repo', repo, loc FROM f
    UNION ALL SELECT 'service', service, loc FROM f WHERE service <> repo
    UNION ALL SELECT 'module', module, loc FROM f WHERE module <> service
)
SELECT metric, level, node, 'node' AS role, value FROM (
    SELECT level, node, sum(loc)::DOUBLE AS loc, count(*)::DOUBLE AS file_count FROM placed GROUP BY 1, 2
) UNPIVOT (value FOR metric IN (loc, file_count))
UNION ALL
-- Nodes per level inside each repo and service, tests included like the graphs, so the explorer can
-- divide their graph counts by size; analysis writes these for the system only.
SELECT 'node_count', level, scope, 'scope', value FROM (
    SELECT scope, count(DISTINCT file)::DOUBLE AS file,
           count(DISTINCT package) FILTER (WHERE package <> module)::DOUBLE AS package,
           count(DISTINCT module) FILTER (WHERE module <> service)::DOUBLE AS module,
           count(DISTINCT service) FILTER (WHERE service <> repo)::DOUBLE AS service
    FROM (SELECT repo AS scope, * FROM file_tree
          UNION ALL SELECT service, * FROM file_tree WHERE service <> repo)
    GROUP BY scope
) UNPIVOT (value FOR level IN (file, package, module, service))
WHERE value > 1
"""


def _collect_sizes(con: duckdb.DuckDBPyConnection, snapshots: list[tuple[Snapshot, str]]) -> None:
    con.execute(
        "CREATE TEMP TABLE sizes (as_of TIMESTAMPTZ, snapshot VARCHAR, metric VARCHAR, level VARCHAR,"
        " node VARCHAR, role VARCHAR, value DOUBLE)"
    )
    for snapshot, as_of in snapshots:
        sizes = snapshot.connect().sql(_SIZES).to_arrow_table()
        con.register("snapshot_sizes", sizes)
        con.execute(
            "INSERT INTO sizes SELECT ?::TIMESTAMPTZ, ?, metric, level, node, role, value FROM snapshot_sizes",
            [as_of, snapshot.id],
        )
        con.unregister("snapshot_sizes")
