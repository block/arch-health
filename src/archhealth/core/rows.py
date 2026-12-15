"""Build `results` rows in bulk: one metric over many nodes, as an Arrow table in the `RESULTS` schema."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import pyarrow as pa

from archhealth.schema import RESULTS, SYSTEM_ID


@dataclass(frozen=True)
class MetricRows:
    """One metric at one level, with the graph parameters it was computed under."""

    metric: str
    level: str
    params: str
    scope: str = SYSTEM_ID

    def table(
        self,
        nodes: Sequence[str],
        values: Sequence[float],
        node2: Sequence[str] | None = None,
        details: Sequence[str | None] | None = None,
    ) -> pa.Table:
        """One row per node (or node pair, with `node2`); `details` is optional JSON per row."""
        size = len(nodes)
        text = pa.string()
        columns = {
            "metric": pa.repeat(pa.scalar(self.metric, text), size),
            "level": pa.repeat(pa.scalar(self.level, text), size),
            "scope_node": pa.repeat(pa.scalar(self.scope, text), size),
            "node": _array(nodes, text),
            "node2": _array(node2, text) if node2 is not None else pa.nulls(size, text),
            "params": pa.repeat(pa.scalar(self.params, text), size),
            "value": _array(values, pa.float64()),
            "details": _array(details, text) if details is not None else pa.nulls(size, text),
        }
        return pa.table(columns, schema=RESULTS)


def _array(values, type_: pa.DataType):
    if isinstance(values, pa.Array | pa.ChunkedArray):
        return values.cast(type_)
    return pa.array(values, type_)
