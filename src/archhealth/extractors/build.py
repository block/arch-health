"""The `build` extractor: declared module dependencies from Gradle and Bazel build files.

Gradle `project(":a:b")` (in either quotes), Gradle's type-safe `projects.a.b` accessors and Bazel
`//a/src/...` labels become `build_dep` edges inside a repo.
Dependencies on Maven artifacts become `maven` references:

- Gradle version-catalog deps (`libs.foo`), through `gradle/libs.versions.toml`
- Bazel `@maven//:group_artifact` labels, through the repo's `maven_install.json`

and modules that publish an artifact become `maven` declarations:

- Bazel `maven_coordinates` tags or attributes
- Gradle modules that apply a publishing plugin, as `GROUP` (from the nearest
  `gradle.properties`) and the module's directory name

so the linker can connect a module in one repo to the module in another that publishes the
artifact it depends on, in both directions.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Iterator
from posixpath import dirname

from archhealth import ids
from archhealth.extractors import layout
from archhealth.gitsource import RepoSpec, list_files, matches, read_blobs, resolve_sha
from archhealth.writer import ExtractorManifest, TableWriter

NAME = "build"
VERSION = "0.3.0"

GRADLE_FILES = ("build.gradle.kts", "build.gradle")
BAZEL_FILES = ("BUILD", "BUILD.bazel")
CATALOG = "gradle/libs.versions.toml"
MAVEN_INSTALL = ("maven_install.json", "gradle/maven_install.json")
GRADLE_PROPERTIES = "gradle.properties"

_CONFIGURATION = re.compile(r"(\w+)\s*\(\s*(?:\w+\s*\()?\s*$")
_PROJECT = re.compile(r"""project\(\s*(?:path\s*[=:]\s*)?["'](:[^"']+)["']""")
_ACCESSOR = re.compile(r"\bprojects\.([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*)")
_WORD_BREAK = re.compile(r"[-_.]")
_CATALOG_REF = re.compile(r"\blibs\.((?:bundles\.)?[A-Za-z0-9_.]+)")
_BAZEL_DEPS = re.compile(r"\b(?:deps|exports|runtime_deps)\s*=\s*\[(.*?)\]", re.DOTALL)
_BAZEL_LABEL = re.compile(r'"//([^:"]*)(?::[^"]*)?"')
# Either a tag, "maven_coordinates=g:a:v", or a java_export attribute, maven_coordinates = "g:a:v".
_MAVEN_TAG = re.compile(r'\bmaven_coordinates\s*=\s*"?([^:"\s]+):([^:"\s]+)')
_MAVEN_LABEL = re.compile(r'"@maven//:([A-Za-z0-9_]+)"')
_GROUP = re.compile(r"^GROUP\s*=\s*(\S+)", re.MULTILINE)
# Publishing plugins: convention plugins named `*.published`, Gradle's own, and vanniktech's.
_PUBLISHED = re.compile(
    r'id\("[\w.-]*\.published"\)|"maven-publish"|`maven-publish`|com\.vanniktech\.maven\.publish'
)


def extract(config: dict, out: TableWriter) -> ExtractorManifest:
    repo: RepoSpec = config["repo"]
    sha = config.get("sha") or resolve_sha(repo)
    includes = config.get("include", [])
    build_files = list_files(repo.path, sha, _is_build_file(includes))
    maven = _MavenIndex(_read_catalog(repo, sha), _read_maven_labels(repo, sha), _read_groups(repo, sha))
    gradle_modules = {_module_of_build_file(path) for path, _ in build_files if path.endswith(GRADLE_FILES)}
    writer = _BuildWriter(out, repo.name, maven, project_accessors(gradle_modules))
    nodes = _ModuleNodes(repo.name)
    for path, content in read_blobs(repo.path, build_files):
        text = content.decode("utf-8", "ignore")
        module = _module_of_build_file(path)
        nodes.add(module)
        if path.endswith(GRADLE_FILES):
            writer.gradle(module, text)
        else:
            writer.bazel(module, text)
    out.write_many("nodes", nodes.rows())
    return ExtractorManifest(NAME, VERSION, inputs={repo.name: sha})


def _is_build_file(includes: list[str]):
    names = {*GRADLE_FILES, *BAZEL_FILES}

    def keep(path: str) -> bool:
        if path.rsplit("/", 1)[-1] not in names:
            return False
        return not includes or any(matches(path, pattern) for pattern in includes)

    return keep


def _module_of_build_file(path: str) -> str:
    directory = dirname(path)
    if "/src/" in "/" + directory + "/":
        return layout.module_of(directory + "/")
    return directory or ids.ROOT_SERVICE


class _BuildWriter:
    """Writes one repo's build-file facts: edges, maven references and maven declarations."""

    def __init__(self, out: TableWriter, repo: str, maven: _MavenIndex, accessors: dict[str, str]):
        self.out = out
        self.repo = repo
        self.maven = maven
        self.accessors = accessors

    def gradle(self, module: str, text: str) -> None:
        src = ids.module_id(self.repo, module)
        self._project_edges(src, text)
        self._catalog_references(src, text)
        published = self.maven.published_as(module) if _PUBLISHED.search(text) else None
        if published:
            self.out.write("declarations", {"node": src, "kind": "maven", "key": published})

    def _project_edges(self, src: str, text: str) -> None:
        for position, module in project_dependencies(text, self.accessors):
            dst = ids.module_id(self.repo, module)
            if dst != src:
                edge = _build_edge(src, dst, "gradle:project", _configuration(text, position))
                self.out.write("edges", edge)

    def _catalog_references(self, src: str, text: str) -> None:
        for match in _CATALOG_REF.finditer(text):
            configuration = _configuration(text, match.start())
            for coordinate in self.maven.catalog.get(_normalise_alias(match.group(1)), []):
                reference = {"src": src, "kind": "maven", "target": coordinate, "scope": configuration}
                self.out.write("references", reference)

    def bazel(self, module: str, text: str) -> None:
        src = ids.module_id(self.repo, module)
        for group, artifact in set(_MAVEN_TAG.findall(text)):
            self.out.write("declarations", {"node": src, "kind": "maven", "key": f"{group}:{artifact}"})
        artifacts = {self.maven.labels.get(label.lower()) for label in _bazel_deps(text, _MAVEN_LABEL)}
        for coordinate in sorted(artifacts - {None}):
            self.out.write("references", {"src": src, "kind": "maven", "target": coordinate, "scope": "deps"})
        targets = {_module_of_build_file(label + "/BUILD") for label in _bazel_deps(text, _BAZEL_LABEL)}
        for target in sorted(targets - {module}):
            self.out.write("edges", _build_edge(src, ids.module_id(self.repo, target), "bazel:deps", "deps"))


def _bazel_deps(text: str, label: re.Pattern) -> set[str]:
    return {found for deps in _BAZEL_DEPS.findall(text) for found in label.findall(deps)}


class _MavenIndex:
    """How this repo names Maven artifacts: catalog aliases, Bazel labels, and Gradle groups."""

    def __init__(self, catalog: dict[str, list[str]], labels: dict[str, str], groups: dict[str, str]):
        self.catalog = catalog
        self.labels = labels
        self.groups = groups

    def published_as(self, module: str) -> str | None:
        """`GROUP:directory-name` for a published Gradle module, from the nearest GROUP."""
        parts = module.split("/")
        for depth in range(len(parts), -1, -1):
            group = self.groups.get("/".join(parts[:depth]))
            if group:
                return f"{group}:{parts[-1]}"
        return None


def _read_maven_labels(repo: RepoSpec, sha: str) -> dict[str, str]:
    """rules_jvm_external `@maven//:` label → group:artifact, from the lock file.

    Lock files key `artifacts` by `group:artifact` (v2) or list `[group:artifact:version, ...]` rows.
    """
    files = list_files(repo.path, sha, lambda path: path in MAVEN_INSTALL)
    labels = {}
    for _, content in read_blobs(repo.path, files):
        artifacts = json.loads(content).get("artifacts", {})
        keys = artifacts if isinstance(artifacts, dict) else [row[0] for row in artifacts]
        for key in keys:
            coordinate = ":".join(key.split(":")[:2])
            labels[re.sub(r"[^a-z0-9]", "_", coordinate.lower())] = coordinate
    return labels


def _read_groups(repo: RepoSpec, sha: str) -> dict[str, str]:
    """Directory → the Maven GROUP its gradle.properties sets."""
    files = list_files(repo.path, sha, lambda path: path.rsplit("/", 1)[-1] == GRADLE_PROPERTIES)
    groups = {}
    for path, content in read_blobs(repo.path, files):
        match = _GROUP.search(content.decode("utf-8", "ignore"))
        if match:
            groups[dirname(path)] = match.group(1)
    return groups


# --- Gradle --------------------------------------------------------------------------------


def project_accessors(modules: set[str]) -> dict[str, str]:
    """Gradle's type-safe accessor for each module directory: `common/client-routing` is
    `projects.common.clientRouting`."""
    return {".".join(_lower_camel(part) for part in module.split("/")): module for module in modules}


def _lower_camel(name: str) -> str:
    first, *rest = _WORD_BREAK.split(name)
    return first + "".join(word[:1].upper() + word[1:] for word in rest)


def project_dependencies(text: str, accessors: dict[str, str]) -> Iterator[tuple[int, str]]:
    """(position, module directory) for each project dependency in a Gradle build file."""
    for match in _PROJECT.finditer(text):
        yield match.start(), match.group(1).strip(":").replace(":", "/")
    for match in _ACCESSOR.finditer(text):
        module = _longest_accessor(match.group(1).split("."), accessors)
        if module:
            yield match.start(), module


def _longest_accessor(parts: list[str], accessors: dict[str, str]) -> str | None:
    """The longest prefix that names a project: `projects.a.b.dependencyProject` is `a/b`."""
    for end in range(len(parts), 0, -1):
        module = accessors.get(".".join(parts[:end]))
        if module:
            return module
    return None


def _configuration(text: str, position: int) -> str:
    """The Gradle configuration, such as `api` or `testImplementation`, a dependency sits in."""
    found = _CONFIGURATION.search(text, max(0, position - 80), position)
    return found.group(1) if found else "unknown"


def _read_catalog(repo: RepoSpec, sha: str) -> dict[str, list[str]]:
    """Normalised accessor → group:artifact coordinates, with bundles expanded."""
    files = list_files(repo.path, sha, lambda path: path == CATALOG)
    if not files:
        return {}
    data = tomllib.loads(next(read_blobs(repo.path, files))[1].decode())
    libraries = {
        _normalise_alias(alias): [coordinate]
        for alias, spec in data.get("libraries", {}).items()
        if (coordinate := _coordinate(spec))
    }
    for alias, members in data.get("bundles", {}).items():
        resolved = [c for member in members for c in libraries.get(_normalise_alias(member), [])]
        libraries[_normalise_alias(f"bundles.{alias}")] = resolved
    return libraries


def _coordinate(spec) -> str | None:
    if isinstance(spec, str):
        return ":".join(spec.split(":")[:2])
    if "module" in spec:
        return spec["module"]
    if "group" in spec and "name" in spec:
        return f"{spec['group']}:{spec['name']}"
    return None


def _normalise_alias(alias: str) -> str:
    return re.sub(r"[-_.]", "", alias).lower()


def _build_edge(src: str, dst: str, source: str, configuration: str) -> dict:
    return {
        "src": src,
        "dst": dst,
        "kind": "build_dep",
        "weight": 1.0,
        "source": source,
        "confidence": "declared",
        "confidence_score": 1.0,
        "attrs": json.dumps({"configuration": configuration}),
    }


class _ModuleNodes:
    def __init__(self, repo: str):
        self.repo = repo
        self.modules: set[str] = set()

    def add(self, module: str) -> None:
        self.modules.add(module)

    def rows(self) -> Iterator[dict]:
        for service in sorted({layout.service_of_dir(module) for module in self.modules}):
            yield {
                "id": ids.service_id(self.repo, service),
                "parent_id": ids.repo_id(self.repo),
                "kind": "service",
                "name": service,
                "attrs": json.dumps({"repo": self.repo, "repo_path": service}),
            }
        for module in sorted(self.modules):
            yield {
                "id": ids.module_id(self.repo, module),
                "parent_id": ids.service_id(self.repo, layout.service_of_dir(module)),
                "kind": "module",
                "name": module,
                "attrs": json.dumps({"repo": self.repo, "path": module}),
            }
