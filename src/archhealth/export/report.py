"""Markdown report: cycle metrics per level and repo, cross-repo evidence, change coupling and the top findings."""

from __future__ import annotations

import json

import duckdb

from archhealth import resolvers
from archhealth.core.queue import priority_queue, render_queue
from archhealth.ids import local_part
from archhealth.schema import SYSTEM_ID, TREE_LEVELS
from archhealth.store import Snapshot

LEVEL_ORDER = (
    "CASE level " + " ".join(f"WHEN '{level}' THEN {i}" for i, level in enumerate(TREE_LEVELS)) + " END"
)

# Module pairs across repos, by whether the build declares them and the code uses them.
CROSS_REPO_EVIDENCE = """
WITH observed AS (
    SELECT a.module AS src, b.module AS dst, sum(e.weight) AS refs
    FROM edges e JOIN file_tree a ON a.file = e.src JOIN file_tree b ON b.file = e.dst
    WHERE e.kind IN ('import', 'type_use') AND a.repo <> b.repo AND NOT a.is_test AND NOT b.is_test
    GROUP BY 1, 2
),
declared AS (
    SELECT DISTINCT e.src, e.dst FROM edges e
    JOIN nodes s ON s.id = e.src JOIN nodes d ON d.id = e.dst
    WHERE e.kind = 'build_dep' AND json_extract_string(s.attrs, '$.repo') <> json_extract_string(d.attrs, '$.repo')
)
SELECT CASE WHEN o.src IS NULL THEN 'declared_only' WHEN d.src IS NULL THEN 'observed_only' ELSE 'both' END
         AS evidence,
       count(*) AS module_pairs, coalesce(sum(o.refs), 0) AS refs
FROM observed o FULL OUTER JOIN declared d ON o.src = d.src AND o.dst = d.dst
GROUP BY 1 ORDER BY 1
"""


def write_report(snapshot: Snapshot) -> str:
    con = snapshot.connect()
    info = snapshot.info()
    sections = [
        f"# Architecture health: dependency cycles\n\nSnapshot `{snapshot.id}`, inputs:\n",
        "\n".join(f"- `{repo}` at `{sha[:12]}`" for repo, sha in sorted(info["inputs"].items())),
        "\n## Cycles per level\n",
        _level_table(con),
        "\n## Cyclicity per repo\n",
        _scope_table(con, "repo:%", 20),
        "\n## Services with the most package-level cyclicity\n",
        _service_table(con),
        "\n## Cross-repo dependencies\n",
        _cross_repo(con, snapshot),
        "\n## Services changed together\n",
        _change_coupling(con),
        "\n"
        + render_queue(priority_queue(snapshot, 10)).replace(
            "# Priority queue", "## Top findings by priority"
        ),
    ]
    return "\n".join(sections) + "\n"


