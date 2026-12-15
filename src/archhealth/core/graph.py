"""Roll file-level edges up to a containment level and load them as a sparse matrix."""

from __future__ import annotations

from dataclasses import dataclass, field

import duckdb
import numpy as np
from scipy import sparse

from archhealth.schema import LEVELS

CODE_EDGE_KINDS = ("import", "type_use")
# Edges a resolver scores below this are left out of the default graph. Resolvers score by how likely
# a binding is right; see `resolvers.py`. Edges with no score on file count as fully trusted.
DEFAULT_MIN_CONFIDENCE = 0.5


@dataclass(frozen=True)
class GraphSpec:
    """Which edges make up the dependency graph at a level. Every result records this.

    Edges are selected by `kind` and by `confidence_score`, never by which language or resolver
    produced them, so a new language's edges join the graph without any change here.
    """

    level: str
    kinds: tuple[str, ...] = CODE_EDGE_KINDS
    min_confidence: float = DEFAULT_MIN_CONFIDENCE
    include_tests: bool = False

    def __post_init__(self):
        if self.level not in LEVELS:
            raise ValueError(f"unknown level {self.level!r}; expected one of {LEVELS}")

    def params(self) -> dict:
        return {
            "kinds": list(self.kinds),
            "min_confidence": self.min_confidence,
            "include_tests": self.include_tests,
        }

    def edge_filter(self, alias: str = "e") -> str:
        """SQL condition on the `edges` table (aliased `alias`) that keeps this graph's edges."""
        kinds = ", ".join(f"'{kind}'" for kind in self.kinds)
        return f"{alias}.kind IN ({kinds}) AND {alias}.confidence_score >= {float(self.min_confidence)!r}"


@dataclass
class Graph:
    spec: GraphSpec
    nodes: list[str]
    matrix: sparse.csr_matrix
    index: dict[str, int] = field(init=False)

    def __post_init__(self):
        self.index = {node: i for i, node in enumerate(self.nodes)}

    @property
    def size(self) -> int:
        return len(self.nodes)


def rolled_up_edges_sql(spec: GraphSpec) -> str:
    """SQL for (src, dst, weight, file_edges) at `spec.level`, with self-loops dropped."""
    level = spec.level
    tests = "" if spec.include_tests else "AND NOT a.is_test AND NOT b.is_test"
    return f"""
        SELECT a.{level} AS src, b.{level} AS dst, sum(e.weight) AS weight, count(*) AS file_edges
        FROM edges e
        JOIN file_tree a ON a.file = e.src
        JOIN file_tree b ON b.file = e.dst
        WHERE {spec.edge_filter("e")} {tests} AND a.{level} <> b.{level}
        GROUP BY 1, 2
    """


def node_universe_sql(spec: GraphSpec) -> str:
    tests = "" if spec.include_tests else "WHERE NOT is_test"
    return f"SELECT DISTINCT {spec.level} AS node FROM file_tree {tests}"


def load_graph(con: duckdb.DuckDBPyConnection, spec: GraphSpec) -> Graph:
    nodes = sorted(row[0] for row in con.execute(node_universe_sql(spec)).fetchall())
    index = {node: i for i, node in enumerate(nodes)}
    edges = con.sql(rolled_up_edges_sql(spec)).to_arrow_table()
    src = np.fromiter((index[n] for n in edges.column("src").to_pylist()), dtype=np.int64)
    dst = np.fromiter((index[n] for n in edges.column("dst").to_pylist()), dtype=np.int64)
    weight = edges.column("weight").to_numpy()
    matrix = sparse.csr_matrix((weight, (src, dst)), shape=(len(nodes), len(nodes)))
    return Graph(spec, nodes, matrix)
