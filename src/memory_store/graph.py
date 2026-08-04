"""Derived graph indexes, queries, and optional graph database exports."""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
import sqlite3
import tempfile
from collections import deque
from pathlib import Path
from typing import Any

from .code_graph import CodeGraphUnavailableError, build_code_graph, code_source_hashes, configured_code_sources
from .config import load_config, save_config, to_posix_path
from .indexer import check_index, indexable_file_hashes, rebuild_index, source_snapshot_errors
from .locking import vault_operation_lock
from .observability import EventSink, OperationReporter
from .relationships import PREDICATE_RE, normalize_predicate, relationship_details, relationship_records


KUZU_INSTALL_MESSAGE = "Kuzu is not installed. Install graph DB extras with `uv tool install .[graph-db] --force`."
GRAPH_SCHEMA_VERSION = 5
KUZU_NODE_STRING_FIELDS = (
    "doc_id",
    "path",
    "scope",
    "kind",
    "language",
    "repository",
    "qualified_name",
    "signature",
    "content_hash",
    "layer",
)
KUZU_NODE_INT_FIELDS = ("start_line", "end_line")
KUZU_EDGE_STRING_FIELDS = (
    "edge_id",
    "relationship_id",
    "source_field",
    "confidence",
    "resolution",
    "evidence",
    "statement",
    "valid_from",
    "valid_to",
    "recorded_at",
    "status",
    "supersedes",
    "layer",
)
KUZU_EDGE_INT_FIELDS = ("line", "call_count")
GRAPH_LAYER_CHOICES = {"memory", "code", "all"}
GRAPH_PROJECTION_CHOICES = {"knowledge", "provenance", "audit", "code", "all"}
AUDIT_NODE_TYPES = {"audit", "log", "patch", "proposal", "rationale"}


class KuzuUnavailableError(RuntimeError):
    """Raised when a Kuzu-backed graph is configured without Kuzu installed."""


def configured_graph_backend(config: dict[str, Any]) -> str:
    """Return the configured graph backend, defaulting to JSON.

    Args:
        config: Loaded vault configuration.

    Returns:
        The normalized graph backend name.

    Raises:
        ValueError: If the configured backend is unsupported.
    """

    retrieval = config.get("retrieval", {})
    graph_config = retrieval.get("graph", {}) if isinstance(retrieval, dict) else {}
    backend = str(graph_config.get("backend") or "json").lower() if isinstance(graph_config, dict) else "json"
    if backend not in {"json", "kuzu"}:
        raise ValueError(f"Unsupported graph backend: {backend}. Expected json or kuzu.")
    return backend


def configured_graph_layer(config: dict[str, Any]) -> str:
    """Return the default graph query layer from ``memory.yaml``.

    Args:
        config: Loaded vault configuration.

    Returns:
        One of ``memory``, ``code``, or ``all``.

    Raises:
        ValueError: If the configured layer is unsupported.
    """

    retrieval = config.get("retrieval", {})
    graph_config = retrieval.get("graph", {}) if isinstance(retrieval, dict) else {}
    layer = str(graph_config.get("default_layer") or "memory").lower() if isinstance(graph_config, dict) else "memory"
    if layer not in GRAPH_LAYER_CHOICES:
        choices = ", ".join(sorted(GRAPH_LAYER_CHOICES))
        raise ValueError(f"Unsupported graph default_layer: {layer}. Expected {choices}.")
    return layer


def require_kuzu() -> Any:
    """Import and return the optional Kuzu module.

    Returns:
        The imported ``kuzu`` module.

    Raises:
        KuzuUnavailableError: If the optional dependency is unavailable.
    """

    try:
        import kuzu
    except ImportError as exc:
        raise KuzuUnavailableError(KUZU_INSTALL_MESSAGE) from exc
    return kuzu


def kuzu_database_path(root: Path) -> Path:
    """Return the generated Kuzu database path for a vault.

    Args:
        root: Resolved vault root.

    Returns:
        Path under ``.generated/graph`` used by the Kuzu backend.
    """

    return root / ".generated" / "graph" / "kuzu"


@vault_operation_lock("write", "graph.enable")
def enable_graph(vault_path: str | Path, backend: str = "json") -> dict[str, Any]:
    """Enable graph indexing in ``memory.yaml``.

    Args:
        vault_path: Path to the memory vault.
        backend: Graph backend name.

    Returns:
        Status dictionary describing the configuration change.
    """

    backend = backend.strip().lower()
    if backend not in {"json", "kuzu"}:
        raise ValueError(f"Unsupported graph backend: {backend}. Expected json or kuzu.")
    if backend == "kuzu":
        require_kuzu()
    root = Path(vault_path).resolve()
    config = load_config(root)
    retrieval = config.setdefault("retrieval", {})
    retrieval["enable_graph"] = True
    graph_config = retrieval.setdefault("graph", {})
    if not isinstance(graph_config, dict):
        graph_config = {}
        retrieval["graph"] = graph_config
    graph_config["backend"] = backend
    save_config(root, config)
    return {"status": "ok", "enabled": True, "backend": backend}


