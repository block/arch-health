"""Parse Java, Kotlin and .proto files into the facts the linker needs.

A file's facts are its package, the names it declares and the names it refers to. Resolving
references to files happens later, across every repository, in `archhealth.link`, so a Kotlin
file in one repository can resolve to a Java class or a generated proto class in another.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import PurePosixPath

import tree_sitter as ts
import tree_sitter_java
import tree_sitter_kotlin

JVM_SUFFIXES = (".java", ".kt")
PROTO_SUFFIX = ".proto"

_COMMENTS_AND_STRINGS = re.compile(
    r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*[\s\S]*?\*/', re.MULTILINE
)
_TYPE_NAME = re.compile(r"\b[A-Z][A-Za-z0-9_]*\b")
_KOTLIN_CALL = re.compile(r"\b([a-z][A-Za-z0-9_]*)\s*[({]")
# Any function the file declares, members and extensions included: `fun <T> Foo.bar(`.
_KOTLIN_FUN = re.compile(r"\bfun\s+(?:<[^>]*>\s*)?(?:[\w.<>?, ]+\.)?([a-z][A-Za-z0-9_]*)\s*\(")
# Fallbacks for files the grammar cannot parse. Formatters put top-level declarations at
# column 0, so these only look there.
_PACKAGE_LINE = re.compile(r"^package\s+([\w.]+)", re.MULTILINE)
_IMPORT_LINE = re.compile(
    r"^import\s+(?:static\s+)?([\w.]+?)(\.\*)?(?:\s+as\s+(\w+))?\s*;?\s*$", re.MULTILINE
)
_TYPE_LINE = re.compile(
    r"^(?:@\w+\s+)*(?:(?:public|internal|private|protected|abstract|open|sealed|non-sealed|final|data|enum|"
    r"annotation|inline|value|fun|expect|actual|static)\s+)*(?:class|interface|object|typealias|enum|record|"
    r"@interface)\s+([A-Z]\w*)",
    re.MULTILINE,
)
_MEMBER_LINE = re.compile(
    r"^(?:(?:public|internal|private|inline|suspend|operator|infix|tailrec|const|lateinit|expect|actual)\s+)*"
    r"(?:fun|val|var)\s+(?:<[^>]*>\s*)?(?:[\w.<>?, ]+\.)?([a-z]\w*)",
    re.MULTILINE,
)
_JVM_NAME = re.compile(r'@file:JvmName\("([^"]+)"\)')

_JAVA_TYPES = {
    "class_declaration",
    "interface_declaration",
    "enum_declaration",
    "record_declaration",
    "annotation_type_declaration",
}
_KOTLIN_TYPES = {"class_declaration", "object_declaration", "type_alias"}
_KOTLIN_MEMBERS = {"function_declaration", "property_declaration"}


@dataclass
class Import:
    name: str
    wildcard: bool = False
    alias: str | None = None

    @property
    def local_name(self) -> str:
        return self.alias or self.name.rsplit(".", 1)[-1]


@dataclass
class FileFacts:
    path: str
    language: str
    package: str = ""
    imports: list[Import] = field(default_factory=list)
    types: list[str] = field(default_factory=list)
    members: list[str] = field(default_factory=list)
    simple_refs: set[str] = field(default_factory=set)
    proto_imports: list[str] = field(default_factory=list)
    proto_path: str | None = None
    generated_from: str | None = None  # the .proto import path a generated file came from
    loc: int = 0
    parse_errors: bool = False

    def qualified(self, name: str) -> str:
        return f"{self.package}.{name}" if self.package else name


def parse_file(path: str, content: bytes) -> FileFacts:
    if path.endswith(".java"):
        return _parse_jvm(path, content, "java")
    if path.endswith(".kt"):
        return _parse_jvm(path, content, "kotlin")
    if path.endswith(PROTO_SUFFIX):
        return parse_proto(path, content)
    raise ValueError(f"not a JVM or proto file: {path}")


@cache
def _parser(language: str) -> ts.Parser:
    grammar = tree_sitter_java if language == "java" else tree_sitter_kotlin
    return ts.Parser(ts.Language(grammar.language()))


def _parse_jvm(path: str, content: bytes, language: str) -> FileFacts:
    tree = _parser(language).parse(content)
    facts = FileFacts(path, language, loc=content.count(b"\n"), parse_errors=tree.root_node.has_error)
    if facts.parse_errors:
        _read_header_by_lines(facts, content)
    else:
        for node in tree.root_node.children:
            _read_top_level(facts, node, language)
    facts.generated_from = generated_from_proto(content)
    if language == "kotlin":
        facts.types.append(_kotlin_facade(path, content))
    facts.simple_refs = _simple_refs(content, facts)
    return facts


def _read_top_level(facts: FileFacts, node: ts.Node, language: str) -> None:
    kind = node.type
    if kind in ("package_declaration", "package_header"):
        facts.package = _qualified_text(node)
    elif kind in ("import_declaration", "import"):
        facts.imports.append(_read_import(node))
    elif kind in (_JAVA_TYPES if language == "java" else _KOTLIN_TYPES):
        _append_name(facts.types, node)
    elif language == "kotlin" and kind in _KOTLIN_MEMBERS:
        _append_name(facts.members, node)
    elif kind == "import_list":
        facts.imports.extend(_read_import(child) for child in node.children if child.type == "import_header")


def _read_header_by_lines(facts: FileFacts, content: bytes) -> None:
    """Read declarations line by line when the grammar fails, rather than trust a broken tree.

    A parse error can swallow a class into an ERROR node and surface its members as if they were
    top level, which loses the class and invents package members.
    """
    code = _COMMENTS_AND_STRINGS.sub(" ", content.decode("utf-8", "ignore"))
    package = _PACKAGE_LINE.search(code)
    facts.package = package.group(1) if package else ""
    facts.imports = [Import(name, bool(star), alias) for name, star, alias in _IMPORT_LINE.findall(code)]
    facts.types = list(dict.fromkeys(_TYPE_LINE.findall(code)))
    if facts.language == "kotlin":
        facts.members = list(dict.fromkeys(_MEMBER_LINE.findall(code)))


def _read_import(node: ts.Node) -> Import:
    name = _qualified_text(node)
    wildcard = any(child.type in ("*", "asterisk", "wildcard_import") for child in node.children)
    alias_nodes = [child for child in node.children if child.type in ("identifier", "import_alias")]
    alias = _text(alias_nodes[-1]).removeprefix("as").strip() if alias_nodes else None
    return Import(name, wildcard, alias)


def _qualified_text(node: ts.Node) -> str:
    for child in node.children:
        if child.type in ("scoped_identifier", "qualified_identifier", "identifier"):
            return _text(child).replace(" ", "")
    return ""


def _append_name(names: list[str], node: ts.Node) -> None:
    name_node = node.child_by_field_name("name")
    if name_node is None:
        name_node = _last_direct_identifier(node)
    if name_node is not None:
        names.append(_text(name_node))


def _last_direct_identifier(node: ts.Node) -> ts.Node | None:
    """Kotlin declarations carry their name as a direct identifier child, after any receiver."""
    found = None
    for child in node.children:
        if child.type in ("identifier", "simple_identifier", "type_identifier"):
            found = child
        elif child.type == "variable_declaration":
            return _last_direct_identifier(child)
        elif child.type in ("function_value_parameters", "class_body", "=", ":"):
            break
    return found


def _kotlin_facade(path: str, content: bytes) -> str:
    """The JVM class holding a Kotlin file's top-level members, which Java code imports."""
    match = _JVM_NAME.search(content[:4000].decode("utf-8", "ignore"))
    if match:
        return match.group(1)
    stem = PurePosixPath(path).stem
    return stem[:1].upper() + stem[1:] + "Kt"


