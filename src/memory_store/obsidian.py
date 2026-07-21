"""Generated Obsidian view pack for memory vaults."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import urllib.parse
from pathlib import Path
from typing import Any

from .config import dump_yaml, load_config, to_posix_path
from .graph import graph_insights, load_graph
from .locking import vault_operation_lock
from .validate import validate_vault

MANIFEST_PATH = ".memory/obsidian/generated-manifest.json"
VIEW_PACK_PATH = ".memory/obsidian/view-pack.yaml"


def init_obsidian(vault_path: str | Path, force: bool = False, open_after: bool = False) -> dict[str, Any]:
    """Create or refresh the generated Obsidian view pack.

    Args:
        vault_path: Path to a memory vault.
        force: Overwrite modified generated files.
        open_after: Open the vault in Obsidian after rendering.

    Returns:
        Render result.
    """

    result = rebuild_obsidian_views(vault_path, force=force)
    if open_after:
        result["open"] = obsidian_open_uri(vault_path)
    return result


@vault_operation_lock("obsidian", "obsidian.rebuild")
def rebuild_obsidian_views(vault_path: str | Path, force: bool = False) -> dict[str, Any]:
    """Render Obsidian view files and update the generated manifest.

    Args:
        vault_path: Path to a memory vault.
        force: Overwrite modified generated files.

    Returns:
        Status dictionary with file actions.
    """

    root = Path(vault_path).resolve()
    config = load_config(root)
    manifest = read_manifest(root)
    files = render_files(root, config)
    blocked = []
    for rel, content in files.items():
        path = root / rel
        old_hash = manifest.get("files", {}).get(rel)
        if path.exists() and old_hash and sha256_text(path.read_text(encoding="utf-8")) != old_hash and not force:
            blocked.append(rel)
    if blocked:
        return {
            "status": "fail",
            "errors": [
                {
                    "code": "modified_generated_view",
                    "path": item,
                    "message": "Generated view was modified; rerun with --force to overwrite.",
                }
                for item in blocked
            ],
            "files": [{"path": item, "action": "blocked", "changed": False} for item in blocked],
        }

    actions = []
    for rel, content in files.items():
        path = root / rel
        existed = path.exists()
        changed = not existed or path.read_text(encoding="utf-8") != content
        if changed:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        actions.append({"path": rel, "action": "update" if existed else "create", "changed": changed})
    new_manifest = {"schema_version": 1, "files": {rel: sha256_text(content) for rel, content in files.items()}}
    manifest_path = root / MANIFEST_PATH
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(new_manifest, indent=2, sort_keys=True), encoding="utf-8")
    return {"status": "ok", "files": actions, "manifest": MANIFEST_PATH}


def obsidian_doctor(vault_path: str | Path) -> dict[str, Any]:
    """Check Obsidian view pack health.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Doctor result.
    """

    root = Path(vault_path).resolve()
    manifest = read_manifest(root)
    checks = []
    checks.append({"code": "manifest", "status": "pass" if manifest else "warn", "message": "Obsidian manifest exists." if manifest else "Obsidian view pack is not initialized."})
    checks.append({"code": "no_obsidian_config", "status": "pass" if not (root / ".obsidian").exists() else "warn", "message": "Generated view pack does not require .obsidian config." if not (root / ".obsidian").exists() else ".obsidian exists; Memory Store did not create it."})
    missing = []
    changed = []
    for rel, expected_hash in manifest.get("files", {}).items():
        path = root / rel
        if not path.exists():
            missing.append(rel)
        elif sha256_text(path.read_text(encoding="utf-8")) != expected_hash:
            changed.append(rel)
    checks.append({"code": "generated_files", "status": "pass" if not missing and not changed else "warn", "message": "Generated view files match manifest." if not missing and not changed else "Some generated view files are missing or changed.", "missing": missing, "changed": changed})
    validation = validate_vault(root)
    checks.append({"code": "vault_validation", "status": "pass" if validation["status"] == "pass" else "fail", "message": "Vault validation passed." if validation["status"] == "pass" else "Vault validation failed.", "details": validation})
    status = "fail" if any(item["status"] == "fail" for item in checks) else "warn" if any(item["status"] == "warn" for item in checks) else "pass"
    return {"status": status, "checks": checks}


def obsidian_open_uri(vault_path: str | Path, launch: bool = False) -> dict[str, Any]:
    """Build or launch an Obsidian open URI for a vault.

    Args:
        vault_path: Path to a memory vault.
        launch: Whether to launch the URI with the OS handler.

    Returns:
        URI result.
    """

    root = Path(vault_path).resolve()
    uri = "obsidian://open?" + urllib.parse.urlencode({"path": str(root)})
    if launch:
        open_uri(uri)
    return {"status": "ok", "uri": uri}


def render_files(root: Path, config: dict[str, Any]) -> dict[str, str]:
    """Render all Obsidian view pack files.

    Args:
        root: Vault root.
        config: Loaded vault config.

    Returns:
        Mapping of vault-relative paths to file content.
    """

    scope = config.get("vault", {}).get("scope", "memory")
    files = {
        VIEW_PACK_PATH: dump_yaml({"name": "Memory Store Obsidian Views", "scope": scope, "generated_by": "memory-store"}),
        "views/Memory Home.md": memory_home(scope),
        "views/All Memory.base": base_file("All memory", 'file.inFolder("wiki")'),
        "views/Active Decisions.base": base_file("Active decisions", 'type == "decision" && status == "active"'),
        "views/Projects.base": base_file("Projects", 'type == "project"'),
        "views/People.base": base_file("People", 'type == "person"'),
        "views/Preferences.base": base_file("Preferences", 'type == "preference"'),
        "views/Questions.base": base_file("Questions", 'type == "question"'),
        "views/Sources.base": base_file("Sources", 'type == "source"'),
        "views/Candidates.base": base_file("Candidates", 'status == "candidate"'),
        "views/Patch Queue.base": base_file(
            "Patch queue",
            'file.inFolder("inbox/proposed-patches") && lifecycle_status == "pending"',
            columns=["file", "lifecycle_status", "status", "risk_level", "created"],
        ),
        "views/Patch History.base": base_file(
            "Patch history",
            'file.inFolder("inbox/proposed-patches") && (lifecycle_status == "applied" || lifecycle_status == "superseded" || lifecycle_status == "rejected")',
            columns=["file", "lifecycle_status", "status", "risk_level", "created"],
        ),
        "views/Stale Or Review.base": base_file("Stale or review", 'review_after != null'),
        "canvases/Memory Overview.canvas": memory_overview_canvas(),
        "canvases/Patch Workflow.canvas": patch_workflow_canvas(),
        "canvases/Source To Wiki.canvas": source_to_wiki_canvas(),
        "canvases/Graph Overview.canvas": graph_overview_canvas(root),
    }
    return files


def memory_home(scope: str) -> str:
    """Render the Obsidian memory home page."""

    return f"""# Memory Home

