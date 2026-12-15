# 004. One containment tree from the system down to files

- Status: Accepted
- Date: 2026-11-24

## Issue

Architecture questions are asked at very different scales: "which services are coupled" and
"which packages in this service form a cycle". A microservice in its own repository and a
directory inside a monolith are the same kind of thing for these questions, but they look nothing
alike on disk. Without one model of scale, each metric would need its own idea of what a service
or a module is.

## Decision

Every node sits in one containment tree: system → repo → service → module → package → file.
Extractors record each edge at the finest level they can see, normally file to file. The core
rolls edges up to any level on demand, so the same metric code runs on services in the whole
system and on packages inside one service.

## Explain

- **Levels.** For JVM code:
  - The service is the repository's top-level directory.
  - The module is the directory before `/src/`.
  - The package is the Java or Kotlin package.
  - Files at the repository root belong to a `(root)` service.
- **Skipping levels.** A language or layout may not have every level. A file then rolls up to its
  nearest ancestor (ADR [003](003-language-neutral-core.md)).
- **Ids.** Node ids carry their place: `repo:<repo>`, `svc:<repo>:<service>`,
  `mod:<repo>:<module>`, `pkg:<repo>:<module>:<package>`, `file:<repo>:<path>`. One `system` node
  is the root of every tree.
- **Roll-up.** `file_tree` maps every file to its ancestor at each level. A level's graph is the file
  graph with each endpoint replaced by its ancestor, self-loops dropped and weights summed.
- **Packages are flat.** A package node is the package that directly holds the files. `a.b` and
  `a.b.c` are two sibling packages, not parent and child.

## Alternatives

- **Separate service and code graphs.** That's how most tools do it. It makes "services in a
  monolith" a special case, and cross-level questions such as "which package edges create this
  service cycle" need a join between two models.
- **Deployable units as services, from a service registry.** More accurate where a registry exists,
  but most open-source repositories don't have one. A company extractor can write service nodes from
  its registry instead of the directory rule.

## Background

Design structure matrix work (Baldwin and Clark; MacCormack, Rusnak and Baldwin) treats a system as
nested modules and computes the same measures at each level. Sonargraph and Structure101 use the
same idea for code inside one repository.

## References

- `src/archhealth/extractors/layout.py`, `schema.py` (`LEVELS`), `store.py` (`node_places`,
  `file_tree`)
