"""Focused graph visualizations for local memory vaults."""

from __future__ import annotations

import math
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from .config import to_posix_path
from .graph import graph_node_role, graph_subgraph
from .locking import vault_operation_lock
from .markdown import slugify
from .obsidian import canvas, edge, file_node, open_uri, text_node


@vault_operation_lock("obsidian", "graph.canvas")
def create_graph_canvas(
    vault_path: str | Path,
    node: str,
    *,
    depth: int = 2,
    limit: int = 50,
    layer: str = "memory",
    projection: str = "knowledge",
    active_only: bool = True,
    output_path: str | Path | None = None,
    force: bool = False,
    open_after: bool = False,
) -> dict[str, Any]:
    """Create one reviewable, node-centered Obsidian Canvas graph.

    Args:
        vault_path: Path to a memory vault.
        node: Center node id or vault-relative path.
        depth: Maximum graph distance from the center node.
        limit: Maximum graph node count, including the center node.
        layer: Memory, code, or all graph layer.
        projection: Knowledge, provenance, audit, code, or all projection.
        active_only: Whether to omit inactive relationship assertions.
        output_path: Optional Canvas path below the vault ``canvases/`` folder.
        force: Whether to replace a different existing Canvas file.
        open_after: Whether to launch the generated file through Obsidian.

    Returns:
        Canvas creation result.
    """

    root = Path(vault_path).resolve()
    subgraph = graph_subgraph(
        root,
        node,
        depth=depth,
        limit=limit,
        layer=layer,
        projection=projection,
        active_only=active_only,
    )
    rendered = render_graph_canvas(subgraph)
    target = graph_canvas_target(root, subgraph["node"], output_path)
    relative = to_posix_path(target.relative_to(root))
    existed = target.exists()
    if existed:
        current = target.read_text(encoding="utf-8")
        if current != rendered and not force:
            return {
                "status": "fail",
                "errors": [
                    {
                        "code": "modified_graph_canvas",
                        "path": relative,
                        "message": "The Canvas file already exists. Use --force to replace it.",
                    }
                ],
            }
        changed = current != rendered
    else:
        changed = True
    if changed:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8", newline="\n")

    result: dict[str, Any] = {
        "status": "ok",
        "path": relative,
        "action": "update" if existed and changed else "create" if changed else "unchanged",
        "changed": changed,
        "center": subgraph["node"],
        "layer": subgraph["layer"],
        "projection": subgraph["projection"],
        "active_only": subgraph["active_only"],
        "depth": subgraph["depth"],
        "nodes": len(subgraph["nodes"]),
        "edges": len(subgraph["edges"]),
    }
    if open_after:
        uri = "obsidian://open?path=" + quote_path(target)
        open_uri(uri)
        result["open"] = {"status": "ok", "uri": uri}
    return result


def graph_canvas_target(root: Path, center: dict[str, Any], output_path: str | Path | None) -> Path:
    """Return a safe output path below the vault Canvas folder."""

    if output_path is None:
        label = str(center.get("id") or center.get("qualified_name") or center.get("title") or "focused-graph")
        candidate = root / "canvases" / f"Graph - {slugify(label)}.canvas"
    else:
        requested = Path(output_path)
        candidate = requested if requested.is_absolute() else root / requested
    target = candidate.resolve()
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise ValueError("Graph Canvas output must stay inside the vault.") from exc
    if not relative.parts or relative.parts[0].casefold() != "canvases":
        raise ValueError("Graph Canvas output must be below canvases/.")
    if target.suffix.casefold() != ".canvas":
        raise ValueError("Graph Canvas output must use the .canvas extension.")
    return target


