"""File-level predictors for an outcome study: does a file's structure predict how its changes go?

One row per non-test file: `repo_full_name`, `file_path`, `checkpoint_date` (when the table was
written) and the size of the cycle the file sits in at each level (0 when it is in none), ready to
join to per-file or per-PR outcome data such as post-merge fixes.
"""

from __future__ import annotations

from pathlib import Path

from archhealth.store import Snapshot

_FEATURES = """
WITH members AS (
    SELECT level, unnest(members) AS member, len(members) AS size FROM findings
),
by_level AS (
    SELECT ft.file,
           max(CASE WHEN m.level = 'file' THEN m.size END) AS file_cycle_size,
           max(CASE WHEN m.level = 'package' THEN m.size END) AS package_cycle_size,
           max(CASE WHEN m.level = 'module' THEN m.size END) AS module_cycle_size,
           max(CASE WHEN m.level = 'service' THEN m.size END) AS service_cycle_size
    FROM file_tree ft
    JOIN members m ON m.member IN (ft.file, ft.package, ft.module, ft.service)
    GROUP BY 1
)
SELECT replace(ft.repo, 'repo:', '') AS repo_full_name,
       json_extract_string(n.attrs, '$.path') AS file_path,
       DATE '{checkpoint}' AS checkpoint_date,
       ft.language, ft.loc,
       coalesce(b.file_cycle_size, 0) AS file_cycle_size,
       coalesce(b.package_cycle_size, 0) AS package_cycle_size,
       coalesce(b.module_cycle_size, 0) AS module_cycle_size,
       coalesce(b.service_cycle_size, 0) AS service_cycle_size
FROM file_tree ft
JOIN nodes n ON n.id = ft.file
LEFT JOIN by_level b ON b.file = ft.file
WHERE NOT ft.is_test
"""


def export_file_features(snapshot: Snapshot, out: Path) -> int:
    con = snapshot.connect()
    checkpoint = snapshot.info()["time"][:10]
    query = _FEATURES.format(checkpoint=checkpoint)
    file_format = "csv" if out.suffix == ".csv" else "parquet"
    con.execute(f"COPY ({query}) TO '{out}' (FORMAT {file_format})")
    return con.execute(f"SELECT count(*) FROM ({query})").fetchone()[0]
