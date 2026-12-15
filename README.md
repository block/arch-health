# arch-health

Architecture health metrics for a set of source repositories: dependency cycles, structure, module
boundaries, ownership and change coupling, from the file up to the repository, and how each of them moves
week by week. It reads repositories straight from git, links them to each other, and writes everything to a
local Parquet store that DuckDB queries. Java, Kotlin, `.proto`, Gradle and Bazel are supported today; a new
language is a plugin.

The decisions behind the design are in [`docs/adrs/`](docs/adrs/overview.md).

## The questions it is built to answer

Each question has two halves: where the property is, and what it costs. A metric is only worth ranking or
gating on once the second half has an answer from outcome data, which is why the store can export a
file-level table to join to post-merge fixes or rework.

1. Which services are tightly coupled, through code and through change?
2. Where are the dependency cycles, and what do they cost?
3. Which interfaces are unstable, and who pays when they change?
4. Where do module boundaries leak?
5. Where is ownership fragmented?
6. Is the architecture getting better or worse, where, and how fast?
7. Which structural fix would pay off most?

## Architecture

```
            ┌────────────── per snapshot (one commit per repo) ──────────────┐
git repos ──▶ extractors ──▶ Parquet store ──▶ linker ──▶ analysis ──▶ results + findings
              jvm, build      nodes, edges,     resolver   cycles,        │
              (git objects,   declarations,     plugins    structure,     ├─▶ report, priority queue
               no checkout)   references                   boundaries,    ├─▶ outcome export
                                                            ownership,    ├─▶ diff feedback on a change
              git ──────────▶ history (shared by all        change        ├─▶ graph visualizer
                              snapshots, each sees its      coupling      └─▶ series ─▶ data explorer
                              own window)
```

- **Extractors** read a repo at a pinned commit with `git ls-tree` and `git cat-file`, so they need no clean
  checkout. They only write facts about one repo: nodes, edges inside it, declarations and references. They are
  registered under the `archhealth.extractors` entry point (contract in `extractors/__init__.py`), and every
  registered one runs unless `--extractors` names a subset.
  - `jvm`: Java, Kotlin and `.proto` files. Declarations come from tree-sitter, with a line reader as the
    fallback for files tree-sitter can't parse, Java and Kotlin alike. Unqualified type names and Kotlin calls
    are found with regular expressions over the code with comments and strings removed. Writes the containment
    tree, declared names, imports and those names.
  - `build`: Gradle (`build.gradle.kts`, version catalogs, `GROUP` from `gradle.properties`) and Bazel
    (`BUILD`, `maven_install.json`, `maven_coordinates`). Writes declared `build_dep` edges and the Maven
    artifacts each module publishes or uses.
  - `git`: first-parent history of the commit it is given as changesets and change items. One commit is one
    changeset, which is one PR in a repo that squash-merges. It keeps only files some extractor reads, and
    `files_changed` counts only those.
- **Store.** One directory of Parquet tables per snapshot, with DuckDB views over them as the query layer: the
  "graph database" is Parquet plus SQL. The snapshot tables have Arrow schemas in `schema.py`, and `TableWriter`
  rejects rows with unknown columns or enum values. History lives once per store; a snapshot's history window
  in `snapshot.json` picks the changesets it sees. Extracting history again replaces the store's history for
  that repo, so every snapshot then sees the new one.
- **Containment tree.** Files roll up `repo → service → module → package → file` under one root, `sys:root`.
  Node ids are documented in `ids.py`. For the JVM: service = the top-level directory (`(root)` for files at the
  top of the repo), module = the directory before `/src/`, package = the Java/Kotlin package. A repo whose code
  sits in a top-level `src/` has one module and one service, both named `src`. The `build` extractor makes a
  module of every directory with a build file, so an aggregating build file with no `src/` below it is a module
  with no files, and a build file at the top of the repo is module `(root)` while its sources are in `src`. A language may skip a level; the `file_tree` view then rolls the file up to the nearest ancestor.
- **Linker.** Resolver plugins (`archhealth.resolvers` entry point: `jvm`, `proto`, `maven`; contract in
  `resolvers.py`) turn declaration/reference pairs into edge candidates, each with a `kind` and a
  `confidence_score`. The linker keeps the nearest declaration (same module, then service, then repo, then
  another repo), never binds to generated code in another repo, and breaks the remaining ties by which repo the
  file already uses most. Same-package and wildcard names bind across modules only where a build dependency
  exists. Cross-repo edges, including Maven artifacts in both directions, are made here.
