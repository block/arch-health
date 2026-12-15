# 009. Change coupling counts logical tasks, imported from outside

- Status: Accepted
- Date: 2026-12-01

## Issue

Two services are coupled by change when one piece of work has to change both. Counting pull
requests that touch both services misses most of that work. A change is often split across several
PRs, across repositories, or into an API change and a later caller change. Which PRs are one piece of
work depends on evidence outside the repositories, such as tickets, links between PRs and their
descriptions. That evidence lives in different systems in every organisation.

## Decision

Change coupling counts **logical tasks**: groups of PRs that are one piece of work. archhealth
doesn't build the groups. `archhealth import-tasks` reads a table of `(repo, pr, task)` rows produced
by whatever system has the evidence. Without an import, every PR is its own task, so coupling inside
one PR still shows.

## Explain

- **Metrics.**
  - `change_coupling` per service pair: tasks that changed both services, for pairs with 2 or more.
  - `cross_service_change_share` per service: the share of its tasks that also changed another
    service.
  - `change_coupled_services` per service: the services it changed together with in 5 or more tasks.
  - System and per-repository shares of tasks and of single PRs that changed more than one service.
- **What is left out.** Merge commits, files with no service, and tasks that change more than 10
  services, which are mostly bulk upgrades, formatting and renames rather than coupling.
- **Details per pair.** How many tasks did it in one PR, each side's share, and the code reference
  weight in each direction, so change coupling can be compared with code coupling.
- **PR share for trends.** Task coverage depends on when the task data starts, so the PR-based share
  is the one to compare across years.
- **Why import, not build.** The evidence (tickets, PR bodies, an LLM judge for the ambiguous pairs)
  is organisation-specific and often lives in a data warehouse. A plain table keeps that out of the
  core.

## Alternatives

- **Same-PR co-change only.** Simple and needs no import, but it misses split and lockstep changes,
  which are the costly kind.
- **A time window instead of tasks** (changes to both services by one author within a few days).
  Cheaper, but noisy: unrelated work by one person lands close together all the time.
- **Build the task links inside archhealth.** It would have to know every ticket system and PR host.

## Background

Gall, Hajek and Jazayeri (1998) introduced detecting coupling from files that change together.
Cataldo, Herbsleb and colleagues (TSE 2009) found that change dependencies predicted failures better
than syntactic dependencies did.

## References

- `src/archhealth/core/change_coupling.py`, `tasks.py`
