from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .config import load_config, to_posix_path
from .indexer import rebuild_index
from .markdown import read_markdown
from .security import is_cross_vault_reference, is_denied_path


def read_page(vault_path: str | Path, page_path: str | Path) -> dict[str, Any]:
    root = Path(vault_path).resolve()
    config = load_config(root)
    rel = to_posix_path(page_path)
    if is_cross_vault_reference(rel):
        raise PermissionError(f"Cross-vault read is not allowed: {rel}")
    if is_denied_path(rel, config.get("access", {}).get("denied_paths", [])):
        raise PermissionError(f"Denied path cannot be read: {rel}")
    path = (root / rel).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise PermissionError(f"Cross-vault read is not allowed: {rel}") from exc
    if not path.exists():
        raise FileNotFoundError(rel)
    frontmatter, body = read_markdown(path)
    return {"path": rel, "frontmatter": frontmatter, "body": body}


def search(vault_path: str | Path, query: str, mode: str = "auto", limit: int | None = None, filters: dict[str, Any] | None = None) -> dict[str, Any]:
    root = Path(vault_path).resolve()
    config = load_config(root)
    scope = config.get("vault", {}).get("scope")
    result_limit = limit or int(config.get("retrieval", {}).get("default_limit", 12))
    catalog_path = root / ".generated" / "indexes" / "catalog.sqlite"
    if not catalog_path.exists():
        rebuild_index(root)
    conn = sqlite3.connect(catalog_path)
    conn.row_factory = sqlite3.Row
    rows = exact_rows(conn, query, scope, result_limit)
    if mode in {"auto", "hybrid", "full-text", "fulltext", "fts"} and len(rows) < result_limit:
        rows.extend(fts_rows(conn, query, scope, result_limit))
    seen: set[str] = set()
    results: list[dict[str, Any]] = []
    denied_paths = config.get("access", {}).get("denied_paths", [])
    excluded_paths = config.get("access", {}).get("excluded_from_index", [])
    for score, row in sorted(rows, key=lambda item: item[0], reverse=True):
        if row["path"] in seen:
            continue
        if is_denied_path(row["path"], denied_paths) or is_denied_path(row["path"], excluded_paths):
            continue
        if filters and not matches_filters(row, filters):
            continue
        seen.add(row["path"])
        frontmatter = json.loads(row["frontmatter_json"] or "{}")
        warnings = result_warnings(row, frontmatter)
        results.append(
            {
                "path": row["path"],
                "id": row["id"],
                "title": row["title"],
                "type": row["type"],
                "score": round(float(score), 4),
                "status": row["status"],
                "confidence": frontmatter.get("confidence", "unknown"),
                "sensitivity": row["sensitivity"],
                "snippet": snippet(row["body_text"], query),
                "sources": frontmatter.get("sources") or [],
                "warnings": warnings,
            }
        )
        if len(results) >= result_limit:
            break
    related = related_pages(root, [item["path"] for item in results], denied_paths + excluded_paths)
    warnings = []
    if any(item["warnings"] for item in results):
        warnings.append("Some results include stale, superseded, deprecated, or contradictory pages.")
    conn.close()
    return {"query": query, "scope": scope, "mode": mode, "results": results, "related": related, "warnings": warnings}


def exact_rows(conn: sqlite3.Connection, query: str, scope: str, limit: int) -> list[tuple[float, sqlite3.Row]]:
    q = f"%{query.lower()}%"
    rows = conn.execute(
        """
        SELECT * FROM documents
        WHERE scope = ? AND (lower(title) LIKE ? OR lower(path) LIKE ? OR lower(id) LIKE ?)
        LIMIT ?
        """,
        (scope, q, q, q, limit),
    ).fetchall()
    return [(100.0, row) for row in rows]


def fts_rows(conn: sqlite3.Connection, query: str, scope: str, limit: int) -> list[tuple[float, sqlite3.Row]]:
    terms = [term for term in re.findall(r"[A-Za-z0-9_]+", query) if term]
    if not terms:
        return []
    match = " OR ".join(terms)
    try:
        rows = conn.execute(
            """
            SELECT d.*, bm25(documents_fts) AS rank
            FROM documents_fts
            JOIN documents d ON d.path = documents_fts.path
            WHERE documents_fts MATCH ? AND d.scope = ?
            LIMIT ?
            """,
            (match, scope, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [(50.0 - float(row["rank"]), row) for row in rows]


def matches_filters(row: sqlite3.Row, filters: dict[str, Any]) -> bool:
    for field_name in ["type", "status"]:
        allowed = filters.get(field_name)
        if allowed and row[field_name] not in allowed:
            return False
    return True


def snippet(text: str, query: str, width: int = 240) -> str:
    lowered = text.lower()
    terms = [term.lower() for term in re.findall(r"[A-Za-z0-9_]+", query)]
    positions = [lowered.find(term) for term in terms if lowered.find(term) >= 0]
    start = max(min(positions) - 60, 0) if positions else 0
    result = " ".join(text[start : start + width].split())
    return result


def result_warnings(row: sqlite3.Row, frontmatter: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    if row["status"] in {"superseded", "deprecated", "archived"}:
        warnings.append(f"Result status is {row['status']}.")
    if row["type"] == "contradiction" and row["status"] == "unresolved":
        warnings.append("Contradiction is unresolved.")
    review_after = frontmatter.get("review_after")
    if review_after:
        warnings.append(f"Review after {review_after}.")
    return warnings


def related_pages(root: Path, paths: list[str], denied_paths: list[str] | None = None) -> list[dict[str, str]]:
    backlinks_path = root / ".generated" / "indexes" / "backlinks.json"
    if not backlinks_path.exists():
        return []
    data = json.loads(backlinks_path.read_text(encoding="utf-8"))
    related: list[dict[str, str]] = []
    for path in paths:
        entry = data.get(path) or {}
        for backlink in entry.get("backlinks", [])[:3]:
            if is_denied_path(backlink, denied_paths):
                continue
            related.append({"path": backlink, "relationship": "backlink"})
        for outlink in entry.get("outlinks", [])[:3]:
            if is_denied_path(outlink, denied_paths):
                continue
            related.append({"path": outlink, "relationship": "outlink"})
    return related
