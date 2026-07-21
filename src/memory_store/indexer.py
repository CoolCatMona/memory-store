"""SQLite catalog, full-text search, and backlink index generation."""

from __future__ import annotations

import hashlib
import json
import posixpath
import sqlite3
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote

from .config import load_config, to_posix_path
from .locking import vault_operation_lock
from .markdown import extract_links, read_markdown, title_from_markdown
from .observability import EventSink, OperationReporter, should_report_progress
from .relationships import relationship_records
from .security import is_denied_path


CATALOG_SCHEMA_VERSION = 3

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
  original_target TEXT NOT NULL,
  link_text TEXT,
  link_type TEXT,
  resolution_status TEXT NOT NULL,
  resolution_candidates_json TEXT NOT NULL,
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
CREATE TABLE relationship_assertions (
  relationship_id TEXT NOT NULL,
  source_path TEXT NOT NULL,
  source_scope TEXT NOT NULL,
  predicate TEXT NOT NULL,
  target TEXT NOT NULL,
  target_path TEXT,
  target_title TEXT,
  target_aliases TEXT,
  statement TEXT,
  evidence TEXT,
  confidence TEXT,
  valid_from TEXT,
  valid_to TEXT,
  recorded_at TEXT,
  status TEXT,
  supersedes TEXT,
  PRIMARY KEY (source_path, relationship_id)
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
CREATE VIRTUAL TABLE relationship_assertions_fts USING fts5(
  statement,
  predicate,
  target,
  target_title,
  target_aliases,
  source_path UNINDEXED,
  source_scope UNINDEXED,
  relationship_id UNINDEXED
);
"""

LinkLookups = dict[str, dict[str, set[str]]]


@vault_operation_lock("catalog", "index.rebuild")
def rebuild_index(
    vault_path: str | Path,
    *,
    progress: EventSink | None = None,
    explain: bool = False,
    operation_id: str | None = None,
) -> dict[str, Any]:
    """Rebuild all local search indexes for a vault.

    Args:
        vault_path: Path to a memory vault.
        progress: Optional metadata-only progress callback.
        explain: Whether to include the operation timeline in the result.
        operation_id: Optional correlation identifier.

    Returns:
        Status dictionary containing document count and catalog path.
    """

    reporter = OperationReporter("index.rebuild", sink=progress, operation_id=operation_id)
    reporter.emit("prepare", "Preparing the catalog rebuild.", status="started", current=0, total=3)
    root = Path(vault_path).resolve()
    config = load_config(root)
    index_dir = root / ".generated" / "indexes"
    index_dir.mkdir(parents=True, exist_ok=True)
    catalog_path = index_dir / "catalog.sqlite"
    if catalog_path.exists():
        catalog_path.unlink()
    conn = sqlite3.connect(catalog_path)
    conn.executescript(CATALOG_SCHEMA)
    conn.execute(f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION}")
    documents: list[dict[str, Any]] = []
    indexable_paths = iter_indexable_markdown(root, config)
    total_documents = len(indexable_paths)
    reporter.emit(
        "scan",
        "Found indexable Markdown documents.",
        current=1,
        total=3,
        items_current=0,
        items_total=total_documents,
    )
    for position, path in enumerate(indexable_paths, start=1):
        rel = to_posix_path(path.relative_to(root))
        frontmatter, body = read_markdown(path)
        documents.append(
            {
                "id": str(frontmatter.get("id") or rel),
                "path": rel,
                "sha256": sha256_file(path),
                "title": title_from_markdown(path, frontmatter, body),
                "type": str(frontmatter.get("type") or "note"),
                "scope": str(frontmatter.get("scope") or config.get("vault", {}).get("scope", "personal")),
                "frontmatter": frontmatter,
                "body": body,
            }
        )
        if should_report_progress(position, total_documents):
            reporter.emit(
                "scan",
                "Read indexable Markdown documents.",
                current=1,
                total=3,
                items_current=position,
                items_total=total_documents,
            )

    link_lookups = build_link_lookups(documents)
    documents_by_id = {str(document["id"]): document for document in documents}
    documents_by_path = {str(document["path"]): document for document in documents}
    backlinks: dict[str, dict[str, list[str]]] = {}
    link_issues: list[dict[str, Any]] = []
    assertion_count = 0
    reporter.emit(
        "catalog",
        "Writing catalog and relationship indexes.",
        current=2,
        total=3,
        items_current=0,
        items_total=total_documents,
    )
    for position, document in enumerate(documents, start=1):
        rel = str(document["path"])
        frontmatter = document["frontmatter"]
        body = str(document["body"])
        row = (
            document["id"],
            rel,
            document["sha256"],
            document["title"],
            document["type"],
            document["scope"],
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
            (document["title"], body, rel, document["type"], document["scope"], row[6], row[7]),
        )
        for alias in frontmatter.get("aliases") or []:
            conn.execute(
                "INSERT OR IGNORE INTO aliases(alias, entity_id, path) VALUES (?, ?, ?)",
                (str(alias), document["id"], rel),
            )
        for relationship in relationship_records(rel, frontmatter.get("relationships") or []):
            target_value = str(relationship["target"])
            target_document = documents_by_id.get(target_value) or documents_by_path.get(target_value)
            target_path = str(target_document["path"]) if target_document else target_value
            target_title = str(target_document["title"]) if target_document else ""
            target_aliases = " ".join(
                str(item)
                for item in (target_document or {}).get("frontmatter", {}).get("aliases", [])
            )
            assertion_row = (
                relationship["relationship_id"],
                rel,
                document["scope"],
                relationship["predicate"],
                target_value,
                target_path,
                target_title,
                target_aliases,
                value_or_none(relationship.get("statement")),
                value_or_none(relationship.get("evidence")),
                value_or_none(relationship.get("confidence")),
                value_or_none(relationship.get("valid_from")),
                value_or_none(relationship.get("valid_to")),
                value_or_none(relationship.get("recorded_at")),
                value_or_none(relationship.get("status")),
                value_or_none(relationship.get("supersedes")),
            )
            conn.execute(
                """
                INSERT INTO relationship_assertions
                (relationship_id, source_path, source_scope, predicate, target, target_path,
                 target_title, target_aliases, statement, evidence, confidence, valid_from,
                 valid_to, recorded_at, status, supersedes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                assertion_row,
            )
            conn.execute(
                """
                INSERT INTO relationship_assertions_fts
                (statement, predicate, target, target_title, target_aliases, source_path,
                 source_scope, relationship_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    assertion_row[8] or "",
                    assertion_row[3],
                    assertion_row[4],
                    assertion_row[6] or "",
                    assertion_row[7] or "",
                    rel,
                    document["scope"],
                    relationship["relationship_id"],
                ),
            )
            assertion_count += 1
        if document["type"] == "source":
            conn.execute(
                "INSERT OR REPLACE INTO sources(source_id, path, sha256, source_type, imported_at, sensitivity) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    document["id"],
                    rel,
                    str(frontmatter.get("hash") or document["sha256"]),
                    value_or_none(frontmatter.get("source_type")),
                    value_or_none(frontmatter.get("imported_at")),
                    value_or_none(frontmatter.get("sensitivity")),
                ),
            )
        backlinks.setdefault(rel, {"backlinks": [], "outlinks": []})
        for link in extract_links(body):
            target, resolution_status, candidates = resolve_link_target(
                link["target"],
                rel,
                link["type"],
                link_lookups,
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO links
                (source_path, target_path, original_target, link_text, link_type, resolution_status, resolution_candidates_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rel,
                    target,
                    link["target"],
                    link["text"],
                    link["type"],
                    resolution_status,
                    json.dumps(candidates),
                ),
            )
            backlinks[rel]["outlinks"].append(target)
            backlinks.setdefault(target, {"backlinks": [], "outlinks": []})
            backlinks[target]["backlinks"].append(rel)
            if resolution_status != "resolved" and not target.upper().endswith("README.MD"):
                link_issues.append(
                    {
                        "source": rel,
                        "target": link["target"],
                        "status": resolution_status,
                        "candidates": candidates,
                    }
                )
        if should_report_progress(position, total_documents):
            reporter.emit(
                "catalog",
                "Wrote catalog documents.",
                current=2,
                total=3,
                items_current=position,
                items_total=total_documents,
            )
    conn.commit()
    conn.close()
    (index_dir / "backlinks.json").write_text(json.dumps(backlinks, indent=2, sort_keys=True), encoding="utf-8")
    reporter.emit(
        "complete",
        "Catalog rebuild completed.",
        status="completed",
        current=3,
        total=3,
        items_current=total_documents,
        items_total=total_documents,
    )
    result: dict[str, Any] = {
        "status": "ok",
        "documents": len(documents),
        "relationship_assertions": assertion_count,
        "catalog": to_posix_path(catalog_path),
        "link_issues": link_issues,
    }
    if explain:
        result["operation"] = reporter.explanation()
    return result


def build_link_lookups(documents: list[dict[str, Any]]) -> LinkLookups:
    """Build exact path, basename, and title lookups for indexed pages.

    Args:
        documents: Indexed document records.

    Returns:
        Case-insensitive lookup maps whose values retain every matching path.
    """

    lookups: LinkLookups = {"paths": {}, "basenames": {}, "titles": {}}
    for document in documents:
        path = str(document["path"])
        lookups["paths"].setdefault(link_lookup_key(path), set()).add(path)
        basename = PurePosixPath(path).stem
        lookups["basenames"].setdefault(link_lookup_key(basename), set()).add(path)
        title = str(document["title"])
        lookups["titles"].setdefault(link_lookup_key(title), set()).add(path)
    return lookups


def resolve_link_target(
    target: str,
    source_path: str,
    link_type: str,
    lookups: LinkLookups,
) -> tuple[str, str, list[str]]:
    """Resolve a local link against indexed document paths and titles.

    Exact vault paths take precedence. Markdown paths and wiki paths containing
    a slash are then resolved relative to the source page. Bare wiki links use
    basename and title matching only when the combined match is unique.

    Args:
        target: Raw Markdown or wiki link target.
        source_path: Vault-relative path containing the link.
        link_type: Extracted link type, such as ``markdown`` or ``wiki``.
        lookups: Indexed path, basename, and title lookup maps.

    Returns:
        A ``(target_path, status, candidates)`` tuple. Status is ``resolved``,
        ``unresolved``, or ``ambiguous``.
    """

    normalized = normalized_link_path(target)
    fallback = normalize_link_target(target)
    direct = matching_link_paths(link_path_variants(normalized), lookups["paths"])
    resolution = classify_link_candidates(direct, fallback)
    if resolution is not None:
        return resolution

    is_relative = link_type == "markdown" or "/" in normalized
    if is_relative and not target.strip().startswith(("/", "\\")):
        source_parent = PurePosixPath(source_path).parent.as_posix()
        relative = posixpath.normpath(posixpath.join(source_parent, normalized))
        relative_matches = matching_link_paths(link_path_variants(relative), lookups["paths"])
        resolution = classify_link_candidates(relative_matches, fallback)
        if resolution is not None:
            return resolution

    if link_type == "wiki" and "/" not in normalized:
        short_name = PurePosixPath(normalized).name
        if short_name.lower().endswith(".md"):
            short_name = short_name[:-3]
        key = link_lookup_key(short_name)
        short_matches = set(lookups["basenames"].get(key, set()))
        short_matches.update(lookups["titles"].get(key, set()))
        resolution = classify_link_candidates(short_matches, fallback)
        if resolution is not None:
            return resolution

    return fallback, "unresolved", []


def normalized_link_path(target: str) -> str:
    """Normalize a link target for path lookup.

    Args:
        target: Raw link target.

    Returns:
        Decoded POSIX path without a heading fragment or vault-root slash.
    """

    path = unquote(target.strip().split("#", 1)[0]).replace("\\", "/")
    return posixpath.normpath(path.lstrip("/"))


def link_path_variants(path: str) -> list[str]:
    """Return path variants with an optional Markdown extension.

    Args:
        path: Normalized link path.

    Returns:
        Candidate vault-relative paths.
    """

    variants = [path]
    if PurePosixPath(path).suffix.lower() != ".md":
        variants.append(f"{path}.md")
    return variants


def matching_link_paths(variants: list[str], lookup: dict[str, set[str]]) -> set[str]:
    """Return indexed paths matching any normalized path variant.

    Args:
        variants: Candidate path strings.
        lookup: Case-insensitive path lookup.

    Returns:
        Matching indexed paths.
    """

    matches: set[str] = set()
    for variant in variants:
        matches.update(lookup.get(link_lookup_key(variant), set()))
    return matches


def classify_link_candidates(
    candidates: set[str],
    fallback: str,
) -> tuple[str, str, list[str]] | None:
    """Classify a set of link-resolution candidates.

    Args:
        candidates: Matching indexed paths.
        fallback: Diagnostic target used when no unique match exists.

    Returns:
        Resolution tuple for non-empty candidates, otherwise ``None``.
    """

    ordered = sorted(candidates)
    if len(ordered) == 1:
        return ordered[0], "resolved", []
    if ordered:
        return fallback, "ambiguous", ordered
    return None


def link_lookup_key(value: str) -> str:
    """Return a case-insensitive exact-match key for a link value.

    Args:
        value: Path component or title.

    Returns:
        Normalized lookup key.
    """

    return value.strip().casefold()


def iter_indexable_markdown(root: Path, config: dict[str, Any]) -> list[Path]:
    """Return Markdown files that should be included in generated indexes.

    Args:
        root: Vault root.
        config: Loaded vault configuration.

    Returns:
        Sorted Markdown paths allowed by policy.
    """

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


def indexable_file_hashes(root: Path, config: dict[str, Any]) -> dict[str, str]:
    """Return a deterministic content snapshot of indexable Markdown files.

    Args:
        root: Vault root.
        config: Loaded vault configuration.

    Returns:
        Mapping of vault-relative paths to SHA-256 hashes.
    """

    return {
        to_posix_path(path.relative_to(root)): sha256_file(path)
        for path in iter_indexable_markdown(root, config)
    }


def source_snapshot_errors(
    current: dict[str, str],
    stored: dict[str, str],
    layer: str,
) -> list[dict[str, str]]:
    """Compare current source coverage with a generated layer snapshot.

    Args:
        current: Current indexable path-to-hash mapping.
        stored: Path-to-hash mapping captured by a generated layer.
        layer: Human-readable generated layer name.

    Returns:
        Freshness errors for added, changed, and deleted source files.
    """

    errors = []
    for path in sorted(current.keys() - stored.keys()):
        errors.append(
            {
                "code": "unindexed_document",
                "path": path,
                "message": f"Indexable file is missing from the {layer}.",
            }
        )
    for path in sorted(current.keys() & stored.keys()):
        if current[path] != stored[path]:
            errors.append(
                {
                    "code": "stale_document",
                    "path": path,
                    "message": f"Indexed hash in the {layer} does not match the current file.",
                }
            )
    for path in sorted(stored.keys() - current.keys()):
        errors.append(
            {
                "code": "missing_document",
                "path": path,
                "message": f"File recorded in the {layer} is no longer indexable or no longer exists.",
            }
        )
    return errors


@vault_operation_lock("catalog", "index.check")
def check_index(vault_path: str | Path) -> dict[str, Any]:
    """Check whether catalog artifacts cover current indexable files.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Pass/fail status dictionary with any index errors.
    """

    root = Path(vault_path).resolve()
    catalog_path = root / ".generated" / "indexes" / "catalog.sqlite"
    if not catalog_path.exists():
        return {"status": "fail", "errors": [{"code": "missing_index", "path": str(catalog_path), "message": "Catalog index is missing."}]}
    try:
        conn = sqlite3.connect(catalog_path)
        try:
            rows = conn.execute("SELECT path, sha256 FROM documents").fetchall()
            schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {
            "status": "fail",
            "errors": [{"code": "invalid_index", "path": to_posix_path(catalog_path), "message": str(exc)}],
        }
    stored = {str(path): str(file_hash) for path, file_hash in rows}
    current = indexable_file_hashes(root, load_config(root))
    errors: list[dict[str, str]] = []
    if schema_version != CATALOG_SCHEMA_VERSION:
        errors.append(
            {
                "code": "outdated_index_schema",
                "path": to_posix_path(catalog_path),
                "message": "Catalog schema is outdated. Rebuild the index.",
            }
        )
    errors.extend(source_snapshot_errors(current, stored, "catalog index"))
    backlinks_path = root / ".generated" / "indexes" / "backlinks.json"
    if not backlinks_path.exists():
        errors.append(
            {
                "code": "missing_backlinks",
                "path": to_posix_path(backlinks_path),
                "message": "Backlink index is missing.",
            }
        )
    else:
        try:
            json.loads(backlinks_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            errors.append(
                {
                    "code": "invalid_backlinks",
                    "path": to_posix_path(backlinks_path),
                    "message": str(exc),
                }
            )
    return {"status": "fail" if errors else "pass", "errors": errors}


def sha256_file(path: str | Path) -> str:
    """Hash a file with SHA-256.

    Args:
        path: File path to hash.

    Returns:
        Hex encoded SHA-256 digest.
    """

    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def value_or_none(value: Any) -> str | None:
    """Convert optional metadata to a string for SQLite storage.

    Args:
        value: Metadata value.

    Returns:
        String value or ``None``.
    """

    if value is None:
        return None
    return str(value)


def normalize_link_target(target: str) -> str:
    """Normalize a Markdown link target into an index path.

    Args:
        target: Link target extracted from Markdown.

    Returns:
        Slash-separated path used in the backlink index.
    """

    normalized = normalized_link_path(target)
    if PurePosixPath(normalized).suffix.lower() == ".md" or "/" in normalized:
        return to_posix_path(normalized)
    slug = normalized.lower().replace(" ", "-")
    return f"wiki/{slug}.md"
