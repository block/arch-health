"""Import logical tasks: which PRs are one piece of work.

The links come from outside the repositories, such as shared tickets, PR descriptions that
reference each other or a reviewer's judgement, and are built wherever that data lives. Bring them
in as a CSV with a `repo`, `pr` and `task` column, one row per PR that shares its task with another
PR:

    repo,pr,task
    acme/billing,1201,PROJ-88
    acme/billing,1207,PROJ-88

The import replaces the store's previous one. Analysis reads it through the `pr_tasks` view.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pyarrow.parquet as pq

from archhealth.schema import PR_TASKS
from archhealth.store import PR_TASKS_PATH


def import_pr_tasks(store: Path, csv_path: Path) -> int:
    """Write the CSV's PR → task rows into the store; returns how many there are."""
    con = duckdb.connect()
    relation = con.sql(
        "SELECT lower(repo) AS repo, pr::BIGINT AS pr, task::VARCHAR AS task"
        " FROM read_csv(?, header = true, normalize_names = true) WHERE pr IS NOT NULL",
        params=[str(csv_path)],
    )
    table = relation.to_arrow_table().cast(PR_TASKS)
    target = Path(store) / PR_TASKS_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, target)
    return table.num_rows
