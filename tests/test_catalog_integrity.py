"""Catalog provenance, publication, path safety, and passage diversity tests."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

import memory_store.indexer as indexer
import memory_store.retrieval as retrieval
from memory_store.config import load_config
from memory_store.indexer import (
    check_index,
    iter_indexable_markdown,
    rebuild_index,
    search_document_chunks,
)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """Create a small vault with document, relationship, and alias metadata."""

    root = tmp_path / "vault"
    wiki = root / "wiki"
    wiki.mkdir(parents=True)
    (root / "memory.yaml").write_text(
        "vault:\n"
        "  scope: team\n"
        "access:\n"
        "  denied_paths: []\n"
        "  excluded_from_index: []\n",
        encoding="utf-8",
    )
    (wiki / "target.md").write_text(
        "---\n"
        "id: target\n"
        "title: Target\n"
        "type: project\n"
        "scope: team\n"
        "status: active\n"
        "sensitivity: internal\n"
        "aliases:\n"
        "  - Destination\n"
        "---\n"
        "# Target\n\nTarget evidence.\n",
        encoding="utf-8",
    )
    (wiki / "source.md").write_text(
        "---\n"
        "id: source\n"
        "title: Source\n"
        "type: project\n"
        "scope: team\n"
        "status: active\n"
        "sensitivity: internal\n"
        "aliases:\n"
        "  - Origin\n"
        "relationships:\n"
        "  - relationship_id: relationship_source_target\n"
        "    predicate: DEPENDS_ON\n"
        "    target: target\n"
        "    statement: Source depends on Target.\n"
        "    evidence: wiki/source.md\n"
        "    confidence: high\n"
        "    valid_from: 2026-01-01\n"
        "    valid_to: null\n"
        "    recorded_at: 2026-01-01\n"
        "    status: active\n"
        "    supersedes: null\n"
        "---\n"
        "# Source\n\nSource evidence.\n",
        encoding="utf-8",
    )
    return root


def error_codes(report: dict[str, Any]) -> set[str]:
    """Return error codes from a catalog check."""

    return {str(error["code"]) for error in report.get("errors", [])}


def catalog_path(vault: Path) -> Path:
    """Return the generated catalog path."""

    return vault / ".generated" / "indexes" / "catalog.sqlite"


def test_check_detects_coherent_document_metadata_tampering(vault: Path) -> None:
    """Compare catalog metadata to Markdown even when related tables agree."""

    rebuild_index(vault)
    with closing(sqlite3.connect(catalog_path(vault))) as conn:
        frontmatter = json.loads(
            conn.execute(
                "SELECT frontmatter_json FROM documents WHERE path = 'wiki/source.md'"
            ).fetchone()[0]
        )
        frontmatter["title"] = "Changed Source"
        frontmatter["status"] = "changed"
        conn.execute(
            """
            UPDATE documents
            SET title = ?, status = ?, frontmatter_json = ?
            WHERE path = 'wiki/source.md'
            """,
            ("Changed Source", "changed", json.dumps(frontmatter, sort_keys=True)),
        )
        conn.execute(
            """
            UPDATE documents_fts
            SET title = ?, status = ?
            WHERE path = 'wiki/source.md'
            """,
            ("Changed Source", "changed"),
        )
        rows = conn.execute(
            "SELECT chunk_id, embedding_text, metadata_json FROM document_chunks WHERE document_path = 'wiki/source.md'"
        ).fetchall()
        for chunk_id, embedding_text, metadata_json in rows:
            metadata = json.loads(metadata_json)
            metadata["document_status"] = "changed"
            changed_embedding = str(embedding_text).replace("Document: Source", "Document: Changed Source")
            conn.execute(
                "UPDATE document_chunks SET embedding_text = ?, metadata_json = ? WHERE chunk_id = ?",
                (changed_embedding, json.dumps(metadata, sort_keys=True), chunk_id),
            )
            conn.execute(
                "UPDATE document_chunks_fts SET embedding_text = ? WHERE chunk_id = ?",
                (changed_embedding, chunk_id),
            )
        conn.commit()

    report = check_index(vault)

    assert report["status"] == "fail"
    assert "invalid_catalog_document" in error_codes(report)
    assert "invalid_catalog_chunk" in error_codes(report)


def test_check_detects_coherent_relationship_tampering(vault: Path) -> None:
    """Compare relationship rows with their current frontmatter assertions."""

    rebuild_index(vault)
    with closing(sqlite3.connect(catalog_path(vault))) as conn:
        conn.execute(
            "UPDATE relationship_assertions SET statement = 'Changed statement.'"
        )
        conn.execute(
            "UPDATE relationship_assertions_fts SET statement = 'Changed statement.'"
        )
        conn.commit()

    report = check_index(vault)

    assert report["status"] == "fail"
    assert "invalid_catalog_relationship" in error_codes(report)


def test_check_detects_paired_passage_deletion_and_fts_tampering(vault: Path) -> None:
    """Detect missing passage coverage even when passage and FTS counts agree."""

    rebuild_index(vault)
    with closing(sqlite3.connect(catalog_path(vault))) as conn:
        chunk_id = str(
            conn.execute(
                "SELECT chunk_id FROM document_chunks WHERE document_path = 'wiki/source.md' LIMIT 1"
            ).fetchone()[0]
        )
        conn.execute("DELETE FROM document_chunks WHERE chunk_id = ?", (chunk_id,))
        conn.execute("DELETE FROM document_chunks_fts WHERE chunk_id = ?", (chunk_id,))
        conn.commit()

    report = check_index(vault)

    assert report["status"] == "fail"
    assert "invalid_catalog_chunk" in error_codes(report)

    rebuild_index(vault)
    with closing(sqlite3.connect(catalog_path(vault))) as conn:
        chunk_id = str(
            conn.execute("SELECT chunk_id FROM document_chunks_fts LIMIT 1").fetchone()[0]
        )
        conn.execute(
            "UPDATE document_chunks_fts SET embedding_text = 'coherent count, wrong content' WHERE chunk_id = ?",
            (chunk_id,),
        )
        conn.commit()

    report = check_index(vault)

    assert report["status"] == "fail"
    assert "invalid_catalog_fts" in error_codes(report)


def test_rebuild_closes_and_removes_staging_files_after_build_failure(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep the published generation and remove staging files after failure."""

    rebuild_index(vault)
    catalog = catalog_path(vault)
    backlinks = vault / ".generated" / "indexes" / "backlinks.json"
    old_catalog = catalog.read_bytes()
    old_backlinks = backlinks.read_bytes()

    def fail_chunking(*args: Any, **kwargs: Any) -> list[Any]:
        del args, kwargs
        raise RuntimeError("injected catalog build failure")

    monkeypatch.setattr(indexer, "chunk_markdown", fail_chunking)

    with pytest.raises(RuntimeError, match="injected catalog build failure"):
        rebuild_index(vault)

    assert catalog.read_bytes() == old_catalog
    assert backlinks.read_bytes() == old_backlinks
    assert not [
        path
        for path in catalog.parent.iterdir()
        if path.name.startswith((".catalog-", ".backlinks-"))
    ]
    with closing(sqlite3.connect(catalog)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 2


def test_publish_failure_restores_the_previous_catalog_pair(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Restore both old artifacts when the second publication replacement fails."""

    rebuild_index(vault)
    catalog = catalog_path(vault)
    backlinks = vault / ".generated" / "indexes" / "backlinks.json"
    old_catalog = catalog.read_bytes()
    old_backlinks = backlinks.read_bytes()
    (vault / "wiki" / "source.md").write_text("# Changed\n\nNew generation.\n", encoding="utf-8")
    real_replace = os.replace
    failed = False

    def fail_second_publication(source: str | Path, target: str | Path) -> None:
        nonlocal failed
        source_path = Path(source)
        target_path = Path(target)
        if (
            not failed
            and source_path.name.startswith(".backlinks-")
            and not source_path.name.startswith(".backlinks-backup-")
            and target_path.name == "backlinks.json"
        ):
            failed = True
            raise OSError("injected backlink publication failure")
        real_replace(source, target)

    monkeypatch.setattr(indexer.os, "replace", fail_second_publication)

    with pytest.raises(OSError, match="injected backlink publication failure"):
        rebuild_index(vault)

    assert failed is True
    assert catalog.read_bytes() == old_catalog
    assert backlinks.read_bytes() == old_backlinks
    assert not [
        path
        for path in catalog.parent.iterdir()
        if path.name.startswith((".catalog-", ".backlinks-"))
    ]


def test_indexing_skips_file_and_directory_symlinks_outside_vault(
    vault: Path,
    tmp_path: Path,
) -> None:
    """Do not resolve or read symlinked Markdown outside the selected vault."""

    external_file = tmp_path / "outside.md"
    external_file.write_text("# Outside\n\nsecret external text\n", encoding="utf-8")
    external_directory = tmp_path / "outside-directory"
    external_directory.mkdir()
    (external_directory / "nested.md").write_text("# Nested outside\n", encoding="utf-8")
    try:
        (vault / "wiki" / "outside.md").symlink_to(external_file)
        (vault / "wiki" / "outside-directory").symlink_to(
            external_directory,
            target_is_directory=True,
        )
    except OSError as exc:
        pytest.skip(f"The test environment cannot create symlinks: {exc}")

    indexed = iter_indexable_markdown(vault, load_config(vault))
    rebuild_index(vault)

    assert all(not path.is_symlink() for path in indexed)
    with closing(sqlite3.connect(catalog_path(vault))) as conn:
        paths = {str(row[0]) for row in conn.execute("SELECT path FROM documents")}
    assert "wiki/outside.md" not in paths
    assert "wiki/outside-directory/nested.md" not in paths


def test_indexing_rejects_simulated_symlink_and_resolved_escape(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise path rejection when the platform cannot create real symlinks."""

    simulated_link = vault / "wiki" / "simulated-link.md"
    simulated_escape = vault / "wiki" / "simulated-escape.md"
    simulated_link.write_text("# Link\n", encoding="utf-8")
    simulated_escape.write_text("# Escape\n", encoding="utf-8")
    outside = tmp_path / "outside-resolved.md"
    outside.write_text("# Outside\n", encoding="utf-8")
    real_is_symlink = Path.is_symlink
    real_resolve = Path.resolve

    def fake_is_symlink(path: Path) -> bool:
        if path == simulated_link:
            return True
        return real_is_symlink(path)

    def fake_resolve(path: Path, strict: bool = False) -> Path:
        if path == simulated_escape:
            return outside
        return real_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    monkeypatch.setattr(Path, "resolve", fake_resolve)

    indexed = iter_indexable_markdown(vault, load_config(vault))
    relative_paths = {path.relative_to(vault).as_posix() for path in indexed}

    assert "wiki/simulated-link.md" not in relative_paths
    assert "wiki/simulated-escape.md" not in relative_paths


def test_indexing_excludes_one_exact_file(vault: Path) -> None:
    """Apply an exact excluded-file path before catalog and vector indexing."""

    config = load_config(vault)
    config["access"]["excluded_from_index"] = ["wiki/source.md"]

    indexed = {
        path.relative_to(vault).as_posix()
        for path in iter_indexable_markdown(vault, config)
    }

    assert "wiki/source.md" not in indexed
    assert "wiki/target.md" in indexed


def test_indexing_rejects_a_simulated_windows_junction(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Do not walk a directory that the platform identifies as a junction."""

    alias = vault / "wiki" / "junction-alias"
    alias.mkdir()
    (alias / "secret.md").write_text("# Secret\n", encoding="utf-8")
    real_is_junction = getattr(Path, "is_junction", None)

    def fake_is_junction(path: Path) -> bool:
        if path == alias:
            return True
        return bool(real_is_junction(path)) if callable(real_is_junction) else False

    monkeypatch.setattr(Path, "is_junction", fake_is_junction, raising=False)

    indexed = {
        path.relative_to(vault).as_posix()
        for path in iter_indexable_markdown(vault, load_config(vault))
    }

    assert "wiki/junction-alias/secret.md" not in indexed


def test_lexical_passage_query_keeps_paths_beyond_one_large_document(tmp_path: Path) -> None:
    """Apply the per-path limit before the global result limit."""

    root = tmp_path / "diverse-vault"
    wiki = root / "wiki"
    wiki.mkdir(parents=True)
    (root / "memory.yaml").write_text(
        "vault:\n"
        "  scope: team\n"
        "retrieval:\n"
        "  chunking:\n"
        "    target_chars: 80\n"
        "    max_chars: 120\n"
        "    target_tokens: 20\n"
        "    max_tokens: 40\n",
        encoding="utf-8",
    )
    dominant = "\n\n".join(
        f"needle needle needle needle needle dominant-{index}"
        for index in range(260)
    )
    (wiki / "dominant.md").write_text(f"# Dominant\n\n{dominant}\n", encoding="utf-8")
    (wiki / "other.md").write_text(
        "# Other\n\nneedle " + ("unrelated " * 30) + "\n",
        encoding="utf-8",
    )
    rebuilt = rebuild_index(root)
    assert rebuilt["document_chunks"] > 200

    conn = sqlite3.connect(catalog_path(root))
    conn.row_factory = sqlite3.Row
    try:
        rows = search_document_chunks(conn, "needle", "team", 5, max_per_path=2)
    finally:
        conn.close()

    paths = [str(row["path"]) for row in rows]
    assert paths.count("wiki/dominant.md") <= 2
    assert "wiki/other.md" in paths


def test_search_closes_catalog_after_any_catalog_phase_failure(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Close the catalog through the general search finally path."""

    rebuild_index(vault)
    connections: list[sqlite3.Connection] = []
    real_connect = sqlite3.connect

    class TrackingConnection(sqlite3.Connection):
        closed = False

        def close(self) -> None:
            self.closed = True
            super().close()

    def tracked_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        kwargs["factory"] = TrackingConnection
        connection = real_connect(*args, **kwargs)
        connections.append(connection)
        return connection

    def fail_passage_search(*args: Any, **kwargs: Any) -> list[Any]:
        del args, kwargs
        raise RuntimeError("injected search failure")

    monkeypatch.setattr(retrieval.sqlite3, "connect", tracked_connect)
    monkeypatch.setattr(retrieval, "check_index", lambda _vault: {"status": "pass", "errors": []})
    monkeypatch.setattr(retrieval, "search_document_chunks", fail_passage_search)

    with pytest.raises(RuntimeError, match="injected search failure"):
        retrieval.search(vault, "Source", mode="full-text")

    assert len(connections) == 1
    assert isinstance(connections[0], TrackingConnection)
    assert connections[0].closed is True
