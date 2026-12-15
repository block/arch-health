"""Module boundary metrics on hand-built edges: interface files, undeclared and unused dependencies."""

import duckdb
import pytest

from archhealth.core.boundaries import boundary_tables
from archhealth.core.graph import GraphSpec

# M1 has f1, f2 and a test file t1; M2 has g1; M3 has h1; M4 has i1.
FILES = [
    ("f1", "M1", False),
    ("f2", "M1", False),
    ("t1", "M1", True),
    ("g1", "M2", False),
    ("h1", "M3", False),
    ("i1", "M4", False),
]
CODE = [
    ("f1", "g1", "import", 1.0),  # M1 → M2: declared
    ("f2", "g1", "type_use", 1.0),  # same module pair, second file
    ("f1", "h1", "import", 1.0),  # M1 → M3: no build_dep either way
    ("t1", "i1", "import", 1.0),  # only test code uses M4
    ("g1", "f1", "import", 0.2),  # below the minimum confidence: not a code edge
]
BUILD_DEPS = [("M1", "M2"), ("M2", "M3"), ("M1", "M4")]  # M2 → M3 is never used in code


@pytest.fixture
def con():
    con = duckdb.connect()
    con.execute("CREATE TABLE file_tree (file VARCHAR, module VARCHAR, is_test BOOLEAN)")
    con.executemany("INSERT INTO file_tree VALUES (?, ?, ?)", FILES)
    con.execute("CREATE TABLE node_places (node VARCHAR, module VARCHAR)")
    con.executemany(
        "INSERT INTO node_places VALUES (?, ?)",
        [(f, m) for f, m, _ in FILES] + [(m, m) for m in ("M1", "M2", "M3", "M4")],
    )
    con.execute(
        "CREATE TABLE edges (src VARCHAR, dst VARCHAR, kind VARCHAR, weight DOUBLE, source VARCHAR, confidence_score DOUBLE)"
    )
    con.executemany("INSERT INTO edges VALUES (?, ?, ?, 1, 'x', ?)", CODE)
    con.executemany(
        "INSERT INTO edges VALUES (?, ?, 'build_dep', 1, 'x', 1.0)", [(a, b) for a, b in BUILD_DEPS]
    )
    return con


def metrics(con):
    found = {}
    for table in boundary_tables(con, GraphSpec("file")):
        for row in table.to_pylist():
            found[(row["metric"], row["node"], row["node2"])] = row["value"]
    return found


def test_interface_files_are_the_ones_other_modules_reference(con):
    found = metrics(con)
    assert {f: found[("interface_file", f, None)] for f in ("f1", "f2", "g1", "h1", "i1")} == {
        "f1": 0,
        "f2": 0,
        "g1": 1,
        "h1": 1,
        "i1": 0,
    }
    assert ("interface_file", "t1", None) not in found  # test files are left out


def test_interface_width_is_the_share_of_a_modules_files_that_are_referenced(con):
    found = metrics(con)
    assert found[("interface_width", "M1", None)] == 0
    assert found[("interface_width", "M2", None)] == 1
    assert found[("interface_width", "M3", None)] == 1


def test_code_between_modules_with_no_build_dep_is_undeclared(con):
    found = metrics(con)
    undeclared = {key[1:]: value for key, value in found.items() if key[0] == "undeclared_dependency"}
    assert undeclared == {("M1", "M3"): 1}
    assert found[("undeclared_dependency_count", "M1", None)] == 1


def test_a_build_dep_without_code_is_unused_but_test_code_counts_as_use(con):
    found = metrics(con)
    unused = {key[1:] for key, value in found.items() if key[0] == "unused_declared_dependency"}
    assert unused == {("M2", "M3")}  # M1 → M4 is used by a test file; M1 → M2 by code
    assert found[("unused_declared_dependency_count", "M2", None)] == 1


def test_a_build_dep_in_the_other_direction_still_declares_the_pair(con):
    con.execute("INSERT INTO edges VALUES ('M3', 'M1', 'build_dep', 1, 'x', 1.0)")
    found = metrics(con)
    assert not [key for key in found if key[0] == "undeclared_dependency"]
