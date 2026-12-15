"""Node ids: the store's join keys, and part of its format.

Every node but the system root has an id of the form `<prefix>:<repo>:<local part>`:

| Level   | Id                                  | Local part                           |
|---------|-------------------------------------|--------------------------------------|
| system  | `sys:root` (`schema.SYSTEM_ID`)     |                                      |
| repo    | `repo:<repo>`                       |                                      |
| service | `svc:<repo>:<service>`              | the service name                     |
| module  | `mod:<repo>:<module path>`          | the module directory                 |
| package | `pkg:<repo>:<module path>:<package>`| `<module path>:<package>`            |
| file    | `file:<repo>:<path>`                | the path from the repo root          |

A repo name never contains `:`; a local part may. Queries may select a level by prefix, as in
`scope_node LIKE 'svc:%'`. Extractors build ids with these functions and nothing else, so nodes
written by different extractors for the same directory or file are the same node.
"""

from __future__ import annotations

ROOT_SERVICE = "(root)"  # the service of files at the top of a repo
DEFAULT_PACKAGE = "(default)"  # the package of files that declare none

PREFIXES = {
    "system": "sys",
    "repo": "repo",
    "service": "svc",
    "module": "mod",
    "package": "pkg",
    "file": "file",
}


def repo_id(repo: str) -> str:
    return f"repo:{repo}"


def service_id(repo: str, service: str) -> str:
    return f"svc:{repo}:{service}"


def module_id(repo: str, module: str) -> str:
    return f"mod:{repo}:{module}"


def package_id(repo: str, module: str, package: str) -> str:
    return f"pkg:{repo}:{module}:{package or DEFAULT_PACKAGE}"


def file_id(repo: str, path: str) -> str:
    return f"file:{repo}:{path}"


def repo_of(node_id: str) -> str:
    """The id of the repo a node is in; the system root is its own."""
    _, sep, rest = node_id.partition(":")
    return repo_id(rest.split(":", 1)[0]) if sep and not node_id.startswith("sys:") else node_id


def local_part(node_id: str) -> str:
    """What names a node inside its repo, such as a file's path; a repo or the root is named whole."""
    parts = node_id.split(":", 2)
    return parts[2] if len(parts) == 3 else node_id
