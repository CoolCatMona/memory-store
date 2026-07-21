"""Local semantic vector indexing and search for memory vaults."""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

from .config import load_config, save_config, to_posix_path
from .env import load_env_file, truthy
from .indexer import indexable_file_hashes, iter_indexable_markdown, source_snapshot_errors
from .locking import vault_operation_lock
from .markdown import read_markdown, title_from_markdown
from .observability import EventSink, OperationReporter, should_report_progress
from .relationships import relationship_records
from .security import is_denied_path

DEFAULT_VECTOR_MODEL = "BAAI/bge-small-en-v1.5"
DEFAULT_VECTOR_BACKEND = "sqlite-vec"
DEFAULT_EMBEDDER = "sentence-transformers"
TEST_EMBEDDER = "local-hash"
VECTOR_SCHEMA_VERSION = 2
REMOTE_EMBEDDERS = {"openai", "azure-openai", "openai-compatible"}
LOCAL_ENDPOINT_EMBEDDERS = {"ollama"}


class EmbeddingProvider(Protocol):
    """Protocol for local embedding providers."""

    name: str
    model: str
    dimensions: int

    def encode(self, texts: list[str]) -> list[list[float]]:
        """Encode text into vectors.

        Args:
            texts: Text inputs to encode.

        Returns:
            One embedding vector per input text.
        """


_EMBEDDING_PROVIDER_CACHE: dict[tuple[Any, ...], EmbeddingProvider] = {}
_EMBEDDING_PROVIDER_CACHE_LOCK = threading.Lock()


@dataclass
class LocalHashEmbeddingProvider:
    """Deterministic local embedding provider for tests and offline smoke checks."""

    dimensions: int = 384
    name: str = TEST_EMBEDDER
    model: str = "local-hash-v1"

    def encode(self, texts: list[str]) -> list[list[float]]:
        """Encode text with a deterministic hashed bag-of-words vector.

        Args:
            texts: Text inputs to encode.

        Returns:
            Normalized vectors.
        """

        return [normalize_vector(hash_embedding(text, self.dimensions)) for text in texts]


class SentenceTransformersProvider:
    """Local SentenceTransformers embedding provider."""

    name = DEFAULT_EMBEDDER

    def __init__(self, model: str = DEFAULT_VECTOR_MODEL) -> None:
        """Load a SentenceTransformers model.

        Args:
            model: SentenceTransformers model name or local model path.

        Raises:
            RuntimeError: If the optional dependency is not installed.
        """

        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise RuntimeError(
                "sentence-transformers is not installed. Install vector extras with `uv tool install .[vector] --force` "
                "or use `--embedder local-hash` for deterministic local smoke tests."
            ) from exc
        self.model = model
        local_only = truthy(os.environ.get("MEMORY_LOCAL_ONLY"))
        try:
            self._model = SentenceTransformer(model, local_files_only=local_only)
        except OSError as exc:
            if local_only:
                raise RuntimeError(
                    f"Embedding model `{model}` is not available in the local cache. Run `mem vector model install {model}` once before using local-only MCP search."
                ) from exc
            raise
        dimension_getter = getattr(self._model, "get_embedding_dimension", None) or self._model.get_sentence_embedding_dimension
        dims = dimension_getter()
        self.dimensions = int(dims) if dims else 0

    def encode(self, texts: list[str]) -> list[list[float]]:
        """Encode text with the configured local model.

        Args:
            texts: Text inputs to encode.

        Returns:
            Normalized vectors.
        """

        vectors = self._model.encode(texts, normalize_embeddings=True)
        return [[float(value) for value in vector] for vector in vectors]


