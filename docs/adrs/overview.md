# Architecture Decision Records

This directory records the significant decisions behind archhealth's engine, so that anyone, human or
agent, can see why it works the way it does before changing it.

Each record gives the issue, the decision, the alternatives considered and the background behind it.
Copy [`adr-template.md`](adr-template.md) to start a new one, number it in sequence, and list it in
the index below.

## Index

- [001. A Parquet store with DuckDB views, in Python](001-parquet-and-duckdb-store.md): no server and
  no graph database; one directory of Parquet tables per snapshot, queried through DuckDB views, with
  graph algorithms in numpy and scipy (Accepted).
- [002. Extractors are plugins that write facts about one repository](002-extractors-emit-facts-about-one-repo.md):
  entry-point modules that read git objects at a pinned commit and write through a schema-checking
  writer; anything across repositories is the linker's job (Accepted).
- [003. The core knows no language](003-language-neutral-core.md): resolvers turn references into
  scored candidate edges, metrics select by `kind` and `confidence_score`, and drivers find
  extractors through the registry (Accepted).
- [004. One containment tree from the system down to files](004-one-containment-tree.md):
  system → repo → service → module → package → file, with edges recorded per file and rolled up on
  demand (Accepted).
- [005. The linker binds each reference to the nearest declaration](005-linking-across-repositories.md):
  same module, then service, then repository, then another repository, with name-only matches gated
  on a build dependency (Accepted).
- [006. Generated code stands for its source, and vendored code is left out](006-generated-and-vendored-code.md):
  generated files link to their `.proto`, generated code in another repository is never a target,
  and `third_party` directories are skipped (Accepted).
- [007. Findings are the main output, ranked by interest × confidence / effort](007-findings-and-the-priority-queue.md):
  each cycle is a finding with a suggested cut, ranked by how much everyday work it costs against
  how hard it is to fix (Accepted).
- [008. Weekly snapshots over one shared history, merged into a series](008-weekly-snapshots-and-series.md):
  one snapshot per week, each reading its own 365-day window of a history extracted once (Accepted).
- [009. Change coupling counts logical tasks, imported from outside](009-change-coupling-over-logical-tasks.md):
  a task is a group of PRs that are one piece of work, built wherever the evidence lives and
  imported as a table (Accepted).
- [010. Size-free views of metrics over time](010-size-free-views.md): per-size and fixed-cohort views
  beside the values as measured, and a badge when a metric mostly tracks size (Accepted).
- [011. A local, read-only visualizer with a tree table as its start page](011-local-read-only-visualizer.md):
  `archhealth serve` on `127.0.0.1`, with the tree, the data explorer and the graph (Accepted).
- [012. No company settings: neutral defaults and plugins](012-no-company-settings.md): a neutral
  root, first-party imports detected from the snapshot, and company sources as plugins or imported
  tables, with no configuration file (Accepted).
- [013. Measure dependencies between service identities](013-service-dependency-evidence.md) records RPC and
  topic-mediated dependencies, coverage and the evidence used for each projection (Proposed).
