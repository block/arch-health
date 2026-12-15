import numpy as np
from scipy import sparse
from scipy.sparse import csgraph

from archhealth.core.cycles import find_cycles
from archhealth.core.graph import Graph, GraphSpec


def graph_of(edges: list[tuple[int, int, float]], n: int) -> Graph:
    rows, cols, weights = zip(*edges, strict=True)
    matrix = sparse.csr_matrix((weights, (rows, cols)), shape=(n, n))
    return Graph(GraphSpec("file"), [f"n{i}" for i in range(n)], matrix)


def test_finds_components_and_cyclicity():
    # 0 ⇄ 1 ⇄ 2 is one cycle, 3 → 4 → 3 another, 5 is acyclic.
    graph = graph_of([(0, 1, 1), (1, 2, 1), (2, 0, 1), (3, 4, 1), (4, 3, 1), (4, 5, 1)], 6)
    summary = find_cycles(graph)
    assert [cycle.size for cycle in summary.cycles] == [3, 2]
    assert summary.cyclicity == 9 + 4
    assert summary.largest == 3
    assert summary.node_pct == 5 / 6


def test_cut_prefers_light_edges_and_breaks_every_cycle():
    # A heavy forward chain 0 → 1 → 2 → 3 with light back edges.
    edges = [(0, 1, 10), (1, 2, 10), (2, 3, 10), (3, 0, 1), (2, 1, 1), (3, 1, 2)]
    graph = graph_of(edges, 4)
    cycle = find_cycles(graph).cycles[0]
    assert cycle.cut_weight == 4
    assert {(src, dst) for src, dst, _ in cycle.cut} == {(3, 0), (2, 1), (3, 1)}
    kept = [(s, d, w) for s, d, w in edges if (s, d) not in {(c[0], c[1]) for c in cycle.cut}]
    rest = graph_of(kept, 4).matrix
    count, _ = csgraph.connected_components(rest, directed=True, connection="strong")
    assert count == 4


def test_cut_on_random_graphs_always_leaves_a_dag():
    rng = np.random.default_rng(7)
    for _ in range(20):
        n = 30
        edges = {(int(a), int(b)) for a, b in rng.integers(0, n, size=(120, 2)) if a != b}
        graph = graph_of([(a, b, float(rng.integers(1, 5))) for a, b in edges], n)
        cut = {(s, d) for cycle in find_cycles(graph).cycles for s, d, _ in cycle.cut}
        kept = [(a, b, 1.0) for a, b in edges if (a, b) not in cut]
        count, _ = csgraph.connected_components(graph_of(kept, n).matrix, directed=True, connection="strong")
        assert count == n
