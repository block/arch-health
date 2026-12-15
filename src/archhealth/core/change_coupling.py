"""Change coupling between services: how often one piece of work has to change two services.

A piece of work is a logical task: the PRs `archhealth import-tasks` says belong together, or one PR
(one changeset) when no task lists it. Over the snapshot's history window:

- `change_coupling` (per service pair): tasks that changed both services. `details` has how many of
  them changed both in one PR (`same_pr`; the rest needed separate PRs), how many tasks changed each
  service (`tasks_a`, `tasks_b`), the share of each one's tasks that also changed the other
  (`share_a`, `share_b`), and the code dependency weight between them each way (`code_ab`, `code_ba`,
  from the service-level graph). Only pairs changed together in at least 2 tasks are written.
- `cross_service_change_share` (per service): the share of its tasks that also changed another service.
- `change_coupled_services` (per service): services it changed together with in at least 5 tasks.
- Per scope, the system and each repo (rows with no node, for the metric series):
  `cross_service_change_share` over all tasks that touched the scope, `cross_service_pr_share` (the
  same over single PRs, which needs no task import and so compares fairly across years), and
  `change_coupled_pairs` (pairs changed together in at least 5 tasks, with a service in the scope).

Merge commits, and tasks that change more than 10 services (bulk upgrades, formatting, renames), are
left out. Test files count: a test that has to change with another service is coupling too. Files
directly under a repo, with no service, are left out.
"""

from __future__ import annotations

import json
from collections import Counter

import duckdb
import pyarrow as pa

from archhealth.core.graph import Graph
from archhealth.core.rows import MetricRows
from archhealth.schema import SYSTEM_ID

MAX_SERVICES_PER_TASK = 10
MIN_PAIR_TASKS = 2
PARTNER_MIN_TASKS = 5

# Each task's services, and the changesets (PRs) that changed them.
_TASK_SERVICES = f"""
CREATE OR REPLACE TEMP TABLE task_services AS
WITH changes AS (
    SELECT id, lower(repo) AS repo, try_cast(json_extract(keys, '$.pr') AS BIGINT) AS pr
    FROM changesets
    WHERE NOT is_merge
), tasks AS (
    SELECT c.id AS changeset, coalesce(t.task, c.id) AS task
    FROM changes c
    LEFT JOIN pr_tasks t ON t.repo = c.repo AND t.pr = c.pr
), touched AS (
    SELECT DISTINCT ci.changeset_id AS changeset, ft.service, ft.repo
    FROM change_items ci
    JOIN file_tree ft ON ft.file = ci.node_id
    WHERE ft.service <> ft.repo
), joined AS (
    SELECT t.task, x.changeset, x.service, x.repo FROM touched x JOIN tasks t USING (changeset)
)
SELECT * FROM joined
WHERE task IN (
    SELECT task FROM joined GROUP BY task HAVING count(DISTINCT service) <= {MAX_SERVICES_PER_TASK}
)
"""

_PAIRS = f"""
WITH ts AS (SELECT DISTINCT task, service FROM task_services),
same_pr AS (
    SELECT DISTINCT a.task, a.service AS a, b.service AS b
    FROM task_services a
    JOIN task_services b ON b.changeset = a.changeset AND a.service < b.service
)
SELECT a.service AS a, b.service AS b, count(*) AS tasks, count(s.task) AS same_pr
FROM ts a
JOIN ts b ON b.task = a.task AND a.service < b.service
LEFT JOIN same_pr s ON s.task = a.task AND s.a = a.service AND s.b = b.service
GROUP BY 1, 2
HAVING count(*) >= {MIN_PAIR_TASKS}
"""

_PER_SERVICE = """
WITH spread AS (SELECT task, count(DISTINCT service) AS services FROM task_services GROUP BY 1)
SELECT ts.service, count(DISTINCT ts.task) AS tasks,
       count(DISTINCT ts.task) FILTER (WHERE s.services > 1) AS multi
FROM task_services ts
JOIN spread s USING (task)
GROUP BY 1
"""


# Per scope (the system, and each repo a task or PR touched): the share of tasks, and of PRs, that
# changed more than one service.
_PER_SCOPE = f"""
WITH task_spread AS (SELECT task, count(DISTINCT service) > 1 AS multi FROM task_services GROUP BY 1),
pr_spread AS (SELECT changeset, count(DISTINCT service) > 1 AS multi FROM task_services GROUP BY 1),
task_scope AS (
    SELECT DISTINCT task, repo AS scope FROM task_services
    UNION ALL SELECT DISTINCT task, '{SYSTEM_ID}' FROM task_services
),
pr_scope AS (
    SELECT DISTINCT changeset, repo AS scope FROM task_services
    UNION ALL SELECT DISTINCT changeset, '{SYSTEM_ID}' FROM task_services
),
t AS (SELECT scope, avg(multi::INT) AS share FROM task_scope JOIN task_spread USING (task) GROUP BY 1),
p AS (SELECT scope, avg(multi::INT) AS share FROM pr_scope JOIN pr_spread USING (changeset) GROUP BY 1)
SELECT scope, t.share, p.share FROM t JOIN p USING (scope) ORDER BY scope
"""