def _level_table(con: duckdb.DuckDBPyConnection) -> str:
    relation = con.sql(f"""
        PIVOT (SELECT level, metric, value FROM results WHERE scope_node = '{SYSTEM_ID}' AND node IS NULL)
        ON metric USING first(value) GROUP BY level ORDER BY {LEVEL_ORDER}
    """)
    columns, rows = relation.columns, relation.fetchall()
    lines = [
        "| Level | Nodes | Edges | Cycles | Largest | Nodes in cycles | Cyclicity |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        value = dict(zip(columns, row, strict=True))
        lines.append(
            f"| {value['level']} | {value['node_count']:,.0f} | {value['edge_count']:,.0f} | {value['cycle_count']:,.0f} "
            f"| {value['cycle_largest']:,.0f} | {100 * value['cycle_node_pct']:.1f}% | {value['cyclicity']:,.0f} |"
        )
    return "\n".join(lines)


def _scope_table(con: duckdb.DuckDBPyConnection, pattern: str, limit: int) -> str:
    rows = con.sql(f"""
        SELECT scope_node, level, value FROM results
        WHERE metric = 'cyclicity' AND scope_node LIKE '{pattern}'
        ORDER BY scope_node, {LEVEL_ORDER} LIMIT {limit}
    """).fetchall()
    lines = ["| Scope | Level | Cyclicity |", "|---|---|---:|"]
    lines += [f"| `{scope}` | {level} | {value:,.0f} |" for scope, level, value in rows]
    return "\n".join(lines)


def _service_table(con: duckdb.DuckDBPyConnection) -> str:
    rows = con.sql("""
        SELECT r.scope_node, r.value, f.value AS file_cyclicity
        FROM results r
        LEFT JOIN results f ON f.scope_node = r.scope_node AND f.metric = 'cyclicity' AND f.level = 'file'
        WHERE r.metric = 'cyclicity' AND r.level = 'package' AND r.scope_node LIKE 'svc:%'
        ORDER BY r.value DESC LIMIT 15
    """).fetchall()
    lines = ["| Service | Package cyclicity | File cyclicity |", "|---|---:|---:|"]
    lines += [
        f"| `{local_part(scope)}` | {value:,.0f} | {(files or 0):,.0f} |" for scope, value, files in rows
    ]
    return "\n".join(lines)


def _cross_repo(con: duckdb.DuckDBPyConnection, snapshot: Snapshot) -> str:
    link_stats = snapshot.dir / "manifests" / "link.json"
    stats = json.loads(link_stats.read_text()) if link_stats.exists() else {}
    lines = []
    if stats:
        for name, resolver in resolvers.registered().items():
            if hasattr(resolver, "summary") and isinstance(stats.get(name), dict):
                lines.append(f"Linker, `{name}`: {resolver.summary(stats[name])}\n")
        lines.append(
            f"{stats['cross_repo_refs']:,} references resolve to another repo; "
            f"{stats['ambiguous_refs']:,} had more than one candidate and took the nearest.\n"
        )
    lines += [
        "Module pairs across repos, by evidence. Observed-only pairs are often transitive build dependencies.\n",
        "| Evidence | Module pairs | Code references |",
        "|---|---:|---:|",
    ]
    lines += [
        f"| {evidence} | {pairs:,} | {refs:,.0f} |"
        for evidence, pairs, refs in con.sql(CROSS_REPO_EVIDENCE).fetchall()
    ]
    return "\n".join(lines)


# Service pairs most often changed by one task, with how much code connects them.
CHANGE_COUPLING = """
SELECT node, node2, value,
       json_extract(details, '$.same_pr')::INT AS same_pr,
       json_extract(details, '$.share_a')::DOUBLE AS share_a,
       json_extract(details, '$.share_b')::DOUBLE AS share_b,
       json_extract(details, '$.code_ab')::DOUBLE + json_extract(details, '$.code_ba')::DOUBLE AS code
FROM results WHERE metric = 'change_coupling'
ORDER BY value DESC, node, node2 LIMIT 15
"""


def _change_coupling(con: duckdb.DuckDBPyConnection) -> str:
    rows = con.sql(CHANGE_COUPLING).fetchall()
    if not rows:
        return "No change coupling: the snapshot has no history window, or no service pair changed together twice."
    lines = [
        "Pairs of services that one task (a PR, or the PRs `import-tasks` groups) changed together. "
        "Share is the fraction of each service's tasks that also changed the other; code is the reference "
        "weight between them, both ways.\n",
        "| Services | Tasks | In one PR | Share | Code |",
        "|---|---:|---:|---:|---:|",
    ]
    lines += [
        f"| `{local_part(a)}` ↔ `{local_part(b)}` | {tasks:,.0f} | {same_pr:,} "
        f"| {share_a:.0%} / {share_b:.0%} | {code:,.0f} |"
        for a, b, tasks, same_pr, share_a, share_b, code in rows
    ]
    return "\n".join(lines)
