"""Compute cycle metrics and findings at every level, and write `results` and `findings`."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import Counter
from dataclasses import dataclass

import duckdb
import pyarrow as pa

from archhealth.core.boundaries import boundary_tables
from archhealth.core.change_coupling import change_coupling_tables
from archhealth.core.cycles import Cycle, CycleSummary, find_cycles
from archhealth.core.graph import Graph, GraphSpec, load_graph
from archhealth.core.ownership import OWNERSHIP_LEVELS, ownership_tables
from archhealth.core.service_graph import service_results
from archhealth.core.structure import structure_tables
from archhealth.schema import FINDINGS, RESULTS, SYSTEM_ID, TREE_LEVELS
from archhealth.store import Snapshot, materialize_file_tree

log = logging.getLogger(__name__)

ANALYSIS_LEVELS = TREE_LEVELS[::-1]  # innermost first
FINDING_LEVELS = ("file", "package", "module", "service")
ANCHOR_LIMIT = 20
EXAMPLES_PER_CUT = 3
CUT_DETAIL_LIMIT = 25


@dataclass
class LevelAnalysis:
    graph: Graph
    summary: CycleSummary
    ancestors: dict[str, tuple[str, str]]


def analyze(snapshot: Snapshot, levels: tuple[str, ...] = ANALYSIS_LEVELS) -> dict[str, LevelAnalysis]:
    con = snapshot.connect()
    materialize_file_tree(con)
    analyses = {level: _analyze_level(con, GraphSpec(level)) for level in levels}
    results = [row for analysis in analyses.values() for row in result_rows(analysis)]
    findings = [
        finding
        for level, analysis in analyses.items()
        if level in FINDING_LEVELS
        for finding in finding_rows(con, analysis, snapshot.id)
    ]
    tables = [pa.Table.from_pylist(results, schema=RESULTS), *_structure_results(con, analyses)]
    _write(snapshot, "results", pa.concat_tables(tables))
    _write(snapshot, "findings", pa.Table.from_pylist(findings, schema=FINDINGS))
    return analyses


def _structure_results(con: duckdb.DuckDBPyConnection, analyses: dict[str, LevelAnalysis]) -> list[pa.Table]:
    """Reach, instability, module-boundary, ownership and change-coupling metrics, beside the cycle metrics."""
    started = time.monotonic()
    tables = [table for analysis in analyses.values() for table in structure_tables(analysis.graph)]
    log.info("structure metrics in %.1fs", time.monotonic() - started)
    if "module" in analyses:
        tables += boundary_tables(con, GraphSpec("file"))
    for level in OWNERSHIP_LEVELS:
        if level in analyses:
            tables += ownership_tables(con, level)
    if "service" in analyses:
        tables.append(service_results(con))
        tables += change_coupling_tables(con, analyses["service"].graph)
    log.info(
        "structure, boundary, ownership and change-coupling metrics in %.1fs", time.monotonic() - started
    )
    return tables


def _analyze_level(con: duckdb.DuckDBPyConnection, spec: GraphSpec) -> LevelAnalysis:
    graph = load_graph(con, spec)
    summary = find_cycles(graph)
    log.info(
        "%s: %d nodes, %d edges, %d cycles, largest %d",
        spec.level,
        graph.size,
        graph.matrix.nnz,
        summary.cycle_count,
        summary.largest,
    )
    return LevelAnalysis(graph, summary, ancestors(con, spec.level))


def _write(snapshot: Snapshot, table: str, data: pa.Table) -> None:
    import pyarrow.parquet as pq

    snapshot.clear(table)
    directory = snapshot.table_dir(table)
    directory.mkdir(parents=True, exist_ok=True)
    pq.write_table(data, directory / "core-0000.parquet")


# --- results -------------------------------------------------------------------------------


def result_rows(analysis: LevelAnalysis) -> list[dict]:
    graph, summary = analysis.graph, analysis.summary
    results = _Results(graph.spec.level, json.dumps(graph.spec.params()))
    rows = [
        results.row("node_count", graph.size),
        results.row("edge_count", graph.matrix.nnz),
        results.row("cycle_count", summary.cycle_count),
        results.row("cycle_largest", summary.largest),
        results.row("cycle_node_pct", summary.node_pct),
        results.row("cyclicity", summary.cyclicity),
    ]
    rows.extend(_per_scope_cyclicity(analysis, results))
    rows.extend(_fan_rows(graph, results))
    return rows


@dataclass(frozen=True)
class _Results:
    """Builds `results` rows for one level and graph parameters."""

    level: str
    params: str

    def row(self, metric: str, value: float, scope: str = SYSTEM_ID, node: str | None = None) -> dict:
        return {
            "metric": metric,
            "level": self.level,
            "scope_node": scope,
            "node": node,
            "node2": None,
            "params": self.params,
            "value": float(value),
            "details": None,
        }


def _per_scope_cyclicity(analysis: LevelAnalysis, results: _Results) -> list[dict]:
    """Cyclicity per service and per repo: each cycle counts toward the scope that holds all of it."""
    totals: Counter[str] = Counter()
    for cycle in analysis.summary.cycles:
        for scope in _enclosing_scopes(analysis, cycle):
            totals[scope] += cycle.size**2
    return [results.row("cyclicity", value, scope) for scope, value in totals.items()]


def _enclosing_scopes(analysis: LevelAnalysis, cycle: Cycle) -> list[str]:
    places = [analysis.ancestors[analysis.graph.nodes[i]] for i in cycle.members]
    services = {service for service, _ in places}
    repos = {repo for _, repo in places}
    scopes = list(repos) if len(repos) == 1 else []
    if len(services) == 1 and analysis.graph.spec.level != "service":
        scopes.extend(services)
    return scopes


def _fan_rows(graph: Graph, results: _Results) -> list[dict]:
    if graph.spec.level == "file":
        return []
    fan_out = (graph.matrix > 0).sum(axis=1).A1
    fan_in = (graph.matrix > 0).sum(axis=0).A1
    rows = []
    for i, node in enumerate(graph.nodes):
        rows.append(results.row("fan_in", float(fan_in[i]), node=node))
        rows.append(results.row("fan_out", float(fan_out[i]), node=node))
    return rows


# --- findings ------------------------------------------------------------------------------


def finding_rows(con: duckdb.DuckDBPyConnection, analysis: LevelAnalysis, snapshot_id: str) -> list[dict]:
    graph = analysis.graph
    cuts = [_named_cut(graph, cycle) for cycle in analysis.summary.cycles]
    evidence = _by_pair(_file_edges_for(con, graph.spec, [edge for cut in cuts for edge in cut]))
    findings = [
        _finding(analysis, cycle, [row for edge in cut for row in evidence.get(edge[:2], [])], snapshot_id)
        for cycle, cut in zip(analysis.summary.cycles, cuts, strict=True)
    ]
    _add_interest(con, analysis.graph.spec.level, findings)
    for finding in findings:
        finding["priority"] = finding["interest"] * finding["confidence"] / max(finding["effort"], 1.0)
    return findings


def finding_kind(level: str) -> str:
    return "cycle" if level == "file" else "package_cycle"


def finding_id(kind: str, level: str, members: list[str]) -> str:
    digest = hashlib.sha1("\n".join([kind, level, *sorted(members)]).encode()).hexdigest()
    return digest[:16]


def _named_cut(graph: Graph, cycle: Cycle) -> list[tuple[str, str, float]]:
    return [(graph.nodes[src], graph.nodes[dst], weight) for src, dst, weight in cycle.cut]


def _by_pair(file_edges: list[tuple]) -> dict[tuple[str, str], list[tuple]]:
    """File edges grouped by the cut edge they sit under. A cut edge belongs to one cycle only."""
    grouped: dict[tuple[str, str], list[tuple]] = {}
    for row in file_edges:
        grouped.setdefault(row[:2], []).append(row)
    return grouped


def _finding(analysis: LevelAnalysis, cycle: Cycle, file_edges: list[tuple], snapshot_id: str) -> dict:
    """One cycle as a finding. `file_edges` are the file-level edges under its cut."""
    graph = analysis.graph
    level = graph.spec.level
    kind = finding_kind(level)
    members = sorted(graph.nodes[i] for i in cycle.members)
    cut = _named_cut(graph, cycle)
    anchors = _anchors(file_edges)
    details = {
        "size": cycle.size,
        "internal_edges": cycle.internal_edges,
        "internal_weight": cycle.internal_weight,
        "cut_edges": len(cut),
        "cut_weight": cycle.cut_weight,
        "repos": sorted({analysis.ancestors[node][1] for node in members}),
        "services": sorted({analysis.ancestors[node][0] for node in members}),
        "cut": [_cut_detail(edge, file_edges) for edge in cut[:CUT_DETAIL_LIMIT]],
    }
    return {
        "id": finding_id(kind, level, members),
        "kind": kind,
        "level": level,
        "members": members,
        "anchors": anchors,
        "first_seen": snapshot_id,
        "interest": 0.0,
        "effort": cycle.cut_weight,
        "confidence": _confidence(file_edges),
        "priority": 0.0,
        "details": json.dumps(details),
    }


def _file_edges_for(
    con: duckdb.DuckDBPyConnection, spec: GraphSpec, cut: list[tuple[str, str, float]]
) -> list[tuple]:
    """The file-level edges under each cut edge:
    (level src, level dst, file src, file dst, source, weight, confidence score)."""
    if not cut:
        return []
    pairs = pa.table({"a": [edge[0] for edge in cut], "b": [edge[1] for edge in cut]})
    con.register("cut_pairs", pairs)
    level = spec.level
    tests = "" if spec.include_tests else "AND NOT fa.is_test AND NOT fb.is_test"
    rows = con.execute(f"""
        SELECT c.a, c.b, e.src, e.dst, e.source, e.weight, e.confidence_score
        FROM cut_pairs c
        JOIN file_tree fa ON fa.{level} = c.a
        JOIN edges e ON e.src = fa.file
        JOIN file_tree fb ON fb.file = e.dst AND fb.{level} = c.b
        WHERE {spec.edge_filter("e")} {tests}
    """).fetchall()
    con.unregister("cut_pairs")
    return rows


def _anchors(file_edges: list[tuple]) -> list[str]:
    weight_by_file: Counter[str] = Counter()
    for _, _, src_file, _, _, weight, _ in file_edges:
        weight_by_file[src_file] += weight
    return [file for file, _ in weight_by_file.most_common(ANCHOR_LIMIT)]


def _cut_detail(edge: tuple[str, str, float], file_edges: list[tuple]) -> dict:
    src, dst, weight = edge
    examples = [
        {"src": row[2], "dst": row[3], "source": row[4], "weight": row[5]}
        for row in file_edges
        if row[0] == src and row[1] == dst
    ]
    examples.sort(key=lambda example: -example["weight"])
    return {"src": src, "dst": dst, "weight": weight, "examples": examples[:EXAMPLES_PER_CUT]}


def _confidence(file_edges: list[tuple]) -> float:
    """The weighted mean of the edges' own confidence scores, as set by the resolver that made them."""
    total = sum(row[5] for row in file_edges)
    if not total:
        return 1.0
    return sum(row[5] * row[6] for row in file_edges) / total


