# 007. Findings are the main output, ranked by interest × confidence / effort

- Status: Accepted
- Date: 2026-11-24

## Issue

System-wide scores such as Decoupling Level and propagation cost are easy to chart, but they barely
move when a team pays down real architecture debt, and they don't say where to look. Engineers and
refactoring agents need concrete problems they can fix, in an order that puts the expensive ones
first.

## Decision

The main output is **findings**: concrete problems, such as one dependency cycle at one level, each
with its member nodes, the anchor files where a fix would happen, and a suggested move. Findings are
ranked by `priority = interest × confidence / effort`. System-wide metrics are kept in `results` as
context. There is no single combined score.

## Explain

- **Cycles first.** Each strongly connected component at file, package, module and service level is
  a finding. Its suggested cut is a greedy, weighted minimum feedback arc set (Eades, Lin and
  Smyth): the lightest set of edges whose removal leaves no cycle, preferring a light back edge
  over a heavy one.
- **Stable ids.** A finding's id is a hash of its kind, level and sorted members, so it keeps its id
  across snapshots while its members stay the same.
- **Interest** is the work the problem already costs: the number of changesets in the history window
  that touched two or more of its members. Findings nobody touches get zero interest and drop out of
  the queue.
- **Effort** is the weight of the suggested cut. **Confidence** comes from the edges' confidence
  scores.
- **Acceptance check.** Each queue item says how to verify a fix: `archhealth diff` shows the finding
  gone and no new findings, and the build and tests pass.
- **No combined score.** The parts are reported separately until outcome data says how to weigh them.

## Alternatives

- **A 1–10 score per service.** It is what people ask for, but nobody knows the weights yet, and a
  single number invites ranking teams before the numbers are trusted.
- **Rank by size alone.** The largest cycle is not always the most expensive one. A large cycle in
  dormant code costs nothing day to day.

## Background

- In a longitudinal case study, bug-fix churn per issue fell from 102 to 34 lines after a team paid
  down architecture debt. System-wide Decoupling Level and propagation cost barely moved, but
  per-instance flaws fell 41–79% (Nayebi et al., ICSE-SEIP 2019).
- Core files in large cycles had 3.4 times more bug-fix changes than peripheral files, after
  controlling for size, age, churn and complexity (Sturtevant 2013).
- Diff-time feedback is acted on far more than batch reports (Distefano et al., "Scaling static
  analyses at Facebook", CACM 2019), which is why `archhealth diff` reports only what a change made
  worse.

## References

- `src/archhealth/core/cycles.py`, `core/queue.py`, `core/rows.py`, `diff.py`
- Nayebi et al., <https://arxiv.org/abs/1811.12904>
