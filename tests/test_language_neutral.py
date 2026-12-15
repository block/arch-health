"""The core knows no language: a second language plugs in with an extractor and a resolver alone."""

import json
from types import SimpleNamespace

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from archhealth.core.analyze import analyze
from archhealth.core.graph import GraphSpec, load_graph
from archhealth.gitsource import RepoSpec
from archhealth.link import link
from archhealth.pipeline import run_extractor
from archhealth.schema import EDGES, TABLES
from archhealth.store import create_snapshot, materialize_file_tree
from archhealth.validate import validate
from archhealth.writer import ExtractorManifest

REPO = "toy/repo"
A, B, C = (f"file:{REPO}:{name}.toy" for name in "abc")
MOD_X, MOD_Y = f"mod:{REPO}:x", f"mod:{REPO}:y"


def _node(node_id, parent, kind, **attrs):
    return {"id": node_id, "parent_id": parent, "kind": kind, "name": node_id, "attrs": json.dumps(attrs)}


def _toy_extract(config, out):
    """A made-up language with only repo → module → file: no service and no package level."""
    repo = f"repo:{REPO}"
    out.write("nodes", _node(repo, "sys:root", "repo"))
    for module in (MOD_X, MOD_Y):
        out.write("nodes", _node(module, repo, "module"))
    for file, module, defines, uses in ((A, MOD_X, "a", "b"), (B, MOD_Y, "b", "a"), (C, MOD_Y, "c", "a")):
        out.write("nodes", _node(file, module, "file", language="toy", loc=3, is_test=False))
        out.write("declarations", {"node": file, "kind": "toy_symbol", "key": defines})
        out.write("references", {"src": file, "kind": "toy_use", "target": uses, "scope": ""})
        out.write("references", {"src": file, "kind": "toy_guess", "target": uses, "scope": ""})
    return ExtractorManifest("toy", "0")


_RESOLVER_SQL = f"""
SELECT r.src, r.target, d.node AS dst, 'import' AS kind, 'toy:use' AS source,
       'observed_code' AS confidence, 0.9::DOUBLE AS confidence_score, false AS gated
FROM "references" r JOIN declarations d ON d.key = r.target AND d.kind = 'toy_symbol'
WHERE r.kind = 'toy_use' AND r.src <> '{C}'
UNION ALL
SELECT r.src, r.target, d.node, 'import', 'toy:guess', 'inferred', 0.3::DOUBLE, false
FROM "references" r JOIN declarations d ON d.key = r.target AND d.kind = 'toy_symbol'
WHERE r.kind = 'toy_guess' AND r.src = '{C}'
"""

TOY_EXTRACTOR = SimpleNamespace(NAME="toy", VERSION="0", extract=_toy_extract)
TOY_RESOLVER = SimpleNamespace(
    NAME="toy",
    SOURCES=("toy:use", "toy:guess"),
    REFERENCE_KINDS=frozenset({"toy_use", "toy_guess"}),
    DECLARATION_KINDS=frozenset({"toy_symbol"}),
    candidates_sql=lambda: _RESOLVER_SQL,
)


@pytest.fixture
def toy_snapshot(tmp_path):
    snapshot = create_snapshot(tmp_path / "store", {REPO: "0" * 40}, "toy1")
    run_extractor(snapshot, TOY_EXTRACTOR, {"repo": RepoSpec(REPO, tmp_path)})
    link(snapshot, [TOY_RESOLVER])
    return snapshot


def test_a_new_language_reaches_the_graph_without_touching_the_core(toy_snapshot):
    edges = toy_snapshot.connect().sql("SELECT src, dst, source, confidence_score FROM edges").fetchall()
    assert set(edges) == {(A, B, "toy:use", 0.9), (B, A, "toy:use", 0.9), (C, A, "toy:guess", 0.3)}

    analyses = analyze(toy_snapshot)
    file_graph = analyses["file"].graph
    assert file_graph.matrix.nnz == 2  # the 0.3 guess is below the default minimum
    assert analyses["file"].summary.cycle_count == 1
    assert analyses["module"].summary.cycle_count == 1  # x <-> y, though neither has a service or package


def test_confidence_comes_from_the_edges_own_score(toy_snapshot):
    con = toy_snapshot.connect()
    materialize_file_tree(con)
    loose = load_graph(con, GraphSpec("file", min_confidence=0.2))
    assert loose.matrix.nnz == 3
    assert load_graph(con, GraphSpec("file", min_confidence=0.95)).matrix.nnz == 0
    analyze(toy_snapshot)
    confidence = toy_snapshot.connect().sql("SELECT confidence FROM findings WHERE level = 'file'").fetchall()
    assert confidence == [(0.9,)]


def test_validate_reports_kinds_no_registered_resolver_handles(toy_snapshot):
    problems = validate(toy_snapshot)
    assert any("references" in problem and "toy_use" in problem for problem in problems)
    assert any("declarations" in problem and "toy_symbol" in problem for problem in problems)


