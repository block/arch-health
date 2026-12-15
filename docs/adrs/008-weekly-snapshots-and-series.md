# 008. Weekly snapshots over one shared history, merged into a series

- Status: Accepted
- Date: 2026-12-01

## Issue

The question "is the architecture getting better or worse, where, and how fast" needs the same
metrics at many points in time. Metrics that use history (ownership, change frequency, interest on
findings, change coupling) need a window of changes before each point. Running `git log` again for
every point would repeat the most expensive part of history extraction, and charting a node over
time shouldn't mean opening every snapshot.

## Decision

`archhealth weekly` builds one `week-YYYY-MM-DD` snapshot per week, of each repository at its last
first-parent commit before that day. Git history is extracted once per store. Each snapshot reads
it through its own window, the 365 days before its date. `archhealth series` merges the results of
every dated snapshot into one table, `<store>/series/results.parquet`, which the explorer charts
read.

## Explain

- **History extent.** `history/extent.json` records how far back history has been extracted. A
  weekly run extends it when an older week needs more.
- **Resumable.** A week that already has results is skipped, so a run picks up after an
  interruption, and a re-run only adds new weeks.
- **Repositories that didn't exist yet.** A repository with no commit before a week's date is left
  out of that week.
- **Series rows.** Each row has an `as_of` time and a `role`. `node` rows are about the node itself,
  such as a module's instability. `scope` rows are about the graph inside it, such as the number of
  package cycles inside a service. Rows about pairs of nodes are left out, since per-node counts
  summarise them.
- **Size rows.** Each snapshot also adds lines of code, file counts and node counts per level, so
  charts can divide by size (ADR [010](010-size-free-views.md)).
- **Known gap.** A week's results aren't recomputed when a metric's definition changes. To rebuild,
  delete the `week-*` snapshots and run `weekly` again.

## Alternatives

- **One temporal graph instead of snapshots.** See ADR [001](001-parquet-and-duckdb-store.md).
- **Monthly snapshots.** Cheaper, but too coarse to see when a cycle formed or which week a split
  landed.
- **History per snapshot.** Simple, but it repeats the slowest step for every week.

## References

- `src/archhealth/weekly.py`, `series.py`, `store.py` (`HistoryWindow`)
