# 002. Extractors are plugins that write facts about one repository

- Status: Accepted
- Date: 2026-11-24

## Issue

Dependency facts come from many places: source code in several languages, build files, git
history and, later, runtime and deployment metadata. If each metric read these sources directly,
every metric would need to know every language and format, and adding a source would mean
touching the metrics.

Extraction is also the slow part. Parsing every file in a large repository takes minutes, while
recomputing metrics over the extracted graph takes seconds, so the two must be separable.

## Decision

Extractors are the only code that reads a source. Each one is a Python module registered under
the `archhealth.extractors` entry point group, with `NAME`, `VERSION` and
`extract(config, out: TableWriter) -> ExtractorManifest`. An extractor writes rows about one
repository: nodes, edges inside it, the names it declares and the names it references. It never
computes roll-ups or derived edges, and it never binds a reference to another repository; that is
the linker's job (ADR [005](005-linking-across-repositories.md)).

Extractors read a repository at a pinned commit through `git ls-tree` and `git cat-file`, so they
need no checkout and can extract any past commit.

## Explain

- **Built-in extractors.** `jvm` parses Java and Kotlin with tree-sitter (with a line reader as a
  fallback where tree-sitter-kotlin fails) and `.proto` files. `build` reads Gradle and Bazel
  build files and Maven coordinates. `git` writes first-parent history as changesets.
- **Declarations and references.** Instead of edges to other files, a language extractor writes
  what each file declares (a class, a proto message, a published Maven artifact) and what it
  references (an import, a type name). Binding the two is a separate step, so a reference can
  resolve into a repository extracted later or in another run.
- **Parts.** Each extractor writes its own part file per repository. Re-running one extractor
  replaces only its rows.
- **Versions.** Every extractor has a `VERSION`, recorded in the manifest, so a store can say
  which extractor version wrote which rows.
- **Pinned commits.** Reading git objects instead of a working tree means a weekly backfill can
  extract three years of commits without checking any of them out, and a dirty working tree can't
  leak into the results.

## Alternatives

- **Extractors that also link.** Simpler for one language, but cross-repository edges would need
  every repository in one extractor run, and each language would reimplement nearest-declaration
  ranking.
- **Reading a working tree.** Simpler code, but every historical snapshot would need a checkout,
  and the results would depend on local state.
- **SCIP or LSIF indexes as input.** Precise, but they need a working build for every commit, which
  large monorepos rarely have for old commits. archhealth can add a SCIP extractor later; it would
  write the same declarations and references.

## Background

The design follows the usual split between fact extraction and analysis in tools such as Code
Maat, Depends and jQAssistant. Python entry points make extractors installable from separate
packages, so a company can keep its own extractors outside this repository.

## References

- `src/archhealth/extractors/__init__.py`, `writer.py`, `gitsource.py`
