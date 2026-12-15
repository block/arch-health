"""Structure metrics on a rolled-up dependency graph: reach, core/periphery, cycle size and instability.

- `vfi` and `vfo`: how many nodes can reach a node, or be reached from it, along dependencies, counting
  the node itself (Baldwin and Clark's visibility fan-in and fan-out). Mutually dependent nodes see the
  same set. `propagation_cost` is mean `vfo` over the node count: the share of the system a change to
  a random node can reach.
- `core_periphery_class`: a node with VFI and VFO both at least the median is `core`; high VFI only is
  `shared`; high VFO only is `control`; neither is `periphery`.
- `cycle_size`: size of the node's strongly connected component, 1 when it is in no cycle.
- `instability`: Ce / (Ca + Ce) from distinct outgoing and incoming dependencies (Martin).
- `sdp_violations`: how many of a node's direct dependencies are less stable than the node itself,
  against Martin's Stable Dependencies Principle (depend in the direction of stability).
  `sdp_violation_pct` is the share of all dependencies at the level that do so.

Reach is computed on the condensation DAG with one bit per node: a component's bitset is the union of its
own members and its dependencies' bitsets, and the reach count is the popcount. Components are processed
in levels, sinks first, so each step is a vectorised gather and OR. Bit columns are handled in blocks to
bound memory on large graphs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import numpy as np
import pyarrow as pa
from scipy import sparse
from scipy.sparse import csgraph

from archhealth.core.graph import Graph
from archhealth.core.rows import MetricRows

REACH_LEVELS = ("file", "package")
INSTABILITY_LEVELS = ("package", "module")

# Class codes stored as the metric value; the name goes in `details`.
CLASS_CODES = {"periphery": 0, "control": 1, "shared": 2, "core": 3}
_CLASS_NAMES = np.array(list(CLASS_CODES))

# A bitset block holds at most this many 64-bit words (256 MiB); wider graphs are done in several passes.
MAX_BLOCK_WORDS = 32_000_000


@dataclass(frozen=True)
class Reach:
    """Reach counts per node, itself included, and the strongly connected component of each node."""

    vfo: np.ndarray
    vfi: np.ndarray
    component: np.ndarray
    component_size: np.ndarray


def reach(matrix: sparse.csr_matrix) -> Reach:
    """VFO and VFI for every node of the graph with adjacency `matrix` (row depends on column)."""
    adjacency = (matrix > 0).astype(np.int32).tocsr()
    count, component = csgraph.connected_components(adjacency, directed=True, connection="strong")
    dag = _condense(adjacency, component, count)
    vfo = _reach_counts(dag, component)
    vfi = _reach_counts(dag.T.tocsr(), component)
    return Reach(vfo, vfi, component, np.bincount(component, minlength=count)[component])


def core_periphery(vfi: np.ndarray, vfo: np.ndarray) -> np.ndarray:
    """Class code per node from its VFI and VFO relative to the medians."""
    high_in, high_out = vfi >= np.median(vfi), vfo >= np.median(vfo)
    names = np.select([high_in & high_out, high_in, high_out], ["core", "shared", "control"], "periphery")
    return np.array([CLASS_CODES[name] for name in names], dtype=np.int64)


def instability(matrix: sparse.csr_matrix) -> np.ndarray:
    """Ce / (Ca + Ce) per node; NaN for a node with no dependencies either way."""
    present = matrix > 0
    efferent = np.asarray(present.sum(axis=1)).ravel().astype(float)
    afferent = np.asarray(present.sum(axis=0)).ravel().astype(float)
    total = efferent + afferent
    return np.divide(efferent, total, out=np.full(len(total), np.nan), where=total > 0)


def sdp_violations(matrix: sparse.csr_matrix, values: np.ndarray) -> tuple[np.ndarray, float]:
    """Per node, its dependencies with higher instability than its own; and their share of all edges."""
    edges = (matrix > 0).tocoo()
    keep = edges.row != edges.col
    src, dst = edges.row[keep], edges.col[keep]
    violates = values[dst] > values[src]
    per_node = np.bincount(src[violates], minlength=matrix.shape[0]).astype(float)
    return per_node, float(violates.mean()) if len(violates) else 0.0


def structure_tables(graph: Graph) -> list[pa.Table]:
    """`results` for the metrics that apply at this graph's level, as tables."""
    level, params = graph.spec.level, json.dumps(graph.spec.params())
    tables = []
    if level in REACH_LEVELS and graph.size:
        tables += _reach_tables(graph, level, params)
    if level in INSTABILITY_LEVELS and graph.size:
        values = instability(graph.matrix)
        defined = ~np.isnan(values)
        nodes = np.asarray(graph.nodes)[defined]
        tables.append(MetricRows("instability", level, params).table(nodes, values[defined]))
        violations, share = sdp_violations(graph.matrix, values)
        tables.append(MetricRows("sdp_violations", level, params).table(nodes, violations[defined]))
        tables.append(_scalar("sdp_violation_pct", level, params, share))
    return tables


