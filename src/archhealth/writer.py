"""TableWriter: the only way extractors write rows. It rejects rows that break the schema."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from archhealth.schema import ENUM_COLUMNS, TABLES

FLUSH_ROWS = 500_000


class SchemaError(ValueError):
    pass


@dataclass
class ExtractorManifest:
    name: str
    version: str
    inputs: dict[str, str] = field(default_factory=dict)
    row_counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(self.__dict__, indent=2, sort_keys=True)


class TableWriter:
    """Buffers rows per table and writes them as Parquet parts under `table_dir(table)`.

    Each writer has a `part` name, such as `jvm-acme__billing`, so several extractors can write
    the same table in one snapshot without clobbering each other.
    """

    def __init__(self, table_dir: Callable[[str], Path], part: str):
        self.table_dir = table_dir
        self.part = part
        self._buffers: dict[str, list[dict]] = {name: [] for name in TABLES}
        self._chunks: dict[str, int] = {name: 0 for name in TABLES}
        self.row_counts: dict[str, int] = {name: 0 for name in TABLES}

    def write(self, table: str, row: dict) -> None:
        _validate(table, row)
        buffer = self._buffers[table]
        buffer.append(row)
        self.row_counts[table] += 1
        if len(buffer) >= FLUSH_ROWS:
            self._flush(table)

    def write_many(self, table: str, rows) -> None:
        for row in rows:
            self.write(table, row)

    def close(self) -> dict[str, int]:
        for table in TABLES:
            self._flush(table)
        return {name: count for name, count in self.row_counts.items() if count}

    def _flush(self, table: str) -> None:
        rows = self._buffers[table]
        if not rows:
            return
        directory = self.table_dir(table)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{self.part}-{self._chunks[table]:04d}.parquet"
        pq.write_table(pa.Table.from_pylist(rows, schema=TABLES[table]), path)
        self._chunks[table] += 1
        self._buffers[table] = []


class MemoryWriter(TableWriter):
    """A TableWriter that keeps its rows in `rows`, for re-reading a few files without a snapshot."""

    def __init__(self):
        super().__init__(lambda table: Path(), "memory")
        self.rows: dict[str, list[dict]] = {name: [] for name in TABLES}

    def _flush(self, table: str) -> None:
        self.rows[table].extend(self._buffers[table])
        self._buffers[table] = []


def _validate(table: str, row: dict) -> None:
    schema = TABLES.get(table)
    if schema is None:
        raise SchemaError(f"unknown table {table!r}")
    unknown = set(row) - set(schema.names)
    if unknown:
        raise SchemaError(f"{table}: unknown columns {sorted(unknown)}")
    for column, allowed in ENUM_COLUMNS.get(table, {}).items():
        value = row.get(column)
        if value not in allowed:
            raise SchemaError(f"{table}.{column}: {value!r} is not one of {sorted(allowed)}")
