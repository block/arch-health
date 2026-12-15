# 010. Size-free views of metrics over time

- Status: Accepted
- Date: 2026-12-02

## Issue

Codebases grow whatever happens to their structure, and they also grow by code moving in: services
merged into a monorepo, or libraries brought into a repository. Most structural counts grow with
size, such as the number of cycles, fan-out and the number of change-coupled pairs. A chart of the
raw values mostly shows growth, not whether the architecture got better or worse.

## Decision

The data explorer shows each metric three ways:

- **as measured**;
- **per size**: graph counts divided by the number of nodes at that level in the scope in the same
  week, and a node's own counts divided by its lines of code;
- **fixed cohort**: the mean over the nodes below the selected one that already existed on a chosen
  start date, so code that arrives later never enters the line.

A chart's "tracks size" badge says the metric's rank correlation with lines of code across nodes is
0.5 or more in the served snapshot.

## Explain

- The series stores size rows (ADR [008](008-weekly-snapshots-and-series.md)), so both views are
  computed in the explorer from stored values, with no new extraction.
- A fixed cohort excludes nodes deleted since the start date, so it shows how existing code changed,
  not how the codebase was reorganised.
- Shares and ratios such as `cycle_node_pct` are already size-free and are shown as they are.

## Alternatives

- **Only ratio metrics.** Loses absolute counts that people do care about, such as the size of the
  largest cycle.
- **Normalise in the analysis.** That would bake one choice of denominator into `results`. Keeping
  raw values there and normalising in the view lets the denominator change without recomputing.

## References

- `src/archhealth/viz/explorer.py`, `viz-frontend/src/explorer.js`
