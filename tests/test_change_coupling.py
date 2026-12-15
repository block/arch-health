"""Service change coupling from hand-built history and imported tasks."""

import json

import duckdb
import pytest
from scipy import sparse

from archhealth.core.change_coupling import MAX_SERVICES_PER_TASK, change_coupling_tables
from archhealth.core.graph import Graph, GraphSpec

FILES = {"a1": "svc:A", "a2": "svc:A", "b1": "svc:B", "c1": "svc:C", "root": "repo:r"}


@pytest.fixture
def con():
    con = duckdb.connect()
    con.execute("CREATE TABLE file_tree (file VARCHAR, service VARCHAR, repo VARCHAR)")
    con.executemany("INSERT INTO file_tree VALUES (?, ?, 'repo:r')", list(FILES.items()))
    con.execute(
        "CREATE TABLE changesets (id VARCHAR, repo VARCHAR, commit_sha VARCHAR, time TIMESTAMPTZ, author VARCHAR,"
        " keys VARCHAR, is_merge BOOLEAN, files_changed INTEGER)"
    )
    con.execute("CREATE TABLE change_items (changeset_id VARCHAR, node_id VARCHAR)")
    con.execute("CREATE TABLE pr_tasks (repo VARCHAR, pr BIGINT, task VARCHAR)")
    return con


def change(con, pr: int, files: tuple[str, ...], merge: bool = False) -> None:
    keys = json.dumps({"pr": pr})
    con.execute(
        "INSERT INTO changesets VALUES (?, 'acme/R', 'sha', '2026-01-01', 'a', ?, ?, ?)",
        [f"c{pr}", keys, merge, len(files)],
    )
    con.executemany("INSERT INTO change_items VALUES (?, ?)", [(f"c{pr}", f) for f in files])


def graph() -> Graph:
    """A depends on B with weight 3."""
    matrix = sparse.csr_matrix(([3.0], ([0], [1])), shape=(3, 3))
    return Graph(GraphSpec("service"), ["svc:A", "svc:B", "svc:C"], matrix)


def metrics(con):
    rows = [row for table in change_coupling_tables(con, graph()) for row in table.to_pylist()]
    return {(r["metric"], r["node"] or r["scope_node"], r["node2"]): r for r in rows}


def test_a_task_split_over_prs_couples_services_like_one_pr(con):
    change(con, 1, ("a1", "b1"))  # one PR changes A and B
    change(con, 2, ("a2",))  # a task of two PRs: A here, B in the next
    change(con, 3, ("b1",))
    change(con, 4, ("c1", "root"))  # C alone; the file with no service doesn't count
    con.execute("INSERT INTO pr_tasks VALUES ('acme/r', 2, 't'), ('acme/r', 3, 't')")
    result = metrics(con)
    pair = result[("change_coupling", "svc:A", "svc:B")]
    assert pair["value"] == 2
    details = json.loads(pair["details"])
    assert details == {
        "same_pr": 1,
        "tasks_a": 2,
        "tasks_b": 2,
        "share_a": 1.0,
        "share_b": 1.0,
        "code_ab": 3.0,
        "code_ba": 0.0,
    }
    assert result[("cross_service_change_share", "svc:A", None)]["value"] == 1.0
    assert result[("cross_service_change_share", "svc:C", None)]["value"] == 0.0
    assert ("change_coupling", "svc:A", "svc:C") not in result
    assert json.loads(pair["params"])["pr_tasks"] == 2
    for scope in ("sys:root", "repo:r"):
        assert result[("cross_service_change_share", scope, None)]["value"] == pytest.approx(2 / 3)
        assert result[("cross_service_pr_share", scope, None)]["value"] == 0.25  # only PR 1 of 4
        assert result[("change_coupled_pairs", scope, None)]["value"] == 0


def test_without_tasks_only_prs_couple(con):
    change(con, 1, ("a1", "b1"))
    change(con, 2, ("a2",))
    change(con, 3, ("b1",))
    result = metrics(con)
    assert ("change_coupling", "svc:A", "svc:B") not in result  # one task only, under the minimum of 2
    assert result[("cross_service_change_share", "svc:A", None)]["value"] == 0.5


def test_merges_and_sweeping_tasks_are_left_out(con):
    change(con, 1, ("a1", "b1"), merge=True)
    change(con, 2, ("a1", "b1"), merge=True)
    sweeping = tuple(f"x{i}" for i in range(MAX_SERVICES_PER_TASK + 1))
    con.executemany("INSERT INTO file_tree VALUES (?, ?, 'repo:r')", [(f, f"svc:{f}") for f in sweeping])
    change(con, 3, ("a1", "b1", *sweeping))
    change(con, 4, ("a1", "b1", *sweeping))
    assert metrics(con) == {}


def test_partners_count_pairs_changed_together_often(con):
    for pr in range(1, 6):
        change(con, pr, ("a1", "b1"))
    change(con, 6, ("a1", "c1"))
    change(con, 7, ("a2", "c1"))
    result = metrics(con)
    assert result[("change_coupled_services", "svc:A", None)]["value"] == 1  # B in 5 tasks; C only in 2
    assert result[("change_coupling", "svc:A", "svc:C")]["value"] == 2
    assert result[("change_coupled_pairs", "sys:root", None)]["value"] == 1
