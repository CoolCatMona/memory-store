from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .indexer import rebuild_index


def rebuild_graph(vault_path: str | Path) -> dict[str, Any]:
    root = Path(vault_path).resolve()
    catalog = root / ".generated" / "indexes" / "catalog.sqlite"
    if not catalog.exists():
        rebuild_index(root)
    conn = sqlite3.connect(catalog)
    conn.row_factory = sqlite3.Row
    nodes = [
        {"id": row["id"], "path": row["path"], "title": row["title"], "type": row["type"], "scope": row["scope"]}
        for row in conn.execute("SELECT id, path, title, type, scope FROM documents ORDER BY path")
    ]
    edges = [
        {"source": row["source_path"], "target": row["target_path"], "type": row["link_type"], "label": row["link_text"]}
        for row in conn.execute("SELECT source_path, target_path, link_type, link_text FROM links ORDER BY source_path, target_path")
    ]
    conn.close()
    graph = {"nodes": nodes, "edges": edges}
    path = root / ".generated" / "indexes" / "graph.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(graph, indent=2, sort_keys=True), encoding="utf-8")
    return {"status": "ok", "nodes": len(nodes), "edges": len(edges), "path": str(path)}
