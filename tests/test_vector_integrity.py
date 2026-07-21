"""Focused tests for vector index artifact integrity."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

import memory_store.vectors as vectors
from memory_store.scaffold import scaffold_vault
from memory_store.vectors import check_vectors, enable_vector, rebuild_vectors, search_vectors


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """Create a vault with enough content to produce multiple vector chunks."""

    root = scaffold_vault(tmp_path / "vault", "personal", "Personal Memory", init_git=False)
    page = root / "wiki" / "concepts" / "vector-integrity.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        "# Vector Integrity\n\n"
        + ("portable vector integrity content " * 80)
        + "\n\n"
        + ("accelerated vector integrity content " * 80)
        + "\n",
        encoding="utf-8",
    )
    return root


def build_vector_index(vault: Path, backend: str) -> dict[str, Any]:
    """Build a deterministic local vector index.

    Args:
        vault: Vault root.
        backend: Vector backend to configure.

    Returns:
        Successful vector rebuild result.
    """

    enable_vector(vault, backend=backend, embedder="local-hash", dimensions=32)
    rebuilt = rebuild_vectors(vault)
    assert rebuilt["status"] == "ok"
    assert rebuilt["chunks"] >= 2
    return rebuilt


def vector_database(vault: Path) -> Path:
    """Return the generated vector database path.

    Args:
        vault: Vault root.

    Returns:
        Vector SQLite database path.
    """

    return vault / ".generated" / "indexes" / "vector.sqlite"


def error_codes(report: dict[str, Any]) -> set[str]:
    """Return error codes from a vector integrity report.

    Args:
        report: Vector integrity report.

    Returns:
        Set of reported error codes.
    """

    return {str(error["code"]) for error in report.get("errors", [])}


def test_search_rebuilds_truncated_vector_chunks_table(vault: Path) -> None:
    """Reject a shortened portable chunk table and rebuild it before search."""

    rebuilt = build_vector_index(vault, backend="sqlite")
    expected_chunks = int(rebuilt["manifest"]["chunks"])
    db_path = vector_database(vault)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DELETE FROM vector_chunks WHERE id = (SELECT MAX(id) FROM vector_chunks)")
        conn.commit()

    report = check_vectors(vault)

    assert report["status"] == "fail"
    assert "vector_chunk_count_mismatch" in error_codes(report)

    result = search_vectors(vault, "portable vector integrity", limit=5)

    assert result["status"] == "ok"
    assert check_vectors(vault)["status"] == "pass"
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM vector_chunks").fetchone()[0] == expected_chunks


def test_search_rebuilds_corrupt_vector_database(vault: Path) -> None:
    """Reject a corrupt SQLite database and rebuild it before search."""

    rebuilt = build_vector_index(vault, backend="sqlite")
    expected_chunks = int(rebuilt["manifest"]["chunks"])
    db_path = vector_database(vault)
    db_path.write_bytes(b"not a sqlite database")

    report = check_vectors(vault)

    assert report["status"] == "fail"
    assert "invalid_vector_index" in error_codes(report)

    result = search_vectors(vault, "portable vector integrity", limit=5)

    assert result["status"] == "ok"
    assert check_vectors(vault)["status"] == "pass"
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM vector_chunks").fetchone()[0] == expected_chunks


def test_search_rebuilds_invalid_vector_chunks_artifact(vault: Path) -> None:
    """Reject a truncated chunk JSON artifact and rebuild it before search."""

    rebuilt = build_vector_index(vault, backend="sqlite")
    expected_chunks = int(rebuilt["manifest"]["chunks"])
    chunks_path = vault / ".generated" / "indexes" / "vector_chunks.json"
    chunks_path.write_text('{"chunks": [', encoding="utf-8")

    report = check_vectors(vault)

    assert report["status"] == "fail"
    assert "invalid_vector_chunks" in error_codes(report)

    result = search_vectors(vault, "portable vector integrity", limit=5)

    assert result["status"] == "ok"
    assert check_vectors(vault)["status"] == "pass"
    chunks = json.loads(chunks_path.read_text(encoding="utf-8"))["chunks"]
    assert len(chunks) == expected_chunks


def test_search_rebuilds_an_older_vector_schema(vault: Path) -> None:
    """Treat pre-assertion vector artifacts as disposable stale indexes."""

    build_vector_index(vault, backend="sqlite")
    manifest_path = vault / ".generated" / "indexes" / "vector-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.pop("schema_version")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    report = check_vectors(vault)

    assert report["status"] == "fail"
    assert "stale_vector_schema" in error_codes(report)
    assert search_vectors(vault, "portable vector integrity", limit=5)["status"] == "ok"
    assert check_vectors(vault)["status"] == "pass"


def test_search_rebuilds_truncated_sqlite_vec_table(vault: Path) -> None:
    """Reject a shortened sqlite-vec table and rebuild it before search."""

    pytest.importorskip("sqlite_vec")
    rebuilt = build_vector_index(vault, backend="sqlite-vec")
    if not rebuilt["manifest"]["sqlite_vec"]:
        pytest.skip("sqlite-vec could not be loaded by SQLite")
    expected_chunks = int(rebuilt["manifest"]["chunks"])
    db_path = vector_database(vault)
    with closing(sqlite3.connect(db_path)) as conn:
        assert vectors.load_sqlite_vec(conn)
        rowid = conn.execute("SELECT MAX(id) FROM vector_chunks").fetchone()[0]
        conn.execute("DELETE FROM vec_chunks WHERE rowid = ?", (rowid,))
        conn.commit()

    report = check_vectors(vault)

    assert report["status"] == "fail"
    assert "sqlite_vec_chunk_count_mismatch" in error_codes(report)

    result = search_vectors(vault, "accelerated vector integrity", limit=5)

    assert result["status"] == "ok"
    assert result["manifest"]["sqlite_vec"] is True
    assert check_vectors(vault)["status"] == "pass"
    with closing(sqlite3.connect(db_path)) as conn:
        assert vectors.load_sqlite_vec(conn)
        assert conn.execute("SELECT COUNT(*) FROM vec_chunks").fetchone()[0] == expected_chunks