class HttpEmbeddingProvider:
    """Base class for HTTP embedding providers."""

    name = "http"

    def __init__(self, model: str, dimensions: int, base_url: str, api_key: str = "", allow_remote: bool = False) -> None:
        """Initialize a HTTP embedding provider.

        Args:
            model: Embedding model or deployment name.
            dimensions: Expected embedding dimensions.
            base_url: Provider base URL.
            api_key: Optional API key.
            allow_remote: Whether non-localhost endpoints are allowed.
        """

        if not allow_remote and not is_local_url(base_url):
            raise RuntimeError("Remote embedding endpoints are disabled for this vault. Set retrieval.vector.allow_remote: true or MEMORY_STORE_ALLOW_REMOTE_EMBEDDINGS=true.")
        self.model = model
        self.dimensions = dimensions
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    def post_json(self, url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
        """POST JSON to an embedding endpoint.

        Args:
            url: Request URL.
            payload: JSON request payload.
            headers: Optional request headers.

        Returns:
            Parsed JSON response.
        """

        body = json.dumps(payload).encode("utf-8")
        request_headers = {"Content-Type": "application/json", **(headers or {})}
        req = urllib.request.Request(url, data=body, headers=request_headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as response:  # noqa: S310 - user-configured embedding endpoint
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Embedding endpoint request failed: {exc}") from exc


class OllamaEmbeddingProvider(HttpEmbeddingProvider):
    """Local Ollama embedding provider."""

    name = "ollama"

    def encode(self, texts: list[str]) -> list[list[float]]:
        """Encode text with Ollama's local embed API.

        Args:
            texts: Text inputs.

        Returns:
            Normalized vectors.
        """

        payload: dict[str, Any] = {"model": self.model, "input": texts}
        if self.dimensions:
            payload["dimensions"] = self.dimensions
        data = self.post_json(f"{self.base_url}/api/embed", payload)
        embeddings = data.get("embeddings") or []
        return [normalize_vector([float(value) for value in embedding]) for embedding in embeddings]


class OpenAICompatibleEmbeddingProvider(HttpEmbeddingProvider):
    """OpenAI-compatible embedding provider."""

    name = "openai-compatible"

    def encode(self, texts: list[str]) -> list[list[float]]:
        """Encode text with an OpenAI-compatible embeddings endpoint.

        Args:
            texts: Text inputs.

        Returns:
            Normalized vectors.
        """

        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        payload: dict[str, Any] = {"model": self.model, "input": texts}
        if self.dimensions:
            payload["dimensions"] = self.dimensions
        data = self.post_json(f"{self.base_url}/embeddings", payload, headers=headers)
        rows = sorted(data.get("data") or [], key=lambda item: int(item.get("index", 0)))
        return [normalize_vector([float(value) for value in row["embedding"]]) for row in rows]


class AzureOpenAIEmbeddingProvider(OpenAICompatibleEmbeddingProvider):
    """Azure OpenAI embedding provider."""

    name = "azure-openai"

    def __init__(self, deployment: str, dimensions: int, endpoint: str, api_key: str, api_version: str, allow_remote: bool = False) -> None:
        """Initialize an Azure OpenAI embedding provider.

        Args:
            deployment: Azure embedding deployment name.
            dimensions: Expected embedding dimensions.
            endpoint: Azure OpenAI resource endpoint.
            api_key: Azure OpenAI API key.
            api_version: Azure OpenAI API version.
            allow_remote: Whether remote endpoints are allowed.
        """

        super().__init__(deployment, dimensions, endpoint, api_key=api_key, allow_remote=allow_remote)
        self.api_version = api_version or "2024-02-01"

    def encode(self, texts: list[str]) -> list[list[float]]:
        """Encode text with Azure OpenAI embeddings.

        Args:
            texts: Text inputs.

        Returns:
            Normalized vectors.
        """

        deployment = urllib.parse.quote(self.model, safe="")
        version = urllib.parse.quote(self.api_version, safe="")
        url = f"{self.base_url}/openai/deployments/{deployment}/embeddings?api-version={version}"
        payload: dict[str, Any] = {"input": texts}
        if self.dimensions:
            payload["dimensions"] = self.dimensions
        data = self.post_json(url, payload, headers={"api-key": self.api_key})
        rows = sorted(data.get("data") or [], key=lambda item: int(item.get("index", 0)))
        return [normalize_vector([float(value) for value in row["embedding"]]) for row in rows]


@vault_operation_lock("write", "vector.enable")
def enable_vector(
    vault_path: str | Path,
    backend: str = DEFAULT_VECTOR_BACKEND,
    embedder: str = DEFAULT_EMBEDDER,
    model: str | None = None,
    dimensions: int | None = None,
) -> dict[str, Any]:
    """Enable vector search in ``memory.yaml``.

    Args:
        vault_path: Path to the memory vault.
        backend: Vector backend name.
        embedder: Embedding provider name.
        model: Embedding model name or local path.
        dimensions: Optional embedding dimensions override.

    Returns:
        Status dictionary describing the configuration change.
    """

    root = Path(vault_path).resolve()
    config = load_config(root)
    model_name = model or default_model(embedder)
    retrieval = config.setdefault("retrieval", {})
    retrieval["enable_vector"] = True
    retrieval["vector"] = {
        "backend": backend,
        "embedder": embedder,
        "model": model_name,
        "dimensions": int(dimensions if dimensions is not None else default_dimensions(embedder)),
        "chunk_chars": int(retrieval.get("vector", {}).get("chunk_chars", 1200)) if isinstance(retrieval.get("vector"), dict) else 1200,
    }
    save_config(root, config)
    return {"status": "ok", "enabled": True, "backend": backend, "embedder": embedder, "model": model_name}


def install_vector_model(model: str = DEFAULT_VECTOR_MODEL, output_path: str | Path | None = None) -> dict[str, Any]:
    """Download or verify a local SentenceTransformers model.

    Args:
        model: SentenceTransformers model name or local path.
        output_path: Optional directory where the model should be saved.

    Returns:
        Model installation result.
    """

    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as exc:
        raise RuntimeError("sentence-transformers is not installed. Install vector extras with `uv tool install .[vector] --force`.") from exc
    loaded = SentenceTransformer(model)
    if output_path:
        target = Path(output_path).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        loaded.save(str(target))
        location = to_posix_path(target)
    else:
        location = model
    dimension_getter = getattr(loaded, "get_embedding_dimension", None) or loaded.get_sentence_embedding_dimension
    dims = dimension_getter()
    return {"status": "ok", "model": model, "path": location, "dimensions": int(dims) if dims else None}


@vault_operation_lock("vector", "vector.rebuild")
def rebuild_vectors(
    vault_path: str | Path,
    *,
    progress: EventSink | None = None,
    explain: bool = False,
    operation_id: str | None = None,
) -> dict[str, Any]:
    """Build the local vector index for a vault.

    Args:
        vault_path: Path to a memory vault.
        progress: Optional metadata-only progress callback.
        explain: Whether to include the operation timeline in the result.
        operation_id: Optional correlation identifier.

    Returns:
        Status dictionary describing generated artifacts.
    """

    reporter = OperationReporter("vector.rebuild", sink=progress, operation_id=operation_id)
    reporter.emit("configure", "Loading vector configuration.", status="started", current=0, total=5)
    root = Path(vault_path).resolve()
    config = load_config(root)
    if not config.get("retrieval", {}).get("enable_vector", False):
        reporter.emit("complete", "Vector rebuild skipped because vector search is disabled.", status="skipped", current=0, total=5)
        result: dict[str, Any] = {"status": "disabled", "message": "Vector search is disabled for this vault."}
        if explain:
            result["operation"] = reporter.explanation()
        return result
    vector_cfg = vector_config(config)
    reporter.emit("model", "Loading the configured embedding provider.", current=1, total=5)
    provider = embedding_provider(vector_cfg)
    source_hashes = indexable_file_hashes(root, config)
    chunks = indexed_chunks(root, config, int(vector_cfg.get("chunk_chars", 1200)))
    total_chunks = len(chunks)
    reporter.emit(
        "chunk",
        "Prepared source chunks for embedding.",
        current=2,
        total=5,
        items_current=total_chunks,
        items_total=total_chunks,
    )
    reporter.emit("embed", "Encoding source chunks.", current=2, total=5, items_current=0, items_total=total_chunks)
    embeddings = provider.encode([chunk["text"] for chunk in chunks]) if chunks else []
    reporter.emit(
        "embed",
        "Encoded source chunks.",
        current=3,
        total=5,
        items_current=total_chunks,
        items_total=total_chunks,
    )
    index_dir = root / ".generated" / "indexes"
    index_dir.mkdir(parents=True, exist_ok=True)
    db_path = index_dir / "vector.sqlite"
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(db_path)
    create_vector_tables(conn)
    backend = str(vector_cfg.get("backend") or DEFAULT_VECTOR_BACKEND)
    sqlite_vec_ready = False
    if backend == "sqlite-vec":
        sqlite_vec_ready = try_create_sqlite_vec_table(conn, provider.dimensions)
    for rowid, (chunk, embedding) in enumerate(zip(chunks, embeddings), start=1):
        embedding = normalize_vector(embedding)
        conn.execute(
            """
            INSERT INTO vector_chunks
            (id, path, chunk_index, chunk_hash, chunk_kind, relationship_id,
             title, heading, text, document_type, document_status, scope,
             sensitivity, embedder, model, dimensions, embedding_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rowid,
                chunk["path"],
                chunk["chunk_index"],
                chunk["chunk_hash"],
                chunk["chunk_kind"],
                chunk.get("relationship_id"),
                chunk["title"],
                chunk["heading"],
                chunk["text"],
                chunk["document_type"],
                chunk.get("document_status"),
                chunk["scope"],
                chunk.get("sensitivity"),
                provider.name,
                provider.model,
                len(embedding),
                json.dumps(embedding),
            ),
        )
        if sqlite_vec_ready:
            insert_sqlite_vec(conn, rowid, embedding)
        if should_report_progress(rowid, total_chunks):
            reporter.emit(
                "write",
                "Wrote vector chunks.",
                current=3,
                total=5,
                items_current=rowid,
                items_total=total_chunks,
            )
    reporter.emit(
        "write",
        "Wrote all vector chunks.",
        current=4,
        total=5,
        items_current=total_chunks,
        items_total=total_chunks,
    )
    conn.commit()
    conn.close()
    chunk_json = index_dir / "vector_chunks.json"
    chunk_json.write_text(json.dumps({"chunks": [{key: value for key, value in chunk.items() if key != "text"} for chunk in chunks]}, indent=2, sort_keys=True), encoding="utf-8")
    manifest = {
        "schema_version": VECTOR_SCHEMA_VERSION,
        "backend": backend,
        "sqlite_vec": sqlite_vec_ready,
        "embedder": provider.name,
        "model": provider.model,
        "dimensions": provider.dimensions,
        "chunks": len(chunks),
        "database": to_posix_path(db_path),
        "configuration": vector_index_configuration(vector_cfg),
        "source_hashes": source_hashes,
    }
    (index_dir / "vector-manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    reporter.emit(
        "complete",
        "Vector rebuild completed.",
        status="completed",
        current=5,
        total=5,
        items_current=total_chunks,
        items_total=total_chunks,
    )
    result = {"status": "ok", "chunks": len(chunks), "database": to_posix_path(db_path), "manifest": manifest}
    if explain:
        result["operation"] = reporter.explanation()
    return result


@vault_operation_lock("vector", "vector.search")
def search_vectors(vault_path: str | Path, query: str, limit: int = 10, filters: dict[str, Any] | None = None) -> dict[str, Any]:
    """Search the local vector index.

    Args:
        vault_path: Path to a memory vault.
        query: Search query.
        limit: Maximum number of chunks to return.
        filters: Optional metadata filters.

    Returns:
        Vector search result dictionary.
    """

    root = Path(vault_path).resolve()
    config = load_config(root)
    if not config.get("retrieval", {}).get("enable_vector", False):
        return {"status": "disabled", "results": [], "warnings": ["Vector search is disabled for this vault."]}
    db_path = root / ".generated" / "indexes" / "vector.sqlite"
    freshness = check_vectors(root)
    if freshness.get("status") != "pass":
        rebuild = rebuild_vectors(root)
        if rebuild.get("status") != "ok":
            return {"status": rebuild.get("status", "fail"), "results": [], "warnings": [rebuild.get("message", "Vector index is unavailable.")]}
    vector_cfg = vector_config(config)
    provider = embedding_provider(vector_cfg)
    query_vector = normalize_vector(provider.encode([query])[0])
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    manifest = read_manifest(root)
    if manifest.get("sqlite_vec") and load_sqlite_vec(conn):
        rows = sqlite_vec_search(conn, query_vector, limit * 3)
    else:
        rows = python_vector_search(conn, query_vector, limit * 3)
    conn.close()
    denied = config.get("access", {}).get("denied_paths", [])
    excluded = config.get("access", {}).get("excluded_from_index", [])
    scope = str(config.get("vault", {}).get("scope") or "")
    results = []
    for score, row in rows:
        if is_denied_path(row["path"], denied) or is_denied_path(row["path"], excluded):
            continue
        if scope and row["scope"] != scope:
            continue
        if filters and not vector_matches_filters(row, filters):
            continue
        results.append(
            {
                "path": row["path"],
                "title": row["title"],
                "chunk_index": row["chunk_index"],
                "chunk_kind": row["chunk_kind"],
                "relationship_id": row["relationship_id"],
                "score": round(float(score), 4),
                "heading": row["heading"],
                "snippet": " ".join(str(row["text"]).split())[:360],
                "sensitivity": row["sensitivity"],
                "match": {"mode": "vector", "embedder": row["embedder"], "model": row["model"]},
            }
        )
        if len(results) >= limit:
            break
    return {"status": "ok", "query": query, "results": results, "manifest": manifest, "warnings": []}


@vault_operation_lock("vector", "vector.check")
def check_vectors(vault_path: str | Path) -> dict[str, Any]:
    """Check whether vector artifacts cover current indexable files.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Vector freshness status with any artifact or coverage errors.
    """

    root = Path(vault_path).resolve()
    config = load_config(root)
    if not config.get("retrieval", {}).get("enable_vector", False):
        return {"status": "disabled", "errors": []}
    index_dir = root / ".generated" / "indexes"
    db_path = index_dir / "vector.sqlite"
    chunks_path = index_dir / "vector_chunks.json"
    manifest_path = index_dir / "vector-manifest.json"
    errors: list[dict[str, str]] = []
    for path, code, message in [
        (db_path, "missing_vector_index", "Vector database is missing."),
        (chunks_path, "missing_vector_chunks", "Vector chunk manifest is missing."),
        (manifest_path, "missing_vector_manifest", "Vector manifest is missing."),
    ]:
        if not path.exists():
            errors.append({"code": code, "path": to_posix_path(path), "message": message})
    if errors:
        return {"status": "fail", "errors": errors}
    try:
        manifest = read_manifest(root)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {
            "status": "fail",
            "errors": [{"code": "invalid_vector_manifest", "path": to_posix_path(manifest_path), "message": str(exc)}],
        }
    if manifest.get("schema_version") != VECTOR_SCHEMA_VERSION:
        errors.append(
            {
                "code": "stale_vector_schema",
                "path": to_posix_path(manifest_path),
                "message": "Vector index schema has changed and must be rebuilt.",
            }
        )
    manifest_chunks = manifest.get("chunks")
    expected_chunks: int | None = None
    if isinstance(manifest_chunks, int) and not isinstance(manifest_chunks, bool) and manifest_chunks >= 0:
        expected_chunks = manifest_chunks
    else:
        errors.append(
            {
                "code": "invalid_vector_manifest",
                "path": to_posix_path(manifest_path),
                "message": "Vector manifest does not record a valid chunk count.",
            }
        )
    try:
        chunks_payload = json.loads(chunks_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        errors.append({"code": "invalid_vector_chunks", "path": to_posix_path(chunks_path), "message": str(exc)})
    else:
        stored_chunks = chunks_payload.get("chunks") if isinstance(chunks_payload, dict) else None
        if not isinstance(stored_chunks, list):
            errors.append(
                {
                    "code": "invalid_vector_chunks",
                    "path": to_posix_path(chunks_path),
                    "message": "Vector chunk artifact does not contain a chunk list.",
                }
            )
        elif expected_chunks is not None and len(stored_chunks) != expected_chunks:
            errors.append(
                {
                    "code": "vector_chunk_artifact_count_mismatch",
                    "path": to_posix_path(chunks_path),
                    "message": f"Vector chunk artifact contains {len(stored_chunks)} chunks; manifest records {expected_chunks}.",
                }
            )
    stored_hashes = manifest.get("source_hashes")
    if not isinstance(stored_hashes, dict):
        errors.append(
            {
                "code": "missing_source_snapshot",
                "path": to_posix_path(manifest_path),
                "message": "Vector manifest does not record source coverage.",
            }
        )
    else:
        current_hashes = indexable_file_hashes(root, config)
        errors.extend(source_snapshot_errors(current_hashes, stored_hashes, "vector index"))
    current_configuration = vector_index_configuration(vector_config(config))
    if manifest.get("configuration") != current_configuration:
        errors.append(
            {
                "code": "stale_vector_configuration",
                "path": to_posix_path(manifest_path),
                "message": "Vector configuration has changed since the index was built.",
            }
        )
    try:
        conn = sqlite3.connect(db_path)
        try:
            if manifest.get("sqlite_vec") and not load_sqlite_vec(conn):
                raise sqlite3.OperationalError("sqlite-vec extension could not be loaded for the vector index")
            integrity_rows = conn.execute("PRAGMA integrity_check").fetchall()
            integrity_errors = [str(row[0]) for row in integrity_rows if str(row[0]).lower() != "ok"]
            if integrity_errors:
                errors.append(
                    {
                        "code": "invalid_vector_index",
                        "path": to_posix_path(db_path),
                        "message": f"SQLite integrity check failed: {'; '.join(integrity_errors[:3])}",
                    }
                )
            chunk_count = int(conn.execute("SELECT COUNT(*) FROM vector_chunks").fetchone()[0])
            if expected_chunks is not None and chunk_count != expected_chunks:
                errors.append(
                    {
                        "code": "vector_chunk_count_mismatch",
                        "path": to_posix_path(db_path),
                        "message": f"vector_chunks contains {chunk_count} rows; manifest records {expected_chunks}.",
                    }
                )
            if manifest.get("sqlite_vec"):
                sqlite_vec_count = int(conn.execute("SELECT COUNT(*) FROM vec_chunks").fetchone()[0])
                if expected_chunks is not None and sqlite_vec_count != expected_chunks:
                    errors.append(
                        {
                            "code": "sqlite_vec_chunk_count_mismatch",
                            "path": to_posix_path(db_path),
                            "message": f"vec_chunks contains {sqlite_vec_count} rows; manifest records {expected_chunks}.",
                        }
                    )
        finally:
            conn.close()
    except sqlite3.Error as exc:
        errors.append({"code": "invalid_vector_index", "path": to_posix_path(db_path), "message": str(exc)})
    return {"status": "fail" if errors else "pass", "errors": errors}


@vault_operation_lock("vector", "vector.doctor")
def vector_doctor(vault_path: str | Path) -> dict[str, Any]:
    """Report vector configuration and dependency readiness.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Doctor-style status dictionary.
    """

    root = Path(vault_path).resolve()
    config = load_config(root)
    checks = []
    enabled = bool(config.get("retrieval", {}).get("enable_vector", False))
    checks.append({"code": "vector_enabled", "status": "pass" if enabled else "warn", "message": "Vector search is enabled." if enabled else "Vector search is disabled."})
    vector_cfg = vector_config(config)
    embedder = str(vector_cfg.get("embedder") or DEFAULT_EMBEDDER)
    backend = str(vector_cfg.get("backend") or DEFAULT_VECTOR_BACKEND)
    checks.append({"code": "vector_backend", "status": "pass", "message": f"Configured backend: {backend}."})
    if embedder == DEFAULT_EMBEDDER:
        checks.append(optional_import_check("sentence_transformers", "sentence-transformers dependency is available.", "Install vector extras with `uv tool install .[vector] --force`."))
    if backend == "sqlite-vec":
        checks.append(optional_import_check("sqlite_vec", "sqlite-vec dependency is available.", "Install vector extras with `uv tool install .[vector] --force`."))
    if embedder in {"ollama", "openai", "openai-compatible", "azure-openai"}:
        checks.extend(provider_doctor_checks(embedder, vector_cfg))
    db_path = root / ".generated" / "indexes" / "vector.sqlite"
    freshness = check_vectors(root)
    fresh = freshness.get("status") == "pass"
    checks.append(
        {
            "code": "vector_index",
            "status": "pass" if fresh else "warn",
            "message": "Vector index is fresh." if fresh else "Vector index is missing or stale.",
        }
    )
    manifest = read_manifest(root)
    if db_path.exists() and manifest.get("sqlite_vec"):
        checks.append(sqlite_vec_index_check(db_path))
    status = "pass" if enabled and all(item["status"] == "pass" for item in checks) else "warn"
    return {"status": status, "checks": checks}


@vault_operation_lock("vector", "vector.stats")
def vector_stats(vault_path: str | Path) -> dict[str, Any]:
    """Return vector index statistics.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Vector index statistics.
    """

    root = Path(vault_path).resolve()
    db_path = root / ".generated" / "indexes" / "vector.sqlite"
    if not db_path.exists():
        return {"status": "missing", "chunks": 0}
    conn = sqlite3.connect(db_path)
    chunks = conn.execute("SELECT COUNT(*) FROM vector_chunks").fetchone()[0]
    paths = conn.execute("SELECT COUNT(DISTINCT path) FROM vector_chunks").fetchone()[0]
    conn.close()
    return {"status": "ok", "chunks": chunks, "documents": paths, "manifest": read_manifest(root)}


@vault_operation_lock("vector", "vector.wipe")
def wipe_vectors(vault_path: str | Path) -> dict[str, Any]:
    """Delete generated vector artifacts.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Status dictionary with deleted artifact paths.
    """

    root = Path(vault_path).resolve()
    deleted = []
    for name in ["vector.sqlite", "vector_chunks.json", "vector-manifest.json"]:
        path = root / ".generated" / "indexes" / name
        if path.exists():
            path.unlink()
            deleted.append(to_posix_path(path))
    return {"status": "ok", "deleted": deleted}


def vector_config(config: dict[str, Any]) -> dict[str, Any]:
    """Read vector configuration with defaults.

    Args:
        config: Loaded vault configuration.

    Returns:
        Vector configuration dictionary.
    """

    retrieval = config.get("retrieval", {})
    vector = retrieval.get("vector") if isinstance(retrieval.get("vector"), dict) else {}
    return {
        "backend": vector.get("backend", DEFAULT_VECTOR_BACKEND),
        "embedder": vector.get("embedder", DEFAULT_EMBEDDER),
        "model": vector.get("model", DEFAULT_VECTOR_MODEL),
        "dimensions": vector.get("dimensions", 384),
        "chunk_chars": vector.get("chunk_chars", 1200),
        "allow_remote": bool(vector.get("allow_remote", False) or retrieval.get("external_embeddings_allowed", False)),
    }


def vector_index_configuration(config: dict[str, Any]) -> dict[str, Any]:
    """Return embedding-affecting configuration for a vector manifest.

    Args:
        config: Vector configuration with defaults applied.

    Returns:
        Stable configuration values that require a vector rebuild when changed.
    """

    return {
        "backend": str(config.get("backend") or DEFAULT_VECTOR_BACKEND),
        "embedder": str(config.get("embedder") or DEFAULT_EMBEDDER),
        "model": str(config.get("model") or ""),
        "dimensions": int(config.get("dimensions") or 0),
        "chunk_chars": int(config.get("chunk_chars") or 1200),
    }


def default_dimensions(embedder: str) -> int:
    """Return default embedding dimensions for an embedder.

    Args:
        embedder: Embedding provider name.

    Returns:
        Default dimensions.
    """

    if embedder in {"openai", "azure-openai"}:
        return 1536
    if embedder == "openai-compatible":
        return 0
    return 384


def default_model(embedder: str) -> str:
    """Return a default model name for an embedder.

    Args:
        embedder: Embedding provider name.

    Returns:
        Default model name.
    """

    if embedder == "ollama":
        return "embeddinggemma"
    if embedder == "openai":
        return "text-embedding-3-small"
    if embedder in {"azure-openai", "openai-compatible"}:
        return ""
    if embedder == TEST_EMBEDDER:
        return "local-hash-v1"
    return DEFAULT_VECTOR_MODEL


def embedding_provider(config: dict[str, Any]) -> EmbeddingProvider:
    """Return a process-cached embedding provider from vector config.

    Args:
        config: Vector configuration dictionary.

    Returns:
        Embedding provider.
    """

    embedder = str(config.get("embedder") or DEFAULT_EMBEDDER)
    if embedder == TEST_EMBEDDER:
        dimensions = int(config.get("dimensions") or 384)
        return cached_embedding_provider(
            (embedder, LocalHashEmbeddingProvider, dimensions),
            lambda: LocalHashEmbeddingProvider(dimensions=dimensions),
        )
    if embedder == DEFAULT_EMBEDDER:
        model = str(config.get("model") or DEFAULT_VECTOR_MODEL)
        return cached_embedding_provider(
            (embedder, SentenceTransformersProvider, model),
            lambda: SentenceTransformersProvider(model),
        )
    env = load_env_file()
    allow_remote = bool(config.get("allow_remote", False) or truthy(env.get("MEMORY_STORE_ALLOW_REMOTE_EMBEDDINGS")))
    dimensions = int(config.get("dimensions") or 0)
    if embedder == "ollama":
        model = str(config.get("model") or env.get("OLLAMA_EMBEDDING_MODEL") or "embeddinggemma")
        base_url = str(env.get("OLLAMA_BASE_URL") or "http://127.0.0.1:11434")
        dims = int(env.get("OLLAMA_EMBEDDING_DIMENSIONS") or dimensions or 0)
        return cached_embedding_provider(
            (embedder, OllamaEmbeddingProvider, model, dims, base_url, allow_remote),
            lambda: OllamaEmbeddingProvider(model, dims, base_url, allow_remote=allow_remote),
        )
    if embedder == "openai":
        model = str(config.get("model") or env.get("OPENAI_EMBEDDING_MODEL") or "text-embedding-3-small")
        base_url = str(env.get("OPENAI_BASE_URL") or "https://api.openai.com/v1")
        dims = int(env.get("OPENAI_EMBEDDING_DIMENSIONS") or dimensions or 1536)
        api_key = str(env.get("OPENAI_API_KEY") or "")
        return cached_embedding_provider(
            (embedder, OpenAICompatibleEmbeddingProvider, model, dims, base_url, credential_fingerprint(api_key), allow_remote),
            lambda: OpenAICompatibleEmbeddingProvider(model, dims, base_url, api_key=api_key, allow_remote=allow_remote),
        )
    if embedder == "openai-compatible":
        model = str(config.get("model") or env.get("OPENAI_COMPATIBLE_EMBEDDING_MODEL") or "")
        base_url = str(env.get("OPENAI_COMPATIBLE_BASE_URL") or "http://127.0.0.1:8000/v1")
        dims = int(env.get("OPENAI_COMPATIBLE_EMBEDDING_DIMENSIONS") or dimensions or 0)
        api_key = str(env.get("OPENAI_COMPATIBLE_API_KEY") or "")
        return cached_embedding_provider(
            (embedder, OpenAICompatibleEmbeddingProvider, model, dims, base_url, credential_fingerprint(api_key), allow_remote),
            lambda: OpenAICompatibleEmbeddingProvider(model, dims, base_url, api_key=api_key, allow_remote=allow_remote),
        )
    if embedder == "azure-openai":
        deployment = str(config.get("model") or env.get("AZURE_OPENAI_EMBEDDING_DEPLOYMENT") or "")
        endpoint = str(env.get("AZURE_OPENAI_ENDPOINT") or "")
        dims = int(env.get("AZURE_OPENAI_EMBEDDING_DIMENSIONS") or dimensions or 1536)
        api_key = str(env.get("AZURE_OPENAI_API_KEY") or "")
        api_version = str(env.get("AZURE_OPENAI_API_VERSION") or "2024-02-01")
        return cached_embedding_provider(
            (
                embedder,
                AzureOpenAIEmbeddingProvider,
                deployment,
                dims,
                endpoint,
                credential_fingerprint(api_key),
                api_version,
                allow_remote,
            ),
            lambda: AzureOpenAIEmbeddingProvider(
                deployment,
                dims,
                endpoint,
                api_key=api_key,
                api_version=api_version,
                allow_remote=allow_remote,
            ),
        )
    raise ValueError(f"Unsupported vector embedder: {embedder}")


def cached_embedding_provider(
    key: tuple[Any, ...],
    factory: Callable[[], EmbeddingProvider],
) -> EmbeddingProvider:
    """Return one provider instance for an effective process configuration.

    Args:
        key: Hashable effective provider configuration.
        factory: Provider constructor called on a cache miss.

    Returns:
        Cached or newly constructed embedding provider.
    """

    with _EMBEDDING_PROVIDER_CACHE_LOCK:
        provider = _EMBEDDING_PROVIDER_CACHE.get(key)
        if provider is None:
            provider = factory()
            _EMBEDDING_PROVIDER_CACHE[key] = provider
        return provider


def credential_fingerprint(value: str) -> str:
    """Return a non-secret cache key component for a credential.

    Args:
        value: Credential value.

    Returns:
        SHA-256 fingerprint or an empty string.
    """

    return hashlib.sha256(value.encode("utf-8")).hexdigest() if value else ""


def indexed_chunks(root: Path, config: dict[str, Any], max_chars: int) -> list[dict[str, Any]]:
    """Return indexable chunks for all allowed Markdown pages.

    Args:
        root: Vault root.
        config: Loaded vault configuration.
        max_chars: Soft maximum chunk size.

    Returns:
        Chunk dictionaries.
    """

    chunks: list[dict[str, Any]] = []
    for path in iter_indexable_markdown(root, config):
        frontmatter, body = read_markdown(path)
        title = title_from_markdown(path, frontmatter, body)
        rel_path = to_posix_path(path.relative_to(root))
        document_type = str(frontmatter.get("type") or "note")
        document_status = str(frontmatter.get("status") or "") or None
        body_chunks = chunk_text(body, max_chars=max_chars)
        for index, chunk in enumerate(body_chunks):
            chunks.append(
                {
                    "path": rel_path,
                    "chunk_index": index,
                    "chunk_hash": hashlib.sha256(chunk.encode("utf-8")).hexdigest(),
                    "chunk_kind": "document",
                    "relationship_id": None,
                    "title": title,
                    "heading": chunk_heading(chunk, title),
                    "text": chunk,
                    "document_type": document_type,
                    "document_status": document_status,
                    "scope": frontmatter.get("scope", config["vault"]["scope"]),
                    "sensitivity": frontmatter.get("sensitivity"),
                }
            )
        next_index = len(body_chunks)
        for relationship in relationship_records(rel_path, frontmatter.get("relationships") or []):
            statement = str(relationship.get("statement") or "").strip()
            if not statement:
                continue
            fact_text = relationship_embedding_text(title, relationship)
            chunks.append(
                {
                    "path": rel_path,
                    "chunk_index": next_index,
                    "chunk_hash": hashlib.sha256(fact_text.encode("utf-8")).hexdigest(),
                    "chunk_kind": "relationship",
                    "relationship_id": relationship["relationship_id"],
                    "title": title,
                    "heading": "Relationship assertion",
                    "text": fact_text,
                    "document_type": document_type,
                    "document_status": document_status,
                    "scope": frontmatter.get("scope", config["vault"]["scope"]),
                    "sensitivity": frontmatter.get("sensitivity"),
                }
            )
            next_index += 1
    return chunks


def relationship_embedding_text(title: str, relationship: dict[str, Any]) -> str:
    """Return bounded text used to embed one reviewed relationship assertion.

    Args:
        title: Source page title.
        relationship: Normalized relationship assertion.

    Returns:
        Plain text containing the source, predicate, target, and statement.
    """

    return "\n".join(
        [
            f"Source: {title}",
            f"Relationship: {relationship['predicate']}",
            f"Target: {relationship['target']}",
            f"Statement: {relationship['statement']}",
        ]
    )


def chunk_text(text: str, max_chars: int = 1200) -> list[str]:
    """Split Markdown body text into paragraph-preserving chunks.

    Args:
        text: Text to chunk.
        max_chars: Soft maximum chunk size.

    Returns:
        Ordered text chunks.
    """

    paragraphs = [part.strip() for part in text.split("\n\n") if part.strip()]
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        if len(current) + len(paragraph) + 2 > max_chars and current:
            chunks.append(current)
            current = paragraph
        else:
            current = f"{current}\n\n{paragraph}".strip()
    if current:
        chunks.append(current)
    return chunks


def chunk_heading(text: str, fallback: str) -> str:
    """Return the first Markdown heading from a chunk.

    Args:
        text: Chunk text.
        fallback: Fallback title.

    Returns:
        Heading text.
    """

    for line in text.splitlines():
        if line.startswith("#"):
            return line.lstrip("#").strip() or fallback
    return fallback


def create_vector_tables(conn: sqlite3.Connection) -> None:
    """Create portable SQLite vector metadata tables.

    Args:
        conn: SQLite connection.
    """

    conn.executescript(
        """
        CREATE TABLE vector_chunks (
          id INTEGER PRIMARY KEY,
          path TEXT NOT NULL,
          chunk_index INTEGER NOT NULL,
          chunk_hash TEXT NOT NULL,
          chunk_kind TEXT NOT NULL,
          relationship_id TEXT,
          title TEXT NOT NULL,
          heading TEXT NOT NULL,
          text TEXT NOT NULL,
          document_type TEXT NOT NULL,
          document_status TEXT,
          scope TEXT NOT NULL,
          sensitivity TEXT,
          embedder TEXT NOT NULL,
          model TEXT NOT NULL,
          dimensions INTEGER NOT NULL,
          embedding_json TEXT NOT NULL
        );
        CREATE INDEX vector_chunks_path_idx ON vector_chunks(path);
        CREATE INDEX vector_chunks_scope_idx ON vector_chunks(scope);
        CREATE INDEX vector_chunks_relationship_idx ON vector_chunks(relationship_id);
        """
    )


def try_create_sqlite_vec_table(conn: sqlite3.Connection, dimensions: int) -> bool:
    """Try to create a sqlite-vec virtual table.

    Args:
        conn: SQLite connection.
        dimensions: Embedding dimensions.

    Returns:
        True when sqlite-vec is available and table creation succeeds.
    """

    if not load_sqlite_vec(conn):
        return False
    try:
        conn.execute(f"CREATE VIRTUAL TABLE vec_chunks USING vec0(embedding float[{dimensions}])")
        return True
    except sqlite3.Error:
        return False


def load_sqlite_vec(conn: sqlite3.Connection) -> bool:
    """Load the sqlite-vec extension into one SQLite connection.

    Args:
        conn: SQLite connection that may query ``vec0`` tables.

    Returns:
        True when the extension is available for this connection.
    """

    try:
        import sqlite_vec
    except ImportError:
        return False
    try:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        return True
    except (sqlite3.Error, AttributeError):
        return False


def sqlite_vec_index_check(db_path: Path) -> dict[str, str]:
    """Check that a sqlite-vec index can be queried.

    Args:
        db_path: Vector SQLite database path.

    Returns:
        Doctor check result.
    """

    try:
        conn = sqlite3.connect(db_path)
        if not load_sqlite_vec(conn):
            return {"code": "sqlite_vec_index", "status": "warn", "message": "sqlite-vec extension could not be loaded for the vector index."}
        conn.execute("SELECT count(*) FROM vec_chunks").fetchone()
        return {"code": "sqlite_vec_index", "status": "pass", "message": "sqlite-vec index is queryable."}
    except sqlite3.Error as exc:
        return {"code": "sqlite_vec_index", "status": "warn", "message": f"sqlite-vec index is not queryable: {exc}"}
    finally:
        try:
            conn.close()
        except UnboundLocalError:
            pass


def insert_sqlite_vec(conn: sqlite3.Connection, rowid: int, embedding: list[float]) -> None:
    """Insert an embedding into sqlite-vec.

    Args:
        conn: SQLite connection.
        rowid: Matching row id from ``vector_chunks``.
        embedding: Embedding vector.
    """

    import sqlite_vec

    conn.execute("INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)", (rowid, sqlite_vec.serialize_float32(embedding)))


def sqlite_vec_search(conn: sqlite3.Connection, query_vector: list[float], limit: int) -> list[tuple[float, sqlite3.Row]]:
    """Search sqlite-vec chunks.

    Args:
        conn: SQLite connection.
        query_vector: Query embedding.
        limit: Maximum candidate rows.

    Returns:
        Scored chunk rows.
    """

    import sqlite_vec

    rows = conn.execute(
        """
        SELECT c.*, v.distance
        FROM vec_chunks v
        JOIN vector_chunks c ON c.id = v.rowid
        WHERE v.embedding MATCH ? AND k = ?
        ORDER BY v.distance
        """,
        (sqlite_vec.serialize_float32(query_vector), limit),
    ).fetchall()
    return [(1.0 / (1.0 + float(row["distance"])), row) for row in rows]


def python_vector_search(conn: sqlite3.Connection, query_vector: list[float], limit: int) -> list[tuple[float, sqlite3.Row]]:
    """Search vector chunks with Python cosine similarity.

    Args:
        conn: SQLite connection.
        query_vector: Query embedding.
        limit: Maximum candidate rows.

    Returns:
        Scored chunk rows.
    """

    scored = []
    for row in conn.execute("SELECT * FROM vector_chunks"):
        score = cosine_similarity(query_vector, json.loads(row["embedding_json"]))
        scored.append((score, row))
    return sorted(scored, key=lambda item: item[0], reverse=True)[:limit]


def hash_embedding(text: str, dimensions: int) -> list[float]:
    """Create a deterministic sparse lexical embedding.

    Args:
        text: Text to embed.
        dimensions: Vector dimensions.

    Returns:
        Embedding vector.
    """

    vector = [0.0] * dimensions
    for token in text.lower().replace("_", " ").split():
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % dimensions
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vector[index] += sign
    return vector


def normalize_vector(vector: list[float]) -> list[float]:
    """Normalize a vector to unit length.

    Args:
        vector: Vector values.

    Returns:
        Normalized vector.
    """

    magnitude = math.sqrt(sum(value * value for value in vector))
    if magnitude == 0:
        return [0.0 for _ in vector]
    return [float(value) / magnitude for value in vector]


def cosine_similarity(left: list[float], right: list[float]) -> float:
    """Compute cosine similarity for normalized or unnormalized vectors.

    Args:
        left: First vector.
        right: Second vector.

    Returns:
        Cosine similarity.
    """

    if not left or not right or len(left) != len(right):
        return 0.0
    left_n = normalize_vector(left)
    right_n = normalize_vector(right)
    return sum(a * b for a, b in zip(left_n, right_n))


def vector_matches_filters(row: sqlite3.Row, filters: dict[str, Any]) -> bool:
    """Check vector row filters.

    Args:
        row: SQLite row.
        filters: Search filters.

    Returns:
        True when row matches filters.
    """

    for filter_name, column_name in {
        "type": "document_type",
        "status": "document_status",
        "sensitivity": "sensitivity",
        "chunk_kind": "chunk_kind",
    }.items():
        allowed = filters.get(filter_name)
        if not allowed:
            continue
        allowed_values = {str(allowed)} if isinstance(allowed, str) else {str(value) for value in allowed}
        if str(row[column_name] or "") not in allowed_values:
            return False
    return True


def optional_import_check(module: str, ok: str, missing: str) -> dict[str, str]:
    """Return a doctor check for an optional module.

    Args:
        module: Module import name.
        ok: Success message.
        missing: Missing dependency message.

    Returns:
        Check dictionary.
    """

    try:
        __import__(module)
    except ImportError:
        return {"code": module, "status": "warn", "message": missing}
    return {"code": module, "status": "pass", "message": ok}


def provider_doctor_checks(embedder: str, config: dict[str, Any]) -> list[dict[str, str]]:
    """Return readiness checks for endpoint-based embedding providers.

    Args:
        embedder: Configured embedder name.
        config: Vector config.

    Returns:
        Doctor checks without secret values.
    """

    env = load_env_file()
    allow_remote = bool(config.get("allow_remote", False) or truthy(env.get("MEMORY_STORE_ALLOW_REMOTE_EMBEDDINGS")))
    if embedder == "ollama":
        url = str(env.get("OLLAMA_BASE_URL") or "http://127.0.0.1:11434")
        return [endpoint_check(url, allow_remote)]
    if embedder == "openai":
        return [
            secret_presence_check("OPENAI_API_KEY", env.get("OPENAI_API_KEY")),
            endpoint_check(str(env.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"), allow_remote),
        ]
    if embedder == "openai-compatible":
        return [
            endpoint_check(str(env.get("OPENAI_COMPATIBLE_BASE_URL") or "http://127.0.0.1:8000/v1"), allow_remote),
            {"code": "openai_compatible_model", "status": "pass" if env.get("OPENAI_COMPATIBLE_EMBEDDING_MODEL") or config.get("model") else "warn", "message": "OpenAI-compatible embedding model is configured." if env.get("OPENAI_COMPATIBLE_EMBEDDING_MODEL") or config.get("model") else "Set OPENAI_COMPATIBLE_EMBEDDING_MODEL or retrieval.vector.model."},
        ]
    if embedder == "azure-openai":
        return [
            secret_presence_check("AZURE_OPENAI_API_KEY", env.get("AZURE_OPENAI_API_KEY")),
            {"code": "azure_openai_endpoint", "status": "pass" if env.get("AZURE_OPENAI_ENDPOINT") else "warn", "message": "Azure OpenAI endpoint is configured." if env.get("AZURE_OPENAI_ENDPOINT") else "Set AZURE_OPENAI_ENDPOINT."},
            {"code": "azure_openai_deployment", "status": "pass" if env.get("AZURE_OPENAI_EMBEDDING_DEPLOYMENT") or config.get("model") else "warn", "message": "Azure OpenAI embedding deployment is configured." if env.get("AZURE_OPENAI_EMBEDDING_DEPLOYMENT") or config.get("model") else "Set AZURE_OPENAI_EMBEDDING_DEPLOYMENT or retrieval.vector.model."},
            endpoint_check(str(env.get("AZURE_OPENAI_ENDPOINT") or ""), allow_remote),
        ]
    return []


def secret_presence_check(code: str, value: str | None) -> dict[str, str]:
    """Report whether a secret-like env var exists without revealing it.

    Args:
        code: Check code.
        value: Secret value.

    Returns:
        Doctor check.
    """

    return {"code": code.lower(), "status": "pass" if value else "warn", "message": f"{code} is set." if value else f"Set {code} in .env or the process environment."}


def endpoint_check(url: str, allow_remote: bool) -> dict[str, str]:
    """Report whether an endpoint is allowed by remote embedding policy.

    Args:
        url: Endpoint URL.
        allow_remote: Whether remote endpoints are allowed.

    Returns:
        Doctor check.
    """

    if not url:
        return {"code": "embedding_endpoint", "status": "warn", "message": "Embedding endpoint is not configured."}
    if allow_remote or is_local_url(url):
        return {"code": "embedding_endpoint", "status": "pass", "message": "Embedding endpoint is allowed by local policy."}
    return {"code": "embedding_endpoint", "status": "warn", "message": "Remote embedding endpoint requires explicit opt-in."}


def is_local_url(url: str) -> bool:
    """Return whether a URL points at a loopback host.

    Args:
        url: URL to inspect.

    Returns:
        True for localhost and loopback IP endpoints.
    """

    host = urllib.parse.urlparse(url).hostname or ""
    return host in {"localhost", "127.0.0.1", "::1"}


def read_manifest(root: Path) -> dict[str, Any]:
    """Read vector manifest if present.

    Args:
        root: Vault root.

    Returns:
        Manifest dictionary.
    """

    path = root / ".generated" / "indexes" / "vector-manifest.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))
