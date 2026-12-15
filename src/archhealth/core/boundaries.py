"""Module boundaries: which files other modules use, and whether code and build files agree.

- `interface_file` (per file): 1 when a file in another module references it, else 0.
- `interface_width` (per module): the share of its files that are interface files.
- `undeclared_dependency` (per module pair): code references from one module to another with no
  `build_dep` declared between them in either direction; the value is the number of file pairs.
  `undeclared_dependency_count` (per module, 0 when none) is how many modules it has such a dependency on.
- `unused_declared_dependency` (per module pair): a declared `build_dep` with no code reference between
  the two modules in either direction; the value is 1. Test code counts as a use here, since a build file
  may declare a dependency only for its tests. `unused_declared_dependency_count` (per module, 0 when
  none) is how many such dependencies it declares.

Code references are the edges the graph spec selects, so the same kinds and confidence apply.
"""

from __future__ import annotations

import json

import duckdb
import pyarrow as pa

from archhealth.core.graph import GraphSpec
from archhealth.core.rows import MetricRows

# Every file edge that crosses a module boundary. `pair` is the two modules in a fixed order, so a
# dependency in either direction has the same key.
_CROSS_MODULE = """
CREATE OR REPLACE TEMP TABLE cross_module AS
SELECT DISTINCT e.src, e.dst, a.module AS src_module, b.module AS dst_module,
       a.is_test OR b.is_test AS involves_test,
       least(a.module, b.module) AS low, greatest(a.module, b.module) AS high
FROM edges e
JOIN file_tree a ON a.file = e.src
JOIN file_tree b ON b.file = e.dst
WHERE {code_edges} AND a.module <> b.module
"""

# Module pairs a build file declares, between the modules that own the two ends.
_DECLARED = """
CREATE OR REPLACE TEMP TABLE declared AS
SELECT DISTINCT a.module AS src_module, b.module AS dst_module,
       least(a.module, b.module) AS low, greatest(a.module, b.module) AS high
FROM edges e
JOIN node_places a ON a.node = e.src
JOIN node_places b ON b.node = e.dst
WHERE e.kind = 'build_dep' AND a.module <> b.module
"""

_INTERFACE_FILES = """
SELECT ft.file, ft.module, (ft.file IN (SELECT dst FROM cross_module {tests}))::DOUBLE AS interface
FROM file_tree ft
{files_filter}
"""

_UNDECLARED = """
SELECT x.src_module, x.dst_module, count(*)::DOUBLE AS file_edges
FROM cross_module x
WHERE {tests} AND NOT EXISTS (SELECT 1 FROM declared d WHERE d.low = x.low AND d.high = x.high)
GROUP BY 1, 2
"""

_UNUSED = """
SELECT d.src_module, d.dst_module
FROM declared d
WHERE NOT EXISTS (SELECT 1 FROM cross_module x WHERE x.low = d.low AND x.high = d.high)
"""


def boundary_tables(con: duckdb.DuckDBPyConnection, spec: GraphSpec) -> list[pa.Table]:
    """Interface and declared-versus-used dependency metrics, from the file edges `spec` selects."""
    params = json.dumps(spec.params())
    con.execute(_CROSS_MODULE.format(code_edges=spec.edge_filter("e")))
    counted = "TRUE" if spec.include_tests else "NOT x.involves_test"
    tests = "" if spec.include_tests else "WHERE NOT involves_test"
    files_filter = "" if spec.include_tests else "WHERE NOT ft.is_test"
    files = con.sql(_INTERFACE_FILES.format(tests=tests, files_filter=files_filter)).to_arrow_table()
    tables = [MetricRows("interface_file", "file", params).table(files["file"], files["interface"])]
    con.register("interface_files", files)
    widths = con.sql("SELECT module, avg(interface) FROM interface_files GROUP BY 1").to_arrow_table()
    con.unregister("interface_files")
    tables.append(MetricRows("interface_width", "module", params).table(widths.column(0), widths.column(1)))

    con.execute(_DECLARED)
    undeclared = con.sql(_UNDECLARED.format(tests=counted)).to_arrow_table()
    tables.append(_pairs("undeclared_dependency", params, undeclared, undeclared["file_edges"]))
    modules = widths.column(0).to_pylist()
    tables.append(_per_module("undeclared_dependency_count", params, undeclared, modules))
    unused = con.sql(_UNUSED).to_arrow_table()
    ones = pa.array([1.0] * unused.num_rows, pa.float64())
    tables.append(_pairs("unused_declared_dependency", params, unused, ones))
    tables.append(_per_module("unused_declared_dependency_count", params, unused, modules))
    return tables


def _pairs(metric: str, params: str, pairs: pa.Table, values) -> pa.Table:
    return MetricRows(metric, "module", params).table(pairs["src_module"], values, node2=pairs["dst_module"])


def _per_module(metric: str, params: str, pairs: pa.Table, modules: list[str]) -> pa.Table:
    """How many pairs each module is the source of; 0 for every other module in `modules`."""
    counts: dict[str, int] = dict.fromkeys(modules, 0)
    for module in pairs["src_module"].to_pylist():
        counts[module] = counts.get(module, 0) + 1
    return MetricRows(metric, "module", params).table(list(counts), [float(n) for n in counts.values()])
