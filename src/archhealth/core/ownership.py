"""Ownership from change history: who changes a file or module, and how often.

For each node at `file` or `module` level, over the changesets in the store (all history in the
snapshot), counting each changeset once per node:

- `distinct_authors`: how many authors changed it.
- `minor_contributors`: authors with fewer than 5% of its changes.
- `top_owner_share`: the largest single author's share of its changes.
- `change_frequency`: changes per 30 days over the snapshot's history window (all of the store's history
  for a snapshot without one); the raw count is in `details`.

Merge commits and changesets touching more than 50 files (mass renames, formatting, bulk upgrades) are
left out. Authors are lower-cased, and a GitHub no-reply address, `12345+login@users.noreply.github.com`,
is read as `login`. Only non-test files count.
"""

from __future__ import annotations

import json

import duckdb
import pyarrow as pa

from archhealth.core.rows import MetricRows

OWNERSHIP_LEVELS = ("file", "module")
MAX_FILES_PER_CHANGESET = 50
MINOR_SHARE = 0.05
DAYS_PER_PERIOD = 30

# A GitHub no-reply address, `123+name@users.noreply.github.com`: authors are counted by `name`.
NO_REPLY_EMAIL = r"^(?:[0-9]+\+)?(.+)@users\.noreply\.github\.com$"

_OWNERSHIP = f"""
WITH usable AS (
    SELECT id, regexp_replace(lower(author), '{NO_REPLY_EMAIL}', '\\1') AS author
    FROM changesets
    WHERE NOT is_merge AND files_changed <= {MAX_FILES_PER_CHANGESET}
),
touched AS (
    SELECT DISTINCT ft.{{level}} AS node, ci.changeset_id, u.author
    FROM change_items ci
    JOIN usable u ON u.id = ci.changeset_id
    JOIN file_tree ft ON ft.file = ci.node_id
    WHERE NOT ft.is_test
),
by_author AS (SELECT node, author, count(*) AS changes FROM touched GROUP BY 1, 2),
totals AS (SELECT node, sum(changes) AS changes, max(changes) AS top FROM by_author GROUP BY 1)
SELECT t.node, t.changes::DOUBLE AS changes, count(*)::DOUBLE AS authors,
       count(*) FILTER (WHERE b.changes < {MINOR_SHARE} * t.changes)::DOUBLE AS minor,
       t.top / t.changes AS top_share
FROM totals t JOIN by_author b ON b.node = t.node
GROUP BY t.node, t.changes, t.top
"""

_WINDOW_DAYS = "SELECT epoch(until - since) / 86400.0 FROM {window}"
_CHANGESET_SPAN = "(SELECT min(time) AS since, max(time) AS until FROM changesets)"


def ownership_tables(con: duckdb.DuckDBPyConnection, level: str) -> list[pa.Table]:
    """The four ownership metrics for every node at `level` that has any changes."""
    window = max(con.execute(_WINDOW_DAYS.format(window=_window_relation(con))).fetchall()[0][0] or 0.0, 1.0)
    params = json.dumps(
        {
            "max_files_per_changeset": MAX_FILES_PER_CHANGESET,
            "minor_share": MINOR_SHARE,
            "window_days": window,
        }
    )
    rows = con.sql(_OWNERSHIP.format(level=level)).to_arrow_table()
    if not rows.num_rows:
        return []
    nodes = rows["node"]
    changes = rows["changes"].to_numpy()
    details = [json.dumps({"changes": int(count)}) for count in changes]
    frequency = changes / (window / DAYS_PER_PERIOD)
    return [
        MetricRows("distinct_authors", level, params).table(nodes, rows["authors"]),
        MetricRows("minor_contributors", level, params).table(nodes, rows["minor"]),
        MetricRows("top_owner_share", level, params).table(nodes, rows["top_share"]),
        MetricRows("change_frequency", level, params).table(nodes, frequency, details=details),
    ]


def _window_relation(con: duckdb.DuckDBPyConnection) -> str:
    """The snapshot's `history_window` view when the connection has one, else the changesets' own span."""
    views = con.execute("SELECT count(*) FROM duckdb_views() WHERE view_name = 'history_window'").fetchone()[
        0
    ]
    return "history_window" if views else _CHANGESET_SPAN
