# 005. The linker binds each reference to the nearest declaration

- Status: Accepted
- Date: 2026-11-24 (repository affinity added 2026-12-07)

## Issue

Many real dependencies cross repositories: a Kotlin service imports a Java library and a generated
proto class from another repository. Names are often declared in several places, such as a class
copied into two repositories, a common simple name in many packages, or a library published as a
Maven artifact and also present as source. Binding a reference to the wrong copy creates edges
that don't exist and cycles that aren't real.

## Decision

After every extractor has run, the linker collects all resolvers' candidates for every reference
in the snapshot and keeps the nearest declaration in the containment tree:

1. same module;
2. same service;
3. same repository;
4. another repository.

A gated candidate, a match by name alone, can bind across modules only when the source module
declares a build dependency on the target module. Among other repositories, the linker prefers the
one the source repository already depends on most.

## Explain

- **Distance.** Distance is computed from `node_places` for both ends of a candidate. Ties at the
  same distance go to the repository with the most affinity, then to the lowest node id, so a run
  is deterministic.
- **The build gate.** Without it, common names such as `toProto` link unrelated modules through
  same-package and wildcard matches. Build dependencies are the `build_dep` edges extractors wrote
  plus the `build_dep` candidates resolvers found, such as a module using a Maven artifact another
  module publishes.
- **Repository affinity.** When a name is declared in several other repositories, the linker counts,
  for each pair of repositories, the references only one repository can satisfy. It binds the
  ambiguous references to the repository with the highest count. Without this, copies checked into
  several repositories bind to whichever repository sorts first.
- **Unresolved references stay unresolved.** A reference with no candidate is an external
  dependency, not an edge.
- **Stats.** Each resolver can report coverage, such as the share of imports it resolved, which the
  report shows.

## Alternatives

- **Only explicit imports.** Precise, but it misses same-package uses in Java and Kotlin, which are
  much of a package's internal coupling.
- **Bind to every candidate.** Inflates fan-out and cycles wherever names are reused.
- **Use the build graph alone.** Build files declare what a module may use, not what it does use,
  and declared-versus-used is one of the things archhealth measures.

## Background

Compilers resolve names by scope, from the innermost outwards. The linker approximates that with
the containment tree, because it has no classpath.

## References

- `src/archhealth/link.py` (`_NEAREST`), `resolvers.py`