@vault_operation_lock("catalog", "graph.rebuild")
@vault_operation_lock("graph", "graph.rebuild")
def rebuild_graph(
    vault_path: str | Path,
    *,
    progress: EventSink | None = None,
    explain: bool = False,
    operation_id: str | None = None,
) -> dict[str, Any]:
    """Rebuild JSON graph artifacts from indexed documents and frontmatter.

    Args:
        vault_path: Path to a memory vault.
        progress: Optional metadata-only progress callback.
        explain: Whether to include the operation timeline in the result.
        operation_id: Optional correlation identifier.

    Returns:
        Status dictionary with node and edge counts.
    """

    reporter = OperationReporter("graph.rebuild", sink=progress, operation_id=operation_id)
    reporter.emit("prepare", "Preparing the graph rebuild.", status="started", current=0, total=5)
    root = Path(vault_path).resolve()
    config = load_config(root)
    catalog = root / ".generated" / "indexes" / "catalog.sqlite"
    if check_index(root).get("status") != "pass":
        reporter.emit("catalog", "Refreshing the source catalog.", current=1, total=5)
        rebuild_index(root)
    backend = configured_graph_backend(config)
    reporter.emit("extract", "Extracting graph nodes and relationships.", current=2, total=5)
    conn = sqlite3.connect(catalog)
    conn.row_factory = sqlite3.Row
    try:
        nodes = document_nodes(conn)
        edges = document_edges(conn)
        documents = [
            {"path": str(row["path"]), "type": str(row["type"]), "body": str(row["body_text"] or "")}
            for row in conn.execute("SELECT path, type, body_text FROM documents ORDER BY path")
        ]
    finally:
        conn.close()
    code_sources = configured_code_sources(root, config)
    code_graph = build_code_graph(code_sources, documents)
    for node in code_graph["nodes"]:
        node["layer"] = "code"
    nodes.extend(code_graph["nodes"])
    edges.extend(code_graph["edges"])
    edges = annotate_edge_layers(nodes, unique_edges(edges))
    graph = {
        "schema_version": GRAPH_SCHEMA_VERSION,
        "model": "typed-property-graph",
        "layers": ["memory"] + (["code"] if code_sources else []),
        "nodes": nodes,
        "edges": edges,
    }
    reporter.emit("extract", "Extracted graph nodes and relationships.", current=3, total=5)
    index_dir = root / ".generated" / "indexes"
    index_dir.mkdir(parents=True, exist_ok=True)
    graph_path = index_dir / "graph.json"
    nodes_path = index_dir / "graph-nodes.jsonl"
    edges_path = index_dir / "graph-edges.jsonl"
    manifest_path = index_dir / "graph-manifest.json"
    graph_path.write_text(json.dumps(graph, indent=2, sort_keys=True), encoding="utf-8")
    nodes_path.write_text("\n".join(json.dumps(item, sort_keys=True) for item in graph["nodes"]) + "\n", encoding="utf-8")
    edges_path.write_text("\n".join(json.dumps(item, sort_keys=True) for item in graph["edges"]) + "\n", encoding="utf-8")
    manifest_path.write_text(
        json.dumps(
            {
                "source_hashes": indexable_file_hashes(root, config),
                "code_source_hashes": code_graph["source_hashes"],
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    result = {
        "status": "ok",
        "backend": backend,
        "nodes": len(graph["nodes"]),
        "edges": len(graph["edges"]),
        "path": to_posix_path(graph_path),
        "nodes_path": to_posix_path(nodes_path),
        "edges_path": to_posix_path(edges_path),
        "manifest_path": to_posix_path(manifest_path),
        "code": code_graph["stats"],
        "warnings": code_graph["warnings"],
    }
    if backend == "kuzu":
        reporter.emit("backend", "Loading graph data into the configured backend.", current=4, total=5)
        kuzu_result = export_kuzu(root, graph, kuzu_database_path(root))
        result["kuzu_path"] = kuzu_result["path"]
    reporter.emit("complete", "Graph rebuild completed.", status="completed", current=5, total=5)
    if explain:
        result["operation"] = reporter.explanation()
    return result


@vault_operation_lock("graph", "graph.check")
def check_graph(vault_path: str | Path) -> dict[str, Any]:
    """Check whether graph artifacts exist and are parseable.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Pass/fail graph check result.
    """

    root = Path(vault_path).resolve()
    backend = configured_graph_backend(load_config(root))
    path = root / ".generated" / "indexes" / "graph.json"
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, Any]] = []
    graph: dict[str, Any] | None = None
    if not path.exists():
        errors.append({"code": "missing_graph", "path": to_posix_path(path), "message": "Graph index is missing."})
    else:
        try:
            graph = read_graph_json(path)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            errors.append({"code": "invalid_graph", "path": to_posix_path(path), "message": str(exc)})

    if graph is not None:
        errors.extend(graph_source_errors(root))
        node_ids = {node["id"] for node in graph.get("nodes", [])}
        for edge in graph.get("edges", []):
            if edge.get("source") not in node_ids:
                errors.append({"code": "missing_source_node", "path": edge.get("source", ""), "message": "Graph edge source node is missing."})
            resolution_status = edge.get("resolution_status")
            if resolution_status == "ambiguous":
                candidates = [str(item) for item in edge.get("resolution_candidates", [])]
                warnings.append(
                    {
                        "code": "ambiguous_link_target",
                        "path": str(edge.get("source", "")),
                        "target": str(edge.get("original_target", "")),
                        "candidates": candidates,
                        "message": f"Link target matches multiple indexed pages: {', '.join(candidates)}.",
                    }
                )
            elif resolution_status == "unresolved":
                warnings.append(
                    {
                        "code": "unresolved_link_target",
                        "path": str(edge.get("source", "")),
                        "target": str(edge.get("original_target", "")),
                        "message": "Link target does not match an indexed page.",
                    }
                )
            elif edge.get("target") not in node_ids and not str(edge.get("target", "")).startswith(("external:", "owner:", "alias:")):
                finding = {"code": "missing_target_node", "path": edge.get("target", ""), "message": "Graph edge target node is missing."}
                if edge.get("type") in {"cites", "supersedes", "superseded_by"}:
                    errors.append(finding)
                else:
                    warnings.append(finding)

    if backend == "kuzu":
        kuzu_path = kuzu_database_path(root)
        try:
            require_kuzu()
        except KuzuUnavailableError as exc:
            errors.append({"code": "kuzu_unavailable", "path": to_posix_path(kuzu_path), "message": str(exc)})
        else:
            if not kuzu_path.exists():
                errors.append({"code": "missing_kuzu", "path": to_posix_path(kuzu_path), "message": "Kuzu graph database is missing. Run `mem graph rebuild --vault <vault>`."})
            else:
                try:
                    kuzu_graph = load_kuzu_graph(root)
                except Exception as exc:  # noqa: BLE001 - backend checks must report extension errors
                    errors.append({"code": "invalid_kuzu", "path": to_posix_path(kuzu_path), "message": str(exc)})
                else:
                    if graph is not None and kuzu_graph != kuzu_graph_projection(graph):
                        errors.append(
                            {
                                "code": "stale_kuzu",
                                "path": to_posix_path(kuzu_path),
                                "message": "Kuzu graph data does not match the generated JSON graph. Run `mem graph rebuild --vault <vault>`.",
                            }
                        )

    return {
        "status": "fail" if errors else "pass",
        "errors": errors,
        "warnings": warnings,
        "nodes": len(graph.get("nodes", [])) if graph is not None else 0,
        "edges": len(graph.get("edges", [])) if graph is not None else 0,
    }


def graph_source_errors(root: Path) -> list[dict[str, str]]:
    """Return graph manifest and source coverage errors.

    Args:
        root: Resolved vault root.

    Returns:
        Graph source freshness errors.
    """

    manifest_path = root / ".generated" / "indexes" / "graph-manifest.json"
    if not manifest_path.exists():
        return [
            {
                "code": "missing_graph_manifest",
                "path": to_posix_path(manifest_path),
                "message": "Graph manifest is missing.",
            }
        ]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return [
            {
                "code": "invalid_graph_manifest",
                "path": to_posix_path(manifest_path),
                "message": str(exc),
            }
        ]
    stored_hashes = manifest.get("source_hashes")
    if not isinstance(stored_hashes, dict):
        return [
            {
                "code": "missing_source_snapshot",
                "path": to_posix_path(manifest_path),
                "message": "Graph manifest does not record source coverage.",
            }
        ]
    config = load_config(root)
    current_hashes = indexable_file_hashes(root, config)
    errors = source_snapshot_errors(current_hashes, stored_hashes, "graph index")
    stored_code_hashes = manifest.get("code_source_hashes", {})
    if not isinstance(stored_code_hashes, dict):
        errors.append(
            {
                "code": "missing_code_source_snapshot",
                "path": to_posix_path(manifest_path),
                "message": "Graph manifest does not record code source coverage.",
            }
        )
        return errors
    try:
        current_code_hashes = code_source_hashes(configured_code_sources(root, config))
    except (CodeGraphUnavailableError, OSError, ValueError) as exc:
        errors.append(
            {
                "code": "code_source_unavailable",
                "path": to_posix_path(manifest_path),
                "message": str(exc),
            }
        )
        return errors
    errors.extend(source_snapshot_errors(current_code_hashes, stored_code_hashes, "code graph index"))
    return errors


def resolve_graph_layer(vault_path: str | Path, layer: str | None) -> str:
    """Resolve an explicit graph layer or the vault's configured default.

    Args:
        vault_path: Path to a memory vault.
        layer: Optional caller-supplied layer name.

    Returns:
        Validated graph layer name.

    Raises:
        ValueError: If the selected layer is unsupported.
    """

    selected = str(layer).lower() if layer is not None else configured_graph_layer(load_config(vault_path))
    if selected not in GRAPH_LAYER_CHOICES:
        choices = ", ".join(sorted(GRAPH_LAYER_CHOICES))
        raise ValueError(f"Unsupported graph layer: {selected}. Expected {choices}.")
    return selected


def graph_for_layer(graph: dict[str, Any], layer: str) -> dict[str, Any]:
    """Return the node and edge subgraph for one query layer.

    Args:
        graph: Complete generated graph.
        layer: Memory, code, or all layer selector.

    Returns:
        Graph dictionary limited to the requested layer.
    """

    if layer == "all":
        return graph
    nodes = [node for node in graph.get("nodes", []) if node_layer(node) == layer]
    node_ids = {str(node["id"]) for node in nodes}
    edges = [
        edge
        for edge in graph.get("edges", [])
        if edge.get("source") in node_ids and edge.get("target") in node_ids
    ]
    return {**graph, "nodes": nodes, "edges": edges}


def graph_for_projection(
    graph: dict[str, Any],
    projection: str = "all",
    *,
    active_only: bool = False,
) -> dict[str, Any]:
    """Return a role-based graph projection.

    ``knowledge`` contains durable memory and generated identity nodes.
    ``provenance`` adds source evidence. ``audit`` contains audit nodes and
    their knowledge context.
    ``code`` contains only code nodes. ``all`` preserves all nodes.

    Args:
        graph: Complete or layer-filtered generated graph.
        projection: Knowledge, provenance, audit, code, or all selector.
        active_only: Whether to omit non-active relationship assertions.

    Returns:
        Graph dictionary limited to the requested projection and edge status.

    Raises:
        ValueError: If the selected projection is unsupported.
    """

    selected = validate_graph_projection(projection)
    if selected == "all":
        nodes = list(graph.get("nodes", []))
    elif selected == "audit":
        roles = {str(node["id"]): graph_node_role(node) for node in graph.get("nodes", [])}
        audit_ids = {node_id for node_id, role in roles.items() if role == "audit"}
        context_ids: set[str] = set()
        for edge in graph.get("edges", []):
            if active_only and not edge_is_active(edge):
                continue
            source = str(edge.get("source") or "")
            target = str(edge.get("target") or "")
            if source in audit_ids and roles.get(target) == "knowledge":
                context_ids.add(target)
            elif target in audit_ids and roles.get(source) == "knowledge":
                context_ids.add(source)
        nodes = [node for node in graph.get("nodes", []) if str(node["id"]) in audit_ids | context_ids]
    else:
        allowed_roles = {
            "knowledge": {"knowledge"},
            "provenance": {"knowledge", "evidence"},
            "code": {"code"},
        }[selected]
        nodes = [node for node in graph.get("nodes", []) if graph_node_role(node) in allowed_roles]
    node_ids = {str(node["id"]) for node in nodes}
    edges = [
        edge
        for edge in graph.get("edges", [])
        if edge.get("source") in node_ids
        and edge.get("target") in node_ids
        and (not active_only or edge_is_active(edge))
    ]
    if selected == "all" and not active_only:
        return graph
    return {**graph, "nodes": nodes, "edges": edges}


def project_graph(
    graph: dict[str, Any],
    *,
    layer: str = "all",
    projection: str = "all",
    active_only: bool = False,
) -> dict[str, Any]:
    """Return a graph subview selected by layer, role, and edge status.

    This function operates on an already loaded graph. It reduces returned
    data and rendering work, but it does not reduce the initial graph load.

    Args:
        graph: Complete generated graph.
        layer: Memory, code, or all layer selector.
        projection: Knowledge, provenance, audit, code, or all selector.
        active_only: Whether to omit non-active relationship assertions.

    Returns:
        Filtered graph dictionary.

    Raises:
        ValueError: If a selector is unsupported.
    """

    selected_layer = validate_graph_layer(layer)
    selected_projection = validate_graph_projection(projection)
    layered = graph_for_layer(graph, selected_layer)
    return graph_for_projection(layered, selected_projection, active_only=active_only)


def validate_graph_layer(layer: str) -> str:
    """Return a validated graph layer name."""

    selected = str(layer).lower()
    if selected not in GRAPH_LAYER_CHOICES:
        choices = ", ".join(sorted(GRAPH_LAYER_CHOICES))
        raise ValueError(f"Unsupported graph layer: {selected}. Expected {choices}.")
    return selected


def validate_graph_projection(projection: str) -> str:
    """Return a validated graph projection name."""

    selected = str(projection).lower()
    if selected not in GRAPH_PROJECTION_CHOICES:
        choices = ", ".join(sorted(GRAPH_PROJECTION_CHOICES))
        raise ValueError(f"Unsupported graph projection: {selected}. Expected {choices}.")
    return selected


def graph_node_role(node: dict[str, Any]) -> str:
    """Return the role used for graph projections."""

    if node_layer(node) == "code":
        return "code"
    path = str(node.get("path") or node.get("id") or "").replace("\\", "/").removeprefix("./").casefold()
    node_type = str(node.get("type") or "").casefold()
    if path == "log.md" or path.startswith("inbox/proposed-patches/") or node_type in AUDIT_NODE_TYPES:
        return "audit"
    if path.startswith("raw/") or node_type == "source":
        return "evidence"
    if path == "index.md" or node_type in {"index", "navigation"}:
        return "navigation"
    return "knowledge"


def edge_is_active(edge: dict[str, Any]) -> bool:
    """Return whether an edge is active for relationship projections."""

    return str(edge.get("status") or "active").casefold() == "active"


def related_nodes(
    vault_path: str | Path,
    node: str,
    depth: int = 1,
    limit: int = 20,
    layer: str | None = None,
    projection: str | None = None,
    active_only: bool = False,
) -> dict[str, Any]:
    """Return graph neighbors for a node id or path.

    Args:
        vault_path: Path to a memory vault.
        node: Node id or vault-relative path.
        depth: Traversal depth.
        limit: Maximum related nodes.
        layer: Optional memory, code, or all graph layer selector.
        projection: Optional knowledge, provenance, audit, code, or all selector.
        active_only: Whether to omit non-active relationship assertions.

    Returns:
        Related graph node result.
    """

    full_graph = load_query_graph(vault_path)
    selected_layer = resolve_graph_layer(vault_path, layer)
    selected_projection = validate_graph_projection(projection or "all")
    node_id = resolve_node_id(full_graph, node)
    graph = project_graph(
        full_graph,
        layer=selected_layer,
        projection=selected_projection,
        active_only=active_only,
    )
    if node_id not in {str(item["id"]) for item in graph.get("nodes", [])}:
        raise ValueError(
            f"Node `{node}` is outside the {selected_layer}/{selected_projection} graph selection. "
            "Use matching layer and projection values."
        )
    adjacency = build_adjacency(graph)
    seen = {node_id}
    queue: deque[tuple[str, int, list[dict[str, Any]]]] = deque([(node_id, 0, [])])
    related = []
    while queue and len(related) < limit:
        current, distance, path_edges = queue.popleft()
        if distance >= depth:
            continue
        for edge in adjacency.get(current, []):
            target = edge["target"] if edge["source"] == current else edge["source"]
            if target in seen:
                continue
            seen.add(target)
            next_edges = path_edges + [edge]
            parallel_edges = [
                candidate
                for candidate in adjacency.get(current, [])
                if {candidate.get("source"), candidate.get("target")} == {current, target}
            ]
            related.append(
                {
                    "node": node_by_id(graph, target),
                    "distance": distance + 1,
                    "via": edge,
                    "edges": parallel_edges,
                }
            )
            queue.append((target, distance + 1, next_edges))
            if len(related) >= limit:
                break
    result = {"status": "ok", "layer": selected_layer, "node": node_by_id(graph, node_id), "related": related}
    if projection is not None:
        result["projection"] = selected_projection
    if active_only:
        result["active_only"] = True
    return result


def graph_subgraph(
    vault_path: str | Path,
    node: str,
    *,
    depth: int = 1,
    limit: int = 50,
    layer: str | None = None,
    projection: str | None = None,
    active_only: bool = False,
) -> dict[str, Any]:
    """Return a compact node-centered graph for visualization.

    Node discovery uses undirected breadth-first traversal. Returned edges keep
    their stored direction. The result includes every traversable edge between
    the selected nodes, including parallel edges.

    Args:
        vault_path: Path to a memory vault.
        node: Center node id or vault-relative path.
        depth: Maximum neighborhood depth.
        limit: Maximum node count, including the center node.
        layer: Optional memory, code, or all graph layer selector.
        projection: Optional knowledge, provenance, audit, code, or all selector.
        active_only: Whether to omit non-active relationship assertions.

    Returns:
        Node-centered graph result with compact node and edge lists.

    Raises:
        ValueError: If a bound or selector is invalid, or the node is outside
            the selected graph.
    """

    if isinstance(depth, bool) or not isinstance(depth, int) or depth < 0:
        raise ValueError("Graph subgraph depth must be a non-negative integer.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10_000:
        raise ValueError("Graph subgraph limit must be between 1 and 10000.")
    full_graph = load_query_graph(vault_path)
    selected_layer = resolve_graph_layer(vault_path, layer)
    selected_projection = validate_graph_projection(projection or "all")
    node_id = resolve_node_id(full_graph, node)
    graph = project_graph(
        full_graph,
        layer=selected_layer,
        projection=selected_projection,
        active_only=active_only,
    )
    available = {str(item["id"]) for item in graph.get("nodes", [])}
    if node_id not in available:
        raise ValueError(
            f"Node `{node}` is outside the {selected_layer}/{selected_projection} graph selection. "
            "Use matching layer and projection values."
        )

    adjacency = build_adjacency(graph)
    selected_ids = [node_id]
    seen = {node_id}
    queue: deque[tuple[str, int]] = deque([(node_id, 0)])
    while queue and len(selected_ids) < limit:
        current, distance = queue.popleft()
        if distance >= depth:
            continue
        incident = sorted(
            adjacency.get(current, []),
            key=lambda edge: (
                str(edge.get("target") if edge.get("source") == current else edge.get("source")),
                str(edge.get("edge_id") or ""),
            ),
        )
        for edge in incident:
            target = str(edge["target"] if edge["source"] == current else edge["source"])
            if target in seen:
                continue
            seen.add(target)
            selected_ids.append(target)
            queue.append((target, distance + 1))
            if len(selected_ids) >= limit:
                break

    selected_id_set = set(selected_ids)
    nodes_by_id = {str(item["id"]): item for item in graph.get("nodes", [])}
    edges = [
        edge
        for edge in graph.get("edges", [])
        if is_traversable_edge(edge)
        and edge.get("source") in selected_id_set
        and edge.get("target") in selected_id_set
    ]
    return {
        "status": "ok",
        "layer": selected_layer,
        "projection": selected_projection,
        "active_only": active_only,
        "node": nodes_by_id[node_id],
        "depth": depth,
        "limit": limit,
        "nodes": [nodes_by_id[item] for item in selected_ids],
        "edges": edges,
    }


def search_graph_nodes(
    vault_path: str | Path,
    query: str,
    *,
    node_type: str | None = None,
    repository: str | None = None,
    limit: int = 20,
    layer: str | None = None,
    projection: str | None = None,
    active_only: bool = False,
) -> dict[str, Any]:
    """Search graph entity identifiers and semantic properties.

    Args:
        vault_path: Path to the memory vault.
        query: Text matched against graph identity fields.
        node_type: Optional node type or code-symbol kind.
        repository: Optional code repository identifier.
        limit: Maximum number of results.
        layer: Optional graph layer selection.
        projection: Optional graph role projection.
        active_only: Whether to omit non-active relationship assertions.

    Returns:
        Matching graph nodes in deterministic relevance order.

    Raises:
        ValueError: If the query is empty.
    """

    needle = query.strip().casefold()
    if not needle:
        raise ValueError("Graph search query must not be empty.")
    selected_layer = resolve_graph_layer(vault_path, layer)
    selected_projection = validate_graph_projection(projection or "all")
    matches: list[tuple[int, str, dict[str, Any]]] = []
    graph = project_graph(
        load_query_graph(vault_path),
        layer=selected_layer,
        projection=selected_projection,
        active_only=active_only,
    )
    for node in graph.get("nodes", []):
        if node_type and node_type not in {str(node.get("type") or ""), str(node.get("kind") or "")}:
            continue
        if repository and str(node.get("repository") or "") != repository:
            continue
        values = [
            str(node.get(field) or "")
            for field in ("id", "title", "qualified_name", "path", "signature")
        ]
        folded = [value.casefold() for value in values if value]
        if needle not in "\n".join(folded):
            continue
        if needle in folded:
            score = 0
        elif any(value.startswith(needle) for value in folded):
            score = 1
        else:
            score = 2
        matches.append((score, str(node.get("id") or ""), node))
    matches.sort(key=lambda item: (item[0], item[1]))
    result = {
        "status": "ok",
        "query": query,
        "layer": selected_layer,
        "results": [item[2] for item in matches[: max(1, limit)]],
    }
    if projection is not None:
        result["projection"] = selected_projection
    if active_only:
        result["active_only"] = True
    return result


def list_relationships(
    vault_path: str | Path,
    *,
    source: str | None = None,
    missing_details: bool = False,
    relationship_status: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """List explicit relationship assertions with stable identifiers.

    Args:
        vault_path: Path to a memory vault.
        source: Optional source page id or path.
        missing_details: Whether to return only structural relationships that
            do not yet contain a factual statement.
        relationship_status: Optional assertion lifecycle status.
        limit: Maximum number of assertions to return.

    Returns:
        Relationship records and an inventory summary.

    Raises:
        ValueError: If the limit is invalid or the source page is unknown.
    """

    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10_000:
        raise ValueError("Relationship limit must be between 1 and 10000.")
    graph = graph_for_layer(load_query_graph(vault_path), "memory")
    source_id = resolve_node_id(graph, source) if source else None
    explicit = [
        dict(edge)
        for edge in graph.get("edges", [])
        if edge.get("source_field") == "relationships"
        and (source_id is None or edge.get("source") == source_id)
        and (not missing_details or not edge.get("statement"))
        and (relationship_status is None or str(edge.get("status") or "active") == relationship_status)
    ]
    explicit.sort(
        key=lambda edge: (
            str(edge.get("source", "")),
            str(edge.get("predicate", "")),
            str(edge.get("target", "")),
            str(edge.get("relationship_id", "")),
        )
    )
    all_explicit = [edge for edge in graph.get("edges", []) if edge.get("source_field") == "relationships"]
    facts = [edge for edge in all_explicit if edge.get("statement")]
    summary = {
        "explicit": len(all_explicit),
        "structural": len(all_explicit) - len(facts),
        "facts": len(facts),
        "with_evidence": sum(bool(edge.get("evidence")) for edge in facts),
        "with_confidence": sum(bool(edge.get("confidence")) for edge in facts),
        "with_validity": sum(bool(edge.get("valid_from") or edge.get("valid_to")) for edge in facts),
        "returned": min(len(explicit), limit),
        "truncated": len(explicit) > limit,
    }
    return {"status": "ok", "relationships": explicit[:limit], "summary": summary}


def relationship_by_id(
    vault_path: str | Path,
    relationship_id: str,
    *,
    source: str | None = None,
) -> dict[str, Any]:
    """Read one explicit relationship assertion by stable identifier.

    Args:
        vault_path: Path to a memory vault.
        relationship_id: Persisted or projected relationship identifier.
        source: Optional source page id or path used to disambiguate reused
            identifiers.

    Returns:
        Matching relationship assertion.

    Raises:
        KeyError: If no relationship matches.
        ValueError: If the identifier is ambiguous across source pages.
    """

    bundle = list_relationships(vault_path, source=source, limit=10_000)
    matches = [item for item in bundle["relationships"] if str(item.get("relationship_id")) == relationship_id]
    if not matches:
        raise KeyError(f"Unknown relationship assertion: {relationship_id}")
    if len(matches) > 1:
        raise ValueError("Relationship id is ambiguous; provide the source page.")
    return {"status": "ok", "relationship": matches[0]}


def shortest_path(
    vault_path: str | Path,
    source: str,
    target: str,
    layer: str | None = None,
    projection: str | None = None,
    active_only: bool = False,
) -> dict[str, Any]:
    """Find a shortest unweighted path between two graph nodes.

    Args:
        vault_path: Path to a memory vault.
        source: Source node id or path.
        target: Target node id or path.
        layer: Optional memory, code, or all graph layer selector.
        projection: Optional graph role projection.
        active_only: Whether to omit non-active relationship assertions.

    Returns:
        Shortest path result.
    """

    full_graph = load_query_graph(vault_path)
    selected_layer = resolve_graph_layer(vault_path, layer)
    selected_projection = validate_graph_projection(projection or "all")
    source_id = resolve_node_id(full_graph, source)
    target_id = resolve_node_id(full_graph, target)
    graph = project_graph(
        full_graph,
        layer=selected_layer,
        projection=selected_projection,
        active_only=active_only,
    )
    layer_node_ids = {str(item["id"]) for item in graph.get("nodes", [])}
    if source_id not in layer_node_ids or target_id not in layer_node_ids:
        raise ValueError(
            f"Both nodes must be inside the {selected_layer}/{selected_projection} graph selection. "
            "Use matching layer and projection values."
        )
    adjacency = build_adjacency(graph)
    queue: deque[tuple[str, list[str], list[dict[str, Any]]]] = deque([(source_id, [source_id], [])])
    seen = {source_id}
    while queue:
        current, path, edges = queue.popleft()
        if current == target_id:
            result = {
                "status": "ok",
                "layer": selected_layer,
                "path": [node_by_id(graph, item) for item in path],
                "edges": edges,
            }
            if projection is not None:
                result["projection"] = selected_projection
            if active_only:
                result["active_only"] = True
            return result
        for edge in adjacency.get(current, []):
            nxt = edge["target"] if edge["source"] == current else edge["source"]
            if nxt in seen:
                continue
            seen.add(nxt)
            queue.append((nxt, path + [nxt], edges + [edge]))
    result = {"status": "not_found", "layer": selected_layer, "path": [], "edges": []}
    if projection is not None:
        result["projection"] = selected_projection
    if active_only:
        result["active_only"] = True
    return result


def graph_insights(
    vault_path: str | Path,
    limit: int = 20,
    layer: str | None = None,
    projection: str | None = None,
    active_only: bool = False,
) -> dict[str, Any]:
    """Return basic graph health and relationship insights.

    Args:
        vault_path: Path to a memory vault.
        limit: Maximum nodes per insight group.
        layer: Optional memory, code, or all graph layer selector.
        projection: Optional graph role projection.
        active_only: Whether to omit non-active relationship assertions.

    Returns:
        Graph insight payload.
    """

    selected_layer = resolve_graph_layer(vault_path, layer)
    selected_projection = validate_graph_projection(projection or "all")
    graph = project_graph(
        load_query_graph(vault_path),
        layer=selected_layer,
        projection=selected_projection,
        active_only=active_only,
    )
    node_ids = {node["id"] for node in graph.get("nodes", [])}
    degree: dict[str, int] = {node_id: 0 for node_id in node_ids}
    incoming: dict[str, int] = {node_id: 0 for node_id in node_ids}
    outgoing: dict[str, int] = {node_id: 0 for node_id in node_ids}
    traversable_edges = [edge for edge in graph.get("edges", []) if is_traversable_edge(edge)]
    for edge in traversable_edges:
        source = edge.get("source")
        target = edge.get("target")
        if source in node_ids:
            degree[source] += 1
            outgoing[source] += 1
        if target in node_ids:
            degree[target] += 1
            incoming[target] += 1
    central = sorted(node_ids, key=lambda item: (-degree[item], item))[:limit]
    orphans = sorted(node_id for node_id, count in degree.items() if count == 0)[:limit]
    sources = sorted((node_id for node_id in node_ids if node_by_id(graph, node_id).get("type") == "source"), key=lambda item: (-incoming[item], item))[:limit]
    result = {
        "status": "ok",
        "layer": selected_layer,
        "nodes": len(node_ids),
        "edges": len(traversable_edges),
        "central_nodes": [node_with_degrees(graph, node_id, degree, incoming, outgoing) for node_id in central],
        "orphan_nodes": [node_by_id(graph, node_id) for node_id in orphans],
        "highly_cited_sources": [node_with_degrees(graph, node_id, degree, incoming, outgoing) for node_id in sources],
    }
    if projection is not None:
        result["projection"] = selected_projection
    if active_only:
        result["active_only"] = True
    return result


@vault_operation_lock("catalog", "graph.temporal-events")
def temporal_events(vault_path: str | Path) -> dict[str, Any]:
    """Export dated graph events from catalog frontmatter.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Temporal event payload.
    """

    root = Path(vault_path).resolve()
    catalog = root / ".generated" / "indexes" / "catalog.sqlite"
    if not catalog.exists():
        rebuild_index(root)
    conn = sqlite3.connect(catalog)
    conn.row_factory = sqlite3.Row
    events = []
    for row in conn.execute("SELECT path, id, title, type, created, updated, last_verified, review_after, frontmatter_json FROM documents ORDER BY path"):
        frontmatter = json.loads(row["frontmatter_json"] or "{}")
        for field_name in ["created", "updated", "last_verified", "review_after"]:
            value = frontmatter.get(field_name) or row[field_name]
            if value:
                events.append({"date": str(value), "event": field_name, "node": row["path"], "doc_id": row["id"], "title": row["title"], "type": row["type"]})
        for relationship in relationship_records(str(row["path"]), frontmatter.get("relationships") or []):
            for field_name, event_name in [
                ("recorded_at", "relationship_recorded"),
                ("valid_from", "relationship_valid_from"),
                ("valid_to", "relationship_valid_to"),
            ]:
                value = relationship.get(field_name)
                if value:
                    events.append(
                        {
                            "date": str(value),
                            "event": event_name,
                            "node": row["path"],
                            "doc_id": row["id"],
                            "title": row["title"],
                            "type": "relationship",
                            "relationship_id": relationship["relationship_id"],
                            "predicate": relationship["predicate"],
                            "target": relationship["target"],
                            "status": relationship.get("status", "active"),
                        }
                    )
    conn.close()
    events.sort(key=lambda item: (item["date"], item["node"], item["event"]))
    output = root / ".generated" / "indexes" / "graph-temporal-events.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"events": events}, indent=2, sort_keys=True), encoding="utf-8")
    return {"status": "ok", "events": events, "path": to_posix_path(output)}


def graphiti_export(
    vault_path: str | Path,
    output_path: str | Path | None = None,
    *,
    layer: str | None = None,
    projection: str | None = None,
    active_only: bool = False,
) -> dict[str, Any]:
    """Write a Graphiti-style episodes export from generated graph data.

    This is an adapter file for downstream experimentation. It is not a live
    Graphiti integration and does not make graph storage canonical.

    Args:
        vault_path: Path to a memory vault.
        output_path: Optional generated output path.
        layer: Optional memory, code, or all graph layer selector.
        projection: Optional knowledge, provenance, audit, code, or all selector.
        active_only: Whether to omit non-active relationship assertions.

    Returns:
        Export result.
    """

    root = Path(vault_path).resolve()
    selected_layer = validate_graph_layer(layer if layer is not None else "all")
    selected_projection = validate_graph_projection(projection if projection is not None else "all")
    graph = project_graph(
        load_graph(root),
        layer=selected_layer,
        projection=selected_projection,
        active_only=active_only,
    )
    node_ids = {str(item["id"]) for item in graph.get("nodes", [])}
    events = [item for item in temporal_events(root)["events"] if str(item.get("node") or "") in node_ids]
    filtered = selected_layer != "all" or selected_projection != "all" or active_only
    default = (
        projected_export_target(root, "graphiti.json", selected_layer, selected_projection, active_only)
        if filtered
        else root / ".generated" / "graph" / "graphiti-episodes.json"
    )
    target = output_target(root, output_path, default)
    generated_root = (root / ".generated").resolve()
    try:
        target.resolve().relative_to(generated_root)
    except ValueError as exc:
        raise ValueError("Graphiti export output must be under .generated.") from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    episodes = [
        {
            "episode_id": f"{event['date']}::{event['node']}::{event['event']}",
            "source": event["node"],
            "created_at": event["date"],
            "name": event["title"],
            "content": f"{event['event']} event for {event['title']}",
            "metadata": {"doc_id": event["doc_id"], "type": event["type"], "adapter": "memory-store-graphiti-json"},
        }
        for event in events
    ]
    payload = {"nodes": graph.get("nodes", []), "edges": graph.get("edges", []), "episodes": episodes}
    target.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return {
        "status": "ok",
        "path": to_posix_path(target),
        "layer": selected_layer,
        "projection": selected_projection,
        "active_only": active_only,
        "nodes": len(graph.get("nodes", [])),
        "edges": len(graph.get("edges", [])),
        "episodes": len(episodes),
    }


def export_graph(
    vault_path: str | Path,
    output_format: str = "json",
    output_path: str | Path | None = None,
    *,
    layer: str | None = None,
    projection: str | None = None,
    active_only: bool = False,
) -> dict[str, Any]:
    """Export graph artifacts.

    Args:
        vault_path: Path to a memory vault.
        output_format: Export format: ``json``, ``graphml``, or ``kuzu``.
        output_path: Optional output path.
        layer: Optional memory, code, or all graph layer selector.
        projection: Optional knowledge, provenance, audit, code, or all selector.
        active_only: Whether to omit non-active relationship assertions.

    Returns:
        Export result dictionary.
    """

    root = Path(vault_path).resolve()
    selected_layer = validate_graph_layer(layer if layer is not None else "all")
    selected_projection = validate_graph_projection(projection if projection is not None else "all")
    graph = project_graph(
        load_graph(root),
        layer=selected_layer,
        projection=selected_projection,
        active_only=active_only,
    )
    filtered = selected_layer != "all" or selected_projection != "all" or active_only
    export_info = {
        "layer": selected_layer,
        "projection": selected_projection,
        "active_only": active_only,
        "nodes": len(graph.get("nodes", [])),
        "edges": len(graph.get("edges", [])),
    }
    if output_format == "json":
        default = (
            projected_export_target(root, "json", selected_layer, selected_projection, active_only)
            if filtered
            else root / ".generated" / "indexes" / "graph.json"
        )
        target = output_target(root, output_path, default)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(graph, indent=2, sort_keys=True), encoding="utf-8")
        return {"status": "ok", "path": to_posix_path(target), **export_info}
    if output_format == "graphml":
        default = (
            projected_export_target(root, "graphml", selected_layer, selected_projection, active_only)
            if filtered
            else root / ".generated" / "indexes" / "graph.graphml"
        )
        target = output_target(root, output_path, default)
        write_graphml(graph, target)
        return {"status": "ok", "path": to_posix_path(target), **export_info}
    if output_format == "kuzu":
        default = (
            projected_export_target(root, "kuzu", selected_layer, selected_projection, active_only)
            if filtered
            else root / ".generated" / "graph" / "kuzu"
        )
        result = export_kuzu(root, graph, output_target(root, output_path, default))
        return {**result, **export_info}
    raise ValueError("format must be json, graphml, or kuzu")


def projected_export_target(
    root: Path,
    output_format: str,
    layer: str,
    projection: str,
    active_only: bool,
) -> Path:
    """Return a non-canonical default path for a filtered graph export."""

    parts = ["graph"]
    if layer != "all":
        parts.append(layer)
    if projection != "all":
        parts.append(projection)
    if active_only:
        parts.append("active")
    stem = "-".join(parts)
    if output_format == "kuzu":
        return root / ".generated" / "graph" / f"{stem}-kuzu"
    return root / ".generated" / "graph" / f"{stem}.{output_format}"


def output_target(root: Path, output_path: str | Path | None, default: Path) -> Path:
    """Resolve an export target relative to the vault root.

    Args:
        root: Vault root.
        output_path: Optional user-provided output path.
        default: Default output path.

    Returns:
        Absolute output path.
    """

    if output_path is None:
        return default
    path = Path(output_path)
    return path if path.is_absolute() else root / path


def to_networkx(
    vault_path: str | Path,
    *,
    layer: str | None = None,
    projection: str | None = None,
    active_only: bool = False,
) -> Any:
    """Convert generated graph JSON to a NetworkX graph.

    Args:
        vault_path: Path to a memory vault.
        layer: Optional memory, code, or all graph layer selector.
        projection: Optional graph role projection.
        active_only: Whether to omit non-active relationship assertions.

    Returns:
        ``networkx.MultiDiGraph`` containing the generated graph.

    Raises:
        RuntimeError: If NetworkX is not installed.
    """

    try:
        import networkx as nx
    except ImportError as exc:
        raise RuntimeError("NetworkX is not installed. Install graph extras with `uv tool install .[graph] --force`.") from exc
    graph = project_graph(
        load_graph(vault_path),
        layer=validate_graph_layer(layer if layer is not None else "all"),
        projection=validate_graph_projection(projection if projection is not None else "all"),
        active_only=active_only,
    )
    nx_graph = nx.MultiDiGraph()
    for node in graph.get("nodes", []):
        node_id = node["id"]
        nx_graph.add_node(node_id, **{key: value for key, value in node.items() if key != "id"})
    for edge in graph.get("edges", []):
        if not is_traversable_edge(edge):
            continue
        nx_graph.add_edge(
            edge["source"],
            edge["target"],
            key=edge.get("edge_id"),
            edge_id=edge.get("edge_id", ""),
            type=edge.get("type", ""),
            predicate=edge.get("predicate", ""),
            label=edge.get("label", ""),
            source_field=edge.get("source_field", ""),
            relationship_id=edge.get("relationship_id", ""),
            confidence=edge.get("confidence", ""),
            resolution=edge.get("resolution", ""),
            evidence=edge.get("evidence", ""),
            statement=edge.get("statement", ""),
            valid_from=edge.get("valid_from", ""),
            valid_to=edge.get("valid_to", ""),
            recorded_at=edge.get("recorded_at", ""),
            status=edge.get("status", ""),
            supersedes=edge.get("supersedes", ""),
            layer=edge.get("layer", ""),
            line=edge.get("line"),
            call_count=edge.get("call_count"),
        )
    return nx_graph


def document_nodes(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Read graph nodes from the document catalog.

    Args:
        conn: Open catalog connection.

    Returns:
        Graph nodes.
    """

    nodes = []
    extras: dict[str, dict[str, Any]] = {}
    for row in conn.execute("SELECT id, path, title, type, scope, frontmatter_json FROM documents ORDER BY path"):
        frontmatter = json.loads(row["frontmatter_json"] or "{}")
        nodes.append(
            {
                "id": row["path"],
                "doc_id": row["id"],
                "path": row["path"],
                "title": row["title"],
                "type": row["type"],
                "scope": row["scope"],
                "layer": "memory",
            }
        )
        for owner in frontmatter.get("owners") or []:
            extras[f"owner:{owner}"] = {
                "id": f"owner:{owner}",
                "title": str(owner),
                "type": "owner",
                "scope": row["scope"],
                "layer": "memory",
            }
        for alias in frontmatter.get("aliases") or []:
            extras[f"alias:{alias}"] = {
                "id": f"alias:{alias}",
                "title": str(alias),
                "type": "alias",
                "scope": row["scope"],
                "layer": "memory",
            }
    nodes.extend(extras.values())
    return nodes


def document_edges(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Read graph edges from links and frontmatter fields.

    Args:
        conn: Open catalog connection.

    Returns:
        Graph edges.
    """

    edges: list[dict[str, Any]] = []
    rows = conn.execute("SELECT path, type, frontmatter_json FROM documents").fetchall()
    frontmatter_by_path: dict[str, dict[str, Any]] = {}
    id_to_path: dict[str, str] = {}
    for row in rows:
        frontmatter = json.loads(row["frontmatter_json"] or "{}")
        path = str(row["path"])
        frontmatter_by_path[path] = frontmatter
        document_id = frontmatter.get("id")
        if document_id:
            id_to_path[str(document_id)] = path

    citations = {
        (source_path, str(target_path))
        for source_path, frontmatter in frontmatter_by_path.items()
        for target_path in frontmatter.get("sources") or []
    }
    link_rows = conn.execute(
        """
        SELECT source_path, target_path, original_target, link_type, link_text,
               resolution_status, resolution_candidates_json
        FROM links
        ORDER BY source_path, target_path
        """
    )
    for row in link_rows:
        if str(row["target_path"]).upper().endswith("README.MD"):
            continue
        edge = relationship_edge(
            str(row["source_path"]),
            str(row["target_path"]),
            "LINKS_TO",
            edge_type=str(row["link_type"] or "link"),
            source_field="body",
            source_label=str(row["link_text"] or ""),
        )
        if row["resolution_status"] != "resolved":
            edge["original_target"] = row["original_target"]
            edge["resolution_status"] = row["resolution_status"]
            edge["resolution_candidates"] = json.loads(row["resolution_candidates_json"])
        edges.append(edge)
    for row in rows:
        frontmatter = json.loads(row["frontmatter_json"] or "{}")
        source = str(row["path"])
        for path in frontmatter.get("sources") or []:
            edges.append(relationship_edge(source, str(path), "CITES", edge_type="cites", source_field="sources"))
        for path in frontmatter.get("related_pages") or []:
            target = resolve_frontmatter_target(path, id_to_path)
            if frontmatter.get("type") == "source" and (target, source) in citations:
                continue
            predicate = "EVIDENCE_FOR" if frontmatter.get("type") == "source" else "RELATED_TO"
            edges.append(relationship_edge(source, target, predicate, edge_type="related", source_field="related_pages"))
        for owner in frontmatter.get("owners") or []:
            edges.append(relationship_edge(source, f"owner:{owner}", "OWNED_BY", edge_type="owned_by", source_field="owners"))
        for alias in frontmatter.get("aliases") or []:
            edges.append(relationship_edge(source, f"alias:{alias}", "HAS_ALIAS", edge_type="has_alias", source_field="aliases"))
        for field_name, edge_type in [("supersedes", "supersedes"), ("superseded_by", "superseded_by")]:
            for item in frontmatter.get(field_name) or []:
                edges.append(
                    relationship_edge(
                        source,
                        resolve_frontmatter_target(item, id_to_path),
                        normalize_predicate(field_name),
                        edge_type=edge_type,
                        source_field=field_name,
                    )
                )
        relationships = frontmatter.get("relationships") or []
        if isinstance(relationships, list):
            try:
                records = relationship_records(source, relationships)
            except ValueError:
                records = []
            for item in records:
                details = relationship_details(item)
                edges.append(
                    relationship_edge(
                        source,
                        resolve_frontmatter_target(item["target"], id_to_path),
                        normalize_predicate(item["predicate"]),
                        edge_type="relationship",
                        source_field="relationships",
                        details=details,
                    )
                )
    return edges


def resolve_frontmatter_target(value: Any, id_to_path: dict[str, str]) -> str:
    """Resolve a relationship target expressed as a page id or path.

    Args:
        value: Raw target identifier or path.
        id_to_path: Mapping from durable page IDs to vault-relative paths.

    Returns:
        Resolved path when the ID is known, otherwise the original target.
    """

    target = str(value).strip()
    return id_to_path.get(target, target)


def relationship_edge(
    source: str,
    target: str,
    predicate: str,
    *,
    edge_type: str,
    source_field: str,
    source_label: str = "",
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one typed, directional graph edge.

    Args:
        source: Source node identifier.
        target: Target node identifier.
        predicate: Directional relationship predicate.
        edge_type: Compatibility edge type.
        source_field: Markdown field that produced the edge.
        source_label: Optional original link label.
        details: Optional relationship assertion properties.

    Returns:
        Normalized graph edge mapping.
    """

    normalized = normalize_predicate(predicate)
    edge = {
        "source": source,
        "target": target,
        "type": edge_type,
        "predicate": normalized,
        "label": normalized,
        "source_field": source_field,
    }
    if source_label:
        edge["source_label"] = source_label
    if details:
        edge.update(details)
    return edge


def unique_edges(edges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate edges.

    Args:
        edges: Edge dictionaries.

    Returns:
        Deduplicated edges.
    """

    seen = set()
    unique = []
    for edge in edges:
        key = (
            edge.get("source"),
            edge.get("target"),
            edge.get("predicate") or edge.get("type"),
            edge.get("statement", ""),
            edge.get("evidence", ""),
            edge.get("confidence", ""),
            edge.get("valid_from", ""),
            edge.get("valid_to", ""),
            edge.get("recorded_at", ""),
            edge.get("status", ""),
            edge.get("supersedes", ""),
            edge.get("relationship_id", ""),
            edge.get("source_field", ""),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(edge)
    return unique


def node_layer(node: dict[str, Any]) -> str:
    """Return the derived layer for a graph node.

    Args:
        node: Graph node dictionary.

    Returns:
        ``memory`` or ``code``.
    """

    configured = str(node.get("layer") or "").lower()
    if configured in {"memory", "code"}:
        return configured
    return "code" if str(node.get("type") or "").startswith("code_") else "memory"


def annotate_edge_layers(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add memory, code, or cross layer metadata to graph edges.

    Args:
        nodes: Complete graph node list.
        edges: Deduplicated graph edge list.

    Returns:
        The same edge dictionaries with a layer field added.
    """

    layers = {str(node["id"]): node_layer(node) for node in nodes}
    for edge in edges:
        edge.setdefault("edge_id", stable_edge_id(edge))
        source_layer = layers.get(str(edge.get("source")), "memory")
        target_layer = layers.get(str(edge.get("target")), "memory")
        edge["layer"] = source_layer if source_layer == target_layer else "cross"
    return edges


def stable_edge_id(edge: dict[str, Any]) -> str:
    """Return a stable generated identifier for any graph edge.

    Args:
        edge: Generated graph edge.

    Returns:
        Identifier derived from durable edge properties.
    """

    keys = (
        "source",
        "target",
        "predicate",
        "source_field",
        "relationship_id",
        "statement",
        "evidence",
        "valid_from",
        "valid_to",
        "line",
    )
    payload = json.dumps({key: edge.get(key) for key in keys}, sort_keys=True, separators=(",", ":"))
    return f"edge_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:20]}"


def is_traversable_edge(edge: dict[str, Any]) -> bool:
    """Return whether a graph edge represents a resolved relationship.

    Args:
        edge: Graph edge dictionary.

    Returns:
        ``False`` for ambiguous or unresolved link diagnostics.
    """

    return edge.get("resolution_status") not in {"ambiguous", "unresolved"}


@vault_operation_lock("catalog", "graph.load")
@vault_operation_lock("graph", "graph.load")
def load_graph(vault_path: str | Path) -> dict[str, Any]:
    """Load graph JSON, rebuilding it when missing, invalid, or stale.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Graph dictionary.
    """

    root = Path(vault_path).resolve()
    path = root / ".generated" / "indexes" / "graph.json"
    if not path.exists() or graph_source_errors(root):
        rebuild_graph(root)
    try:
        return read_graph_json(path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        rebuild_graph(root)
        return read_graph_json(path)


def read_graph_json(path: Path) -> dict[str, Any]:
    """Read and validate the generated JSON graph container.

    Args:
        path: Generated graph JSON path.

    Returns:
        Parsed graph dictionary.

    Raises:
        ValueError: If the JSON value does not contain node and edge lists.
    """

    graph = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list) or not isinstance(graph.get("edges"), list):
        raise ValueError("Graph index must contain node and edge lists.")
    if graph.get("schema_version") != GRAPH_SCHEMA_VERSION:
        raise ValueError(
            f"Graph schema is stale. Expected version {GRAPH_SCHEMA_VERSION}; run `mem graph rebuild --vault <vault>`."
        )
    return graph


@vault_operation_lock("catalog", "graph.query")
@vault_operation_lock("graph", "graph.query")
def load_query_graph(vault_path: str | Path) -> dict[str, Any]:
    """Load graph data from the configured query backend.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Graph data materialized in the existing in-memory shape.

    Raises:
        KuzuUnavailableError: If Kuzu is configured but unavailable.
    """

    root = Path(vault_path).resolve()
    graph = load_graph(root)
    if configured_graph_backend(load_config(root)) == "json":
        return graph

    try:
        kuzu_graph = load_kuzu_graph(root)
    except KuzuUnavailableError:
        raise
    except Exception:  # noqa: BLE001 - a disposable backend can be rebuilt after any open/query failure
        rebuild_graph(root)
        graph = read_graph_json(root / ".generated" / "indexes" / "graph.json")
        kuzu_graph = load_kuzu_graph(root)
    if kuzu_graph != kuzu_graph_projection(graph):
        rebuild_graph(root)
        graph = read_graph_json(root / ".generated" / "indexes" / "graph.json")
        kuzu_graph = load_kuzu_graph(root)
    return kuzu_graph


def kuzu_graph_projection(graph: dict[str, Any]) -> dict[str, Any]:
    """Return the portion of a JSON graph represented in Kuzu.

    Kuzu relationships require both endpoint nodes, so dangling JSON edges stay
    in the diagnostic JSON source but are not inserted into the database.

    Args:
        graph: Generated JSON graph.

    Returns:
        Graph dictionary normalized to the Kuzu schema.
    """

    nodes: list[dict[str, Any]] = []
    for item in graph.get("nodes", []):
        node = {
            "id": str(item["id"]),
            "title": str(item.get("title") or ""),
            "type": str(item.get("type") or ""),
        }
        for field_name in KUZU_NODE_STRING_FIELDS:
            value = item.get(field_name)
            if value not in {None, ""}:
                node[field_name] = str(value)
        for field_name in KUZU_NODE_INT_FIELDS:
            value = item.get(field_name)
            if value is not None:
                node[field_name] = int(value)
        nodes.append(node)
    node_ids = {node["id"] for node in nodes}
    edges: list[dict[str, str]] = []
    for item in graph.get("edges", []):
        if not is_traversable_edge(item) or item.get("source") not in node_ids or item.get("target") not in node_ids:
            continue
        edge = {
            "source": str(item["source"]),
            "target": str(item["target"]),
            "type": str(item.get("type") or ""),
            "predicate": normalize_predicate(item.get("predicate") or item.get("type") or "RELATED_TO"),
            "label": str(item.get("label") or item.get("predicate") or ""),
        }
        for field_name in KUZU_EDGE_STRING_FIELDS:
            value = item.get(field_name)
            if value not in {None, ""}:
                edge[field_name] = str(value)
        for field_name in KUZU_EDGE_INT_FIELDS:
            value = item.get(field_name)
            if value is not None:
                edge[field_name] = int(value)
        edges.append(edge)
    return {"nodes": nodes, "edges": edges}


@vault_operation_lock("graph", "graph.kuzu-query")
def load_kuzu_graph(vault_path: str | Path) -> dict[str, Any]:
    """Query a generated Kuzu database into the in-memory graph shape.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Graph dictionary populated from Kuzu query rows.

    Raises:
        FileNotFoundError: If the generated Kuzu database is missing.
        KuzuUnavailableError: If the optional dependency is unavailable.
    """

    root = Path(vault_path).resolve()
    path = kuzu_database_path(root)
    kuzu = require_kuzu()
    if not path.exists():
        raise FileNotFoundError(f"Kuzu graph database is missing at {to_posix_path(path)}.")
    database = kuzu.Database(str(path), read_only=True)
    conn = None
    try:
        conn = kuzu.Connection(database)
        node_rows = kuzu_query_rows(
            conn,
            "MATCH (n:Node) RETURN n.id AS id, n.doc_id AS doc_id, n.title AS title, "
            "n.type AS type, n.path AS path, n.scope AS scope, n.kind AS kind, n.layer AS layer, "
            "n.language AS language, n.repository AS repository, n.qualified_name AS qualified_name, "
            "n.signature AS signature, n.content_hash AS content_hash, n.start_line AS start_line, "
            "n.end_line AS end_line ORDER BY n.sort_order",
        )
        edge_rows = kuzu_query_rows(
            conn,
            "MATCH (source:Node)-[edge]->(target:Node) "
            "RETURN source.id AS source, target.id AS target, edge.type AS type, "
            "label(edge) AS predicate, edge.label AS label, edge.edge_id AS edge_id, "
            "edge.relationship_id AS relationship_id, "
            "edge.source_field AS source_field, "
            "edge.confidence AS confidence, edge.resolution AS resolution, edge.evidence AS evidence, "
            "edge.statement AS statement, edge.valid_from AS valid_from, edge.valid_to AS valid_to, "
            "edge.recorded_at AS recorded_at, edge.status AS status, edge.supersedes AS supersedes, edge.layer AS layer, "
            "edge.line AS line, edge.call_count AS call_count "
            "ORDER BY edge.sort_order",
        )
    finally:
        if conn is not None:
            conn.close()
        database.close()

    nodes: list[dict[str, Any]] = []
    for row in node_rows:
        node = {"id": str(row["id"]), "title": str(row.get("title") or ""), "type": str(row.get("type") or "")}
        for field_name in KUZU_NODE_STRING_FIELDS:
            value = row.get(field_name)
            if value not in {None, ""}:
                node[field_name] = str(value)
        for field_name in KUZU_NODE_INT_FIELDS:
            value = row.get(field_name)
            if value not in {None, 0}:
                node[field_name] = int(value)
        nodes.append(node)
    edges: list[dict[str, str]] = []
    for row in edge_rows:
        edge = {
            "source": str(row["source"]),
            "target": str(row["target"]),
            "type": str(row.get("type") or ""),
            "predicate": str(row.get("predicate") or ""),
            "label": str(row.get("label") or ""),
        }
        for field_name in KUZU_EDGE_STRING_FIELDS:
            value = row.get(field_name)
            if value not in {None, ""}:
                edge[field_name] = str(value)
        for field_name in KUZU_EDGE_INT_FIELDS:
            value = row.get(field_name)
            if value not in {None, 0}:
                edge[field_name] = int(value)
        edges.append(edge)
    return {"nodes": nodes, "edges": edges}


def kuzu_query_rows(conn: Any, statement: str) -> list[dict[str, Any]]:
    """Execute a Kuzu query and return dictionary rows.

    Args:
        conn: Open Kuzu connection.
        statement: Cypher query to execute.

    Returns:
        Query rows keyed by returned column name.
    """

    result = conn.execute(statement)
    try:
        rows = result.rows_as_dict().get_all()
        return [dict(row) for row in rows]
    finally:
        result.close()


def execute_kuzu(conn: Any, statement: str, parameters: dict[str, Any] | None = None) -> None:
    """Execute a Kuzu statement and close its query result.

    Args:
        conn: Open Kuzu connection.
        statement: Cypher or DDL statement to execute.
        parameters: Optional query parameters.
    """

    result = conn.execute(statement, parameters) if parameters is not None else conn.execute(statement)
    result.close()


def build_adjacency(graph: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Build undirected adjacency from graph edges.

    Args:
        graph: Graph dictionary.

    Returns:
        Mapping of node id to incident edges.
    """

    adjacency: dict[str, list[dict[str, Any]]] = {}
    node_ids = {node["id"] for node in graph.get("nodes", [])}
    for edge in graph.get("edges", []):
        if not is_traversable_edge(edge):
            continue
        if edge.get("source") not in node_ids or edge.get("target") not in node_ids:
            continue
        adjacency.setdefault(edge["source"], []).append(edge)
        adjacency.setdefault(edge["target"], []).append(edge)
    return adjacency


def resolve_node_id(graph: dict[str, Any], value: str) -> str:
    """Resolve a node id or document id/path.

    Args:
        graph: Graph dictionary.
        value: Node id, document id, or path.

    Returns:
        Resolved node id.

    Raises:
        KeyError: If no node matches.
    """

    for node in graph.get("nodes", []):
        if value in {node.get("id"), node.get("path"), node.get("doc_id")}:
            return node["id"]
    raise KeyError(f"Unknown graph node: {value}")


def node_by_id(graph: dict[str, Any], node_id: str) -> dict[str, Any]:
    """Find a graph node by id.

    Args:
        graph: Graph dictionary.
        node_id: Node id.

    Returns:
        Node dictionary.
    """

    for node in graph.get("nodes", []):
        if node.get("id") == node_id:
            return node
    return {"id": node_id, "title": node_id, "type": "external"}


def node_with_degrees(graph: dict[str, Any], node_id: str, degree: dict[str, int], incoming: dict[str, int], outgoing: dict[str, int]) -> dict[str, Any]:
    """Return node metadata with degree counts.

    Args:
        graph: Graph dictionary.
        node_id: Node id.
        degree: Total degree map.
        incoming: Incoming degree map.
        outgoing: Outgoing degree map.

    Returns:
        Node metadata plus degree counts.
    """

    node = dict(node_by_id(graph, node_id))
    node["degree"] = degree.get(node_id, 0)
    node["incoming"] = incoming.get(node_id, 0)
    node["outgoing"] = outgoing.get(node_id, 0)
    return node


def write_graphml(graph: dict[str, Any], target: Path) -> None:
    """Write a small GraphML export without extra dependencies.

    Args:
        graph: Graph dictionary.
        target: Output path.
    """

    import html

    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<graphml xmlns="http://graphml.graphdrawing.org/xmlns">',
        '  <key id="title" for="node" attr.name="title" attr.type="string"/>',
        '  <key id="type" for="all" attr.name="type" attr.type="string"/>',
            '  <key id="kind" for="node" attr.name="kind" attr.type="string"/>',
            '  <key id="layer" for="all" attr.name="layer" attr.type="string"/>',
        '  <key id="language" for="node" attr.name="language" attr.type="string"/>',
        '  <key id="repository" for="node" attr.name="repository" attr.type="string"/>',
        '  <key id="path" for="node" attr.name="path" attr.type="string"/>',
        '  <key id="qualified_name" for="node" attr.name="qualified_name" attr.type="string"/>',
        '  <key id="signature" for="node" attr.name="signature" attr.type="string"/>',
        '  <key id="start_line" for="node" attr.name="start_line" attr.type="int"/>',
        '  <key id="end_line" for="node" attr.name="end_line" attr.type="int"/>',
        '  <key id="predicate" for="edge" attr.name="predicate" attr.type="string"/>',
        '  <key id="label" for="edge" attr.name="label" attr.type="string"/>',
        '  <key id="edge_id" for="edge" attr.name="edge_id" attr.type="string"/>',
        '  <key id="source_field" for="edge" attr.name="source_field" attr.type="string"/>',
        '  <key id="relationship_id" for="edge" attr.name="relationship_id" attr.type="string"/>',
        '  <key id="confidence" for="edge" attr.name="confidence" attr.type="string"/>',
        '  <key id="resolution" for="edge" attr.name="resolution" attr.type="string"/>',
            '  <key id="evidence" for="edge" attr.name="evidence" attr.type="string"/>',
            '  <key id="statement" for="edge" attr.name="statement" attr.type="string"/>',
            '  <key id="valid_from" for="edge" attr.name="valid_from" attr.type="string"/>',
            '  <key id="valid_to" for="edge" attr.name="valid_to" attr.type="string"/>',
            '  <key id="recorded_at" for="edge" attr.name="recorded_at" attr.type="string"/>',
            '  <key id="status" for="edge" attr.name="status" attr.type="string"/>',
            '  <key id="supersedes" for="edge" attr.name="supersedes" attr.type="string"/>',
        '  <key id="line" for="edge" attr.name="line" attr.type="int"/>',
        '  <key id="call_count" for="edge" attr.name="call_count" attr.type="int"/>',
        '  <graph id="memory" edgedefault="directed">',
    ]
    node_ids = {node["id"] for node in graph.get("nodes", [])}
    for node in graph.get("nodes", []):
        lines.append(f'    <node id="{html.escape(node["id"])}">')
        lines.append(f'      <data key="title">{html.escape(str(node.get("title", "")))}</data>')
        lines.append(f'      <data key="type">{html.escape(str(node.get("type", "")))}</data>')
        for field_name in ("kind", "layer", "language", "repository", "path", "qualified_name", "signature", "start_line", "end_line"):
            if node.get(field_name) not in {None, ""}:
                lines.append(f'      <data key="{field_name}">{html.escape(str(node[field_name]))}</data>')
        lines.append("    </node>")
    for index, edge in enumerate(graph.get("edges", [])):
        if not is_traversable_edge(edge):
            continue
        if edge.get("source") not in node_ids or edge.get("target") not in node_ids:
            continue
        edge_id = str(edge.get("edge_id") or f"e{index}")
        lines.append(f'    <edge id="{html.escape(edge_id)}" source="{html.escape(edge["source"])}" target="{html.escape(edge["target"])}">')
        lines.append(f'      <data key="type">{html.escape(str(edge.get("type", "")))}</data>')
        lines.append(f'      <data key="predicate">{html.escape(str(edge.get("predicate", "")))}</data>')
        lines.append(f'      <data key="label">{html.escape(str(edge.get("label", "")))}</data>')
        lines.append(f'      <data key="source_field">{html.escape(str(edge.get("source_field", "")))}</data>')
        for field_name in (
            "edge_id",
            "relationship_id",
            "confidence",
            "resolution",
            "evidence",
            "statement",
            "valid_from",
            "valid_to",
            "recorded_at",
            "status",
            "supersedes",
            "layer",
            "line",
            "call_count",
        ):
            if edge.get(field_name) not in {None, ""}:
                lines.append(f'      <data key="{field_name}">{html.escape(str(edge[field_name]))}</data>')
        lines.append("    </edge>")
    lines.extend(["  </graph>", "</graphml>"])
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")


def export_kuzu(root: Path, graph: dict[str, Any], output_path: Path) -> dict[str, Any]:
    """Export graph data into an optional Kuzu database.

    Args:
        root: Vault root.
        graph: Graph dictionary.
        output_path: Kuzu database path.

    Returns:
        Export result dictionary.

    Raises:
        KuzuUnavailableError: If Kuzu is not installed.
        ValueError: If the output path is outside ``.generated/graph``.
    """

    generated_root = (root / ".generated" / "graph").resolve()
    target = output_path.resolve()
    try:
        target.relative_to(generated_root)
    except ValueError as exc:
        raise ValueError("Kuzu export output must be under the vault .generated/graph directory.") from exc
    if target == generated_root:
        raise ValueError("Kuzu export output must be a child directory under .generated/graph.")
    kuzu = require_kuzu()
    if target.exists():
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)
    database = kuzu.Database(str(target))
    conn = None
    try:
        conn = kuzu.Connection(database)
        execute_kuzu(
            conn,
            "CREATE NODE TABLE Node(id STRING, doc_id STRING, title STRING, type STRING, "
            "path STRING, scope STRING, kind STRING, layer STRING, language STRING, repository STRING, "
            "qualified_name STRING, signature STRING, content_hash STRING, start_line INT64, "
            "end_line INT64, sort_order INT64, PRIMARY KEY(id))",
        )
        projection = kuzu_graph_projection(graph)
        predicates = sorted({edge["predicate"] for edge in projection["edges"]})
        for predicate in predicates or ["MemoryRelationship"]:
            if predicate != "MemoryRelationship" and not PREDICATE_RE.fullmatch(predicate):
                raise ValueError(f"Invalid Kuzu relationship predicate: {predicate}")
            execute_kuzu(
                conn,
                f"CREATE REL TABLE {predicate}(FROM Node TO Node, type STRING, label STRING, "
                "edge_id STRING, relationship_id STRING, source_field STRING, confidence STRING, resolution STRING, evidence STRING, statement STRING, "
                "valid_from STRING, valid_to STRING, recorded_at STRING, status STRING, supersedes STRING, layer STRING, "
                "line INT64, call_count INT64, sort_order INT64)",
            )
        with tempfile.TemporaryDirectory(prefix="kuzu-import-", dir=target.parent) as staging_name:
            staging = Path(staging_name)
            node_csv = staging / "nodes.csv"
            with node_csv.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle, lineterminator="\n", quoting=csv.QUOTE_ALL)
                writer.writerow(
                    [
                        "id",
                        "doc_id",
                        "title",
                        "type",
                        "path",
                        "scope",
                        "kind",
                        "layer",
                        "language",
                        "repository",
                        "qualified_name",
                        "signature",
                        "content_hash",
                        "start_line",
                        "end_line",
                        "sort_order",
                    ]
                )
                for sort_order, node in enumerate(projection["nodes"]):
                    writer.writerow(
                        [
                            node["id"],
                            node.get("doc_id", ""),
                            node.get("title", ""),
                            node.get("type", ""),
                            node.get("path", ""),
                            node.get("scope", ""),
                            node.get("kind", ""),
                            node.get("layer", ""),
                            node.get("language", ""),
                            node.get("repository", ""),
                            node.get("qualified_name", ""),
                            node.get("signature", ""),
                            node.get("content_hash", ""),
                            node.get("start_line", ""),
                            node.get("end_line", ""),
                            sort_order,
                        ]
                    )
            execute_kuzu(conn, f'COPY Node FROM "{to_posix_path(node_csv)}" (HEADER=true)')
            edges_by_predicate: dict[str, list[tuple[int, dict[str, Any]]]] = {}
            for sort_order, edge in enumerate(projection["edges"]):
                edges_by_predicate.setdefault(edge["predicate"], []).append((sort_order, edge))
            for predicate, predicate_edges in edges_by_predicate.items():
                edge_csv = staging / f"{predicate}.csv"
                with edge_csv.open("w", encoding="utf-8", newline="") as handle:
                    writer = csv.writer(handle, lineterminator="\n", quoting=csv.QUOTE_ALL)
                    for sort_order, edge in predicate_edges:
                        writer.writerow(
                            [
                                edge["source"],
                                edge["target"],
                                edge.get("type", ""),
                                edge.get("label", ""),
                                edge.get("edge_id", ""),
                                edge.get("relationship_id", ""),
                                edge.get("source_field", ""),
                                edge.get("confidence", ""),
                                edge.get("resolution", ""),
                                edge.get("evidence", ""),
                                edge.get("statement", ""),
                                edge.get("valid_from", ""),
                                edge.get("valid_to", ""),
                                edge.get("recorded_at", ""),
                                edge.get("status", ""),
                                edge.get("supersedes", ""),
                                edge.get("layer", ""),
                                edge.get("line", ""),
                                edge.get("call_count", ""),
                                sort_order,
                            ]
                        )
                execute_kuzu(conn, f'COPY {predicate} FROM "{to_posix_path(edge_csv)}"')
    finally:
        if conn is not None:
            conn.close()
        database.close()
    return {"status": "ok", "backend": "kuzu", "path": to_posix_path(target)}
