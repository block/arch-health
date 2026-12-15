"""Dependency cycles: strongly connected components and the cheapest edges to cut.

Metrics: `cycle_count`, `cycle_largest`, `cycle_node_pct` and `cyclicity`
(Σ size², from Sonargraph). The cut is a greedy minimum feedback arc set (Eades, Lin and Smyth
1993): the edges to remove so the component has no cycle, weighted by how many references each
edge carries, so a light back-edge is preferred over a heavy one.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass

import numpy as np
from scipy import sparse
from scipy.sparse import csgraph

from archhealth.core.graph import Graph


@dataclass
class Cycle:
    members: list[int]
    internal_edges: int
    internal_weight: float
    cut: list[tuple[int, int, float]]

    @property
    def size(self) -> int:
        return len(self.members)

    @property
    def cut_weight(self) -> float:
        return sum(weight for _, _, weight in self.cut)


@dataclass
class CycleSummary:
    cycles: list[Cycle]
    node_count: int

    @property
    def cycle_count(self) -> int:
        return len(self.cycles)

    @property
    def largest(self) -> int:
        return max((cycle.size for cycle in self.cycles), default=0)

    @property
    def nodes_in_cycles(self) -> int:
        return sum(cycle.size for cycle in self.cycles)

    @property
    def node_pct(self) -> float:
        return self.nodes_in_cycles / self.node_count if self.node_count else 0.0

    @property
    def cyclicity(self) -> int:
        return sum(cycle.size**2 for cycle in self.cycles)


def find_cycles(graph: Graph) -> CycleSummary:
    _, labels = csgraph.connected_components(graph.matrix, directed=True, connection="strong")
    sizes = np.bincount(labels)
    cycles = []
    for label in np.flatnonzero(sizes > 1):
        members = np.flatnonzero(labels == label)
        cycles.append(_cycle(graph.matrix, members))
    cycles.sort(key=lambda cycle: -cycle.size)
    return CycleSummary(cycles, graph.size)


def _cycle(matrix: sparse.csr_matrix, members: np.ndarray) -> Cycle:
    sub = matrix[members][:, members].tocoo()
    edges = [
        (int(members[i]), int(members[j]), float(w))
        for i, j, w in zip(sub.row, sub.col, sub.data, strict=True)
    ]
    order = _eades_order(members.tolist(), edges)
    position = {node: i for i, node in enumerate(order)}
    cut = [edge for edge in edges if position[edge[0]] >= position[edge[1]]]
    cut.sort(key=lambda edge: edge[2])
    return Cycle(members.tolist(), len(edges), float(sub.data.sum()), cut)


def _eades_order(nodes: list[int], edges: list[tuple[int, int, float]]) -> list[int]:
    """Order nodes so few, light edges point backwards. Edges pointing backwards form the cut."""
    state = _GreedyState(nodes, edges)
    left: list[int] = []
    right: list[int] = []
    while state.remaining:
        sink = state.pop_sink()
        if sink is not None:
            right.append(sink)
            continue
        source = state.pop_source()
        left.append(source if source is not None else state.pop_best())
    return left + right[::-1]


class _GreedyState:
    """Weighted in/out degrees of the nodes left, with a lazy heap on out − in weight."""

    def __init__(self, nodes: list[int], edges: list[tuple[int, int, float]]):
        self.out, self.into = _adjacency(nodes, edges)
        self.out_weight = {node: sum(self.out[node].values()) for node in nodes}
        self.in_weight = {node: sum(self.into[node].values()) for node in nodes}
        self.remaining = set(nodes)
        self.sinks = [node for node in nodes if not self.out[node]]
        self.sources = [node for node in nodes if not self.into[node]]
        self.heap = [(-self._delta(node), node) for node in nodes]
        heapq.heapify(self.heap)

    def pop_sink(self) -> int | None:
        return self._pop_from(self.sinks, self.out)

    def pop_source(self) -> int | None:
        return self._pop_from(self.sources, self.into)

    def pop_best(self) -> int:
        while True:
            delta, node = heapq.heappop(self.heap)
            if node in self.remaining and -delta == self._delta(node):
                self._remove(node)
                return node

    def _pop_from(self, candidates: list[int], degree: dict[int, dict[int, float]]) -> int | None:
        while candidates:
            node = candidates.pop()
            if node in self.remaining and not degree[node]:
                self._remove(node)
                return node
        return None

    def _delta(self, node: int) -> float:
        return self.out_weight[node] - self.in_weight[node]

    def _remove(self, node: int) -> None:
        self.remaining.discard(node)
        for dst, weight in self.out.pop(node).items():
            del self.into[dst][node]
            self.in_weight[dst] -= weight
            self._touch(dst, became_source=not self.into[dst])
        for src, weight in self.into.pop(node).items():
            del self.out[src][node]
            self.out_weight[src] -= weight
            self._touch(src, became_sink=not self.out[src])

    def _touch(self, node: int, became_source: bool = False, became_sink: bool = False) -> None:
        if became_source:
            self.sources.append(node)
        if became_sink:
            self.sinks.append(node)
        heapq.heappush(self.heap, (-self._delta(node), node))


def _adjacency(
    nodes: list[int], edges: list[tuple[int, int, float]]
) -> tuple[dict[int, dict[int, float]], dict[int, dict[int, float]]]:
    """Outgoing and incoming edge weights per node."""
    out: dict[int, dict[int, float]] = {node: {} for node in nodes}
    into: dict[int, dict[int, float]] = {node: {} for node in nodes}
    for src, dst, weight in edges:
        out[src][dst] = weight
        into[dst][src] = weight
    return out, into