- **Analysis** rolls file edges up to each level and runs graph algorithms in Python (scipy sparse). The default
  graph is `import` and `type_use` edges with confidence ≥ 0.5, tests excluded; every result records the
  parameters it was computed with. Metrics select edges by kind and confidence only, never by language.
- **Outputs**: a Markdown report, a priority queue of findings, a file-level table for an outcome study, `diff`
  feedback on a change, the graph visualizer, and the weekly series behind the data explorer.

## Metrics

All metrics are rows in `results` (`metric`, `level`, `scope_node`, `node`, `node2`, `params`, `value`, `details`).

### Dependency cycles (Acyclic Dependencies Principle)

At every level (file, package, module, service, repo), for the whole system:

| Metric | Meaning |
|---|---|
| `node_count`, `edge_count` | size of the graph at the level |
| `cycle_count` | strongly connected components with more than one node |
| `cycle_largest` | members of the largest one |
| `cycle_node_pct` | share of nodes in any cycle |
| `cyclicity` | Σ size² over cycles (Sonargraph); also per service and per repo, for cycles inside them |
| `cycle_size` | per file and package: size of its cycle, 1 when it is in none |

Each cycle at file, package, module and service level is also a **finding**, with a suggested cut: a greedy,
weighted minimum feedback arc set (Eades, Lin and Smyth). Findings are ranked by priority = interest ×
confidence / effort. Interest is how many changesets touched two or more of the cycle's members; effort is the
weight of the cut.

### Structure

| Metric | Levels | Meaning |
|---|---|---|
| `fan_in`, `fan_out` | package, module, service, repo | distinct direct dependents and dependencies |
| `vfi`, `vfo` | file, package | visibility fan-in and fan-out (Baldwin and Clark): nodes that reach it, or that it reaches, transitively, itself included |
| `core_periphery_class` | file, package | `core` (VFI and VFO at or above the median), `shared` (high VFI), `control` (high VFO) or `periphery` (MacCormack) |
| `propagation_cost` | file, package (system) | mean VFO / node count: the share of the system a change can reach |
| `core_size_pct` | file, package (system) | share of nodes in the core |
| `instability` | package, module | Ce / (Ca + Ce) from direct dependencies (Martin); none for isolated nodes |
| `sdp_violations` | package, module | direct dependencies on a less stable node, against the Stable Dependencies Principle |
| `sdp_violation_pct` | package, module (system) | share of dependencies that do so |

### Module boundaries

| Metric | Level | Meaning |
|---|---|---|
| `interface_file` | file | 1 when a file in another module references it |
| `interface_width` | module | share of its files that are interface files |
| `undeclared_dependency` | module pair | code references with no `build_dep` between the modules in either direction; value is file pairs |
| `undeclared_dependency_count` | module | modules it depends on that way |
| `unused_declared_dependency` | module pair | a `build_dep` with no code reference either way. Test code counts as use, although the row's `params` record the default `include_tests: false` |
| `unused_declared_dependency_count` | module | such dependencies it declares |

### Ownership

Over the snapshot's history window, leaving out merges, changesets over 50 files and test files. GitHub no-reply
addresses are read as the login. These rows record their own `params` (the window and the filters), not the
graph's.

| Metric | Levels | Meaning |
|---|---|---|
| `distinct_authors` | file, module | authors who changed it |
| `minor_contributors` | file, module | authors with under 5% of its changes (Bird et al.) |
| `top_owner_share` | file, module | the most active author's share of its changes |
| `change_frequency` | file, module | changes per 30 days; the raw count is in `details` |

### Change coupling

Two services are coupled by change when one piece of work has to change both. A piece of work is a logical task:
the PRs that `archhealth import-tasks` groups (from shared tickets, PR references or whatever else says two PRs
are one change), or a single PR when no task lists it. Counted over the snapshot's history window, leaving out
merges, files with no service, and tasks that change more than 10 services (bulk upgrades, formatting, renames).
Test files count, and so does the `(root)` service.

| Metric | Levels | Meaning |
|---|---|---|
| `change_coupling` | service pair | tasks that changed both, for pairs with 2 or more; `details` has how many did it in one PR (`same_pr`), each service's share of its tasks that also changed the other (`share_a`, `share_b`) and the code reference weight each way (`code_ab`, `code_ba`) |
| `cross_service_change_share` | service | share of its tasks that also changed another service |
| `change_coupled_services` | service | services it changed together with in 5 or more tasks |
| `cross_service_change_share`, `cross_service_pr_share`, `change_coupled_pairs` | service (system and per repo) | share of tasks, and of single PRs, that changed more than one service; pairs changed together in 5 or more tasks. For the series: the PR share needs no task import, so it compares fairly across years |

