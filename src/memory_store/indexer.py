from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from .config import load_config, to_posix_path
from .markdown import extract_links, read_markdown, title_from_markdown
from .security import is_denied_path


CATALOG_SCHEMA = """
CREATE TABLE documents (
  id TEXT PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,
  sha256 TEXT NOT NULL,
  title TEXT NOT NULL,
  type TEXT NOT NULL,
  scope TEXT NOT NULL,
  status TEXT,
  sensitivity TEXT,
  created TEXT,
  updated TEXT,
  last_verified TEXT,
  review_after TEXT,
  frontmatter_json TEXT NOT NULL,
  body_text TEXT NOT NULL
);
CREATE TABLE aliases (
  alias TEXT NOT NULL,
  entity_id TEXT NOT NULL,
  path TEXT NOT NULL,
  PRIMARY KEY (alias, entity_id)
);
CREATE TABLE links (
  source_path TEXT NOT NULL,
  target_path TEXT NOT NULL,
  link_text TEXT,
  link_type TEXT,
  PRIMARY KEY (source_path, target_path, link_text)
);
CREATE TABLE sources (
  source_id TEXT PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,
  sha256 TEXT,
  source_type TEXT,
  imported_at TEXT,
  sensitivity TEXT
);
CREATE VIRTUAL TABLE documents_fts USING fts5(
  title,
  body_text,
  path UNINDEXED,
  type UNINDEXED,
  scope UNINDEXED,
  status UNINDEXED,
  sensitivity UNINDEXED
);
"""


def rebuild_index(vault_path: str | Path) -> dict[str, Any]:
    root = Path(vault_path).resolve()
    config = load_config(root)
    index_dir = root / ".generated" / "indexes"
    index_dir.mkdir(parents=True, exist_ok=True)
    catalog_path = index_dir / "catalog.sqlite"
    if catalog_path.exists():
        catalog_path.unlink()
    conn = sqlite3.connect(catalog_path)
    conn.executescript(CATALOG_SCHEMA)
    backlinks: dict[str, dict[str, list[str]]] = {}
    count = 0
    for path in iter_indexable_markdown(root, config):
        rel = to_posix_path(path.relative_to(root))
        frontmatter, body = read_markdown(path)
        sha = sha256_file(path)
        doc_id = str(frontmatter.get("id") or rel)
        title = title_from_markdown(path, frontmatter, body)
        doc_type = str(frontmatter.get("type") or "note")
        scope = str(frontmatter.get("scope") or config.get("vault", {}).get("scope", "personal"))
        row = (
            doc_id,
            rel,
            sha,
            title,
            doc_type,
            scope,
            value_or_none(frontmatter.get("status")),
            value_or_none(frontmatter.get("sensitivity")),
            value_or_none(frontmatter.get("created")),
            value_or_none(frontmatter.get("updated")),
            value_or_none(frontmatter.get("last_verified")),
            value_or_none(frontmatter.get("review_after")),
            json.dumps(frontmatter, sort_keys=True),
            body,
        )
        conn.execute(
            """
            INSERT INTO documents
            (id, path, sha256, title, type, scope, status, sensitivity, created, updated, last_verified, review_after, frontmatter_json, body_text)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            row,
        )
        conn.execute(
            "INSERT INTO documents_fts(title, body_text, path, type, scope, status, sensitivity) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (title, body, rel, doc_type, scope, row[6], row[7]),
        )
        for alias in frontmatter.get("aliases") or []:
            conn.execute(
                "INSERT OR IGNORE INTO aliases(alias, entity_id, path) VALUES (?, ?, ?)",
                (str(alias), doc_id, rel),
            )
        if doc_type == "source":
            conn.execute(
                "INSERT OR REPLACE INTO sources(source_id, path, sha256, source_type, imported_at, sensitivity) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    doc_id,
                    rel,
                    str(frontmatter.get("hash") or sha),
                    value_or_none(frontmatter.get("source_type")),
                    value_or_none(frontmatter.get("imported_at")),
                    value_or_none(frontmatter.get("sensitivity")),
                ),
            )
        backlinks.setdefault(rel, {"backlinks": [], "outlinks": []})
        for link in extract_links(body):
            target = normalize_link_target(link["target"])
            conn.execute(
                "INSERT OR IGNORE INTO links(source_path, target_path, link_text, link_type) VALUES (?, ?, ?, ?)",
                (rel, target, link["text"], link["type"]),
            )
            backlinks[rel]["outlinks"].append(target)
            backlinks.setdefault(target, {"backlinks": [], "outlinks": []})
            backlinks[target]["backlinks"].append(rel)
        count += 1
    conn.commit()
    conn.close()
    (index_dir / "backlinks.json").write_text(json.dumps(backlinks, indent=2, sort_keys=True), encoding="utf-8")
    return {"status": "ok", "documents": count, "catalog": to_posix_path(catalog_path)}


def iter_indexable_markdown(root: Path, config: dict[str, Any]) -> list[Path]:
    denied = config.get("access", {}).get("denied_paths", [])
    excluded = set(config.get("access", {}).get("excluded_from_index", []))
    files: list[Path] = []
    for base in ["index.md", "log.md", "wiki", "raw"]:
        start = root / base
        candidates = [start] if start.is_file() else list(start.rglob("*.md")) if start.exists() else []
        for path in candidates:
            rel = to_posix_path(path.relative_to(root))
            parts = rel.split("/")
            if any(parts[0] == item or rel.startswith(f"{item}/") for item in excluded):
                continue
            if is_denied_path(rel, denied):
                continue
            if path.name.upper() == "README.MD":
                continue
            files.append(path)
    return sorted(files)


def check_index(vault_path: str | Path) -> dict[str, Any]:
    root = Path(vault_path).resolve()
    catalog_path = root / ".generated" / "indexes" / "catalog.sqlite"
    if not catalog_path.exists():
        return {"status": "fail", "errors": [{"code": "missing_index", "path": str(catalog_path), "message": "Catalog index is missing."}]}
    conn = sqlite3.connect(catalog_path)
    rows = conn.execute("SELECT path, sha256 FROM documents").fetchall()
    conn.close()
    errors = []
    for rel, stored_hash in rows:
        path = root / rel
        if not path.exists():
            errors.append({"code": "missing_document", "path": rel, "message": "Indexed file no longer exists."})
        elif sha256_file(path) != stored_hash:
            errors.append({"code": "stale_document", "path": rel, "message": "Indexed hash does not match current file."})
    return {"status": "fail" if errors else "pass", "errors": errors}


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def value_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def normalize_link_target(target: str) -> str:
    target = target.strip()
    if target.endswith(".md") or "/" in target:
        return to_posix_path(target)
    slug = target.lower().replace(" ", "-")
    return f"wiki/{slug}.md"
