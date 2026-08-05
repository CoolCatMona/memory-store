"""SQLite catalog, full-text search, and backlink index generation."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import sqlite3
import stat
import uuid
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote

from .chunking import CHUNKER_NAME, CHUNKER_VERSION, chunk_markdown, passage_config
from .config import load_config, to_posix_path
from .locking import vault_operation_lock
from .markdown import extract_links, read_markdown, title_from_markdown
from .observability import EventSink, OperationReporter, should_report_progress
from .relationships import relationship_records
from .security import is_denied_path


CATALOG_SCHEMA_VERSION = 5

CATALOG_SCHEMA = """
CREATE TABLE catalog_metadata (
  key TEXT PRIMARY KEY,
  value_json TEXT NOT NULL
);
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
CREATE TABLE document_chunks (
  chunk_id TEXT PRIMARY KEY,
  document_path TEXT NOT NULL,
  chunk_index INTEGER NOT NULL,
  text TEXT NOT NULL,
  embedding_text TEXT NOT NULL,
  heading_path_json TEXT NOT NULL,
  start_char INTEGER NOT NULL,
  end_char INTEGER NOT NULL,
  start_line INTEGER NOT NULL,
  end_line INTEGER NOT NULL,
  source_hash TEXT NOT NULL,
  estimated_tokens INTEGER NOT NULL,
  metadata_json TEXT NOT NULL,
  UNIQUE (document_path, chunk_index),
  FOREIGN KEY (document_path) REFERENCES documents(path)
);
CREATE INDEX document_chunks_path_index
  ON document_chunks(document_path, chunk_index);
