"""`archhealth diff`: what a change makes worse, compared by identity with the base snapshot.

It re-reads only the source files the change touches, with every registered extractor that reads
files one by one, swaps their rows into the base snapshot, re-links, and compares cycles level by
level. It reports only what got worse: a new cycle, or a cycle that grew, with the new edges that
closed it. Edges extractors write themselves, such as build dependencies, are kept from the base:
changes to build files are not re-read, so a new build dependency is not seen.
"""

from __future__ import annotations

from dataclasses import dataclass

import pyarrow as pa

from archhealth import extractors
from archhealth.core.analyze import FINDING_LEVELS, _file_edges_for, finding_id, finding_kind
from archhealth.core.cycles import CycleSummary, find_cycles
from archhealth.core.graph import Graph, GraphSpec, load_graph
from archhealth.gitsource import RepoSpec, changed_files, resolve_sha
from archhealth.ids import file_id, local_part
from archhealth.link import linked_edges_sql, resolve
from archhealth.resolvers import link_sources
from archhealth.schema import TABLES
from archhealth.store import Snapshot, materialize_file_tree
from archhealth.writer import MemoryWriter

MEMBER_SAMPLE = 10
EDGE_LIMIT = 20


@dataclass
class Change:
    """The files one change touches in one repo, as (status, path) pairs, and its head commit."""

    repo: RepoSpec
    head_sha: str
    files: list[tuple[str, str]]


@dataclass
class CycleGrowth:
    """A head cycle bigger than any base cycle it overlaps, with the edges that are new in it."""

    members: set[str]
    before: int
    new_edges: list[tuple[str, str, float]]


def diff(snapshot: Snapshot, repo: RepoSpec, base: str, head: str) -> dict:
    base_sha, head_sha = (
        resolve_sha(RepoSpec(repo.name, repo.path, base)),
        resolve_sha(RepoSpec(repo.name, repo.path, head)),
    )
    suffixes = extractors.source_suffixes()
    changes = [
        (status, path)
        for status, path in changed_files(repo.path, base_sha, head_sha)
        if path.endswith(suffixes)
    ]
    result = {
        "repo": repo.name,
        "base": base_sha,
        "head": head_sha,
        "snapshot": snapshot.id,
        "changed_files": len(changes),
        "levels": {},
        "worse": [],
        "unknown": [],
    }
    snapshot_sha = snapshot.info()["inputs"].get(repo.name)
    if snapshot_sha != base_sha:
        result["unknown"].append(
            f"snapshot {snapshot.id} is at {str(snapshot_sha)[:12]}, not the base {base_sha[:12]}"
        )
    if not changes:
        return result
    base_con = snapshot.connect()
    head_con = snapshot.connect()
    _apply_change(head_con, Change(repo, head_sha, changes), result)
    for con in (base_con, head_con):
        materialize_file_tree(con)
    for level in FINDING_LEVELS:
        _compare_level(base_con, head_con, GraphSpec(level), result)
    return result


def _apply_change(con, change: Change, result: dict) -> None:
    """Replace the changed files' rows with the head versions, then re-link the whole snapshot."""
    repo = change.repo
    changed_ids = [file_id(repo.name, path) for _, path in change.files]
    present = sorted(path for status, path in change.files if status != "D")
    out = MemoryWriter()
    for extractor in extractors.file_extractors():
        config = {"repo": repo, "sha": change.head_sha, "include": [], "paths": present}
        result["unknown"] += [
            f"{extractor.NAME}: {warning}" for warning in extractor.extract(config, out).warnings
        ]
    out.close()
    con.register("changed_ids", pa.table({"id": changed_ids}))
    for table in ("nodes", "declarations", "references"):
        con.register(f"new_{table}", pa.Table.from_pylist(out.rows[table], schema=TABLES[table]))
    con.execute("""
        CREATE OR REPLACE TEMP VIEW nodes AS
        SELECT * FROM (SELECT * FROM new_nodes UNION ALL
                       SELECT * FROM raw_nodes WHERE id NOT IN (SELECT id FROM changed_ids))
        QUALIFY row_number() OVER (PARTITION BY id) = 1
    """)
    con.execute("""CREATE OR REPLACE TEMP VIEW declarations AS
        SELECT * FROM raw_declarations WHERE node NOT IN (SELECT id FROM changed_ids)
        UNION ALL SELECT * FROM new_declarations""")
    con.execute("""CREATE OR REPLACE TEMP VIEW "references" AS
        SELECT * FROM raw_references WHERE src NOT IN (SELECT id FROM changed_ids)
        UNION ALL SELECT * FROM new_references""")
    resolve(con)
    con.execute(f"CREATE TEMP TABLE head_link AS {linked_edges_sql()}")
    sources = ", ".join(f"'{source}'" for source in link_sources())
    con.execute(f"""CREATE OR REPLACE TEMP VIEW edges AS
        SELECT * FROM raw_edges WHERE source NOT IN ({sources}) UNION ALL SELECT * FROM head_link""")


