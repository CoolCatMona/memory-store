"""Tests for local-only sentence-transformer loading."""

from __future__ import annotations

import sys
from types import ModuleType

from memory_store.vectors import SentenceTransformersProvider


def test_sentence_transformer_honors_local_only(monkeypatch) -> None:
    """Generated MCP safety configuration should disable model-hub access."""

    captured: dict[str, object] = {}

    class FakeSentenceTransformer:
        """Minimal sentence-transformers test double."""

        def __init__(self, model: str, **kwargs: object) -> None:
            captured.update({"model": model, **kwargs})

        def get_sentence_embedding_dimension(self) -> int:
            """Return a stable fake embedding width."""

            return 3

    module = ModuleType("sentence_transformers")
    module.SentenceTransformer = FakeSentenceTransformer  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)
    monkeypatch.setenv("MEMORY_LOCAL_ONLY", "1")

    provider = SentenceTransformersProvider("local/example")

    assert provider.dimensions == 3
    assert captured == {"model": "local/example", "local_files_only": True}