CREATE VIRTUAL TABLE documents_fts USING fts5(
  title,
  body_text,
  path UNINDEXED,
  type UNINDEXED,
  scope UNINDEXED,
  status UNINDEXED,
  sensitivity UNINDEXED
);
CREATE VIRTUAL TABLE document_chunks_fts USING fts5(
  embedding_text,
  document_path UNINDEXED,
  chunk_id UNINDEXED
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
        progress: Optional operation progress callback.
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
    build_id = uuid.uuid4().hex
    staged_catalog_path = index_dir / f".catalog-{build_id}.sqlite"
    staged_backlinks_path = index_dir / f".backlinks-{build_id}.json"
    return _rebuild_index_files(
        root=root,
        config=config,
        index_dir=index_dir,
        catalog_path=catalog_path,
        staged_catalog_path=staged_catalog_path,
        staged_backlinks_path=staged_backlinks_path,
        reporter=reporter,
        explain=explain,
    )


def _rebuild_index_files(
    *,
    root: Path,
    config: dict[str, Any],
    index_dir: Path,
    catalog_path: Path,
    staged_catalog_path: Path,
    staged_backlinks_path: Path,
    reporter: OperationReporter,
    explain: bool,
) -> dict[str, Any]:
    """Build staged catalog files and close all resources after a failure."""

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(staged_catalog_path)
        return _populate_catalog(
            conn=conn,
            root=root,
            config=config,
            index_dir=index_dir,
            catalog_path=catalog_path,
            staged_catalog_path=staged_catalog_path,
            staged_backlinks_path=staged_backlinks_path,
            reporter=reporter,
            explain=explain,
        )
    finally:
        if conn is not None:
            conn.close()
        for path in (staged_catalog_path, staged_backlinks_path):
            try:
                path.unlink()
            except FileNotFoundError:
                pass


def _populate_catalog(
    *,
    conn: sqlite3.Connection,
    root: Path,
    config: dict[str, Any],
    index_dir: Path,
    catalog_path: Path,
    staged_catalog_path: Path,
    staged_backlinks_path: Path,
    reporter: OperationReporter,
    explain: bool,
) -> dict[str, Any]:
    """Populate and publish one complete staged catalog generation."""

    conn.executescript(CATALOG_SCHEMA)
    conn.execute(f"PRAGMA user_version = {CATALOG_SCHEMA_VERSION}")
    conn.execute(
        "INSERT INTO catalog_metadata(key, value_json) VALUES (?, ?)",
        ("configuration", json.dumps(catalog_index_configuration(config), sort_keys=True)),
    )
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
    chunk_count = 0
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
        chunk_metadata = {
            "document_type": document["type"],
            "document_status": row[6],
            "scope": document["scope"],
            "sensitivity": row[7],
        }
        document_chunks = chunk_markdown(
            body,
            path=rel,
            title=str(document["title"]),
            source_hash=str(document["sha256"]),
            metadata=chunk_metadata,
            config=config,
        )
        for chunk_index, chunk in enumerate(document_chunks):
            conn.execute(
                """
                INSERT INTO document_chunks
                (chunk_id, document_path, chunk_index, text, embedding_text,
                 heading_path_json, start_char, end_char, start_line, end_line,
                 source_hash, estimated_tokens, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chunk.chunk_id,
                    rel,
                    chunk_index,
                    chunk.text,
                    chunk.embedding_text,
                    json.dumps(list(chunk.heading_path), ensure_ascii=False),
                    chunk.start_char,
                    chunk.end_char,
                    chunk.start_line,
                    chunk.end_line,
                    chunk.source_hash,
                    chunk.estimated_tokens,
                    json.dumps(chunk.metadata, ensure_ascii=False, sort_keys=True),
                ),
            )
            conn.execute(
                """
                INSERT INTO document_chunks_fts
                (embedding_text, document_path, chunk_id)
                VALUES (?, ?, ?)
                """,
                (chunk.embedding_text, rel, chunk.chunk_id),
            )
            chunk_count += 1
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
    backlinks_text = json.dumps(backlinks, indent=2, sort_keys=True)
    backlinks_hash = hashlib.sha256(backlinks_text.encode("utf-8")).hexdigest()
    conn.execute(
        "INSERT INTO catalog_metadata(key, value_json) VALUES (?, ?)",
        ("backlinks_sha256", json.dumps(backlinks_hash)),
    )
    conn.commit()
    conn.close()
    staged_backlinks_path.write_bytes(backlinks_text.encode("utf-8"))
    publish_catalog_artifacts(
        index_dir=index_dir,
        staged_catalog_path=staged_catalog_path,
        staged_backlinks_path=staged_backlinks_path,
        catalog_path=catalog_path,
        backlinks_path=index_dir / "backlinks.json",
    )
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
        "document_chunks": chunk_count,
        "relationship_assertions": assertion_count,
        "catalog": to_posix_path(catalog_path),
        "link_issues": link_issues,
    }
    if explain:
        result["operation"] = reporter.explanation()
    return result


def publish_catalog_artifacts(
    *,
    index_dir: Path,
    staged_catalog_path: Path,
    staged_backlinks_path: Path,
    catalog_path: Path,
    backlinks_path: Path,
) -> None:
    """Publish catalog and backlink files with rollback after replacement errors."""

    publication_id = uuid.uuid4().hex
    backup_catalog = index_dir / f".catalog-backup-{publication_id}.sqlite"
    backup_backlinks = index_dir / f".backlinks-backup-{publication_id}.json"
    catalog_published = False
    backlinks_published = False
    try:
        if catalog_path.exists():
            os.replace(catalog_path, backup_catalog)
        if backlinks_path.exists():
            os.replace(backlinks_path, backup_backlinks)
        os.replace(staged_catalog_path, catalog_path)
        catalog_published = True
        os.replace(staged_backlinks_path, backlinks_path)
        backlinks_published = True
    except Exception:
        if backlinks_published:
            backlinks_path.unlink(missing_ok=True)
        if catalog_published:
            catalog_path.unlink(missing_ok=True)
        if backup_catalog.exists():
            os.replace(backup_catalog, catalog_path)
        if backup_backlinks.exists():
            os.replace(backup_backlinks, backlinks_path)
        raise
    finally:
        for backup, target in (
            (backup_catalog, catalog_path),
            (backup_backlinks, backlinks_path),
        ):
            if target.exists():
                try:
                    backup.unlink()
                except FileNotFoundError:
                    pass


def search_document_chunks(
    conn: sqlite3.Connection,
    query: str,
    scope: str,
    limit: int,
    *,
    max_per_path: int = 2,
) -> list[sqlite3.Row]:
    """Find lexical source-passage matches in the catalog.

    The rows include exact passage coordinates, the FTS rank, and joined
    document fields. A lower ``fts_rank`` value is more relevant.

    Args:
        conn: Open catalog connection.
        query: User search text.
        scope: Required document scope.
        limit: Maximum number of passage rows.
        max_per_path: Maximum returned passages for one document path.

    Returns:
        Passage rows in FTS rank and source order.
    """

    if limit <= 0 or max_per_path <= 0:
        return []
    terms = [term for term in re.findall(r"\w+", query, flags=re.UNICODE) if term]
    if not terms:
        return []
    match = " OR ".join(f'"{term}"' for term in terms)
    try:
        return conn.execute(
            """
            WITH matches AS (
              SELECT
                c.chunk_id,
                c.document_path AS path,
                c.chunk_index,
                c.text,
                c.embedding_text,
                c.heading_path_json,
                c.start_char,
                c.end_char,
                c.start_line,
                c.end_line,
                c.source_hash,
                c.estimated_tokens,
                c.metadata_json,
                d.id AS document_id,
                d.title,
                d.type,
                d.scope,
                d.status,
                d.sensitivity,
                bm25(document_chunks_fts) AS fts_rank
              FROM document_chunks_fts
              JOIN document_chunks c
                ON c.chunk_id = document_chunks_fts.chunk_id
              JOIN documents d
                ON d.path = c.document_path
              WHERE document_chunks_fts MATCH ? AND d.scope = ?
            ),
            ranked AS (
              SELECT
                matches.*,
                ROW_NUMBER() OVER (
                  PARTITION BY path
                  ORDER BY fts_rank, chunk_index
                ) AS path_rank
              FROM matches
            )
            SELECT *
            FROM ranked
            WHERE path_rank <= ?
            ORDER BY fts_rank, path, chunk_index
            LIMIT ?
            """,
            (match, scope, max_per_path, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []


def catalog_index_configuration(config: dict[str, Any]) -> dict[str, Any]:
    """Return configuration values that affect catalog contents."""

    return {
        "chunker": CHUNKER_NAME,
        "chunker_version": CHUNKER_VERSION,
        "passages": passage_config(config),
        "vault_scope": str(config.get("vault", {}).get("scope") or ""),
    }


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

    root = root.resolve()
    denied = config.get("access", {}).get("denied_paths", [])
    excluded = config.get("access", {}).get("excluded_from_index", [])
    files: list[Path] = []
    for base in ["index.md", "log.md", "wiki", "raw"]:
        start = root / base
        if is_link_or_junction(start):
            continue
        if start.is_file():
            candidates = [start]
        elif start.is_dir():
            candidates = []
            for directory, names, filenames in os.walk(start, followlinks=False):
                directory_path = Path(directory)
                names[:] = [
                    name
                    for name in names
                    if not is_link_or_junction(directory_path / name)
                ]
                candidates.extend(
                    directory_path / name
                    for name in filenames
                    if Path(name).suffix.lower() == ".md"
                )
        else:
            candidates = []
        for path in candidates:
            if not is_safe_index_path(root, path):
                continue
            rel = to_posix_path(path.relative_to(root))
            resolved_rel = to_posix_path(path.resolve(strict=True).relative_to(root))
            if (
                is_denied_path(rel, excluded)
                or is_denied_path(rel, denied)
                or is_denied_path(resolved_rel, excluded)
                or is_denied_path(resolved_rel, denied)
            ):
                continue
            if path.name.upper() == "README.MD":
                continue
            files.append(path)
    return sorted(files)


def is_safe_index_path(root: Path, path: Path) -> bool:
    """Return whether a source file is regular, in-vault, and free of links."""

    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    current = root
    for part in relative.parts:
        current = current / part
        if is_link_or_junction(current):
            return False
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return False
    return resolved.is_file()


def is_link_or_junction(path: Path) -> bool:
    """Return whether a path is a symbolic link or Windows junction.

    ``Path.is_junction`` is available in Python 3.12 and later. The reparse-tag
    fallback keeps the same protection on supported older Python versions.
    """

    try:
        if path.is_symlink():
            return True
        junction_check = getattr(path, "is_junction", None)
        if callable(junction_check) and junction_check():
            return True
        file_status = os.lstat(path)
    except (OSError, RuntimeError):
        return False
    reparse_tag = int(getattr(file_status, "st_reparse_tag", 0) or 0)
    mount_point_tag = int(getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003))
    return reparse_tag == mount_point_tag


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


def catalog_content_errors(
    conn: sqlite3.Connection,
    root: Path,
    config: dict[str, Any],
) -> list[dict[str, str]]:
    """Compare every generated catalog row with current Markdown sources."""

    catalog_path = to_posix_path(root / ".generated" / "indexes" / "catalog.sqlite")
    documents: list[dict[str, Any]] = []
    expected_document_rows: list[tuple[Any, ...]] = []
    expected_document_fts: list[tuple[Any, ...]] = []
    expected_chunk_rows: list[tuple[Any, ...]] = []
    expected_chunk_fts: list[tuple[Any, ...]] = []
    expected_aliases: set[tuple[Any, ...]] = set()
    expected_sources: set[tuple[Any, ...]] = set()

    for path in iter_indexable_markdown(root, config):
        rel = to_posix_path(path.relative_to(root))
        frontmatter, body = read_markdown(path)
        file_hash = sha256_file(path)
        document_id = str(frontmatter.get("id") or rel)
        title = title_from_markdown(path, frontmatter, body)
        document_type = str(frontmatter.get("type") or "note")
        scope = str(frontmatter.get("scope") or config.get("vault", {}).get("scope", "personal"))
        status = value_or_none(frontmatter.get("status"))
        sensitivity = value_or_none(frontmatter.get("sensitivity"))
        document = {
            "id": document_id,
            "path": rel,
            "sha256": file_hash,
            "title": title,
            "type": document_type,
            "scope": scope,
            "frontmatter": frontmatter,
            "body": body,
        }
        documents.append(document)
        expected_document_rows.append(
            (
                document_id,
                rel,
                file_hash,
                title,
                document_type,
                scope,
                status,
                sensitivity,
                value_or_none(frontmatter.get("created")),
                value_or_none(frontmatter.get("updated")),
                value_or_none(frontmatter.get("last_verified")),
                value_or_none(frontmatter.get("review_after")),
                json.dumps(frontmatter, sort_keys=True),
                body,
            )
        )
        expected_document_fts.append(
            (title, body, rel, document_type, scope, status, sensitivity)
        )
        chunk_metadata = {
            "document_type": document_type,
            "document_status": status,
            "scope": scope,
            "sensitivity": sensitivity,
        }
        for chunk_index, chunk in enumerate(
            chunk_markdown(
                body,
                path=rel,
                title=title,
                source_hash=file_hash,
                metadata=chunk_metadata,
                config=config,
            )
        ):
            expected_chunk_rows.append(
                (
                    chunk.chunk_id,
                    rel,
                    chunk_index,
                    chunk.text,
                    chunk.embedding_text,
                    json.dumps(list(chunk.heading_path), ensure_ascii=False),
                    chunk.start_char,
                    chunk.end_char,
                    chunk.start_line,
                    chunk.end_line,
                    chunk.source_hash,
                    chunk.estimated_tokens,
                    json.dumps(chunk.metadata, ensure_ascii=False, sort_keys=True),
                )
            )
            expected_chunk_fts.append((chunk.embedding_text, rel, chunk.chunk_id))
        for alias in frontmatter.get("aliases") or []:
            expected_aliases.add((str(alias), document_id, rel))
        if document_type == "source":
            expected_sources.add(
                (
                    document_id,
                    rel,
                    str(frontmatter.get("hash") or file_hash),
                    value_or_none(frontmatter.get("source_type")),
                    value_or_none(frontmatter.get("imported_at")),
                    sensitivity,
                )
            )

    documents_by_id = {str(document["id"]): document for document in documents}
    documents_by_path = {str(document["path"]): document for document in documents}
    expected_assertions: list[tuple[Any, ...]] = []
    expected_assertion_fts: list[tuple[Any, ...]] = []
    for document in documents:
        rel = str(document["path"])
        frontmatter = document["frontmatter"]
        for relationship in relationship_records(rel, frontmatter.get("relationships") or []):
            target_value = str(relationship["target"])
            target_document = documents_by_id.get(target_value) or documents_by_path.get(target_value)
            target_path = str(target_document["path"]) if target_document else target_value
            target_title = str(target_document["title"]) if target_document else ""
            target_aliases = " ".join(
                str(item)
                for item in (target_document or {}).get("frontmatter", {}).get("aliases", [])
            )
            assertion = (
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
            expected_assertions.append(assertion)
            expected_assertion_fts.append(
                (
                    assertion[8] or "",
                    assertion[3],
                    assertion[4],
                    assertion[6] or "",
                    assertion[7] or "",
                    rel,
                    document["scope"],
                    relationship["relationship_id"],
                )
            )

    comparisons = [
        (
            "invalid_catalog_document",
            "Catalog document content or metadata does not match current Markdown.",
            expected_document_rows,
            conn.execute(
                """
                SELECT id, path, sha256, title, type, scope, status, sensitivity,
                       created, updated, last_verified, review_after,
                       frontmatter_json, body_text
                FROM documents
                """
            ).fetchall(),
        ),
        (
            "invalid_catalog_chunk",
            "Catalog passage coverage or provenance does not match current Markdown.",
            expected_chunk_rows,
            conn.execute(
                """
                SELECT chunk_id, document_path, chunk_index, text, embedding_text,
                       heading_path_json, start_char, end_char, start_line, end_line,
                       source_hash, estimated_tokens, metadata_json
                FROM document_chunks
                """
            ).fetchall(),
        ),
        (
            "invalid_catalog_relationship",
            "Catalog relationship assertions do not match current Markdown.",
            expected_assertions,
            conn.execute(
                """
                SELECT relationship_id, source_path, source_scope, predicate, target,
                       target_path, target_title, target_aliases, statement, evidence,
                       confidence, valid_from, valid_to, recorded_at, status, supersedes
                FROM relationship_assertions
                """
            ).fetchall(),
        ),
        (
            "invalid_catalog_metadata",
            "Catalog aliases do not match current Markdown metadata.",
            list(expected_aliases),
            conn.execute("SELECT alias, entity_id, path FROM aliases").fetchall(),
        ),
        (
            "invalid_catalog_metadata",
            "Catalog source metadata does not match current Markdown.",
            list(expected_sources),
            conn.execute(
                "SELECT source_id, path, sha256, source_type, imported_at, sensitivity FROM sources"
            ).fetchall(),
        ),
        (
            "invalid_catalog_fts",
            "Document full-text rows do not map one-to-one to catalog documents.",
            expected_document_fts,
            conn.execute(
                "SELECT title, body_text, path, type, scope, status, sensitivity FROM documents_fts"
            ).fetchall(),
        ),
        (
            "invalid_catalog_fts",
            "Passage full-text rows do not map one-to-one to catalog passages.",
            expected_chunk_fts,
            conn.execute(
                "SELECT embedding_text, document_path, chunk_id FROM document_chunks_fts"
            ).fetchall(),
        ),
        (
            "invalid_catalog_fts",
            "Relationship full-text rows do not map one-to-one to assertions.",
            expected_assertion_fts,
            conn.execute(
                """
                SELECT statement, predicate, target, target_title, target_aliases,
                       source_path, source_scope, relationship_id
                FROM relationship_assertions_fts
                """
            ).fetchall(),
        ),
    ]
    errors: list[dict[str, str]] = []
    for code, message, expected, actual in comparisons:
        if Counter(expected) != Counter(tuple(row) for row in actual):
            errors.append({"code": code, "path": catalog_path, "message": message})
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
    config = load_config(root)
    catalog_path = root / ".generated" / "indexes" / "catalog.sqlite"
    if not catalog_path.exists():
        return {"status": "fail", "errors": [{"code": "missing_index", "path": str(catalog_path), "message": "Catalog index is missing."}]}
    try:
        conn = sqlite3.connect(catalog_path)
        try:
            rows = conn.execute("SELECT path, sha256 FROM documents").fetchall()
            schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            stored_configuration: dict[str, Any] | None = None
            chunk_count: int | None = None
            chunk_fts_count: int | None = None
            invalid_chunk_count: int | None = None
            invalid_chunk_line_count: int | None = None
            content_errors: list[dict[str, str]] = []
            stored_backlinks_hash: str | None = None
            if schema_version == CATALOG_SCHEMA_VERSION:
                metadata_row = conn.execute(
                    "SELECT value_json FROM catalog_metadata WHERE key = 'configuration'"
                ).fetchone()
                if metadata_row is not None:
                    try:
                        parsed_configuration = json.loads(str(metadata_row[0]))
                    except json.JSONDecodeError:
                        parsed_configuration = None
                    if isinstance(parsed_configuration, dict):
                        stored_configuration = parsed_configuration
                backlinks_metadata = conn.execute(
                    "SELECT value_json FROM catalog_metadata WHERE key = 'backlinks_sha256'"
                ).fetchone()
                if backlinks_metadata is not None:
                    try:
                        parsed_backlinks_hash = json.loads(str(backlinks_metadata[0]))
                    except json.JSONDecodeError:
                        parsed_backlinks_hash = None
                    if isinstance(parsed_backlinks_hash, str):
                        stored_backlinks_hash = parsed_backlinks_hash
                chunk_count = int(conn.execute("SELECT COUNT(*) FROM document_chunks").fetchone()[0])
                chunk_fts_count = int(conn.execute("SELECT COUNT(*) FROM document_chunks_fts").fetchone()[0])
                invalid_chunk_count = int(
                    conn.execute(
                        """
                        SELECT COUNT(*)
                        FROM document_chunks c
                        LEFT JOIN documents d ON d.path = c.document_path
                        WHERE d.path IS NULL
                           OR c.source_hash != d.sha256
                           OR c.start_char < 0
                           OR c.end_char <= c.start_char
                           OR c.end_char > length(d.body_text)
                           OR c.start_line < 1
                           OR c.end_line < c.start_line
                           OR c.text != substr(d.body_text, c.start_char + 1, c.end_char - c.start_char)
                        """
                    ).fetchone()[0]
                )
                invalid_chunk_line_count = 0
                for chunk_row in conn.execute(
                    """
                    SELECT c.start_char, c.start_line, c.end_line, c.text, d.body_text
                    FROM document_chunks c
                    JOIN documents d ON d.path = c.document_path
                    """
                ):
                    start_char, start_line, end_line, chunk_text, body_text = chunk_row
                    expected_start = str(body_text).count("\n", 0, int(start_char)) + 1
                    expected_end = expected_start + str(chunk_text)[:-1].count("\n")
                    if int(start_line) != expected_start or int(end_line) != expected_end:
                        invalid_chunk_line_count += 1
                content_errors = catalog_content_errors(conn, root, config)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {
            "status": "fail",
            "errors": [{"code": "invalid_index", "path": to_posix_path(catalog_path), "message": str(exc)}],
        }
    stored = {str(path): str(file_hash) for path, file_hash in rows}
    current = indexable_file_hashes(root, config)
    errors: list[dict[str, str]] = []
    if schema_version != CATALOG_SCHEMA_VERSION:
        errors.append(
            {
                "code": "outdated_index_schema",
                "path": to_posix_path(catalog_path),
                "message": "Catalog schema is outdated. Rebuild the index.",
            }
        )
    elif chunk_count != chunk_fts_count:
        errors.append(
            {
                "code": "catalog_chunk_count_mismatch",
                "path": to_posix_path(catalog_path),
                "message": "Catalog passage and full-text passage counts differ.",
            }
        )
    if invalid_chunk_count or invalid_chunk_line_count:
        errors.append(
            {
                "code": "invalid_catalog_chunk",
                "path": to_posix_path(catalog_path),
                "message": "Catalog passage text or source coordinates are invalid.",
            }
        )
    errors.extend(content_errors)
    if schema_version == CATALOG_SCHEMA_VERSION and stored_configuration != catalog_index_configuration(config):
        errors.append(
            {
                "code": "stale_catalog_configuration",
                "path": to_posix_path(catalog_path),
                "message": "Catalog passage or scope settings have changed. Rebuild the index.",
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
            backlinks_bytes = backlinks_path.read_bytes()
            json.loads(backlinks_bytes.decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            errors.append(
                {
                    "code": "invalid_backlinks",
                    "path": to_posix_path(backlinks_path),
                    "message": str(exc),
                }
            )
        else:
            actual_backlinks_hash = hashlib.sha256(backlinks_bytes).hexdigest()
            if stored_backlinks_hash != actual_backlinks_hash:
                errors.append(
                    {
                        "code": "catalog_backlinks_mismatch",
                        "path": to_posix_path(backlinks_path),
                        "message": "The backlink artifact does not match the catalog generation.",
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
