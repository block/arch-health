"""End to end: extract two repos, link across them, find cycles, and diff a change."""

import json

from archhealth.core.analyze import analyze
from archhealth.diff import diff
from archhealth.extractors.build import project_accessors, project_dependencies
from archhealth.gitsource import RepoSpec
from archhealth.link import link
from archhealth.pipeline import extract
from archhealth.validate import validate

from conftest import commit, write

SERVER = "file:acme/server:ledger/service/src/main"
LEDGER = f"{SERVER}/kotlin/com/example/server/ledger/Ledger.kt"
ENTRY = f"{SERVER}/kotlin/com/example/server/ledger/Entry.kt"
REPORT = f"{SERVER}/java/com/example/server/ledger/Report.java"
OLD = "file:acme/server:ledger/legacy/src/main/kotlin/com/example/server/ledger/Old.kt"
API = "file:acme/server:ledger/api/src/main/kotlin/com/example/server/ledger/api/LedgerApi.kt"
MONEY = "file:acme/lib:common/src/main/java/com/example/common/Money.java"
STRINGS = "file:acme/lib:common/src/main/java/com/example/common/Strings.java"
PAYMENT = "file:acme/lib:protos/src/main/proto/acme/payments/payment.proto"
AMOUNT = "file:acme/lib:protos/src/main/proto/acme/payments/amount.proto"


def build(tmp_path, repos):
    snapshot = extract(tmp_path / "store", repos)
    link(snapshot)
    return snapshot


def edges(snapshot) -> set[tuple[str, str, str]]:
    return set(snapshot.connect().sql("SELECT src, dst, source FROM edges").fetchall())


def test_links_across_repos_and_languages(tmp_path, repos):
    found = edges(build(tmp_path, repos))
    assert (LEDGER, MONEY, "jvm:import") in found  # Kotlin → Java nested class, other repo
    assert (LEDGER, API, "jvm:import") in found
    assert (API, PAYMENT, "jvm:import") in found  # Kotlin → generated proto class, other repo
    assert (PAYMENT, AMOUNT, "proto:import") in found
    assert (LEDGER, ENTRY, "jvm:same_package") in found
    assert (ENTRY, LEDGER, "jvm:same_package") in found
    assert (REPORT, STRINGS, "jvm:wildcard") in found
    assert (REPORT, ENTRY, "jvm:same_package") in found  # Java → Kotlin file facade EntryKt
    assert (
        "mod:acme/server:ledger/service",
        "mod:acme/server:ledger/api",
        "gradle:project",
    ) in found
    assert ("mod:acme/server:ledger/service", "mod:acme/lib:common", "maven:artifact") in found


def test_maven_artifacts_link_modules_in_both_directions(tmp_path, repos):
    found = edges(build(tmp_path, repos))
    # Bazel @maven//: label → a Gradle module published as GROUP:directory.
    assert ("mod:acme/lib:bridge", "mod:acme/server:ledger/api", "maven:artifact") in found
    # Gradle catalog dep → a Bazel java_export's maven_coordinates attribute.
    assert ("mod:acme/server:ledger/api", "mod:acme/lib:protos", "maven:artifact") in found


def test_same_package_names_need_a_build_dependency_across_modules(tmp_path, repos):
    found = edges(build(tmp_path, repos))
    assert not {edge for edge in found if edge[0] == OLD}


def test_snapshot_validates(tmp_path, repos):
    assert validate(build(tmp_path, repos)) == []


def test_cycles_exclude_tests(tmp_path, repos):
    analyses = analyze(build(tmp_path, repos))
    file_cycles = analyses["file"].summary.cycles
    assert len(file_cycles) == 1
    members = {analyses["file"].graph.nodes[i] for i in file_cycles[0].members}
    assert members == {LEDGER, ENTRY}
    assert analyses["module"].summary.cycle_count == 0


def test_diff_reports_a_new_module_cycle(tmp_path, repos):
    server, library = repos
    snapshot = build(tmp_path, repos)
    analyze(snapshot)
    base = commit_change(server)
    result = diff(snapshot, RepoSpec(server.name, server.path), base, "HEAD")
    worse = {(signal["signal"], signal["level"]) for signal in result["worse"]}
    assert ("new_cycle", "module") in worse
    assert ("grown_cycle", "file") in worse
    module_signal = next(s for s in result["worse"] if s["level"] == "module")
    assert module_signal["new_edges"][0]["files"][0]["src"] == API


def test_analyze_writes_structure_boundary_and_ownership_metrics(tmp_path, repos):
    snapshot = build(tmp_path, repos)
    analyze(snapshot)
    results = {
        (metric, level, node, node2): value
        for metric, level, node, node2, value in snapshot.connect()
        .sql("SELECT metric, level, node, node2, value FROM results")
        .fetchall()
    }
    assert results[("cycle_size", "file", LEDGER, None)] == 2
    assert results[("cycle_size", "file", OLD, None)] == 1
    assert results[("vfo", "file", LEDGER, None)] >= 2
    assert results[("vfi", "file", ENTRY, None)] >= 2
    assert ("propagation_cost", "package", None, None) in results
    assert results[("interface_file", "file", API, None)] == 1  # Ledger.kt in another module imports it
    assert results[("distinct_authors", "file", LEDGER, None)] == 1
    assert results[("change_frequency", "file", LEDGER, None)] > 0
    assert ("instability", "module", "mod:acme/server:ledger/service", None) in results


def commit_change(server) -> str:
    from conftest import git

    base = git(server.path, "rev-parse", "HEAD").strip()
    write(
        server.path,
        {
            "ledger/api/src/main/kotlin/com/example/server/ledger/api/LedgerApi.kt": (
                "package com.example.server.ledger.api\n\nimport com.example.protos.payments.Payment\n"
                "import com.example.server.ledger.Ledger\n\ninterface LedgerApi { fun post(payment: Payment): Ledger }\n"
            ),
        },
    )
    commit(server.path, "api returns the ledger (#2)")
    return base


def test_gradle_project_dependencies_in_either_quotes_and_as_type_safe_accessors():
    accessors = project_accessors({"common/client-routing", "common", "ledger/api_v2"})
    text = """dependencies {
  api project(':ledger:api')
  implementation(project(path: ":common"))
  implementation(projects.common.clientRouting)
  testImplementation projects.ledger.apiV2.dependencyProject
  implementation(projects.unknown)
}"""
    found = [module for _, module in project_dependencies(text, accessors)]
    assert found == ["ledger/api", "common", "common/client-routing", "ledger/api_v2"]


def test_link_stats_count_first_party_imports_per_resolver(tmp_path, repos):
    snapshot = build(tmp_path, repos)
    jvm = json.loads((snapshot.dir / "manifests" / "link.json").read_text())["jvm"]
    assert 0 < jvm["first_party_imports"] <= jvm["imports"]
    assert (
        jvm["first_party_imports_resolved"] == jvm["first_party_imports"]
    )  # every com.example import is in the snapshot
