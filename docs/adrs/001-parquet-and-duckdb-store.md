# 001. A Parquet store with DuckDB views, in Python

- Status: Accepted
- Date: 2026-11-24

## Issue

archhealth computes metrics over a dependency graph of hundreds of thousands of files across
several repositories. Most of them need the whole graph at once: strongly connected components,
transitive reach (visibility fan-in and fan-out) and change coupling, which is a large sparse
matrix product. We need somewhere to keep the graph and its history, and a language to run the
analysis in.

A database server would have to be provisioned, kept running and kept in step with the code. The
results also have to be reproducible: any number must be traceable to the commits it came from.

## Decision

The core is Python, with DuckDB for set-shaped work and numpy and scipy sparse matrices for graph
algorithms.
The store is a directory of Parquet tables, one set per snapshot, with DuckDB views over them as
the query layer. There is no server and no graph database. Every table has an Arrow schema, and
every snapshot records the commit of each repository it came from.

## Explain

- **Layout.** `<store>/snapshots/<id>/<table>/<part>.parquet` holds `nodes`, `edges`,
  `declarations`, `references`, `results` and `findings`. `<store>/history/` holds `changesets`
  and `change_items` once per store. `Snapshot.connect()` opens an in-memory DuckDB connection
  with one view per table.
- **Parts.** Each extractor writes its own part file (such as `jvm-<repo>`), so extractors can run
  separately and be re-run without touching each other's rows.
- **Schemas.** `schema.py` has one Arrow schema per table. `TableWriter` rejects rows that don't
  match, and `archhealth validate` checks a whole store.
- **Snapshots, not a temporal graph.** A snapshot is the graph at one pinned commit per
  repository. Nothing records when a node or edge appeared; trends come from comparing snapshots
  (ADR [008](008-weekly-snapshots-and-series.md)). Every metric needs the whole graph at one point
  in time anyway, so each point has to be materialised.
- **Python.** Chosen over Kotlin with JGraphT for speed of iteration and the library fit:
  DuckDB, pyarrow, scipy sparse and tree-sitter bindings.

## Alternatives

- **A graph database (Neo4j).** The metrics are whole-graph algorithms, not traversals from a
  starting node, and the data fits in memory. A server adds operations and makes snapshots
  mutable. A graph database can still be an export target.
- **A temporal graph with `valid_from` and `valid_to` on each node and edge.** Smaller on disk
  (a weekly snapshot of two large repositories is about 300 MB), and it answers "when did this
  edge appear". We can compact snapshots into one later if those questions matter. Today every
  metric would have to rebuild each week's graph from it first.
- **Kotlin and JGraphT.** A better fit for parsing JVM code, but slower to iterate on, with
  weaker data tooling.

## Background

Code Maat, Depends and similar tools write flat files that a separate step analyses. archhealth
keeps that split, with one versioned format between the two, so the extraction and the analysis
can change separately.

## References

- `src/archhealth/store.py`, `schema.py`, `writer.py`
