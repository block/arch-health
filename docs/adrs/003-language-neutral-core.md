# 003. The core knows no language

- Status: Accepted
- Date: 2026-11-25

## Issue

The first version of the linker and the metrics matched edges by `source` strings such as
`jvm:import`. Each new language would have had to touch the core, and a metric's meaning
depended on which extractor happened to write an edge. Metrics should be expressible without
knowing anything about Kotlin, Java or protobuf.

## Decision

Everything that knows how one language's names bind lives in a resolver, a module registered under
the `archhealth.resolvers` entry point group. A resolver returns candidate edges as SQL over the
`declarations` and `references` views, each with a `kind` and a `confidence_score` from 0 to 1.
Metrics select edges by `kind` and minimum `confidence_score` only, through one function,
`edge_filter()`, and never by `source`. The core (`link.py`, `store.py`, `core/`) contains no
language names.

## Explain

- **The candidate contract.** Each candidate row has `src, target, dst, kind, source, confidence,
  confidence_score, gated`. `gated` marks a match by name alone, such as a same-package or wildcard
  match, which the linker accepts across modules only with a build dependency.
- **Scores.** A resolver says how far to trust each match. In the JVM resolver an explicit import is
  `import` at 1.0, a same-package match is `type_use` at 0.9 and gated, and a wildcard import is
  `import` at 0.8 and gated.
- **The default graph.** `import` and `type_use` edges with a score of 0.5 or more, with tests left
  out. Every result records these parameters in `params`.
- **Skipped levels.** A language may have no module or package level. The `node_places` view walks
  `parent_id`, so a file rolls up to its nearest ancestor at each level.
- **Drivers go through the registries too.** `diff`, the `git` history extractor, `weekly` and the
  CLI never import a particular extractor. An extractor that reads files one by one declares its
  `SUFFIXES` and honours `config["paths"]`, so `diff` can re-read just the changed files; a history
  extractor declares `HISTORY = True`; every registered extractor runs unless the caller names a
  subset. Node ids come from `archhealth.ids`, not from an extractor.
- **Resolver stats are namespaced.** A resolver's coverage numbers sit under its `NAME` in
  `manifests/link.json`, so two resolvers can report a stat with the same name.
- **`source` stays for provenance.** It records which resolver or extractor wrote an edge, for
  debugging and the declared-versus-observed comparison, but no metric reads it.

## Alternatives

- **One edge kind per language.** Simple, but every metric would list every language's kinds.
- **Booleans instead of scores.** A score lets the same graph be read strictly or loosely, and lets a
  future resolver express "probably" without a new kind.

## Background

Graph tools that support many languages (Depends, Sourcetrail, SCIP) all separate a language's
symbol resolution from the language-independent graph. archhealth puts the boundary at the same
place.

## References

- `src/archhealth/resolvers.py`, `link.py`, `core/graph.py` (`edge_filter`)
