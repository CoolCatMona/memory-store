from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .config import load_config
from .indexer import iter_indexable_markdown
from .markdown import read_markdown


def rebuild_vectors(vault_path: str | Path) -> dict[str, Any]:
    """Build a deterministic local vector-like chunk index.

    This is intentionally not a semantic embedding model. It gives the optional
    phase a local, policy-respecting artifact and leaves real embeddings behind
    explicit provider configuration.
    """

    root = Path(vault_path).resolve()
    config = load_config(root)
    if not config.get("retrieval", {}).get("enable_vector", False):
        return {"status": "disabled", "message": "Vector search is disabled for this vault."}
    chunks = []
    for path in iter_indexable_markdown(root, config):
        frontmatter, body = read_markdown(path)
        for index, chunk in enumerate(chunk_text(body)):
            chunks.append(
                {
                    "path": str(path.relative_to(root)).replace("\\", "/"),
                    "chunk_index": index,
                    "chunk_hash": hashlib.sha256(chunk.encode("utf-8")).hexdigest(),
                    "fingerprint": local_fingerprint(chunk),
                    "scope": frontmatter.get("scope", config["vault"]["scope"]),
                    "sensitivity": frontmatter.get("sensitivity"),
                }
            )
    out = root / ".generated" / "indexes" / "vector_chunks.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"chunks": chunks}, indent=2, sort_keys=True), encoding="utf-8")
    return {"status": "ok", "chunks": len(chunks), "path": str(out)}


def chunk_text(text: str, max_chars: int = 1200) -> list[str]:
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


def local_fingerprint(text: str) -> list[int]:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return [int(byte) for byte in digest[:16]]
