# 012. No company settings: neutral defaults and plugins

- Status: Accepted
- Date: 2026-12-08

## Issue

The engine was built against one company's repositories, and some of their conventions leaked into
it: a system root named after the company, an import-coverage stat for one package prefix,
publishing rules written around one repository's Gradle plugins, and node ids built by the JVM
extractor's layout module. Anyone else running it would get numbers that quietly assume someone
else's code base, or would have to fork the engine to change them.

## Decision

The engine has no company-specific settings. Every value that once named a company is now either
neutral or detected from the snapshot, and anything a company needs beyond that comes in through the
extractor and resolver entry points or the logical-task import. There is no configuration file.

## Explain

- **The root is `sys:root`.** One root of the containment tree, whatever the repositories are. The
  visualizer reads it from `/api/meta`.
- **First-party imports are detected.** The JVM resolver counts an import as first-party when its
  package root (the first two segments, such as `com.example`) is one the snapshot declares types
  under. The rest are third-party libraries and the JDK.
- **Publishing is read from the build.** A Gradle module publishes an artifact when it applies
  Gradle's `maven-publish`, the vanniktech publish plugin, or a convention plugin whose id ends in
  `.published`. The last is one convention for naming publishing plugins, not a standard; builds that
  name theirs differently need a resolver or a different rule.
- **Node ids are part of the format.** `archhealth.ids` builds and reads them; extractors and
  consumers use it rather than formatting or parsing ids themselves.
- **Company sources are plugins.** An internal service catalogue, an ownership registry or a message
  bus is an extractor or resolver in a separate package, registered under the entry points.
- **Data from elsewhere is a table.** Logical tasks come in as a CSV of `repo, pr, task`, however
  they were built.

## Alternatives

- **A configuration file** for the system name, the first-party prefix and the publishing plugins.
  It would work, but each of those values could be detected or made neutral, and a file of settings
  nobody needs to change is one more thing to document and get wrong.
- **Leave the defaults and let others override them.** Every new user would start with numbers
  shaped by a code base they have never seen.

## Background

Most static-analysis tools that span repositories (Sonargraph, Structure101, CodeScene) read the
code base's own structure rather than a description of it, and add company knowledge through
plugins or imported tables. The entry points and the task import were already there for the same
reason; this record removes the last values that bypassed them.

## References

- `src/archhealth/ids.py`, `src/archhealth/extractors/__init__.py`, `src/archhealth/resolvers.py`
- [003. The core knows no language](003-language-neutral-core.md)