def _add_interest(con: duckdb.DuckDBPyConnection, level: str, findings: list[dict]) -> None:
    """Interest: changesets in the history window that touch files in two or more members.

    This is a stand-in for excess churn, the extra change a cycle causes: it counts changes that span it.
    A finding nobody touches gets zero.
    """
    if not findings:
        return
    membership = pa.table(
        {
            "finding": [f["id"] for f in findings for _ in f["members"]],
            "member": [member for f in findings for member in f["members"]],
        }
    )
    con.register("finding_members", membership)
    counts = dict(
        con.execute(f"""
        SELECT finding, count(*) FROM (
            SELECT fm.finding, ci.changeset_id
            FROM change_items ci
            JOIN file_tree ft ON ft.file = ci.node_id
            JOIN finding_members fm ON fm.member = ft.{level}
            GROUP BY 1, 2
            HAVING count(DISTINCT fm.member) >= 2
        ) GROUP BY 1
    """).fetchall()
    )
    con.unregister("finding_members")
    for finding in findings:
        finding["interest"] = float(counts.get(finding["id"], 0))


def ancestors(con: duckdb.DuckDBPyConnection, level: str) -> dict[str, tuple[str, str]]:
    """Each node at `level` → (its service, its repo)."""
    rows = con.execute(f"SELECT DISTINCT {level}, service, repo FROM file_tree").fetchall()
    return {node: (service, repo) for node, service, repo in rows}