Without an import every PR is its own task, so only coupling inside one PR shows.

## Metrics over time

`archhealth weekly` builds one `week-YYYY-MM-DD` snapshot per week, at each repo's last first-parent commit
before that day; a repo with no commit yet is left out of that week. It extracts `git log` once, far enough
back for the oldest week's window, and each snapshot reads its own 365 days of it. Weeks that are already
analyzed are skipped, so it resumes after an interruption and adds new weeks when re-run.

It ends by writing `store/series/results.parquet`: the per-node and per-level results of every dated snapshot,
with an `as_of` time and a `role` (`node`: about the node itself; `scope`: about the graph inside it). Pair rows
are left out; per-node counts such as `undeclared_dependency_count` cover them. `archhealth series` rewrites it
on its own.

## Visualizer and data explorer

`archhealth serve` starts a local, read-only web app on `127.0.0.1`:

- `/`: the tree. An expandable table of repo → service → module → package → file, each row with its scores rolled
  up from everything below it: lines and files, the share of its lines in package cycles, the largest package
  cycle it touches, the stable-dependency violation share of its packages' dependencies, undeclared module
  dependencies, tasks crossing services, commits per 30 days and their authors (each commit counted once per row),
  and its findings with their top priority. Shading compares a row with its siblings; headers sort every level.
- `/explorer.html`: the data explorer. Walk repo → service → module → package → file in the tree or search for a
  node. For the selected node it charts its own metrics and the cycle and structure metrics of the graph inside
  it, week by week, and lists its children with their latest values, sortable.
- `/graph.html`: the whole graph at a level, drawn with sigma.js. Double-click a node to drill in, colour by cycle,
  and click a finding to highlight it.
- Code grows whatever happens to its structure, so the explorer has two size-free views besides the values as
  measured. **Per size** divides counts by size in the same week: graph counts by the nodes at that level in the
  scope, a node's own counts by its lines of code. **Fixed cohort** charts the mean over the nodes below the
  selected one that already existed on a start date, so code that arrives later never enters the line. A chart's
  "tracks size" badge says the metric's rank correlation with lines of code across nodes is 0.5 or more in the
  served snapshot.

## Install