Scope: `{scope}`

## Review

- [[All Memory.base|All memory]]
- [[Active Decisions.base|Active decisions]]
- [[Candidates.base|Candidates]]
- [[Patch Queue.base|Patch queue]]
- [[Patch History.base|Patch history]]
- [[Stale Or Review.base|Stale or review]]

## Explore

- [[Sources.base|Sources]]
- [[Projects.base|Projects]]
- [[People.base|People]]
- [[Questions.base|Questions]]
- [[Memory Overview.canvas|Memory overview]]
- [[Graph Overview.canvas|Graph overview]]
"""


def base_file(name: str, filters: str, columns: list[str] | None = None) -> str:
    """Render a simple Obsidian Bases file.

    Args:
        name: View title.
        filters: Obsidian Bases filter statement.
        columns: Optional visible table columns.

    Returns:
        Serialized Obsidian Bases content.
    """

    return dump_yaml(
        {
            "name": name,
            "views": [
                {
                    "type": "table",
                    "name": name,
                    "filters": {"and": [filters]},
                    "columns": columns or ["file", "type", "status", "confidence", "sensitivity", "updated", "review_after"],
                }
            ],
        }
    )


def memory_overview_canvas() -> str:
    """Render the overview canvas."""

    return canvas(
        [
            file_node("home", "views/Memory Home.md", 0, 0),
            file_node("raw", "raw/README.md", -360, 180),
            file_node("wiki", "wiki/README.md", 0, 180),
            file_node("patches", "inbox/README.md", 360, 180),
        ],
        [edge("home", "raw"), edge("raw", "wiki"), edge("wiki", "patches")],
    )


def patch_workflow_canvas() -> str:
    """Render the patch workflow canvas."""

    return canvas(
        [
            text_node("candidate", "Candidate memory", -360, 0),
            text_node("proposal", "Proposed patch", 0, 0),
            text_node("approval", "Explicit approval", 360, 0),
            text_node("commit", "Git commit", 720, 0),
        ],
        [edge("candidate", "proposal"), edge("proposal", "approval"), edge("approval", "commit")],
    )


def source_to_wiki_canvas() -> str:
    """Render source-to-wiki canvas."""

    return canvas(
        [
            text_node("source", "Raw source evidence", -300, 0),
            text_node("candidate", "Candidate memory", 60, 0),
            text_node("wiki", "Sourced wiki page", 420, 0),
        ],
        [edge("source", "candidate"), edge("candidate", "wiki")],
    )


def graph_overview_canvas(root: Path) -> str:
    """Render a clickable neighborhood around the most connected graph page."""

    try:
        insights = graph_insights(root, limit=50)
        central_nodes = [
            item
            for item in insights.get("central_nodes") or []
            if not str(item.get("type") or "").startswith("code_") and item.get("path")
        ]
        if not central_nodes:
            return canvas([text_node("graph", "Run `mem graph rebuild` to populate graph views.", 0, 0)], [])
        center = central_nodes[0]
        center_id = str(center.get("id"))
        center_path = str(center.get("path") or center_id)
        graph = load_graph(root)
        node_by_id = {str(item.get("id")): item for item in graph.get("nodes", [])}
        incident = [
            item
            for item in graph.get("edges", [])
            if center_id in {str(item.get("source")), str(item.get("target"))}
            and item.get("resolution_status") not in {"ambiguous", "unresolved"}
        ]
        nodes = [file_node("center", center_path, 0, 0)]
        edges = []
        relationships_by_neighbor: dict[str, list[dict[str, Any]]] = {}
        for relationship in incident:
            neighbor_id = str(relationship.get("target")) if str(relationship.get("source")) == center_id else str(relationship.get("source"))
            neighbor = node_by_id.get(neighbor_id)
            if neighbor and str(neighbor.get("type") or "").startswith("code_"):
                continue
            neighbor_path = str(neighbor.get("path")) if neighbor and neighbor.get("path") else ""
            if not neighbor_path:
                continue
            relationships_by_neighbor.setdefault(neighbor_id, []).append(relationship)
        for index, (neighbor_id, relationships) in enumerate(list(relationships_by_neighbor.items())[:12], start=1):
            neighbor = node_by_id[neighbor_id]
            neighbor_path = str(neighbor["path"])
            node_id = f"neighbor-{index}"
            x = ((index - 1) % 4 - 1) * 300
            y = 220 + ((index - 1) // 4) * 180
            nodes.append(file_node(node_id, neighbor_path, x, y))
            outgoing = sorted(
                {
                    str(item.get("predicate") or item.get("type") or "RELATED_TO")
                    for item in relationships
                    if str(item.get("source")) == center_id
                }
            )
            incoming = sorted(
                {
                    str(item.get("predicate") or item.get("type") or "RELATED_TO")
                    for item in relationships
                    if str(item.get("target")) == center_id
                }
            )
            if outgoing:
                edges.append(edge("center", node_id, label=" / ".join(outgoing), edge_id=f"center-to-{node_id}"))
            if incoming:
                edges.append(edge(node_id, "center", label=" / ".join(incoming), edge_id=f"{node_id}-to-center"))
        return canvas(nodes, edges)
    except Exception:  # noqa: BLE001 - view pack should render before graph setup
        return canvas([text_node("graph", "Run `mem graph rebuild` to populate graph views.", 0, 0)], [])


def canvas(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> str:
    """Serialize a JSON Canvas payload."""

    return json.dumps({"nodes": nodes, "edges": edges}, indent=2, sort_keys=True) + "\n"


def text_node(node_id: str, text: str, x: int, y: int) -> dict[str, Any]:
    """Return a JSON Canvas text node."""

    return {"id": node_id, "type": "text", "text": text, "x": x, "y": y, "width": 240, "height": 120}


def file_node(node_id: str, path: str, x: int, y: int) -> dict[str, Any]:
    """Return a JSON Canvas file node."""

    return {"id": node_id, "type": "file", "file": path, "x": x, "y": y, "width": 260, "height": 140}


def edge(edge_from: str, edge_to: str, label: str = "", edge_id: str | None = None) -> dict[str, Any]:
    """Return a JSON Canvas edge."""

    result = {
        "id": edge_id or f"{edge_from}-to-{edge_to}",
        "fromNode": edge_from,
        "toNode": edge_to,
        "toEnd": "arrow",
    }
    if label:
        result["label"] = label
    return result


def read_manifest(root: Path) -> dict[str, Any]:
    """Read the generated Obsidian manifest."""

    path = root / MANIFEST_PATH
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_text(text: str) -> str:
    """Hash text content."""

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def open_uri(uri: str) -> None:
    """Open a URI with the host OS."""

    if os.name == "nt":
        os.startfile(uri)  # type: ignore[attr-defined] # noqa: S606
    elif sys_platform() == "darwin":
        subprocess.run(["open", uri], check=False)
    else:
        subprocess.run(["xdg-open", uri], check=False)


def sys_platform() -> str:
    """Return platform name for open helpers."""

    import sys

    return sys.platform
