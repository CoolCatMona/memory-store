"""Language-aware source-code graph extraction."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from .config import load_config, to_posix_path


CODE_GRAPH_INSTALL_MESSAGE = "Code graph parsers are not installed. Install extras with `uv sync --extra code-graph`."
CODE_SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
BACKTICK_RE = re.compile(r"`([^`\r\n]+)`")
IDENTIFIER_RE = re.compile(r"[A-Za-z_~$][A-Za-z0-9_~$]*$")
CALLABLE_KINDS = {"constructor", "function", "method"}
TYPE_KINDS = {"class", "enum", "interface", "record", "struct"}
LANGUAGE_MODULES = {
    "cpp": "tree_sitter_cpp",
    "java": "tree_sitter_java",
    "javascript": "tree_sitter_javascript",
    "python": "tree_sitter_python",
}
LANGUAGE_EXTENSIONS = {
    "cpp": {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"},
    "java": {".java"},
    "javascript": {".js", ".jsx", ".mjs", ".cjs"},
    "python": {".py", ".pyi"},
}
LANGUAGE_ALIASES = {"c++": "cpp", "js": "javascript", "py": "python"}
DEFAULT_EXCLUDED_PARTS = {
    ".git",
    ".idea",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    ".vscode",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "target",
    "vendor",
}
LOCAL_CODE_SOURCES = Path(".generated/graph/code-sources.json")


class CodeGraphUnavailableError(RuntimeError):
    """Raised when configured code sources cannot be parsed locally."""


@dataclass(frozen=True)
class CodeSource:
    """One external source repository attached to a generated graph."""

    repository: str
    root: Path
    include: tuple[str, ...] = (".",)
    exclude: tuple[str, ...] = ()
    languages: tuple[str, ...] = tuple(LANGUAGE_MODULES)
    max_file_bytes: int = 1_000_000

    def as_dict(self) -> dict[str, Any]:
        """Return the local generated descriptor shape."""

        return {
            "id": self.repository,
            "path": to_posix_path(self.root),
            "include": list(self.include),
            "exclude": list(self.exclude),
            "languages": list(self.languages),
            "max_file_bytes": self.max_file_bytes,
        }


@dataclass(frozen=True)
class Symbol:
    """One source symbol extracted from a concrete syntax tree."""

    id: str
    repository: str
    file_id: str
    path: str
    language: str
    name: str
    qualified_name: str
    kind: str
    signature: str
    start_line: int
    end_line: int
    parent_id: str | None
    parent_qualified_name: str

    def as_node(self) -> dict[str, Any]:
        """Return the property-graph node shape."""

        return {
            "id": self.id,
            "title": self.qualified_name,
            "type": "code_symbol",
            "kind": self.kind,
            "language": self.language,
            "repository": self.repository,
            "path": self.path,
            "qualified_name": self.qualified_name,
            "signature": self.signature,
            "start_line": self.start_line,
            "end_line": self.end_line,
        }


@dataclass(frozen=True)
class CallReference:
    """One syntactic call made inside a known callable symbol."""

    caller_id: str
    repository: str
    path: str
    language: str
    callee: str
    line: int


@dataclass(frozen=True)
class TypeReference:
    """One syntactic inheritance or implementation reference."""

    source_id: str
    repository: str
    language: str
    target_name: str
    predicate: str
    path: str
    line: int


def register_code_source(
    vault_path: str | Path,
    source_path: str | Path,
    *,
    repository: str | None = None,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    languages: list[str] | None = None,
    max_file_bytes: int = 1_000_000,
) -> dict[str, Any]:
    """Register a machine-local repository for generated code indexing."""

    root = Path(vault_path).resolve()
    source_root = Path(source_path).expanduser().resolve()
    raw = {
        "id": repository or source_root.name,
        "path": str(source_root),
        "include": include or ["."],
        "exclude": exclude or [],
        "languages": languages or sorted(LANGUAGE_MODULES),
        "max_file_bytes": max_file_bytes,
    }
    source = parse_code_source(root, raw)
    if not source.root.is_dir():
        raise ValueError(f"Code source directory does not exist: {to_posix_path(source.root)}")
    path = root / LOCAL_CODE_SOURCES
    payload = read_local_code_source_payload(path)
    sources = {str(item.get("id")): item for item in payload.get("sources", []) if isinstance(item, dict)}
    sources[source.repository] = source.as_dict()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"sources": [sources[key] for key in sorted(sources)]}, indent=2) + "\n", encoding="utf-8")
    return {"status": "ok", "repository": source.repository, "path": to_posix_path(path), "source": source.as_dict()}


def remove_code_source(vault_path: str | Path, repository: str) -> dict[str, Any]:
    """Remove one machine-local code source descriptor."""

    root = Path(vault_path).resolve()
    path = root / LOCAL_CODE_SOURCES
    payload = read_local_code_source_payload(path)
    sources = [item for item in payload.get("sources", []) if isinstance(item, dict) and str(item.get("id")) != repository]
    if len(sources) == len(payload.get("sources", [])):
        raise ValueError(f"Code source is not registered: {repository}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"sources": sources}, indent=2) + "\n", encoding="utf-8")
    return {"status": "ok", "repository": repository, "path": to_posix_path(path)}


def configured_code_sources(vault_path: str | Path, config: dict[str, Any] | None = None) -> list[CodeSource]:
    """Return durable and machine-local code source descriptors."""

    root = Path(vault_path).resolve()
    loaded = config or load_config(root)
    retrieval = loaded.get("retrieval", {})
    graph = retrieval.get("graph", {}) if isinstance(retrieval, dict) else {}
    configured = graph.get("code_sources", []) if isinstance(graph, dict) else []
    if configured is None or configured == "":
        configured = []
    if not isinstance(configured, list):
        raise ValueError("retrieval.graph.code_sources must be a list.")
    merged: dict[str, CodeSource] = {}
    for item in configured:
        source = parse_code_source(root, item)
        merged[source.repository] = source
    local_payload = read_local_code_source_payload(root / LOCAL_CODE_SOURCES)
    for item in local_payload.get("sources", []):
        source = parse_code_source(root, item)
        merged[source.repository] = source
    return [merged[key] for key in sorted(merged)]


def list_code_sources(vault_path: str | Path) -> dict[str, Any]:
    """List all configured code sources without indexing them."""

    sources = configured_code_sources(vault_path)
    return {"status": "ok", "sources": [source.as_dict() for source in sources]}


def parse_code_source(vault_root: Path, raw: Any) -> CodeSource:
    """Validate and normalize one code source descriptor."""

    if not isinstance(raw, dict):
        raise ValueError("Each code source must be a mapping.")
    repository = str(raw.get("id") or "").strip()
    if not CODE_SOURCE_ID_RE.fullmatch(repository):
        raise ValueError(f"Invalid code source id: {repository or '<empty>'}")
    raw_path = os.path.expandvars(os.path.expanduser(str(raw.get("path") or "").strip()))
    if not raw_path:
        raise ValueError(f"Code source {repository} is missing a path.")
    source_root = Path(raw_path)
    if not source_root.is_absolute():
        source_root = vault_root / source_root
    include = tuple(normalize_string_list(raw.get("include") or ["."]))
    exclude = tuple(normalize_string_list(raw.get("exclude") or []))
    languages = tuple(normalize_language(item) for item in normalize_string_list(raw.get("languages") or sorted(LANGUAGE_MODULES)))
    unknown = sorted(set(languages) - set(LANGUAGE_MODULES))
    if unknown:
        raise ValueError(f"Unsupported code graph languages: {', '.join(unknown)}")
    max_file_bytes = int(raw.get("max_file_bytes") or 1_000_000)
    if max_file_bytes < 1:
        raise ValueError("Code source max_file_bytes must be positive.")
    return CodeSource(
        repository=repository,
        root=source_root.resolve(),
        include=include or (".",),
        exclude=exclude,
        languages=languages,
        max_file_bytes=max_file_bytes,
    )


def normalize_string_list(value: Any) -> list[str]:
    """Normalize one scalar or list into non-empty strings."""

    values = value if isinstance(value, list) else [value]
    return [str(item).strip() for item in values if str(item).strip()]


def normalize_language(value: str) -> str:
    """Return a supported canonical language name."""

    language = str(value).strip().lower()
    return LANGUAGE_ALIASES.get(language, language)


def read_local_code_source_payload(path: Path) -> dict[str, Any]:
    """Read the disposable local source descriptor file."""

    if not path.exists():
        return {"sources": []}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid local code source descriptor: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("sources"), list):
        raise ValueError("Local code source descriptor must contain a sources list.")
    return payload


def iter_code_files(source: CodeSource) -> list[tuple[Path, str, str]]:
    """Return supported files inside configured source boundaries."""

    if not source.root.is_dir():
        raise ValueError(f"Code source directory does not exist: {to_posix_path(source.root)}")
    files: dict[str, tuple[Path, str, str]] = {}
    for include in source.include:
        candidate = (source.root / include).resolve()
        try:
            candidate.relative_to(source.root)
        except ValueError as exc:
            raise ValueError(f"Code source include escapes repository root: {include}") from exc
        candidates = [candidate] if candidate.is_file() else candidate.rglob("*") if candidate.is_dir() else []
        for path in candidates:
            if not path.is_file() or path.is_symlink():
                continue
            resolved = path.resolve()
            try:
                relative = resolved.relative_to(source.root).as_posix()
            except ValueError:
                continue
            if excluded_code_path(relative, source.exclude):
                continue
            language = language_for_path(path, source.languages)
            if not language:
                continue
            try:
                if path.stat().st_size > source.max_file_bytes:
                    continue
            except OSError:
                continue
            files[relative] = (path, relative, language)
    return [files[key] for key in sorted(files)]


def excluded_code_path(relative: str, configured: tuple[str, ...]) -> bool:
    """Return whether a repository-relative path is excluded."""

    path = PurePosixPath(relative)
    if any(
        part.lower() in DEFAULT_EXCLUDED_PARTS
        or part.lower().startswith("build-")
        or part.lower().startswith("cmake-build-")
        for part in path.parts
    ):
        return True
    normalized = relative.casefold()
    for item in configured:
        prefix = PurePosixPath(item.replace("\\", "/")).as_posix().strip("/").casefold()
        if prefix and (normalized == prefix or normalized.startswith(prefix + "/")):
            return True
    return False


def language_for_path(path: Path, allowed: tuple[str, ...]) -> str | None:
    """Resolve a supported language from a file extension."""

    suffix = path.suffix.lower()
    for language in allowed:
        if suffix in LANGUAGE_EXTENSIONS[language]:
            return language
    return None


def code_source_hashes(sources: list[CodeSource]) -> dict[str, str]:
    """Hash every indexed code file for graph freshness checks."""

    hashes: dict[str, str] = {}
    for source in sources:
        for path, relative, _language in iter_code_files(source):
            try:
                hashes[f"{source.repository}:{relative}"] = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                continue
    return hashes


def build_code_graph(sources: list[CodeSource], documents: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """Extract repository, file, symbol, and relationship graph records."""

    if not sources:
        return {"nodes": [], "edges": [], "source_hashes": {}, "warnings": [], "stats": empty_stats()}
    parsers = load_parsers({language for source in sources for language in source.languages})
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    symbols: list[Symbol] = []
    calls: list[CallReference] = []
    type_references: list[TypeReference] = []
    source_hashes: dict[str, str] = {}
    warnings: list[dict[str, Any]] = []
    file_nodes: list[dict[str, Any]] = []
    for source in sources:
        repository_id = repository_node_id(source.repository)
        nodes.append(
            {
                "id": repository_id,
                "title": source.repository,
                "type": "code_repository",
                "kind": "repository",
                "repository": source.repository,
            }
        )
        for path, relative, language in iter_code_files(source):
            try:
                content = path.read_bytes()
            except OSError as exc:
                warnings.append({"code": "code_file_read_failed", "repository": source.repository, "path": relative, "message": str(exc)})
                continue
            digest = hashlib.sha256(content).hexdigest()
            source_hashes[f"{source.repository}:{relative}"] = digest
            file_id = code_file_node_id(source.repository, relative)
            file_node = {
                "id": file_id,
                "title": relative,
                "type": "code_file",
                "kind": "file",
                "language": language,
                "repository": source.repository,
                "path": relative,
                "content_hash": digest,
            }
            nodes.append(file_node)
            file_nodes.append(file_node)
            edges.append(code_edge(repository_id, file_id, "HAS_FILE", resolution="configured_source", confidence="high"))
            tree = parsers[language].parse(content)
            if tree is None:
                warnings.append({"code": "code_parse_failed", "repository": source.repository, "path": relative, "message": "Parser returned no syntax tree."})
                continue
            if tree.root_node.has_error:
                warnings.append({"code": "code_parse_error", "repository": source.repository, "path": relative, "message": "Syntax tree contains parse errors."})
            file_symbols, file_calls, file_types = extract_file_symbols(
                source.repository,
                file_id,
                relative,
                language,
                content,
                tree.root_node,
            )
            symbols.extend(file_symbols)
            calls.extend(file_calls)
            type_references.extend(file_types)
    nodes.extend(symbol.as_node() for symbol in symbols)
    for symbol in symbols:
        edges.append(code_edge(symbol.file_id, symbol.id, "DEFINES", resolution="syntax_tree", confidence="high", line=symbol.start_line))
        if symbol.parent_id:
            edges.append(code_edge(symbol.parent_id, symbol.id, "DEFINES", resolution="syntax_tree", confidence="high", line=symbol.start_line))
    resolved_calls, unresolved_calls = resolve_calls(symbols, calls)
    edges.extend(resolved_calls)
    resolved_types, unresolved_types = resolve_type_references(symbols, type_references)
    edges.extend(resolved_types)
    if documents:
        edges.extend(document_code_reference_edges(documents, file_nodes, symbols))
    stats = {
        "repositories": len(sources),
        "files": len(file_nodes),
        "symbols": len(symbols),
        "calls": len(resolved_calls),
        "unresolved_calls": unresolved_calls,
        "type_relationships": len(resolved_types),
        "unresolved_type_relationships": unresolved_types,
        "content_references": sum(1 for edge in edges if edge["predicate"] == "REFERENCES_CODE"),
    }
    return {"nodes": nodes, "edges": edges, "source_hashes": source_hashes, "warnings": warnings, "stats": stats}


def empty_stats() -> dict[str, int]:
    """Return zero-valued code graph counters."""

    return {
        "repositories": 0,
        "files": 0,
        "symbols": 0,
        "calls": 0,
        "unresolved_calls": 0,
        "type_relationships": 0,
        "unresolved_type_relationships": 0,
        "content_references": 0,
    }


def load_parsers(languages: set[str]) -> dict[str, Any]:
    """Load optional Tree-sitter parsers for configured languages."""

    try:
        from tree_sitter import Language, Parser
    except ImportError as exc:
        raise CodeGraphUnavailableError(CODE_GRAPH_INSTALL_MESSAGE) from exc
    parsers: dict[str, Any] = {}
    for language in sorted(languages):
        try:
            module = importlib.import_module(LANGUAGE_MODULES[language])
        except ImportError as exc:
            raise CodeGraphUnavailableError(CODE_GRAPH_INSTALL_MESSAGE) from exc
        parsers[language] = Parser(Language(module.language()))
    return parsers


def extract_file_symbols(
    repository: str,
    file_id: str,
    path: str,
    language: str,
    content: bytes,
    root_node: Any,
) -> tuple[list[Symbol], list[CallReference], list[TypeReference]]:
    """Walk one syntax tree and collect definitions and references."""

    symbols: list[Symbol] = []
    calls: list[CallReference] = []
    type_references: list[TypeReference] = []
    identity_counts: dict[tuple[str, str, str], int] = {}
    Context = tuple[tuple[str, ...], tuple[str, ...], str | None, Symbol | None]
    contexts: list[Context] = []
    cursor = root_node.walk()
    while True:
        node = cursor.node
        scope_names, scope_kinds, parent_id, current_callable = contexts[-1] if contexts else ((), (), None, None)
        active_scope_names = scope_names
        active_scope_kinds = scope_kinds
        active_parent_id = parent_id
        active_callable = current_callable
        if node.is_named:
            definition = definition_for_node(language, node, content, scope_kinds[-1] if scope_kinds else "")
            if definition:
                name, kind, parameters = definition
                qualified_name = ".".join((*scope_names, name))
                signature = f"{name}{parameters}" if parameters else name
                identity = (kind, qualified_name, signature)
                identity_counts[identity] = identity_counts.get(identity, 0) + 1
                symbol = Symbol(
                    id=code_symbol_node_id(
                        repository,
                        path,
                        kind,
                        qualified_name,
                        signature,
                        ordinal=identity_counts[identity],
                    ),
                    repository=repository,
                    file_id=file_id,
                    path=path,
                    language=language,
                    name=name,
                    qualified_name=qualified_name,
                    kind=kind,
                    signature=signature,
                    start_line=node.start_point.row + 1,
                    end_line=node.end_point.row + 1,
                    parent_id=parent_id,
                    parent_qualified_name=".".join(scope_names),
                )
                symbols.append(symbol)
                active_scope_names = (*scope_names, name)
                active_scope_kinds = (*scope_kinds, kind)
                active_parent_id = symbol.id
                if kind in CALLABLE_KINDS:
                    active_callable = symbol
                if kind in TYPE_KINDS:
                    for predicate, target_name in inheritance_references(language, node, content):
                        type_references.append(
                            TypeReference(
                                source_id=symbol.id,
                                repository=repository,
                                language=language,
                                target_name=target_name,
                                predicate=predicate,
                                path=path,
                                line=node.start_point.row + 1,
                            )
                        )
            call = call_for_node(language, node, content)
            if call and active_callable:
                calls.append(
                    CallReference(
                        caller_id=active_callable.id,
                        repository=repository,
                        path=path,
                        language=language,
                        callee=call,
                        line=node.start_point.row + 1,
                    )
                )
        contexts.append((active_scope_names, active_scope_kinds, active_parent_id, active_callable))
        if cursor.goto_first_child():
            continue
        while True:
            contexts.pop()
            if cursor.goto_next_sibling():
                break
            if not cursor.goto_parent():
                return symbols, calls, type_references


def definition_for_node(language: str, node: Any, content: bytes, scope_kind: str) -> tuple[str, str, str] | None:
    """Return name, kind, and parameter text for one definition node."""

    kind = ""
    name_node = None
    parameters_node = None
    if language == "python":
        if node.type == "class_definition":
            kind = "class"
        elif node.type == "function_definition":
            kind = "method" if scope_kind in TYPE_KINDS else "function"
            parameters_node = node.child_by_field_name("parameters")
        else:
            return None
        name_node = node.child_by_field_name("name")
    elif language == "java":
        kind_by_type = {
            "annotation_type_declaration": "interface",
            "class_declaration": "class",
            "enum_declaration": "enum",
            "interface_declaration": "interface",
            "record_declaration": "record",
            "method_declaration": "method",
            "constructor_declaration": "constructor",
        }
        kind = kind_by_type.get(node.type, "")
        if not kind:
            return None
        name_node = node.child_by_field_name("name")
        parameters_node = node.child_by_field_name("parameters")
    elif language == "javascript":
        if node.type == "class_declaration":
            kind = "class"
            name_node = node.child_by_field_name("name")
        elif node.type in {"function_declaration", "generator_function_declaration"}:
            kind = "function"
            name_node = node.child_by_field_name("name")
            parameters_node = node.child_by_field_name("parameters")
        elif node.type == "method_definition":
            kind = "method"
            name_node = node.child_by_field_name("name")
            parameters_node = node.child_by_field_name("parameters")
        elif node.type == "variable_declarator":
            value = node.child_by_field_name("value")
            if value is None or value.type not in {"arrow_function", "function_expression", "generator_function"}:
                return None
            kind = "method" if scope_kind in TYPE_KINDS else "function"
            name_node = node.child_by_field_name("name")
            parameters_node = value.child_by_field_name("parameters")
        else:
            return None
    elif language == "cpp":
        if node.type in {"class_specifier", "struct_specifier", "enum_specifier"}:
            kind = {"class_specifier": "class", "struct_specifier": "struct", "enum_specifier": "enum"}[node.type]
            name_node = node.child_by_field_name("name")
        elif node.type == "namespace_definition":
            kind = "namespace"
            name_node = node.child_by_field_name("name")
        elif node.type == "function_definition":
            kind = "method" if scope_kind in {"class", "struct"} else "function"
            declarator = node.child_by_field_name("declarator")
            name_node = cpp_declarator_name(declarator)
            parameters_node = first_descendant(declarator, {"parameter_list"})
        else:
            return None
    if name_node is None:
        return None
    name = node_text(name_node, content).strip()
    if not name:
        return None
    parameters = re.sub(r"\s+", " ", node_text(parameters_node, content)).strip() if parameters_node is not None else ""
    return name, kind, parameters


def cpp_declarator_name(node: Any) -> Any | None:
    """Find the declared C++ function name inside nested declarators."""

    if node is None:
        return None
    if node.type in {"destructor_name", "field_identifier", "identifier", "operator_name", "type_identifier"}:
        return node
    direct = node.child_by_field_name("declarator")
    if direct is not None:
        found = cpp_declarator_name(direct)
        if found is not None:
            return found
    for child in node.named_children:
        found = cpp_declarator_name(child)
        if found is not None:
            return found
    return None


def first_descendant(node: Any, types: set[str]) -> Any | None:
    """Return the first descendant with a requested node type."""

    if node is None:
        return None
    if node.type in types:
        return node
    for child in node.named_children:
        found = first_descendant(child, types)
        if found is not None:
            return found
    return None


def inheritance_references(language: str, node: Any, content: bytes) -> list[tuple[str, str]]:
    """Extract declared base classes and implemented interfaces."""

    references: list[tuple[str, str]] = []
    if language == "python":
        bases = node.child_by_field_name("superclasses")
        if bases is not None:
            references.extend(("EXTENDS", node_text(child, content)) for child in bases.named_children)
    elif language == "java":
        superclass = node.child_by_field_name("superclass")
        if superclass is not None:
            names = outermost_type_names(superclass, content)
            references.extend(("EXTENDS", name) for name in names[:1])
        interfaces = node.child_by_field_name("interfaces")
        if interfaces is not None:
            references.extend(("IMPLEMENTS", name) for name in outermost_type_names(interfaces, content))
    elif language == "javascript":
        heritage = next((child for child in node.named_children if child.type == "class_heritage"), None)
        if heritage is not None:
            names = [node_text(child, content) for child in heritage.named_children]
            references.extend(("EXTENDS", name) for name in names[:1])
    elif language == "cpp":
        bases = next((child for child in node.named_children if child.type == "base_class_clause"), None)
        if bases is not None:
            references.extend(("EXTENDS", name) for name in outermost_type_names(bases, content))
    return [(predicate, clean_type_name(name)) for predicate, name in references if clean_type_name(name)]


def outermost_type_names(node: Any, content: bytes) -> list[str]:
    """Return non-overlapping type names beneath a grammar wrapper node."""

    accepted = {
        "generic_type",
        "identifier",
        "qualified_identifier",
        "scoped_identifier",
        "scoped_type_identifier",
        "type_identifier",
    }
    names: list[str] = []

    def walk(current: Any) -> None:
        """Collect the outermost accepted type name below one node.

        Args:
            current: Current tree-sitter node.
        """

        if current.type in accepted:
            names.append(node_text(current, content))
            return
        for child in current.named_children:
            walk(child)

    walk(node)
    return names


def clean_type_name(value: str) -> str:
    """Normalize a referenced type into a resolvable qualified name."""

    text = re.sub(r"<.*>", "", value.strip())
    text = re.sub(r"\b(public|private|protected|virtual)\b", "", text)
    return re.sub(r"\s+", "", text).replace("::", ".")


def call_for_node(language: str, node: Any, content: bytes) -> str | None:
    """Return the called name for one syntax node."""

    function_node = None
    if language == "python" and node.type == "call":
        function_node = node.child_by_field_name("function")
    elif language == "java" and node.type == "method_invocation":
        name = node.child_by_field_name("name")
        obj = node.child_by_field_name("object")
        if name is not None:
            return ".".join(part for part in [node_text(obj, content) if obj is not None else "", node_text(name, content)] if part)
    elif language == "java" and node.type == "object_creation_expression":
        function_node = node.child_by_field_name("type")
    elif language in {"cpp", "javascript"} and node.type == "call_expression":
        function_node = node.child_by_field_name("function")
    if function_node is None:
        return None
    value = re.sub(r"\s+", "", node_text(function_node, content))
    return value or None


def resolve_calls(symbols: list[Symbol], calls: list[CallReference]) -> tuple[list[dict[str, Any]], int]:
    """Resolve only conservative syntactic calls to indexed symbols."""

    symbol_by_id = {symbol.id: symbol for symbol in symbols}
    candidates = [symbol for symbol in symbols if symbol.kind in CALLABLE_KINDS]
    by_name = group_symbols(candidates, lambda item: (item.repository, item.language, item.name))
    by_qualified = group_symbols(
        candidates,
        lambda item: (item.repository, item.language, normalize_qualified_name(item.qualified_name)),
    )
    resolved: dict[tuple[str, str], dict[str, Any]] = {}
    unresolved = 0
    for call in calls:
        caller = symbol_by_id.get(call.caller_id)
        if caller is None:
            unresolved += 1
            continue
        target, resolution, confidence = resolve_symbol_reference(call.callee, caller, by_name, by_qualified)
        if target is None:
            unresolved += 1
            continue
        key = (call.caller_id, target.id)
        if key in resolved:
            resolved[key]["call_count"] += 1
            continue
        resolved[key] = code_edge(
            call.caller_id,
            target.id,
            "CALLS",
            resolution=resolution,
            confidence=confidence,
            evidence=f"{call.path}:{call.line}",
            line=call.line,
            call_count=1,
        )
    return list(resolved.values()), unresolved


def resolve_symbol_reference(
    raw_name: str,
    caller: Symbol,
    by_name: dict[tuple[str, str, str], list[Symbol]],
    by_qualified: dict[tuple[str, str, str], list[Symbol]],
) -> tuple[Symbol | None, str, str]:
    """Resolve a call by exact scope, exact qualification, or unique local name."""

    normalized = normalize_qualified_name(raw_name)
    simple_match = IDENTIFIER_RE.search(normalized)
    if not simple_match:
        return None, "unresolved", "unknown"
    simple = simple_match.group(0)
    scope = caller.parent_qualified_name
    if scope:
        scoped = by_qualified.get(
            (caller.repository, caller.language, normalize_qualified_name(f"{scope}.{simple}")),
            [],
        )
        if len(scoped) == 1:
            return scoped[0], "same_scope", "high"
    if "." in normalized:
        exact = by_qualified.get((caller.repository, caller.language, normalized), [])
        if len(exact) == 1:
            return exact[0], "qualified_name", "high"
    same_file = [
        symbol
        for symbol in by_name.get((caller.repository, caller.language, simple), [])
        if symbol.path == caller.path
    ]
    if len(same_file) == 1:
        return same_file[0], "same_file", "high"
    unique = by_name.get((caller.repository, caller.language, simple), [])
    if len(unique) == 1:
        return unique[0], "unique_repository_name", "medium"
    return None, "unresolved", "unknown"


def resolve_type_references(symbols: list[Symbol], references: list[TypeReference]) -> tuple[list[dict[str, Any]], int]:
    """Resolve explicit inheritance declarations to indexed types."""

    types = [symbol for symbol in symbols if symbol.kind in TYPE_KINDS]
    by_name = group_symbols(types, lambda item: (item.repository, item.language, item.name))
    by_qualified = group_symbols(
        types,
        lambda item: (item.repository, item.language, normalize_qualified_name(item.qualified_name)),
    )
    edges: list[dict[str, Any]] = []
    unresolved = 0
    for reference in references:
        normalized = normalize_qualified_name(reference.target_name)
        simple_match = IDENTIFIER_RE.search(normalized)
        if not simple_match:
            unresolved += 1
            continue
        candidates = by_qualified.get((reference.repository, reference.language, normalized), [])
        resolution = "qualified_name"
        if len(candidates) != 1:
            candidates = by_name.get((reference.repository, reference.language, simple_match.group(0)), [])
            resolution = "unique_repository_name"
        if len(candidates) != 1:
            unresolved += 1
            continue
        edges.append(
            code_edge(
                reference.source_id,
                candidates[0].id,
                reference.predicate,
                resolution=resolution,
                confidence="high" if resolution == "qualified_name" else "medium",
                evidence=f"{reference.path}:{reference.line}",
                line=reference.line,
            )
        )
    return edges, unresolved


def group_symbols(symbols: list[Symbol], key: Any) -> dict[Any, list[Symbol]]:
    """Group symbols by a caller-provided stable key."""

    grouped: dict[Any, list[Symbol]] = {}
    for symbol in symbols:
        grouped.setdefault(key(symbol), []).append(symbol)
    return grouped


def document_code_reference_edges(
    documents: list[dict[str, str]],
    file_nodes: list[dict[str, Any]],
    symbols: list[Symbol],
) -> list[dict[str, Any]]:
    """Link exact code paths and unambiguous backticked symbols from memory content."""

    file_keys: dict[str, list[dict[str, Any]]] = {}
    for node in file_nodes:
        path = str(node["path"])
        repository = str(node["repository"])
        for key in {path, f"{repository}/{path}"}:
            file_keys.setdefault(normalize_reference_token(key), []).append(node)
    qualified_keys = group_symbols(symbols, lambda item: normalize_reference_token(item.qualified_name))
    simple_keys = group_symbols(symbols, lambda item: normalize_reference_token(item.name))
    edges: dict[tuple[str, str], dict[str, Any]] = {}
    for document in documents:
        source = str(document.get("path") or "")
        body = str(document.get("body") or "")
        if not source or not body:
            continue
        for match in BACKTICK_RE.finditer(body):
            raw = match.group(1).strip()
            token = normalize_reference_token(raw)
            candidates: list[Any] = file_keys.get(token, [])
            resolution = "exact_code_path"
            confidence = "high"
            if not candidates:
                candidates = qualified_keys.get(token, [])
                resolution = "exact_qualified_symbol"
            if not candidates and IDENTIFIER_RE.fullmatch(token) and looks_like_code_symbol(token):
                candidates = simple_keys.get(token, [])
                resolution = "unique_symbol_name"
                confidence = "medium"
            if len(candidates) != 1:
                continue
            target = candidates[0].id if isinstance(candidates[0], Symbol) else str(candidates[0]["id"])
            key = (source, target)
            if key not in edges:
                edges[key] = code_edge(
                    source,
                    target,
                    "REFERENCES_CODE",
                    resolution=resolution,
                    confidence=confidence,
                    evidence=raw,
                )
    return list(edges.values())


def normalize_reference_token(value: str) -> str:
    """Normalize a backticked path or symbol reference."""

    token = value.strip().replace("\\", "/")
    token = re.sub(r"\([^()]*\)$", "", token)
    return token.strip(" .,:;()[]{}")


def looks_like_code_symbol(value: str) -> bool:
    """Reject ordinary lowercase words when linking unqualified symbols."""

    return len(value) >= 4 and bool(re.search(r"[A-Z_]", value))


def normalize_qualified_name(value: str) -> str:
    """Normalize language-specific member separators."""

    text = re.sub(r"<[^<>]*>", "", str(value))
    text = re.sub(r"\s+", "", text)
    text = text.replace("::", ".").replace("->", ".")
    text = re.sub(r"^(self|this)\.", "", text)
    return text.strip(".")


def code_edge(
    source: str,
    target: str,
    predicate: str,
    *,
    resolution: str,
    confidence: str,
    evidence: str = "",
    line: int | None = None,
    call_count: int | None = None,
) -> dict[str, Any]:
    """Build one generated code relationship edge."""

    edge: dict[str, Any] = {
        "source": source,
        "target": target,
        "type": predicate.lower(),
        "predicate": predicate,
        "label": predicate,
        "source_field": "syntax_tree" if predicate != "REFERENCES_CODE" else "body",
        "resolution": resolution,
        "confidence": confidence,
    }
    if evidence:
        edge["evidence"] = evidence
    if line is not None:
        edge["line"] = line
    if call_count is not None:
        edge["call_count"] = call_count
    return edge


def repository_node_id(repository: str) -> str:
    """Return the stable repository node id."""

    return f"code:repository:{repository}"


def code_file_node_id(repository: str, path: str) -> str:
    """Return the stable repository-relative file node id."""

    return f"code:file:{repository}:{path}"


def code_symbol_node_id(
    repository: str,
    path: str,
    kind: str,
    qualified_name: str,
    signature: str,
    *,
    ordinal: int = 1,
) -> str:
    """Return a stable symbol id that distinguishes overloads."""

    digest = hashlib.sha256(f"{kind}|{qualified_name}|{signature}|{ordinal}".encode("utf-8")).hexdigest()[:12]
    return f"code:symbol:{repository}:{path}#{qualified_name}@{digest}"


def node_text(node: Any, content: bytes) -> str:
    """Decode one syntax node from its byte range."""

    if node is None:
        return ""
    return content[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