def test_file_tree_keeps_files_that_miss_a_level(toy_snapshot):
    con = toy_snapshot.connect()
    repo = f"repo:{REPO}"
    rows = {
        row[0]: row[1:]
        for row in con.sql("SELECT file, package, module, service, repo FROM file_tree").fetchall()
    }
    # No package or service: the package rolls up to the module, and the service to the repo.
    assert rows[A] == (MOD_X, MOD_X, repo, repo)
    assert rows[B] == (MOD_Y, MOD_Y, repo, repo)
    assert len(rows) == 3


def test_file_tree_handles_a_file_hanging_off_the_repo_and_a_full_chain(tmp_path):
    snapshot = create_snapshot(tmp_path / "store", {}, "s")
    nodes = [
        _node("repo:r", "sys:root", "repo"),
        _node("svc:r:s", "repo:r", "service"),
        _node("mod:r:m", "svc:r:s", "module"),
        _node("pkg:r:m:p", "mod:r:m", "package"),
        _node("file:r:full", "pkg:r:m:p", "file"),
        _node("file:r:loose", "repo:r", "file"),
        _node("file:r:orphan", None, "file"),
    ]
    directory = snapshot.table_dir("nodes")
    directory.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist(nodes, schema=TABLES["nodes"]), directory / "t-0000.parquet")
    con = snapshot.connect()
    view = con.sql("SELECT file, package, module, service, repo FROM file_tree ORDER BY file").fetchall()
    materialize_file_tree(con)
    table = con.sql("SELECT file, package, module, service, repo FROM file_tree ORDER BY file").fetchall()
    assert view == table
    assert dict((row[0], row[1:]) for row in table) == {
        "file:r:full": ("pkg:r:m:p", "mod:r:m", "svc:r:s", "repo:r"),
        "file:r:loose": ("repo:r", "repo:r", "repo:r", "repo:r"),
        "file:r:orphan": ("sys:root", "sys:root", "sys:root", "sys:root"),
    }


def _graph_db():
    """An in-memory `edges` and `file_tree` with one edge per confidence score."""
    con = duckdb.connect()
    con.execute("CREATE TABLE file_tree (file VARCHAR, package VARCHAR, is_test BOOLEAN)")
    con.execute(
        "INSERT INTO file_tree VALUES ('f1','p1',false),('f2','p2',false),('f3','p3',false),('f4','p4',false)"
    )
    con.execute(
        "CREATE TABLE edges (src VARCHAR, dst VARCHAR, kind VARCHAR, weight DOUBLE, source VARCHAR, confidence_score DOUBLE)"
    )
    con.execute(
        """INSERT INTO edges VALUES
        ('f1','f2','import',1,'anything:goes',1.0),
        ('f2','f3','type_use',2,'x:y',0.6),
        ('f3','f4','import',4,'z',0.2),
        ('f4','f1','build_dep',8,'maven:artifact',1.0)"""
    )
    return con


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        (GraphSpec("package"), {("p1", "p2"), ("p2", "p3")}),
        (GraphSpec("package", min_confidence=0.9), {("p1", "p2")}),
        (GraphSpec("package", min_confidence=0.0), {("p1", "p2"), ("p2", "p3"), ("p3", "p4")}),
        (GraphSpec("package", kinds=("build_dep",)), {("p4", "p1")}),
    ],
)
def test_graph_spec_selects_edges_by_kind_and_minimum_confidence(spec, expected):
    graph = load_graph(_graph_db(), spec)
    coo = graph.matrix.tocoo()
    found = {(graph.nodes[i], graph.nodes[j]) for i, j in zip(coo.row, coo.col, strict=True)}
    assert found == expected


def test_graph_spec_params_record_the_selection():
    assert GraphSpec("file", min_confidence=0.7).params() == {
        "kinds": ["import", "type_use"],
        "min_confidence": 0.7,
        "include_tests": False,
    }


def test_edges_without_a_score_count_as_fully_trusted(tmp_path):
    snapshot = create_snapshot(tmp_path / "store", {}, "old")
    directory = snapshot.table_dir("edges")
    directory.mkdir(parents=True)
    legacy = EDGES.remove(EDGES.get_field_index("confidence_score"))
    row = {"src": "a", "dst": "b", "kind": "import", "weight": 1.0, "source": "s", "confidence": "inferred"}
    pq.write_table(pa.Table.from_pylist([row], schema=legacy), directory / "old-0000.parquet")
    assert snapshot.connect().sql("SELECT confidence_score FROM edges").fetchall() == [(1.0,)]


def _three_repo_extract(config, out):
    """app uses `shared` and `only`; lib declares both, and a copy in aaa/copy (sorting first) has `shared`."""
    for repo, defines in (("toy/app", []), ("toy/aaa-copy", ["shared"]), ("toy/lib", ["shared", "only"])):
        module, file = f"mod:{repo}:m", f"file:{repo}:f.toy"
        out.write("nodes", _node(f"repo:{repo}", "sys:root", "repo"))
        out.write("nodes", _node(module, f"repo:{repo}", "module"))
        out.write("nodes", _node(file, module, "file", language="toy", loc=3, is_test=False))
        for key in defines:
            out.write("declarations", {"node": file, "kind": "toy_symbol", "key": key})
    for uses in ("shared", "only"):
        out.write("references", {"src": "file:toy/app:f.toy", "kind": "toy_use", "target": uses, "scope": ""})
    return ExtractorManifest("toy", "0")


