"""Focused tests for vector index artifact integrity."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

import memory_store.vectors as vectors
from memory_store.config import load_config, save_config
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


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("missing", "expected"),
        ("extra", "expected"),
        ("wrong-dimensions", "dimensions"),
        ("nan", "non-finite"),
        ("text", "non-finite or non-numeric"),
    ],
)
def test_rebuild_rejects_invalid_embedding_provider_output(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    message: str,
) -> None:
    """Reject malformed provider batches before any vector artifact is published."""

    class InvalidProvider:
        name = "invalid"
        model = "invalid-v1"
        dimensions = 8

        def encode(self, texts: list[str]) -> list[list[float]]:
            count = len(texts)
            if failure == "missing":
                return [[0.0] * 8 for _ in range(max(0, count - 1))]
            if failure == "extra":
                return [[0.0] * 8 for _ in range(count + 1)]
            if failure == "wrong-dimensions":
                return [[0.0] * 7 for _ in texts]
            if failure == "nan":
                return [[float("nan")] * 8 for _ in texts]
            return [["invalid", *([0.0] * 7)] for _ in texts]  # type: ignore[list-item]

    enable_vector(vault, backend="sqlite", embedder="local-hash", dimensions=8)
    monkeypatch.setattr(vectors, "embedding_provider", lambda _config: InvalidProvider())

    with pytest.raises(RuntimeError, match=message):
        rebuild_vectors(vault)

    index_dir = vault / ".generated" / "indexes"
    assert not vector_database(vault).exists()
    assert not [path for path in index_dir.iterdir() if path.name.startswith(".vector-")]


def test_search_rejects_invalid_query_embedding(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not rank results when the query provider returns a non-finite vector."""

    build_vector_index(vault, backend="sqlite")

    class InvalidQueryProvider:
        name = "local-hash"
        model = "local-hash-v1"
        dimensions = 32

        def encode(self, texts: list[str]) -> list[list[float]]:
            return [[float("inf")] * 32 for _ in texts]

    monkeypatch.setattr(vectors, "embedding_provider", lambda _config: InvalidQueryProvider())

    with pytest.raises(RuntimeError, match="non-finite"):
        search_vectors(vault, "portable vector integrity", limit=5)


def test_vector_check_has_quick_and_deep_integrity_levels(vault: Path) -> None:
    """Reserve full row validation for explicit deep vector checks."""

    build_vector_index(vault, backend="sqlite")
    with closing(sqlite3.connect(vector_database(vault))) as conn:
        conn.execute("UPDATE vector_chunks SET embedding_json = 'invalid' WHERE id = 1")
        conn.commit()

    assert check_vectors(vault, deep=False)["status"] == "pass"
    report = check_vectors(vault)
    assert report["status"] == "fail"
    assert "invalid_vector_embedding" in error_codes(report)


def test_search_rebuilds_same_count_tampered_passage_text(vault: Path) -> None:
    """Verify selected vector evidence against current Markdown before return."""

    build_vector_index(vault, backend="sqlite")
    with closing(sqlite3.connect(vector_database(vault))) as conn:
        conn.execute(
            "UPDATE vector_chunks SET text = 'INJECTED GENERATED TEXT' "
            "WHERE id = (SELECT MIN(id) FROM vector_chunks "
            "WHERE chunk_kind = 'document' AND path = 'wiki/concepts/vector-integrity.md' "
            "AND text LIKE '%portable%')"
        )
        conn.commit()

    assert check_vectors(vault, deep=False)["status"] == "pass"
    result = search_vectors(vault, "portable vector integrity", limit=5)

    assert result["rebuilt"] is True
    assert all("INJECTED GENERATED TEXT" not in item["snippet"] for item in result["results"])
    assert check_vectors(vault)["status"] == "pass"