def _reach_tables(graph: Graph, level: str, params: str) -> list[pa.Table]:
    nodes, size = graph.nodes, graph.size
    found = reach(graph.matrix)
    codes = core_periphery(found.vfi, found.vfo)
    names = _CLASS_NAMES[codes]
    details = [json.dumps({"class": name}) for name in names]
    return [
        MetricRows("vfo", level, params).table(nodes, found.vfo),
        MetricRows("vfi", level, params).table(nodes, found.vfi),
        MetricRows("cycle_size", level, params).table(nodes, found.component_size),
        MetricRows("core_periphery_class", level, params).table(nodes, codes, details=details),
        _scalar("propagation_cost", level, params, found.vfo.mean() / size),
        _scalar("core_size_pct", level, params, float(np.mean(codes == CLASS_CODES["core"]))),
    ]


def _scalar(metric: str, level: str, params: str, value: float) -> pa.Table:
    return MetricRows(metric, level, params).table([None], [value])


def _condense(adjacency: sparse.csr_matrix, component: np.ndarray, count: int) -> sparse.csr_matrix:
    """The DAG of components: one edge per pair of components with a dependency between them."""
    coo = adjacency.tocoo()
    src, dst = component[coo.row], component[coo.col]
    keep = src != dst
    dag = sparse.csr_matrix(
        (np.ones(keep.sum(), dtype=np.int32), (src[keep], dst[keep])), shape=(count, count)
    )
    dag.sum_duplicates()
    dag.data[:] = 1
    return dag


def _reach_counts(dag: sparse.csr_matrix, component: np.ndarray) -> np.ndarray:
    """For each node, how many nodes its component reaches in `dag`, own members included."""
    count, nodes = dag.shape[0], len(component)
    steps = _union_steps(dag, _levels(dag))
    words = (nodes + 63) // 64
    block = max(1, MAX_BLOCK_WORDS // max(count, 1))
    totals = np.zeros(count, dtype=np.int64)
    index = np.arange(nodes)
    for first in range(0, words, block):
        last = min(words, first + block)
        bits = np.zeros((count, last - first), dtype=np.uint64)
        mine = index[(index // 64 >= first) & (index // 64 < last)]
        np.bitwise_or.at(
            bits, (component[mine], mine // 64 - first), np.uint64(1) << (mine % 64).astype(np.uint64)
        )
        for targets, children, offsets in steps:
            bits[targets] |= np.bitwise_or.reduceat(bits[children], offsets, axis=0)
        totals += np.bitwise_count(bits).sum(axis=1, dtype=np.int64)
    return totals[component]


def _levels(dag: sparse.csr_matrix) -> list[np.ndarray]:
    """Components grouped so every component comes after all of its dependencies: sinks first."""
    remaining = np.diff(dag.indptr).copy()
    dependants = dag.T.tocsr()
    frontier = np.flatnonzero(remaining == 0)
    levels = []
    while frontier.size:
        levels.append(frontier)
        parents, shared = np.unique(
            dependants.indices[_ranges(dependants.indptr[frontier], dependants.indptr[frontier + 1])],
            return_counts=True,
        )
        remaining[parents] -= shared
        frontier = parents[remaining[parents] == 0]
    return levels


def _union_steps(dag: sparse.csr_matrix, levels: list[np.ndarray]) -> list[tuple]:
    """Per level: the components with dependencies, their dependencies flattened, and the group offsets."""
    steps = []
    for level in levels:
        starts, ends = dag.indptr[level], dag.indptr[level + 1]
        lengths = ends - starts
        with_children = lengths > 0
        if not with_children.any():
            continue
        children = dag.indices[_ranges(starts[with_children], ends[with_children])]
        kept = lengths[with_children]
        steps.append((level[with_children], children, np.cumsum(kept) - kept))
    return steps


def _ranges(starts: np.ndarray, ends: np.ndarray) -> np.ndarray:
    """The concatenation of `arange(start, end)` for each pair."""
    lengths = ends - starts
    return np.repeat(starts - (np.cumsum(lengths) - lengths), lengths) + np.arange(lengths.sum())
