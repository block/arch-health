"""Reach, core/periphery, cycle size and instability on small graphs with known answers."""

import numpy as np
import pytest
from scipy import sparse

from archhealth.core import structure
from archhealth.core.graph import Graph, GraphSpec
from archhealth.core.structure import (
    CLASS_CODES,
    core_periphery,
    instability,
    reach,
    sdp_violations,
    structure_tables,
)

# a → b → c → d, c → e, and e ⇄ f: a chain with a two-node cycle at its end.
A, B, C, D, E, F = range(6)
CHAIN_AND_CYCLE = [(A, B), (B, C), (C, D), (C, E), (E, F), (F, E)]


def matrix_of(edges, n):
    rows, cols = zip(*edges, strict=True)
    return sparse.csr_matrix((np.ones(len(edges)), (rows, cols)), shape=(n, n))


def test_reach_counts_include_the_node_and_treat_a_cycle_as_one():
    found = reach(matrix_of(CHAIN_AND_CYCLE, 6))
    assert found.vfo.tolist() == [6, 5, 4, 1, 2, 2]
    assert found.vfi.tolist() == [1, 2, 3, 4, 5, 5]
    assert found.component_size.tolist() == [1, 1, 1, 1, 2, 2]


def test_reach_matches_a_transitive_closure_on_a_random_graph():
    rng = np.random.default_rng(7)
    n = 150
    dense = (rng.random((n, n)) < 0.02).astype(float)
    np.fill_diagonal(dense, 0)
    closure = np.linalg.matrix_power(np.eye(n) + dense, n) > 0
    found = reach(sparse.csr_matrix(dense))
    assert found.vfo.tolist() == closure.sum(axis=1).tolist()
    assert found.vfi.tolist() == closure.sum(axis=0).tolist()


def test_reach_is_the_same_when_bit_columns_are_processed_in_blocks(monkeypatch):
    chain = matrix_of([(i, i + 1) for i in range(129)], 130)  # spans three 64-bit words
    whole = reach(chain)
    monkeypatch.setattr(structure, "MAX_BLOCK_WORDS", 130)  # one word column per pass
    blocked = reach(chain)
    assert whole.vfo.tolist() == list(range(130, 0, -1))
    assert blocked.vfo.tolist() == whole.vfo.tolist()
    assert blocked.vfi.tolist() == whole.vfi.tolist() == list(range(1, 131))


def test_core_periphery_splits_on_the_medians():
    found = reach(matrix_of(CHAIN_AND_CYCLE, 6))
    codes = core_periphery(found.vfi, found.vfo)
    # median VFI 3.5, median VFO 3: a, b, c reach a lot (control); d, e, f are used by a lot (shared).
    assert codes.tolist() == [CLASS_CODES["control"]] * 3 + [CLASS_CODES["shared"]] * 3


def test_a_mutually_dependent_group_is_the_core():
    triangle = reach(matrix_of([(0, 1), (1, 2), (2, 0)], 3))
    assert core_periphery(triangle.vfi, triangle.vfo).tolist() == [CLASS_CODES["core"]] * 3
    assert CLASS_CODES["periphery"] == 0


def test_instability_is_efferent_over_total_coupling():
    # a → b → c, plus an isolated node: a is maximally unstable, c maximally stable.
    values = instability(matrix_of([(0, 1), (1, 2)], 4))
    assert values[:3].tolist() == [1.0, 0.5, 0.0]
    assert np.isnan(values[3])


def test_structure_tables_write_per_node_rows_and_level_totals():
    graph = Graph(GraphSpec("file"), [f"n{i}" for i in range(6)], matrix_of(CHAIN_AND_CYCLE, 6))
    rows = {}
    for table in structure_tables(graph):
        for row in table.to_pylist():
            rows[(row["metric"], row["node"])] = row
    assert rows[("vfo", "n0")]["value"] == 6
    assert rows[("vfi", "n5")]["value"] == 5
    assert rows[("cycle_size", "n4")]["value"] == 2
    assert rows[("cycle_size", "n0")]["value"] == 1
    assert rows[("core_periphery_class", "n3")]["value"] == CLASS_CODES["shared"]
    assert rows[("core_periphery_class", "n3")]["details"] == '{"class": "shared"}'
    assert rows[("propagation_cost", None)]["value"] == pytest.approx(20 / 36)
    assert rows[("core_size_pct", None)]["value"] == 0
    assert ("instability", "n0") not in rows  # file level has no instability


def test_instability_is_written_at_package_level_and_skips_isolated_nodes():
    graph = Graph(GraphSpec("package"), list("pqrs"), matrix_of([(0, 1), (1, 2)], 4))
    found = {
        row["node"]: row["value"]
        for table in structure_tables(graph)
        for row in table.to_pylist()
        if row["metric"] == "instability"
    }
    assert found == {"p": 1.0, "q": 0.5, "r": 0.0}


def test_sdp_violations_count_dependencies_on_less_stable_nodes():
    # 0 has I = 2/4; 1 has I = 3/4, so 0 → 1 points away from stability. Every other edge is fine.
    edges = [(0, 1), (2, 0), (3, 0), (0, 4), (1, 5), (1, 6), (1, 7)]
    matrix = matrix_of(edges, 8)
    per_node, share = sdp_violations(matrix, instability(matrix))
    assert per_node.tolist() == [1, 0, 0, 0, 0, 0, 0, 0]
    assert share == pytest.approx(1 / 7)
