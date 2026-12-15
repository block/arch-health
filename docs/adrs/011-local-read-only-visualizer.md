# 011. A local, read-only visualizer with a tree table as its start page

- Status: Accepted
- Date: 2026-11-24 (tree table start page 2026-12-07)

## Issue

The original design listed a UI as a non-goal and planned exports to existing viewers instead. In
practice, exploring a new store means looking up nodes, drilling from the system into one service,
and seeing how its numbers changed. Doing that through exports and ad hoc queries was too slow.

The first visualizer drew the whole graph at a level with a force-directed layout. On a graph of
thousands of services it showed a hairball, and it was hard to find a node or compare siblings.

## Decision

`archhealth serve` runs a local, read-only web app on `127.0.0.1` over one store:

- `/`: a tree table of repo → service → module → package → file. Each row shows scores rolled up
  from everything below it, shaded against its siblings, and every column sorts.
- `/explorer.html`: the data explorer. For a selected node it charts its own metrics and the
  metrics of the graph inside it over time (ADR [008](008-weekly-snapshots-and-series.md)), and lists
  its children.
- `/graph.html`: the force-directed graph at one level, kept for looking at a cycle's shape.

The frontend is plain JavaScript bundled with esbuild into static files that the Python package
serves. The bundles are committed, so running the server needs no Node toolchain.

## Explain

- **Rolled-up scores** come from `viz/rollup.py`. Each is a sum or roll-up over an ancestry table, so
  a row's value covers everything below it. Changes are counted as distinct changesets per row, so a
  commit touching many files under a row counts once.
- **Read-only, local only.** The server binds to the loopback address and never writes to the store.
  Anything shared beyond one machine should be an export.
- **URL state.** The explorer keeps the selected node and view in the URL fragment, so a view can be
  linked. Values from the URL are never inserted as HTML.

## Alternatives

- **Only exports to existing viewers** (CodeCharta, Neo4j, Markdown). Still useful for sharing, but
  none of them shows metrics over time per node.
- **Keep the force-directed graph as the start page.** It looks impressive, but it doesn't answer
  "where is it worst" for a large system.
- **A hosted dashboard.** Needs hosting, authentication and a database. Not worth it until the
  numbers are trusted and someone besides the authors uses them.

## References

- `src/archhealth/viz/`, `viz-frontend/`