def test_search_rebuilds_tampered_relationship_text(vault: Path) -> None:
    """Verify standalone relationship-vector text against current frontmatter."""

    page = vault / "wiki" / "concepts" / "relationship.md"
    page.write_text(
        "---\n"
        "id: relationship_source\n"
        "title: Relationship source\n"
        "type: concept\n"
        "scope: personal\n"
        "relationships:\n"
        "  -\n"
        "    relationship_id: rel_integrity\n"
        "    predicate: SUPPORTS\n"
        "    target: wiki/concepts/vector-integrity.md\n"
        "    statement: Calibrated relationship integrity evidence.\n"
        "---\n"
        "# Relationship source\n",
        encoding="utf-8",
    )
    build_vector_index(vault, backend="sqlite")
    with closing(sqlite3.connect(vector_database(vault))) as conn:
        conn.execute(
            "UPDATE vector_chunks SET text = 'INJECTED RELATIONSHIP TEXT' "
            "WHERE relationship_id = 'rel_integrity'"
        )
        conn.commit()

    result = search_vectors(vault, "calibrated relationship integrity evidence", limit=10)

    matching = [item for item in result["results"] if item["relationship_id"] == "rel_integrity"]
    assert result["rebuilt"] is True
    assert matching
    assert "Calibrated relationship integrity evidence." in matching[0]["snippet"]
    assert "INJECTED" not in matching[0]["snippet"]


def test_rebuild_excludes_wrong_scope_text_before_provider(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not send a wrong-scope page to any configured embedding provider."""

    wrong_scope = vault / "wiki" / "concepts" / "other-scope.md"
    wrong_scope.write_text(
        "---\nscope: another-team\n---\n# Other scope\n\nREMOTE_SCOPE_SENTINEL\n",
        encoding="utf-8",
    )
    captured: list[str] = []

    class RecordingProvider:
        name = "local-hash"
        model = "local-hash-v1"
        dimensions = 32

        def encode(self, texts: list[str]) -> list[list[float]]:
            captured.extend(texts)
            return vectors.LocalHashEmbeddingProvider(32).encode(texts)

    enable_vector(vault, backend="sqlite", embedder="local-hash", dimensions=32)
    monkeypatch.setattr(vectors, "embedding_provider", lambda _config: RecordingProvider())

    rebuild_vectors(vault)

    assert captured
    assert all("REMOTE_SCOPE_SENTINEL" not in text for text in captured)


def test_vector_candidate_pool_expands_for_per_path_diversity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reach another document when one path fills the first vector pool."""

    dominant = [
        (1.0 - index / 1000, {"path": "wiki/dominant.md", "scope": "team"})
        for index in range(200)
    ]
    other = (0.1, {"path": "wiki/other.md", "scope": "team"})
    calls: list[int] = []

    def fake_rows(
        db_path: Path,
        manifest: dict[str, Any],
        query_vector: list[float],
        candidate_count: int,
    ) -> list[tuple[float, Any]]:
        del db_path, manifest, query_vector
        calls.append(candidate_count)
        return [*dominant, other][:candidate_count]

    monkeypatch.setattr(vectors, "search_vector_rows", fake_rows)

    selected = vectors.adaptive_vector_rows(
        tmp_path / "unused.sqlite",
        {"chunks": 201},
        [1.0],
        200,
        denied=[],
        excluded=[],
        scope="team",
        filters=None,
        max_per_path=1,
        limit=2,
    )

    assert calls == [200, 201]
    assert [row["path"] for _, row in selected] == ["wiki/dominant.md", "wiki/other.md"]


def test_vector_scope_change_marks_published_index_stale(vault: Path) -> None:
    """Include the vault scope in the source-vector freshness contract."""

    build_vector_index(vault, backend="sqlite")
    config = load_config(vault)
    config["vault"]["scope"] = "another-team"
    save_config(vault, config)

    report = check_vectors(vault, deep=False)

    assert report["status"] == "fail"
    assert "stale_vector_configuration" in error_codes(report)


def test_rebuild_removes_staged_database_after_write_failure(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Close and remove the staged SQLite database after a write failure."""

    enable_vector(vault, backend="sqlite", embedder="local-hash", dimensions=32)
    create_tables = vectors.create_vector_tables

    def fail_after_create(conn: sqlite3.Connection) -> None:
        create_tables(conn)
        raise RuntimeError("injected write failure")

    monkeypatch.setattr(vectors, "create_vector_tables", fail_after_create)

    with pytest.raises(RuntimeError, match="injected write failure"):
        rebuild_vectors(vault)

    index_dir = vault / ".generated" / "indexes"
    assert not vector_database(vault).exists()
    assert not [path for path in index_dir.iterdir() if path.name.startswith(".vector-")]