def render_graph_canvas(subgraph: dict[str, Any]) -> str:
    """Render a focused graph result as JSON Canvas."""

    graph_nodes = list(subgraph.get("nodes") or [])
    graph_edges = list(subgraph.get("edges") or [])
    if not graph_nodes:
        return canvas([text_node("empty", "No graph nodes matched this view.", 0, 0)], [])

    center_id = str(subgraph["node"]["id"])
    distances = graph_distances(center_id, graph_edges)
    positions = graph_positions(graph_nodes, center_id, distances)
    canvas_ids = {str(item["id"]): f"node-{index:04d}" for index, item in enumerate(graph_nodes)}
    nodes: list[dict[str, Any]] = []
    for item in graph_nodes:
        graph_id = str(item["id"])
        x, y = positions[graph_id]
        path = str(item.get("path") or "")
        if path.endswith(".md"):
            rendered_node = file_node(canvas_ids[graph_id], path, x, y)
        else:
            title = str(item.get("title") or item.get("qualified_name") or graph_id)
            kind = str(item.get("kind") or item.get("type") or "node")
            rendered_node = text_node(canvas_ids[graph_id], f"{title}\n\n{kind}", x, y)
        rendered_node["color"] = node_color(item, graph_id == center_id)
        nodes.append(rendered_node)

    grouped: dict[tuple[str, str], set[str]] = defaultdict(set)
    for item in graph_edges:
        source = str(item.get("source") or "")
        target = str(item.get("target") or "")
        if source not in canvas_ids or target not in canvas_ids:
            continue
        label = str(item.get("predicate") or item.get("type") or item.get("label") or "RELATED_TO")
        grouped[(source, target)].add(label)
    edges = [
        edge(
            canvas_ids[source],
            canvas_ids[target],
            label=" / ".join(sorted(labels)),
            edge_id=f"edge-{index:04d}",
        )
        for index, ((source, target), labels) in enumerate(sorted(grouped.items()))
    ]
    return canvas(nodes, edges)


def graph_distances(center_id: str, edges: list[dict[str, Any]]) -> dict[str, int]:
    """Return undirected distances from a center graph node."""

    adjacency: dict[str, set[str]] = defaultdict(set)
    for item in edges:
        source = str(item.get("source") or "")
        target = str(item.get("target") or "")
        if source and target:
            adjacency[source].add(target)
            adjacency[target].add(source)
    distances = {center_id: 0}
    queue: deque[str] = deque([center_id])
    while queue:
        current = queue.popleft()
        for neighbor in sorted(adjacency.get(current, set())):
            if neighbor in distances:
                continue
            distances[neighbor] = distances[current] + 1
            queue.append(neighbor)
    return distances


def graph_positions(
    nodes: list[dict[str, Any]],
    center_id: str,
    distances: dict[str, int],
) -> dict[str, tuple[int, int]]:
    """Place graph nodes in deterministic distance rings."""

    positions = {center_id: (0, 0)}
    rings: dict[int, list[str]] = defaultdict(list)
    for item in nodes:
        node_id = str(item["id"])
        if node_id == center_id:
            continue
        rings[distances.get(node_id, max(distances.values(), default=0) + 1)].append(node_id)
    for distance, node_ids in sorted(rings.items()):
        ordered = sorted(node_ids)
        minimum_radius = 360 * max(1, distance)
        spacing_radius = math.ceil(len(ordered) * 300 / (2 * math.pi))
        radius = max(minimum_radius, spacing_radius)
        for index, node_id in enumerate(ordered):
            angle = (2 * math.pi * index / len(ordered)) - (math.pi / 2)
            positions[node_id] = (round(radius * math.cos(angle)), round(radius * math.sin(angle)))
    return positions


def node_color(node: dict[str, Any], center: bool) -> str:
    """Return a JSON Canvas preset color for one graph role."""

    if center:
        return "5"
    return {"knowledge": "4", "evidence": "6", "audit": "1", "code": "3", "navigation": "2"}.get(
        graph_node_role(node),
        "2",
    )


def quote_path(path: Path) -> str:
    """Percent-encode one absolute path for an Obsidian URI."""

    import urllib.parse

    return urllib.parse.quote(str(path), safe="")