def _simple_refs(content: bytes, facts: FileFacts) -> set[str]:
    """Unqualified names this file uses that an import does not already account for."""
    code = _COMMENTS_AND_STRINGS.sub(" ", content.decode("utf-8", "ignore"))
    names = set(_TYPE_NAME.findall(code))
    if facts.language == "kotlin":
        # A call to a function the file declares is most likely to that one, not to a
        # same-named top-level function elsewhere in the package.
        names.update(set(_KOTLIN_CALL.findall(code)) - set(_KOTLIN_FUN.findall(code)))
    names -= {imp.local_name for imp in facts.imports if not imp.wildcard}
    names -= set(facts.types) | set(facts.members)
    return names


def _text(node: ts.Node) -> str:
    return node.text.decode("utf-8", "ignore") if node.text else ""


# --- .proto files -------------------------------------------------------------------------

_GENERATED_HEADER = re.compile(rb"Code generated by Wire|Generated by the protocol buffer compiler")
# Wire writes `// Source: a.B in a/b.proto` (or `// Source file: a/b.proto at 8:1`), protoc `// source: a/b.proto`.
_GENERATED_SOURCE = re.compile(rb"^// [Ss]ource(?: file)?: (?:\S+ in )?(\S+\.proto)", re.MULTILINE)
_HEADER_BYTES = 1000


