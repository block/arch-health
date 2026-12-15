"""The `jvm` extractor: Java, Kotlin and .proto files → containment nodes, declarations, references."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from itertools import islice

from archhealth import ids
from archhealth.extractors import layout
from archhealth.extractors.jvm_parse import JVM_SUFFIXES, PROTO_SUFFIX, FileFacts, parse_file
from archhealth.gitsource import RepoSpec, list_files, path_filter, read_blobs, resolve_sha
from archhealth.schema import SYSTEM_ID
from archhealth.writer import ExtractorManifest, TableWriter

NAME = "jvm"
VERSION = "0.3.0"
SUFFIXES = (*JVM_SUFFIXES, PROTO_SUFFIX)
_BATCH = 400


def extract(config: dict, out: TableWriter) -> ExtractorManifest:
    repo: RepoSpec = config["repo"]
    sha = config.get("sha") or resolve_sha(repo)
    files = list_files(repo.path, sha, _wanted(config))
    tree = _TreeBuilder(repo.name)
    parse_errors = 0
    for facts in parse_all(repo, files, config.get("workers")):
        tree.add(facts)
        out.write_many("declarations", declarations(repo.name, facts))
        out.write_many("references", references(repo.name, facts))
        parse_errors += facts.parse_errors
    out.write_many("nodes", tree.nodes())
    manifest = ExtractorManifest(NAME, VERSION, inputs={repo.name: sha})
    if parse_errors:
        manifest.warnings.append(f"{parse_errors} of {len(files)} files parsed with syntax errors")
    return manifest


def _wanted(config: dict):
    """Which paths to read: source files under the includes, or only `config["paths"]` when given."""
    keep = path_filter(config.get("include", []), SUFFIXES)
    if "paths" not in config:
        return keep
    only = set(config["paths"])
    return lambda path: path in only and keep(path)


def parse_all(repo: RepoSpec, files: list[tuple[str, str]], workers: int | None) -> Iterator[FileFacts]:
    workers = workers or max(1, (os.cpu_count() or 2) - 2)
    batches = _batched(read_blobs(repo.path, files), _BATCH)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for result in pool.map(_parse_batch, batches, chunksize=1):
            yield from result


def _parse_batch(batch: list[tuple[str, bytes]]) -> list[FileFacts]:
    return [parse_file(path, content) for path, content in batch]


def _batched(items: Iterable, size: int) -> Iterator[list]:
    iterator = iter(items)
    while batch := list(islice(iterator, size)):
        yield batch


def declarations(repo: str, facts: FileFacts) -> Iterator[dict]:
    node = ids.file_id(repo, facts.path)
    for name in facts.types:
        yield {"node": node, "kind": "jvm_type", "key": facts.qualified(name)}
    for name in facts.members:
        yield {"node": node, "kind": "jvm_member", "key": facts.qualified(name)}
    if facts.proto_path:
        yield {"node": node, "kind": "proto_path", "key": facts.proto_path}


def references(repo: str, facts: FileFacts) -> Iterator[dict]:
    src = ids.file_id(repo, facts.path)
    scope = facts.package
    for imp in facts.imports:
        kind = "import_wildcard" if imp.wildcard else "import"
        yield {"src": src, "kind": kind, "target": imp.name, "scope": scope}
    for name in sorted(facts.simple_refs):
        yield {"src": src, "kind": "simple", "target": name, "scope": scope}
    for path in facts.proto_imports:
        yield {"src": src, "kind": "proto_import", "target": path, "scope": scope}
    if facts.generated_from:
        yield {"src": src, "kind": "proto_generated", "target": facts.generated_from, "scope": scope}


class _TreeBuilder:
    """Collects the repo → service → module → package → file nodes for the files parsed."""

    def __init__(self, repo: str):
        self.repo = repo
        self._nodes: dict[str, dict] = {}
        self._add(ids.repo_id(repo), SYSTEM_ID, "repo", repo, {})

    def add(self, facts: FileFacts) -> None:
        repo, path = self.repo, facts.path
        service, module = layout.service_of(path), layout.module_of(path)
        service_node = ids.service_id(repo, service)
        module_node = ids.module_id(repo, module)
        package_node = ids.package_id(repo, module, facts.package)
        self._add(service_node, ids.repo_id(repo), "service", service, {"repo": repo, "repo_path": service})
        self._add(module_node, service_node, "module", module, {"repo": repo, "path": module})
        self._add(package_node, module_node, "package", facts.package or ids.DEFAULT_PACKAGE, {})
        attrs = {
            "repo": repo,
            "path": path,
            "language": facts.language,
            "loc": facts.loc,
            "is_test": layout.is_test_path(path),
            "is_generated": facts.generated_from is not None,
        }
        self._add(ids.file_id(repo, path), package_node, "file", path.rsplit("/", 1)[-1], attrs)

    def nodes(self) -> Iterator[dict]:
        yield from self._nodes.values()

    def _add(self, node_id: str, parent: str | None, kind: str, name: str, attrs: dict) -> None:
        if node_id not in self._nodes:
            self._nodes[node_id] = {
                "id": node_id,
                "parent_id": parent,
                "kind": kind,
                "name": name,
                "attrs": json.dumps(attrs),
            }
