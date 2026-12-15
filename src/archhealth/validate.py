"""`archhealth validate`: check every Parquet part against the schema, and edges against nodes."""

from __future__ import annotations

import pyarrow.parquet as pq

from archhealth.resolvers import unhandled_kinds
from archhealth.schema import ENUM_COLUMNS, TABLES
from archhealth.store import HISTORY_TABLES, SNAPSHOT_TABLES, Snapshot


def validate(snapshot: Snapshot) -> list[str]:
    problems = []
    for table in (*SNAPSHOT_TABLES, *HISTORY_TABLES):
        for path in sorted(snapshot.table_dir(table).glob("*.parquet")):
            problems += _check_part(table, path)
    con = snapshot.connect()
    dangling = con.execute("""
        SELECT count(*) FROM edges e
        WHERE NOT EXISTS (SELECT 1 FROM nodes WHERE id = e.src) OR NOT EXISTS (SELECT 1 FROM nodes WHERE id = e.dst)
    """).fetchone()[0]
    if dangling:
        problems.append(f"edges: {dangling} edges point at nodes no extractor wrote")
    problems += _unhandled(con)
    return problems


def _unhandled(con) -> list[str]:
    """Reference and declaration kinds no registered resolver handles: they can never become edges."""
    references = {row[0] for row in con.execute('SELECT DISTINCT kind FROM "references"').fetchall()}
    declarations = {row[0] for row in con.execute("SELECT DISTINCT kind FROM declarations").fetchall()}
    unhandled = unhandled_kinds(references, declarations)
    return [f"{table}: no resolver handles kinds {kinds}" for table, kinds in unhandled.items() if kinds]


def _check_part(table: str, path) -> list[str]:
    data = pq.read_table(path)
    expected = TABLES[table]
    if not data.schema.equals(expected, check_metadata=False):
        return [f"{path}: schema differs from {table} v0.1"]
    problems = []
    for column, allowed in ENUM_COLUMNS.get(table, {}).items():
        bad = set(data.column(column).unique().to_pylist()) - allowed
        if bad:
            problems.append(f"{path}: {table}.{column} has values outside the enum: {sorted(map(str, bad))}")
    return problems