def generated_from_proto(content: bytes) -> str | None:
    """The import path of the .proto a Wire- or protoc-generated Java or Kotlin file was generated from."""
    head = content[:_HEADER_BYTES]
    if not _GENERATED_HEADER.search(head):
        return None
    source = _GENERATED_SOURCE.search(head)
    return source.group(1).decode() if source else None


_PROTO_PACKAGE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.MULTILINE)
_PROTO_OPTION = re.compile(r'^\s*option\s+(java_package|java_outer_classname)\s*=\s*"([^"]+)"', re.MULTILINE)
_PROTO_IMPORT = re.compile(r'^\s*import\s+(?:public\s+|weak\s+)?"([^"]+)"\s*;', re.MULTILINE)
_PROTO_TOP_LEVEL = re.compile(r"^(message|enum|service)\s+(\w+)", re.MULTILINE)
_PROTO_ROOT_MARKERS = ("/src/main/proto/", "/src/main/protos/", "/proto/", "/protos/")


def parse_proto(path: str, content: bytes) -> FileFacts:
    """A .proto file declares the JVM classes Wire and protoc generate from it."""
    text = _COMMENTS_AND_STRINGS.sub(_keep_quoted_lines, content.decode("utf-8", "ignore"))
    options = dict(_PROTO_OPTION.findall(text))
    package_match = _PROTO_PACKAGE.search(text)
    proto_package = package_match.group(1) if package_match else ""
    facts = FileFacts(path, "proto", package=options.get("java_package", proto_package))
    facts.loc = content.count(b"\n")
    facts.proto_path = proto_import_path(path)
    facts.proto_imports = _PROTO_IMPORT.findall(text)
    for kind, name in _PROTO_TOP_LEVEL.findall(text):
        facts.types.extend(_generated_classes(kind, name))
    facts.types.append(options.get("java_outer_classname") or _outer_class_name(path, facts.types))
    return facts


def proto_import_path(path: str) -> str:
    """The path other .proto files use to import this one, relative to its proto root."""
    for marker in _PROTO_ROOT_MARKERS:
        head, sep, tail = ("/" + path).rpartition(marker)
        if sep:
            return tail
    return path


def _keep_quoted_lines(match: re.Match) -> str:
    """Strip comments but keep the string literals that options and imports use."""
    text = match.group(0)
    return text if text.startswith('"') else " "


def _generated_classes(kind: str, name: str) -> list[str]:
    if kind != "service":
        return [name]
    return [
        f"{name}Grpc",
        f"{name}Client",
        f"Grpc{name}Client",
        f"{name}BlockingServer",
        f"{name}WireGrpc",
        f"{name}ImplBase",
    ]


def _outer_class_name(path: str, declared: list[str]) -> str:
    stem = PurePosixPath(path).stem
    camel = "".join(part[:1].upper() + part[1:] for part in re.split(r"[_\-.]", stem) if part)
    return f"{camel}OuterClass" if camel in declared else camel