You need git, Python 3.13 or later and [uv](https://docs.astral.sh/uv/).

Run it straight from GitHub, without installing:

```sh
uvx --from git+https://github.com/block/arch-health archhealth --help
```

Or install the `archhealth` command:

```sh
uv tool install git+https://github.com/block/arch-health
```

To work on it, clone the repository and run `uv sync`; then use `uv run archhealth …` from the clone.
The visualizer's pages are built and committed under `src/archhealth/viz/static/`, so none of these
needs Node.

## Quick start

```sh
uv sync
uv run archhealth run --store store \
  --repo acme/billing=~/src/billing@origin/main \
  --repo acme/platform=~/src/platform@origin/main \
  --include acme/platform:common/            # optional: only part of a repo

uv run archhealth validate --store store
uv run archhealth report --store store --out report.md
uv run archhealth queue --store store --top 20
uv run archhealth weekly --store store \
  --repo acme/billing=~/src/billing@origin/main \
  --repo acme/platform=~/src/platform@origin/main \
  --start 2025-12-31
uv run archhealth serve --store store            # http://127.0.0.1:8765/, /explorer.html and /graph.html
uv run archhealth diff --store store --repo acme/billing=~/src/billing \
  --base origin/main --head my-branch
```

`run` and `extract` write a new snapshot (named by `--snapshot`, or a timestamp), and `run` also replaces the
store's history for the repos it reads. `link` and `analyze` run those pipeline steps on their own; `export`
writes the file-level outcome table; `series` rebuilds the metric series; `import-tasks --file pr_tasks.csv`
imports logical tasks for change coupling (re-run `analyze` after it). Commands that read a snapshot default to
the most recently written one, preferring analyzed ones.

`diff` re-reads only the source files a change touches, re-links, and reports cycles that are new or grew,
level by level. It does not re-read build files, so a dependency added in a build file is not seen.

## Writing a plugin

Everything that knows about a language or a data source is a plugin, found through Python entry points.
The engine's own `jvm`, `build` and `git` extractors and `jvm`, `proto` and `maven` resolvers are
registered the same way, in this repository's `pyproject.toml`. To add your own, make a separate package
that depends on `archhealth` and registers its modules; once both are installed in one environment,
`archhealth run` and `archhealth weekly` use them.

```toml
[project]
name = "archhealth-python"
dependencies = ["archhealth"]

[tool.uv.sources]
archhealth = { git = "https://github.com/block/arch-health" }

[project.entry-points."archhealth.extractors"]
python = "archhealth_python.extractor"

[project.entry-points."archhealth.resolvers"]
python = "archhealth_python.resolver"
```

Pick the hook by what the data is:

- **Facts read from one repo** at a commit (source files, build files, manifests): an **extractor**.
- **How names bind** to declarations, within a repo or across repos: a **resolver**.
- **Data from outside any repo** (a service catalogue, runtime traces, an issue tracker): an import
  file, such as `import-service-edges` or `import-tasks`.

### An extractor

An extractor writes only facts about one repo: containment nodes, declarations (what a file defines) and
references (names a file uses). It reads the repo with `git ls-tree` and `git cat-file`, never a checkout.
The full contract is in [`extractors/__init__.py`](src/archhealth/extractors/__init__.py) and the table
schemas in [`schema.py`](src/archhealth/schema.py). This sketch reads Python files and records each one's
module name and imports:

```python
# archhealth_python/extractor.py
import json
import re

from archhealth import ids
from archhealth.extractors import layout
from archhealth.gitsource import list_files, path_filter, read_blobs, resolve_sha
from archhealth.schema import SYSTEM_ID
from archhealth.writer import ExtractorManifest

NAME = "python"
VERSION = "0.1.0"
SUFFIXES = (".py",)  # lets `archhealth diff` re-read only changed files

IMPORT = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))", re.M)


def extract(config, out):
    repo = config["repo"]
    sha = config.get("sha") or resolve_sha(repo)
    keep = path_filter(config.get("include", []), SUFFIXES)
    if "paths" in config:
        keep = lambda path, only=set(config["paths"]), k=keep: path in only and k(path)
    nodes = {}

    def node(id, parent, kind, name, **attrs):
        nodes.setdefault(id, dict(id=id, parent_id=parent, kind=kind, name=name, attrs=json.dumps(attrs)))

    node(ids.repo_id(repo.name), SYSTEM_ID, "repo", repo.name)
    for path, content in read_blobs(repo.path, list_files(repo.path, sha, keep)):
        text = content.decode("utf-8", "ignore")
        service, module = layout.service_of(path), layout.module_of(path)
        dotted = path.split("/src/", 1)[-1].removesuffix(".py").removesuffix("/__init__").replace("/", ".")
        package = dotted.rpartition(".")[0]
        file = ids.file_id(repo.name, path)
        node(ids.service_id(repo.name, service), ids.repo_id(repo.name), "service", service)
        node(ids.module_id(repo.name, module), ids.service_id(repo.name, service), "module", module)
        node(ids.package_id(repo.name, module, package), ids.module_id(repo.name, module), "package", package)
        node(
            file,
            ids.package_id(repo.name, module, package),
            "file",
            path.rsplit("/", 1)[-1],
            repo=repo.name,
            path=path,
            language="python",
            loc=text.count("\n"),
            is_test=layout.is_test_path(path),
        )
        out.write("declarations", {"node": file, "kind": "python_module", "key": dotted})
        for match in IMPORT.finditer(text):
            name = match[1] or match[2]
            out.write("references", {"src": file, "kind": "python_import", "target": name, "scope": None})
    out.write_many("nodes", nodes.values())
    return ExtractorManifest(NAME, VERSION, inputs={repo.name: sha})
```

Declaration and reference kinds are open vocabularies; prefix them with your language. Node and edge
kinds, levels and confidences are fixed in `schema.py`, and the writer rejects values it doesn't know.

### A resolver

A resolver is one SQL query over the `declarations` and `"references"` views that proposes edges. The
linker unions every resolver's candidates, keeps the nearest declaration in the containment tree, and
writes the edges, across repos too. The contract is in [`resolvers.py`](src/archhealth/resolvers.py):

```python
# archhealth_python/resolver.py
NAME = "python"
SOURCES = ("python:import",)
REFERENCE_KINDS = frozenset({"python_import"})
DECLARATION_KINDS = frozenset({"python_module"})


def candidates_sql():
    return """
    SELECT r.src, r.target, d.node AS dst, 'import' AS kind, 'python:import' AS source,
           'observed_code' AS confidence, 1.0::DOUBLE AS confidence_score, false AS gated
    FROM "references" r
    JOIN declarations d ON d.kind = 'python_module' AND d.key = r.target
    WHERE r.kind = 'python_import'
    """
```

Give each candidate a `confidence_score` for how likely the binding is right: metrics use edges with a
score of 0.5 or more by default. Set `gated` for names that only plausibly bind where a build dependency
exists. `archhealth link` reports reference and declaration kinds that no registered resolver handles.

To check a plugin, install it next to `archhealth`, run `archhealth run` on a small repo, then
`archhealth validate` and `archhealth report`. The tests in `tests/` show how to build tiny git repos in
a temporary directory to test against.

## Layout

| Path | What |
|------|------|
| `src/archhealth/schema.py` | the information model: one Arrow schema per table, levels and vocabularies |
| `src/archhealth/ids.py` | node ids |
| `src/archhealth/store.py` | snapshots, history windows, and the DuckDB views over them |
| `src/archhealth/extractors/` | the extractor contract; the `jvm`, `build` and `git` extractors; the `jvm`, `proto` and `maven` resolvers |
| `src/archhealth/resolvers.py`, `link.py` | the resolver contract, and linking candidates into edges across repos |
| `src/archhealth/core/` | graph loading, cycles, structure, boundaries, ownership, change coupling, results and findings, priority queue |
| `src/archhealth/tasks.py` | importing logical tasks |
| `src/archhealth/weekly.py`, `series.py` | weekly snapshots and the metric series over them |
| `src/archhealth/diff.py` | what a change makes worse |
| `src/archhealth/export/` | Markdown report and outcome export |
| `src/archhealth/viz/` | the visualizer and data explorer server, and their built static pages |
| `viz-frontend/` | frontend source (sigma.js graph, SVG charts); `npm run build` writes `src/archhealth/viz/static/` |
| `docs/adrs/` | architecture decision records |

### Service dependencies

The package computes service metrics for synchronous RPC and asynchronous pub/sub. It does not yet
ship extractors for these edge types. Supply a snapshot with typed service/topic edges from a plugin,
or import external evidence into an existing snapshot. For example:

```csv
src,dst,kind,source,confidence
store,billing,rpc,client-calls,observed_code
billing,eu/payments,produces,contracts,declared
eu/payments,store,consumes,contracts,declared
email,,covered_rpc,service-directory,declared
```

```sh
archhealth import-service-edges --store store --snapshot week-1 --file facts.csv
archhealth analyze --store store --snapshot week-1
archhealth service-graph --store store --snapshot week-1
```

Use stable service IDs across all feeds and cluster-qualified topic IDs. The import atomically
replaces the snapshot's external feed. Combine sources in the input file. Optional columns are
`confidence_score` (0–1, default 1) and `attrs` (a JSON object for provenance such as observation
time, protocol or contract). A direct `pubsub` row points from subscriber to publisher. Topic facts
preserve the topic in the projected pair. Coverage rows (`covered_rpc`, `covered_pubsub`) identify
services covered by a feed even when they have no known peer. Missing coverage produces no row.

Fan-in counts distinct dependents and fan-out distinct dependencies. Cycle size is the number of
services in the strongly connected component, or 1 for an acyclic service. The JSON export includes
RPC, pub/sub and combined graphs with example cycles and edge transports. Use `--observed-only`
to require code or runtime observations on both legs of a topic dependency, and
`--exclude-top-topics 20` to test sensitivity to widely consumed topics. A mixed cycle can span
several independent requests. In the example, store depends on billing by both transports and has
one distinct dependency in the combined graph.

## Development

```sh
uv sync
uv run pytest -q                  # tests build tiny git repos in a temp dir
uv run ruff check && uv run ruff format
cd viz-frontend && npm ci && npm run build   # after editing viz-frontend/src/
```

Commit the rebuilt files in `src/archhealth/viz/static/` with a frontend change. Read
[`AGENTS.md`](AGENTS.md) for conventions, and record significant design decisions in `docs/adrs/`.

## Project resources

| Resource | Description |
|---|---|
| [CODEOWNERS](./CODEOWNERS) | The project leads |
| [GOVERNANCE.md](./GOVERNANCE.md) | Project governance |
| [LICENSE](./LICENSE) | Apache License, Version 2.0 |

