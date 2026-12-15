# AGENTS.md

This is the public repository for archhealth. Everything in it must make sense to someone outside the
companies that use it.

## Boundary rules

- **No internal references.** No company or product names, internal repository names, hostnames, internal
  tools, warehouse objects, chat channels, people or internal results, in code, comments, tests, docs or
  commit-facing text such as fixtures. Use made-up names: `acme/*` for repositories and `com.example` for
  packages.
- **Company needs go through seams, not settings.** A company-specific source is an extractor or resolver
  in another package, registered under the entry points; company data comes in as a table, such as
  `archhealth import-tasks`. Don't add a company-specific default, constant or branch to the engine (see
  [ADR 012](docs/adrs/012-no-company-settings.md)).

## Commands

Run these from the repository root.

- `uv run pytest -q`: tests. They build two tiny git repos in a temp dir, so they need no real checkout.
- `uv run ruff check` and `uv run ruff format`: lint and format.
- `cd viz-frontend && npm ci && npm run build`: rebuild the visualizer bundles (`app.js`, `explorer.js`,
  `tree.js`) after editing `viz-frontend/src/`. Commit the rebuilt files in `src/archhealth/viz/static/`
  with the source change.

## Conventions

- The decisions behind the design are in `docs/adrs/` (index: `docs/adrs/overview.md`). Record a new
  significant decision there, and surface any change that departs from an accepted one.
- The snapshot tables have Arrow schemas in `schema.py`. `TableWriter` rejects rows with unknown columns or
  enum values, so add a column or enum value there first. `archhealth validate` checks a store against the
  schemas.
- Extractors only emit facts about one repo: nodes, edges inside the repo, declarations and references.
  Anything that crosses repos is the linker's job. The extractor contract is in `extractors/__init__.py`.
- The core (`link.py`, `core/`, `store.py`) and the drivers (`pipeline.py`, `weekly.py`, `diff.py`,
  `cli.py`) know no language. A language's name matching lives in a resolver (`archhealth.resolvers` entry
  point, contract in `resolvers.py`) that scores each edge it proposes; metrics select edges by `kind` and
  `confidence_score`, never by `source`. Drivers find extractors through the registry, never by importing
  one. Do not add `jvm:`-style strings to the core.
- In Python, build and read node ids with `archhealth.ids`; don't format or split them by hand.
- Use DuckDB SQL over the store's views for set-shaped work; keep Python for graph algorithms.
- DuckDB 2.x: use `con.sql(q).to_arrow_table()` and `con.execute(q).fetchone()`. Relations have no `fetchone()`.
- Stores are local and large: never commit `store/` or Parquet files.
- `uv.lock` and `viz-frontend/package-lock.json` resolve through the public registries (`pypi.org`,
  `files.pythonhosted.org`, `registry.npmjs.org`). If your uv or npm config points at a mirror, point the
  URLs back before committing; the versions and hashes are the same.
