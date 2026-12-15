"""The on-disk store: one directory of Parquet tables per snapshot, queried with DuckDB.

    <store>/snapshots/<snapshot>/snapshot.json         id, time, inputs (repo → sha)
    <store>/snapshots/<snapshot>/manifests/<part>.json one per extractor run
    <store>/snapshots/<snapshot>/<table>/<part>-NNNN.parquet
    <store>/history/<table>/<part>-NNNN.parquet          changesets, change_items

History is shared by every snapshot in a store. A snapshot's history window, in `snapshot.json`,
selects the changesets it sees, so snapshots of different dates can share one history extraction.

DuckDB views over these files are the query layer: the "graph database" is Parquet plus SQL.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pyarrow as pa

from archhealth.schema import PR_TASKS, SYSTEM_ID, TABLES

MAX_DEPTH = 16  # more ancestors than any containment tree has; stops a parent_id cycle
SNAPSHOT_TABLES = ("nodes", "edges", "declarations", "references", "results", "findings", "service_facts")
HISTORY_TABLES = ("changesets", "change_items")
HISTORY_EXTENT = "extent.json"  # in <store>/history: what `archhealth weekly` last extracted
PR_TASKS_PATH = Path("tasks") / "pr_tasks.parquet"  # in <store>: written by `archhealth import-tasks`


@dataclass(frozen=True)
class HistoryWindow:
    """The change history a snapshot sees: changesets committed after `since`, up to `until`."""

    since: datetime
    until: datetime

    @staticmethod
    def ending(until: datetime, days: int) -> HistoryWindow:
        return HistoryWindow(until - timedelta(days=days), until)

    @staticmethod
    def from_json(data: dict) -> HistoryWindow:
        return HistoryWindow(datetime.fromisoformat(data["since"]), datetime.fromisoformat(data["until"]))

    def to_json(self) -> dict:
        return {"since": self.since.isoformat(), "until": self.until.isoformat()}


@dataclass
class Snapshot:
    store: Path
    id: str

    @property
    def dir(self) -> Path:
        return self.store / "snapshots" / self.id

    @property
    def history_dir(self) -> Path:
        return self.store / "history"

    def info(self) -> dict:
        return json.loads((self.dir / "snapshot.json").read_text())

    def history_window(self) -> HistoryWindow | None:
        """None for a snapshot written before windows existed: it sees all history in the store."""
        info_path = self.dir / "snapshot.json"
        if not info_path.exists():
            return None
        window = json.loads(info_path.read_text()).get("history")
        return HistoryWindow.from_json(window) if window else None

    def analyzed(self) -> bool:
        return any((self.dir / "results").glob("*.parquet"))

    def table_dir(self, table: str) -> Path:
        return (self.history_dir if table in HISTORY_TABLES else self.dir) / table

    def clear(self, table: str, part: str = "") -> bool:
        """Remove a table's files, or one part's chunks; True if there were any."""
        directory = self.table_dir(table)
        if not part:
            existed = directory.exists()
            shutil.rmtree(directory, ignore_errors=True)
            return existed
        # Exactly this part's chunks: `jvm-acme__pay` must not match `jvm-acme__pay-server-0000`.
        chunk = re.compile(re.escape(part) + r"-\d+\.parquet")
        paths = [path for path in directory.glob("*.parquet") if chunk.fullmatch(path.name)]
        for path in paths:
            path.unlink()
        return bool(paths)

    def connect(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect()
        con.execute("SET preserve_insertion_order = false")
        for table in (*SNAPSHOT_TABLES, *HISTORY_TABLES):
            _create_view(con, f"raw_{table}", table, self.table_dir(table))
        con.execute(
            "CREATE VIEW nodes AS SELECT * FROM raw_nodes QUALIFY row_number() OVER (PARTITION BY id) = 1"
        )
        for table in (*SNAPSHOT_TABLES[1:], *HISTORY_TABLES):
            con.execute(f'CREATE VIEW "{table}" AS SELECT * FROM raw_{table}')
        # Edges written before `confidence_score` existed have none; treat them as fully trusted.
        con.execute(
            "CREATE OR REPLACE VIEW edges AS SELECT * REPLACE (coalesce(confidence_score, 1.0) AS confidence_score) FROM raw_edges"
        )
        window = self.history_window()
        if window:
            con.execute(
                "CREATE OR REPLACE VIEW changesets AS SELECT * FROM raw_changesets"
                f" WHERE time > '{window.since.isoformat()}'::TIMESTAMPTZ"
                f" AND time <= '{window.until.isoformat()}'::TIMESTAMPTZ"
            )
            con.execute(
                "CREATE OR REPLACE VIEW change_items AS SELECT * FROM raw_change_items"
                " SEMI JOIN changesets ON changesets.id = raw_change_items.changeset_id"
            )
            con.execute(
                f"CREATE VIEW history_window AS SELECT '{window.since.isoformat()}'::TIMESTAMPTZ AS since,"
                f" '{window.until.isoformat()}'::TIMESTAMPTZ AS until"
            )
        else:
            con.execute(
                "CREATE VIEW history_window AS SELECT min(time) AS since, max(time) AS until FROM changesets"
            )
        _create_pr_tasks_view(con, self.store / PR_TASKS_PATH)
        con.execute(_NODE_PLACES)
        con.execute(_FILE_TREE)
        return con


def materialize_file_tree(con: duckdb.DuckDBPyConnection) -> None:
    """Compute `file_tree` once into a temp table that shadows the view.

    The view walks every file's ancestors; queries that use it many times, such as analysis, are
    much faster against a table. Call it again after replacing `nodes`.
    """
    con.execute("CREATE OR REPLACE TEMP TABLE file_tree AS SELECT * FROM main.file_tree")


def create_snapshot(
    store: Path,
    inputs: dict[str, str],
    snapshot_id: str | None = None,
    history: HistoryWindow | None = None,
) -> Snapshot:
    now = datetime.now(UTC)
    snapshot_id = snapshot_id or now.strftime("%Y%m%dT%H%M%SZ")
    snapshot = Snapshot(Path(store), snapshot_id)
    snapshot.dir.mkdir(parents=True, exist_ok=True)
    info_path = snapshot.dir / "snapshot.json"
    info = json.loads(info_path.read_text()) if info_path.exists() else {"id": snapshot_id, "inputs": {}}
    info["time"] = now.isoformat()
    info["inputs"].update(inputs)
    if history:
        info["history"] = history.to_json()
    info_path.write_text(json.dumps(info, indent=2, sort_keys=True))
    return snapshot


def latest_snapshot(store: Path) -> Snapshot:
    """The most recently written snapshot, preferring analyzed ones; weekly snapshots of past dates are
    written in date order, so the newest week wins over older weeks but not over a newer `run`."""
    snapshots = [Snapshot(Path(store), path.name) for path in (Path(store) / "snapshots").iterdir()]
    snapshots = [snapshot for snapshot in snapshots if (snapshot.dir / "snapshot.json").exists()]
    if not snapshots:
        raise FileNotFoundError(f"no snapshots in {store}")
    return max(snapshots, key=lambda snapshot: (snapshot.analyzed(), snapshot.info()["time"]))


def open_snapshot(store: Path, snapshot_id: str | None) -> Snapshot:
    return Snapshot(Path(store), snapshot_id) if snapshot_id else latest_snapshot(store)


def _create_pr_tasks_view(con: duckdb.DuckDBPyConnection, path: Path) -> None:
    if path.exists():
        con.execute(f"CREATE VIEW pr_tasks AS SELECT * FROM read_parquet('{path}')")
        return
    con.register("pr_tasks_empty", pa.Table.from_pylist([], schema=PR_TASKS))
    con.execute("CREATE VIEW pr_tasks AS SELECT * FROM pr_tasks_empty")


def _create_view(con: duckdb.DuckDBPyConnection, name: str, table: str, directory: Path) -> None:
    empty = pa.Table.from_pylist([], schema=TABLES[table])
    con.register(f"{name}_empty", empty)
    if any(directory.glob("*.parquet")):
        # Parts written under an older schema lack newer columns; UNION BY NAME fills them with NULL.
        con.execute(
            f"CREATE VIEW {name} AS SELECT * FROM read_parquet('{directory}/*.parquet', union_by_name = true)"
            f" UNION ALL BY NAME SELECT * FROM {name}_empty"
        )
        return
    con.execute(f"CREATE VIEW {name} AS SELECT * FROM {name}_empty")


# Each file and module with its ancestor at every containment level (see `schema.py` for what the
# levels mean per language). Ancestors are found by walking `parent_id` and matching `kind`, so a
# language may leave a level out. A missing level takes the nearest ancestor above it: a file with no
# package belongs to its module at the package level, a module with no service to its repo, and so on.
# That keeps every node in the tree at every level, so roll-ups never drop it.
_NODE_PLACES = f"""
CREATE VIEW node_places AS
WITH RECURSIVE n AS MATERIALIZED (SELECT id, parent_id, kind FROM nodes),
walk(node, anc, parent, anc_kind, depth) AS (
    SELECT id, id, parent_id, kind, 0 FROM n WHERE kind IN ('file', 'module')
    UNION ALL
    SELECT w.node, p.id, p.parent_id, p.kind, w.depth + 1
    FROM walk w JOIN n p ON p.id = w.parent WHERE w.depth < {MAX_DEPTH}
),
found AS (
    SELECT node,
           arg_min(anc, depth) FILTER (WHERE anc_kind = 'package') AS package,
           arg_min(anc, depth) FILTER (WHERE anc_kind = 'module') AS module,
           arg_min(anc, depth) FILTER (WHERE anc_kind = 'service') AS service,
           arg_min(anc, depth) FILTER (WHERE anc_kind = 'repo') AS repo
    FROM walk GROUP BY node
)
SELECT node,
       coalesce(package, module, service, repo, '{SYSTEM_ID}') AS package,
       coalesce(module, service, repo, '{SYSTEM_ID}') AS module,
       coalesce(service, repo, '{SYSTEM_ID}') AS service,
       coalesce(repo, '{SYSTEM_ID}') AS repo
FROM found
"""

_FILE_TREE = f"""
CREATE VIEW file_tree AS
SELECT f.id AS file, p.package, p.module, p.service, p.repo,
       '{SYSTEM_ID}' AS system,
       coalesce(json_extract(f.attrs, '$.is_test')::BOOLEAN, false) AS is_test,
       json_extract_string(f.attrs, '$.language') AS language,
       coalesce(json_extract(f.attrs, '$.loc')::INTEGER, 0) AS loc
FROM nodes f
JOIN node_places p ON p.node = f.id
WHERE f.kind = 'file'
"""