def _compare_level(base_con, head_con, spec: GraphSpec, result: dict) -> None:
    base_graph, head_graph = load_graph(base_con, spec), load_graph(head_con, spec)
    base, head = find_cycles(base_graph), find_cycles(head_graph)
    result["levels"][spec.level] = {"cyclicity_base": base.cyclicity, "cyclicity_head": head.cyclicity}
    base_cycles = _member_sets(base_graph, base)
    for cycle in head.cycles:
        members = {head_graph.nodes[i] for i in cycle.members}
        overlapping = [prior for prior in base_cycles if prior & members]
        before = max((len(prior) for prior in overlapping), default=0)
        if len(members) <= before:
            continue
        growth = CycleGrowth(members, before, _new_edges_inside(base_graph, head_graph, cycle.members))
        result["worse"].append(_signal(head_con, spec, growth))


def _member_sets(graph: Graph, summary: CycleSummary) -> list[set[str]]:
    return [{graph.nodes[i] for i in cycle.members} for cycle in summary.cycles]


def _new_edges_inside(base: Graph, head: Graph, members: list[int]) -> list[tuple[str, str, float]]:
    sub = head.matrix[members][:, members].tocoo()
    new = []
    for i, j, weight in zip(sub.row, sub.col, sub.data, strict=True):
        src, dst = head.nodes[members[i]], head.nodes[members[j]]
        if not _has_edge(base, src, dst):
            new.append((src, dst, float(weight)))
    return new


def _has_edge(graph: Graph, src: str, dst: str) -> bool:
    if src not in graph.index or dst not in graph.index:
        return False
    return bool(graph.matrix[graph.index[src], graph.index[dst]])


def _signal(con, spec: GraphSpec, growth: CycleGrowth) -> dict:
    new_edges = growth.new_edges[:EDGE_LIMIT]
    examples = _file_edges_for(con, spec, new_edges)
    return {
        "signal": "new_cycle" if growth.before == 0 else "grown_cycle",
        "level": spec.level,
        "finding": finding_id(finding_kind(spec.level), spec.level, sorted(growth.members)),
        "size_before": growth.before,
        "size_after": len(growth.members),
        "members_sample": sorted(growth.members)[:MEMBER_SAMPLE],
        "new_edges": [_edge_with_files(edge, examples) for edge in new_edges],
    }


def _edge_with_files(edge: tuple[str, str, float], examples: list[tuple]) -> dict:
    src, dst, weight = edge
    files = [{"src": row[2], "dst": row[3], "source": row[4]} for row in examples if row[:2] == (src, dst)]
    return {"src": src, "dst": dst, "refs": weight, "files": files[:3]}


def render_diff(result: dict) -> str:
    lines = [f"# archhealth diff {result['base'][:10]}..{result['head'][:10]} in {result['repo']}", ""]
    lines.append(f"{result['changed_files']} source files changed.")
    lines += [_cyclicity_line(level, values) for level, values in result["levels"].items() if _delta(values)]
    if not result["worse"]:
        lines.append("\nNothing got worse.")
    for signal in result["worse"]:
        lines += _render_signal(signal)
    if result["unknown"]:
        lines += ["\n## Unknown", *(f"- {note}" for note in result["unknown"])]
    return "\n".join(lines) + "\n"


def _delta(values: dict) -> int:
    return values["cyclicity_head"] - values["cyclicity_base"]


def _cyclicity_line(level: str, values: dict) -> str:
    return f"- {level} cyclicity {values['cyclicity_base']:,} → {values['cyclicity_head']:,} ({_delta(values):+,})"


def _render_signal(signal: dict) -> list[str]:
    verb = "New" if signal["signal"] == "new_cycle" else "Grown"
    lines = [f"\n## {verb} {signal['level']} cycle: {signal['size_before']} → {signal['size_after']} members"]
    for edge in signal["new_edges"][:5]:
        lines.append(f"- new edge `{local_part(edge['src'])}` → `{local_part(edge['dst'])}`")
        lines += [
            f"  - `{local_part(f['src'])}` uses `{local_part(f['dst'])}` ({f['source']})"
            for f in edge["files"]
        ]
    return lines