def change_coupling_tables(con: duckdb.DuckDBPyConnection, service_graph: Graph) -> list[pa.Table]:
    """The three change-coupling metrics, from the snapshot's changesets and the imported tasks."""
    params = _params(con)
    con.execute(_TASK_SERVICES)
    per_service = {service: (tasks, multi) for service, tasks, multi in con.execute(_PER_SERVICE).fetchall()}
    if not per_service:
        return []
    pairs = con.execute(_PAIRS).fetchall()
    rows = [_pair_row(pair, per_service, service_graph) for pair in pairs]
    pair_table = MetricRows("change_coupling", "service", params).table(
        [row[0] for row in rows],
        [row[2] for row in rows],
        node2=[row[1] for row in rows],
        details=[row[3] for row in rows],
    )
    return [
        pair_table,
        *_service_tables(per_service, _partners(pairs), params),
        *_scope_tables(con, pairs, params),
    ]


def _scope_tables(con: duckdb.DuckDBPyConnection, pairs: list[tuple], params: str) -> list[pa.Table]:
    """System and per-repo rows, for the metric series: how much work crosses services over time."""
    coupled = _coupled_pairs_per_scope(con, pairs)
    tables = []
    for scope, task_share, pr_share in con.execute(_PER_SCOPE).fetchall():
        for metric, value in (
            ("cross_service_change_share", task_share),
            ("cross_service_pr_share", pr_share),
            ("change_coupled_pairs", float(coupled[scope])),
        ):
            tables.append(MetricRows(metric, "service", params, scope=scope).table([None], [value]))
    return tables


def _coupled_pairs_per_scope(con: duckdb.DuckDBPyConnection, pairs: list[tuple]) -> Counter[str]:
    """Pairs changed together in at least PARTNER_MIN_TASKS tasks, in the system and per repo of either side."""
    repo_of = dict(con.execute("SELECT DISTINCT service, repo FROM task_services").fetchall())
    coupled: Counter[str] = Counter()
    for a, b, _tasks, _ in (pair for pair in pairs if pair[2] >= PARTNER_MIN_TASKS):
        coupled[SYSTEM_ID] += 1
        coupled.update({repo_of[a], repo_of[b]})
    return coupled


def _service_tables(
    per_service: dict[str, tuple[int, int]], partners: Counter[str], params: str
) -> list[pa.Table]:
    services = list(per_service)
    return [
        MetricRows("cross_service_change_share", "service", params).table(
            services, [per_service[s][1] / per_service[s][0] for s in services]
        ),
        MetricRows("change_coupled_services", "service", params).table(
            services, [float(partners[s]) for s in services]
        ),
    ]


def _params(con: duckdb.DuckDBPyConnection) -> str:
    return json.dumps(
        {
            "max_services_per_task": MAX_SERVICES_PER_TASK,
            "min_pair_tasks": MIN_PAIR_TASKS,
            "partner_min_tasks": PARTNER_MIN_TASKS,
            "pr_tasks": con.execute("SELECT count(*) FROM pr_tasks").fetchone()[0],
        }
    )


def _partners(pairs: list[tuple]) -> Counter[str]:
    """How many services each one changed together with in at least PARTNER_MIN_TASKS tasks."""
    partners: Counter[str] = Counter()
    for a, b, tasks, _ in pairs:
        if tasks >= PARTNER_MIN_TASKS:
            partners[a] += 1
            partners[b] += 1
    return partners


def _pair_row(pair: tuple, per_service: dict[str, tuple[int, int]], graph: Graph) -> tuple:
    a, b, tasks, same_pr = pair
    tasks_a, tasks_b = per_service[a][0], per_service[b][0]
    details = {
        "same_pr": same_pr,
        "tasks_a": tasks_a,
        "tasks_b": tasks_b,
        "share_a": round(tasks / tasks_a, 4),
        "share_b": round(tasks / tasks_b, 4),
        "code_ab": _code_weight(graph, a, b),
        "code_ba": _code_weight(graph, b, a),
    }
    return a, b, float(tasks), json.dumps(details)


def _code_weight(graph: Graph, src: str, dst: str) -> float:
    i, j = graph.index.get(src), graph.index.get(dst)
    return float(graph.matrix[i, j]) if i is not None and j is not None else 0.0