def test_a_name_declared_in_several_other_repos_binds_to_the_one_the_repo_already_uses(tmp_path):
    snapshot = create_snapshot(tmp_path / "store", {"toy/app": "0" * 40}, "toy3")
    extractor = SimpleNamespace(NAME="toy", VERSION="0", extract=_three_repo_extract)
    run_extractor(snapshot, extractor, {"repo": RepoSpec("toy/app", tmp_path)})
    link(snapshot, [TOY_RESOLVER])
    edges = snapshot.connect().sql("SELECT dst FROM edges WHERE source = 'toy:use'").fetchall()
    assert edges == [("file:toy/lib:f.toy",)]  # not the copy in toy/aaa-copy, though it sorts first


def _generated_copy_extract(config, out, with_source=True):
    """app uses `shared` and `only`. gen has `only` and a generated copy of `shared`; src has `shared` itself."""
    files = (
        ("toy/app", "f", [], False),
        ("toy/gen", "only", ["only"], False),
        ("toy/gen", "gen", ["shared"], True),
    )
    if with_source:
        files = (*files, ("toy/src", "f", ["shared"], False))
    for repo, name, defines, generated in files:
        module, file = f"mod:{repo}:m", f"file:{repo}:{name}.toy"
        out.write("nodes", _node(f"repo:{repo}", "sys:root", "repo"))
        out.write("nodes", _node(module, f"repo:{repo}", "module"))
        out.write(
            "nodes", _node(file, module, "file", language="toy", loc=3, is_test=False, is_generated=generated)
        )
        for key in defines:
            out.write("declarations", {"node": file, "kind": "toy_symbol", "key": key})
    for uses in ("shared", "only"):
        out.write("references", {"src": "file:toy/app:f.toy", "kind": "toy_use", "target": uses, "scope": ""})
    return ExtractorManifest("toy", "0")


def test_generated_code_in_another_repo_loses_to_its_hand_written_source(tmp_path):
    snapshot = create_snapshot(tmp_path / "store", {"toy/app": "0" * 40}, "toy4")
    extractor = SimpleNamespace(NAME="toy", VERSION="0", extract=_generated_copy_extract)
    run_extractor(snapshot, extractor, {"repo": RepoSpec("toy/app", tmp_path)})
    link(snapshot, [TOY_RESOLVER])
    edges = snapshot.connect().sql("SELECT dst FROM edges WHERE source = 'toy:use' ORDER BY dst").fetchall()
    # app depends on gen for `only`, but `shared` still binds to src, not to gen's generated copy.
    assert edges == [("file:toy/gen:only.toy",), ("file:toy/src:f.toy",)]


def _generated_only_extract(config, out):
    """As above, but no repo has the source of `shared`: only gen's generated copy declares it."""
    return _generated_copy_extract(config, out, with_source=False)


def test_generated_code_in_another_repo_is_never_a_target(tmp_path):
    snapshot = create_snapshot(tmp_path / "store", {"toy/app": "0" * 40}, "toy5")
    extractor = SimpleNamespace(NAME="toy", VERSION="0", extract=_generated_only_extract)
    run_extractor(snapshot, extractor, {"repo": RepoSpec("toy/app", tmp_path)})
    link(snapshot, [TOY_RESOLVER])
    edges = snapshot.connect().sql("SELECT dst FROM edges WHERE source = 'toy:use'").fetchall()
    assert edges == [("file:toy/gen:only.toy",)]  # `shared` has no source in the snapshot: external


def test_repos_whose_names_share_a_prefix_keep_their_own_rows(tmp_path):
    """`acme/pay` and `acme/pay-server` write parts `toy-acme__pay` and `toy-acme__pay-server`;
    re-extracting the first must not clear the second."""
    snapshot = create_snapshot(tmp_path / "store", {}, "prefix")
    for name in ("acme/pay-server", "acme/pay"):
        run_extractor(snapshot, TOY_EXTRACTOR, {"repo": RepoSpec(name, tmp_path)})
    run_extractor(snapshot, TOY_EXTRACTOR, {"repo": RepoSpec("acme/pay", tmp_path)})
    parts = sorted(path.name for path in snapshot.table_dir("nodes").glob("*.parquet"))
    assert parts == ["toy-acme__pay-0000.parquet", "toy-acme__pay-server-0000.parquet"]


def test_link_stats_sit_under_each_resolvers_name(toy_snapshot):
    stats = json.loads((toy_snapshot.dir / "manifests" / "link.json").read_text())
    assert "toy" not in stats  # the toy resolver reports no stats of its own
    counting = SimpleNamespace(**vars(TOY_RESOLVER), stats=lambda con: {"imports": 1})
    stats = link(toy_snapshot, [counting])
    assert stats["toy"] == {"imports": 1}
    assert {"cross_repo_refs", "ambiguous_refs"} <= set(stats)
