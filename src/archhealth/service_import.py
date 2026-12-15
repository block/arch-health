"""Replace a snapshot's external service facts after validating the complete input."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq

from archhealth.schema import CONFIDENCES, EDGES, SERVICE_KINDS
from archhealth.store import Snapshot

REQUIRED = {"src", "dst", "kind", "source", "confidence"}


def _check_fields(row: dict) -> None:
    if None in row or any(value is None for value in row.values()):
        raise ValueError("row has a different field count from its header")
    for key in REQUIRED:
        if row[key] != row[key].strip():
            raise ValueError(f"unexpected whitespace in {key}")


def _fact(row: dict) -> dict:
    _check_fields(row)
    kind = row["kind"]
    if kind not in SERVICE_KINDS or row["confidence"] not in CONFIDENCES:
        raise ValueError("unknown edge kind or evidence type")
    if not row["source"] or not row["src"]:
        raise ValueError("source and src are required")
    if bool(row["dst"]) == kind.startswith("covered_"):
        raise ValueError("dst is required for edges and must be empty for coverage rows")
    score = float(row.get("confidence_score") or 1.0)
    if not 0 <= score <= 1:
        raise ValueError("confidence_score must be between zero and one")
    attrs = _parse_attrs(row.get("attrs"))
    return {**row, "dst": row["dst"] or None, "attrs": attrs, "weight": 1.0, "confidence_score": score}


def _parse_attrs(value):
    attrs = json.loads(value or "{}")
    if not isinstance(attrs, dict):
        raise ValueError("attrs must be a JSON object")
    return json.dumps(attrs)


def import_facts(snapshot: Snapshot, path: Path) -> int:
    snapshot.info()  # refuse to create a partition in an unknown snapshot
    rows = _read_csv(path)
    directory = snapshot.table_dir("service_facts")
    directory.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=directory) as stage:
        output = Path(stage) / "facts.parquet"
        pq.write_table(pa.Table.from_pylist(rows, schema=EDGES), output)
        output.replace(directory / "external-0000.parquet")
    return len(rows)


def _read_csv(path):
    with path.open(newline="") as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames or []
        columns = set(fields)
        if len(columns) != len(fields):
            raise ValueError("duplicate CSV headers")
        if not REQUIRED <= columns <= REQUIRED | {"confidence_score", "attrs"}:
            raise ValueError(f"expected {sorted(REQUIRED)} with optional confidence_score and attrs")
        rows = []
        for row in reader:
            try:
                rows.append(_fact(row))
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{path}:{reader.line_num}: {exc}") from exc
    return rows
