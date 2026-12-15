"""The archhealth information model: table schemas and enums (schema version 0.1).

This module is the contract between extractors and the analysis core. Extractors write rows
that match these schemas; the core only reads them.

Containment levels
------------------
Every language maps its own units onto the same containment tree, repo → service → module →
package → file, so that roll-ups and metrics work the same way for all of them. A node's
`parent_id` points one level up. An extractor may leave a level out; the `file_tree` view then
uses the nearest ancestor that exists, so the file still rolls up (see `store.py`).

| Level   | JVM (Java, Kotlin)           | Go                      | Rust               | TypeScript               |
|---------|------------------------------|-------------------------|--------------------|--------------------------|
| repo    | git repository               | git repository          | git repository     | git repository           |
| service | top-level directory          | top-level directory     | top-level directory| top-level directory      |
| module  | build target directory       | `go.mod`                | crate              | `package.json`           |
| package | `package` statement          | directory               | module path        | directory                |
| file    | source file                  | source file             | source file        | source file              |

Languages that have no notion of a level skip it. A Go repo without nested modules has no
service level between repo and module, for example.

Linking
-------
Extractors write declarations (what a file defines) and references (what a file asks for).
The linker never interprets either; each registered resolver (see `archhealth.resolvers`)
owns the `kind` values it understands and turns matching pairs into edge candidates. Edge
`kind` and `confidence` are fixed vocabularies below; `source` is free text that records which
resolver or extractor produced an edge, and nothing in the core branches on it. Selection of
edges for a metric uses `kind` and `confidence_score`.
"""

from __future__ import annotations

import pyarrow as pa

SCHEMA_VERSION = "0.1"

NODE_KINDS = frozenset(
    {
        "system",
        "repo",
        "service",
        "module",
        "package",
        "file",
        "class",
        "topic",
        "contract",
        "datastore",
        "team",
    }
)

# Containment levels, outermost first. A metric runs at one of these levels.
SYSTEM_ID = "sys:root"  # the single root of every containment tree

LEVELS = ("system", "repo", "service", "module", "package", "file")
TREE_LEVELS = LEVELS[1:]  # the levels of the nodes below the root

EDGE_KINDS = frozenset(
    {
        "import",
        "call",
        "extend",
        "implement",
        "type_use",
        "build_dep",
        "rpc",
        "pubsub",
        "graphql",
        "proxying",
        "produces",
        "consumes",
        "owns",
        "provides",
        "uses",
        "carries",
        "archives",
        "runtime",
    }
)

STRUCTURAL_EDGE_KINDS = ("import", "call", "extend", "implement", "type_use")

CONFIDENCES = ("inferred", "declared", "observed_code", "observed_runtime")

# `references.kind` and `declarations.kind` are open vocabularies, namespaced by language, such as
# `go_package` or `proto_path`. A resolver declares the kinds it handles in `REFERENCE_KINDS` and
# `DECLARATION_KINDS`, and `archhealth validate` reports kinds no registered resolver handles.

NODES = pa.schema(
    [
        ("id", pa.string()),
        ("parent_id", pa.string()),
        ("kind", pa.string()),
        ("name", pa.string()),
        ("attrs", pa.string()),
    ]
)

EDGES = pa.schema(
    [
        ("src", pa.string()),
        ("dst", pa.string()),
        ("kind", pa.string()),
        ("weight", pa.float64()),
        ("source", pa.string()),
        ("confidence", pa.string()),
        # How far to trust this edge, 0 to 1: the resolver's estimate that the binding is right.
        # `confidence` says how the edge was established; the score ranks edges within that.
        ("confidence_score", pa.float64()),
        ("attrs", pa.string()),
    ]
)

DECLARATIONS = pa.schema(
    [
        ("node", pa.string()),
        ("kind", pa.string()),
        ("key", pa.string()),
    ]
)

REFERENCES = pa.schema(
    [
        ("src", pa.string()),
        ("kind", pa.string()),
        ("target", pa.string()),
        ("scope", pa.string()),
    ]
)

CHANGESETS = pa.schema(
    [
        ("id", pa.string()),
        ("repo", pa.string()),
        ("commit_sha", pa.string()),
        ("time", pa.timestamp("ms", tz="UTC")),
        ("author", pa.string()),
        ("keys", pa.string()),
        ("is_merge", pa.bool_()),
        ("files_changed", pa.int32()),
    ]
)

CHANGE_ITEMS = pa.schema(
    [
        ("changeset_id", pa.string()),
        ("node_id", pa.string()),
        ("lines_added", pa.int32()),
        ("lines_removed", pa.int32()),
        ("change_kind", pa.string()),
    ]
)

RESULTS = pa.schema(
    [
        ("metric", pa.string()),
        ("level", pa.string()),
        ("scope_node", pa.string()),
        ("node", pa.string()),
        ("node2", pa.string()),
        ("params", pa.string()),
        ("value", pa.float64()),
        ("details", pa.string()),
    ]
)

FINDINGS = pa.schema(
    [
        ("id", pa.string()),
        ("kind", pa.string()),
        ("level", pa.string()),
        ("members", pa.list_(pa.string())),
        ("anchors", pa.list_(pa.string())),
        ("first_seen", pa.string()),
        ("interest", pa.float64()),
        ("effort", pa.float64()),
        ("confidence", pa.float64()),
        ("priority", pa.float64()),
        ("details", pa.string()),
    ]
)

# Logical tasks: which PRs are one piece of work, from outside the repos (`archhealth import-tasks`).
# One file per store; a PR it does not list is a task on its own.
PR_TASKS = pa.schema([("repo", pa.string()), ("pr", pa.int64()), ("task", pa.string())])

SERVICE_KINDS = frozenset({"rpc", "pubsub", "produces", "consumes", "covered_rpc", "covered_pubsub"})

TABLES: dict[str, pa.Schema] = {
    "service_facts": EDGES,
    "nodes": NODES,
    "edges": EDGES,
    "declarations": DECLARATIONS,
    "references": REFERENCES,
    "changesets": CHANGESETS,
    "change_items": CHANGE_ITEMS,
    "results": RESULTS,
    "findings": FINDINGS,
}

# Columns whose values must come from a fixed set, per table.
ENUM_COLUMNS: dict[str, dict[str, frozenset[str]]] = {
    "service_facts": {"kind": SERVICE_KINDS, "confidence": frozenset(CONFIDENCES)},
    "nodes": {"kind": NODE_KINDS},
    "edges": {"kind": EDGE_KINDS, "confidence": frozenset(CONFIDENCES)},
}
