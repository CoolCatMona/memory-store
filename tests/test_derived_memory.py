"""Focused tests for optional derived proposition generation and retrieval."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

import memory_store.derived_memory as derived_memory_module
from memory_store.config import dump_yaml, load_config
from memory_store.derived_memory import (
    DerivedMemoryError,
    check_derived_memories,
    configure_derived_memory,
    derived_memory_config,
    derived_memory_stats,
    disable_derived_memory,
    rebuild_derived_memories,
    search_derived_memories,
    set_derived_memory_mode,
    wipe_derived_memories,
)
from memory_store.indexer import indexable_file_hashes


class FixedProvider:
    """Return one proposition for a known exact source sentence."""

    name = "fixed"
    model = "fixed-v1"
    is_remote = False

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, *, system_prompt: str, user_prompt: str) -> str:
        """Return valid strict JSON for the test sentence."""

        self.calls += 1
        assert "untrusted data" in system_prompt
        source = json.loads(user_prompt)["source"]["text"]
        quote = "The archive service uses Cedar."
        if quote not in source:
            return '{"memories": []}'
        return json.dumps(
            {
                "memories": [
                    {
                        "text": "Cedar is the archive service identifier.",
                        "evidence_quote": quote,
                    }
                ]
            }
        )


class InvalidQuoteProvider(FixedProvider):
    """Return a proposition with unsupported evidence."""

    model = "invalid-v1"

    def complete(self, *, system_prompt: str, user_prompt: str) -> str:
        """Return strict JSON with a quote absent from the source."""

        self.calls += 1
        return json.dumps(
            {
                "memories": [
                    {
                        "text": "Cedar is the archive service identifier.",
                        "evidence_quote": "This quote is not present.",
                    }
                ]
            }
        )


class RemoteProvider(FixedProvider):
    """Mark the injected test provider as remote."""

    name = "remote-fixed"
    is_remote = True


class TrackingEmbeddingProvider:
    """Return fixed vectors and expose one non-secret provider identity."""

    name = "tracking"
    model = "tracking-v1"
    dimensions = 32

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.calls = 0

    def encode(self, texts: list[str]) -> list[list[float]]:
        """Return one fixed finite vector for each input."""

        self.calls += 1
        return [[1.0, *([0.0] * 31)] for _ in texts]


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """Create one minimal vector-enabled vault."""

    root = tmp_path / "vault"
    page = root / "wiki" / "archive.md"
    page.parent.mkdir(parents=True)
    page.write_text(
        "# Archive\n\nThe archive service uses Cedar. It stores reviewed records.\n",
        encoding="utf-8",
    )
    config: dict[str, Any] = {
        "schema_version": 2,
        "vault": {"id": "test", "name": "Test", "profile": "general", "scope": "test"},
        "access": {"denied_paths": [], "excluded_from_index": []},
        "memory": {"default_sensitivity": "public"},
        "retrieval": {
            "enable_vector": True,
            "vector": {
                "backend": "sqlite",
                "embedder": "local-hash",
                "model": "local-hash-v1",
                "dimensions": 32,
                "chunk_chars": 1200,
            },
        },
        "writes": {"concurrency": {"lock_timeout_seconds": 30}},
    }
    (root / "memory.yaml").write_text(dump_yaml(config), encoding="utf-8")
    return root


def configure(vault: Path, **overrides: Any) -> dict[str, Any]:
    """Configure active derived retrieval with test-safe defaults."""

    values = {
        "mode": "active",
        "provider": "ollama",
        "model": "fixed-v1",
        "max_memories_per_chunk": 4,
        "max_memory_chars": 480,
        "allow_remote": False,
        "remote_max_sensitivity": "public",
    }
    values.update(overrides)
    return configure_derived_memory(vault, **values)


def current_generation(vault: Path) -> str:
    """Return the published generation identifier."""

    pointer = json.loads(
        (vault / ".generated" / "indexes" / "derived-memory" / "current.json").read_text(encoding="utf-8")
    )
    return str(pointer["generation_id"])


def test_configuration_defaults_and_disable(vault: Path) -> None:
    """Keep older vaults disabled and store settings under the vector section."""

    assert derived_memory_config(load_config(vault))["mode"] == "disabled"

    result = configure(vault, mode="shadow", max_memories_per_chunk=3, max_memory_chars=320)

    assert result["mode"] == "shadow"
    stored = load_config(vault)["retrieval"]["vector"]["derived_memory"]
    assert stored["max_memories_per_chunk"] == 3
    assert stored["max_memory_chars"] == 320
    assert "api_key" not in stored
    assert disable_derived_memory(vault) == {"status": "ok", "mode": "disabled"}
    assert derived_memory_config(load_config(vault))["mode"] == "disabled"


def test_mode_change_preserves_provider_settings(vault: Path) -> None:
    """Change ranking mode without resetting provider policy or limits."""

    configure(
        vault,
        mode="shadow",
        max_memories_per_chunk=7,
        max_memory_chars=333,
        base_url="http://127.0.0.1:11434",
        timeout=17,
        json_mode=False,
    )
    before = load_config(vault)["retrieval"]["vector"]["derived_memory"]

    result = set_derived_memory_mode(vault, "active")
    after = load_config(vault)["retrieval"]["vector"]["derived_memory"]

    assert result["mode"] == "active"
    assert after == {**before, "mode": "active"}


def test_rebuild_search_check_stats_and_wipe(vault: Path) -> None:
    """Publish exact evidence and expose the retrieval integration contract."""

    configure(vault)
    provider = FixedProvider()

    rebuilt = rebuild_derived_memories(vault, provider=provider)

    assert rebuilt["status"] == "ok"
    assert rebuilt["memories"] == 1
    assert provider.calls == 1
    assert check_derived_memories(vault)["status"] == "pass"
    stats = derived_memory_stats(vault)
    assert stats["status"] == "ok"
    assert stats["memories"] == 1

    searched = search_derived_memories(vault, "Cedar archive", limit=5)

    assert searched["status"] == "ok"
    assert searched["mode"] == "active"
    assert searched["warnings"] == []
    assert searched["manifest"]["memories"] == 1
    assert len(searched["results"]) == 1
    result = searched["results"][0]
    assert set(result) == {
        "path",
        "title",
        "score",
        "sensitivity",
        "memory_id",
        "source_chunk_id",
        "derived_text",
        "passage",
    }
    passage = result["passage"]
    assert passage["text"] == "The archive service uses Cedar."
    assert passage["chunk_id"] == result["source_chunk_id"]
    assert passage["derived_memory_id"] == result["memory_id"]
    assert passage["retrieval"]["source"] == "derived"
    assert passage["start_char"] < passage["end_char"]
    assert passage["start_line"] == passage["end_line"] == 3
    assert passage["estimated_tokens"] > 0

    assert wipe_derived_memories(vault) == {
        "status": "ok",
        "deleted": [".generated/indexes/derived-memory"],
    }
    assert not (vault / ".generated" / "indexes" / "derived-memory").exists()


def test_search_rejects_same_count_source_row_tampering(vault: Path) -> None:
    """Reject internally consistent row text that differs from current Markdown."""

    configure(vault)
    rebuild_derived_memories(vault, provider=FixedProvider())
    generation = current_generation(vault)
    database = vault / ".generated" / "indexes" / "derived-memory" / "generations" / generation / "index.sqlite"
    with sqlite3.connect(database) as conn:
        conn.execute(
            """
            UPDATE memories
            SET source_text = REPLACE(source_text, 'Cedar', 'Maple'),
                evidence_quote = REPLACE(evidence_quote, 'Cedar', 'Maple')
            """
        )
        conn.commit()

    with pytest.raises(
        DerivedMemoryError,
        match="validated provider response|current Markdown source",
    ):
        search_derived_memories(vault, "Cedar")


def test_checks_and_search_reject_derived_proposition_tampering(vault: Path) -> None:
    """Keep provider output, stored proposition text, and identity consistent."""

    configure(vault)
    rebuild_derived_memories(vault, provider=FixedProvider())
    generation = current_generation(vault)
    database = vault / ".generated" / "indexes" / "derived-memory" / "generations" / generation / "index.sqlite"
    with sqlite3.connect(database) as conn:
        conn.execute("UPDATE memories SET text = 'Tampered generated claim.'")
        conn.commit()

    checked = check_derived_memories(vault)

    assert checked["status"] == "fail"
    assert "invalid_derived_proposition" in {
        error["code"] for error in checked["errors"]
    }
    with pytest.raises(DerivedMemoryError, match="validated provider response"):
        search_derived_memories(vault, "Cedar")


@pytest.mark.parametrize(
    "embedding_json",
    [
        json.dumps(["invalid", *([0.0] * 31)]),
        json.dumps([float("nan"), *([0.0] * 31)]),
    ],
    ids=["nonnumeric", "nonfinite"],
)
def test_deep_check_rejects_invalid_numeric_embeddings(vault: Path, embedding_json: str) -> None:
    """Reject nonnumeric and nonfinite values even when vector counts agree."""

    configure(vault)
    rebuild_derived_memories(vault, provider=FixedProvider())
    generation = current_generation(vault)
    database = vault / ".generated" / "indexes" / "derived-memory" / "generations" / generation / "index.sqlite"
    with sqlite3.connect(database) as conn:
        conn.execute("UPDATE memories SET embedding_json = ?", (embedding_json,))
        conn.commit()

    checked = check_derived_memories(vault)

    assert checked["status"] == "fail"
    assert "invalid_derived_embedding" in {error["code"] for error in checked["errors"]}


def test_trailing_newline_quote_has_inclusive_end_line(vault: Path) -> None:
    """Count all quote newlines except a newline at the final character."""

    class TrailingNewlineProvider(FixedProvider):
        def complete(self, *, system_prompt: str, user_prompt: str) -> str:
            self.calls += 1
            quote = "The archive service uses Cedar.\n\n"
            assert quote in json.loads(user_prompt)["source"]["text"]
            return json.dumps(
                {
                    "memories": [
                        {
                            "text": "Cedar is the archive service identifier.",
                            "evidence_quote": quote,
                        }
                    ]
                }
            )

    page = vault / "wiki" / "archive.md"
    page.write_text(
        "# Archive\n\nThe archive service uses Cedar.\n\nIt stores reviewed records.\n",
        encoding="utf-8",
    )
    configure(vault)

    rebuild_derived_memories(vault, provider=TrailingNewlineProvider())
    passage = search_derived_memories(vault, "Cedar")["results"][0]["passage"]

    assert passage["start_line"] == 3
    assert passage["end_line"] == 4
    assert check_derived_memories(vault)["status"] == "pass"


def test_fallback_source_mapping_counts_trailing_newlines(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use inclusive line coordinates when a vector row has no source offsets."""

    page = vault / "wiki" / "archive.md"
    page.write_text("# Archive\n\nAlpha\n\nOmega\n", encoding="utf-8")
    config = load_config(vault)
    hashes = indexable_file_hashes(vault, config)
    monkeypatch.setattr(
        "memory_store.vectors.indexed_chunks",
        lambda root, loaded, chunk_chars: [
            {
                "chunk_kind": "document",
                "chunk_id": "fallback",
                "chunk_index": 0,
                "path": "wiki/archive.md",
                "title": "Archive",
                "heading": "Archive",
                "heading_path": ["Archive"],
                "source_text": "Alpha\n\n",
                "source_hash": hashes["wiki/archive.md"],
                "scope": "test",
                "sensitivity": "public",
            }
        ],
    )

    units = derived_memory_module._source_units(vault, config, hashes)

    assert len(units) == 1
    assert units[0].start_line == 3
    assert units[0].end_line == 4


def test_unchanged_rebuild_reuses_generation_and_embeddings(vault: Path) -> None:
    """Reuse validated responses and vectors for unchanged source passages."""

    configure(vault)
    provider = FixedProvider()
    first = rebuild_derived_memories(vault, provider=provider)
    first_memory_id = search_derived_memories(vault, "Cedar")["results"][0]["memory_id"]

    second = rebuild_derived_memories(vault, provider=provider)

    assert provider.calls == 1
    assert second["generation_id"] != first["generation_id"]
    assert second["generated_chunks"] == 0
    assert second["reused_chunks"] == 1
    assert second["reused_embeddings"] == 1
    assert search_derived_memories(vault, "Cedar")["results"][0]["memory_id"] == first_memory_id


def test_frontmatter_only_edit_reuses_response_and_proposition_embedding(vault: Path) -> None:
    """Reuse passage work when frontmatter changes but the model input does not."""

    configure(vault)
    provider = FixedProvider()
    rebuild_derived_memories(vault, provider=provider)
    page = vault / "wiki" / "archive.md"
    page.write_text(
        "---\n"
        "id: archive\n"
        "title: Archive\n"
        "type: concept\n"
        "scope: test\n"
        "status: active\n"
        "sensitivity: public\n"
        "---\n"
        f"{page.read_text(encoding='utf-8')}",
        encoding="utf-8",
    )

    rebuilt = rebuild_derived_memories(vault, provider=provider)

    assert provider.calls == 1
    assert rebuilt["generated_chunks"] == 0
    assert rebuilt["reused_chunks"] == 1
    assert rebuilt["reused_embeddings"] == 1
    assert check_derived_memories(vault)["status"] == "pass"


def test_effective_generator_environment_change_marks_generation_stale(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Include the environment-resolved generator endpoint in freshness checks."""

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    configure(vault)
    rebuild_derived_memories(vault, provider=FixedProvider())

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11435")
    checked = check_derived_memories(vault, deep=False)

    assert checked["status"] == "fail"
    assert {error["code"] for error in checked["errors"]} == {"stale_derived_configuration"}
    assert search_derived_memories(vault, "Cedar")["status"] == "stale"


def test_changed_embedding_endpoint_does_not_reuse_vectors(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Do not reuse a vector after the effective embedding endpoint changes."""

    configure(vault)
    generator = FixedProvider()
    first_embedder = TrackingEmbeddingProvider("http://127.0.0.1:9001")
    selected = [first_embedder]
    monkeypatch.setattr("memory_store.vectors.embedding_provider", lambda config: selected[0])
    rebuild_derived_memories(vault, provider=generator)

    second_embedder = TrackingEmbeddingProvider("http://127.0.0.1:9002")
    selected[0] = second_embedder
    rebuilt = rebuild_derived_memories(vault, provider=generator)

    assert generator.calls == 1
    assert rebuilt["reused_chunks"] == 1
    assert rebuilt["reused_embeddings"] == 0
    assert first_embedder.calls == 1
    assert second_embedder.calls == 1


def test_changed_generator_endpoint_does_not_reuse_response(vault: Path) -> None:
    """Do not reuse model output after the effective generator endpoint changes."""

    class EndpointProvider(FixedProvider):
        def __init__(self, base_url: str) -> None:
            super().__init__()
            self.base_url = base_url

    configure(vault)
    first_provider = EndpointProvider("http://127.0.0.1:8001")
    rebuild_derived_memories(vault, provider=first_provider)

    second_provider = EndpointProvider("http://127.0.0.1:8002")
    rebuilt = rebuild_derived_memories(vault, provider=second_provider)

    assert first_provider.calls == 1
    assert second_provider.calls == 1
    assert rebuilt["generated_chunks"] == 1
    assert rebuilt["reused_chunks"] == 0
    assert rebuilt["reused_embeddings"] == 0


def test_quick_check_and_search_do_not_rebuild_source_units(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep query-time freshness checks independent from passage creation."""

    configure(vault)
    rebuild_derived_memories(vault, provider=FixedProvider())

    def fail_source_units(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("source units must not be built")

    monkeypatch.setattr("memory_store.derived_memory._source_units", fail_source_units)

    assert check_derived_memories(vault, deep=False)["status"] == "pass"
    assert search_derived_memories(vault, "Cedar")["status"] == "ok"
    deep = check_derived_memories(vault)
    assert deep["status"] == "fail"
    assert "invalid_derived_sources" in {error["code"] for error in deep["errors"]}


def test_search_wraps_corrupt_database_data(vault: Path) -> None:
    """Report stored JSON corruption as one derived-memory search error."""

    configure(vault)
    rebuild_derived_memories(vault, provider=FixedProvider())
    generation = current_generation(vault)
    database = vault / ".generated" / "indexes" / "derived-memory" / "generations" / generation / "index.sqlite"
    with sqlite3.connect(database) as conn:
        conn.execute("UPDATE memories SET embedding_json = ?", ("not-json",))
        conn.commit()

    with pytest.raises(DerivedMemoryError, match="could not be searched safely"):
        search_derived_memories(vault, "Cedar")


def test_shadow_mode_uses_the_same_published_generation(vault: Path) -> None:
    """Change ranking mode without making unchanged generated data stale."""

    configure(vault)
    rebuild_derived_memories(vault, provider=FixedProvider())

    configure(vault, mode="shadow")
    checked = check_derived_memories(vault)
    searched = search_derived_memories(vault, "Cedar")

    assert checked["status"] == "pass"
    assert searched["status"] == "ok"
    assert searched["mode"] == "shadow"
    assert searched["warnings"]


def test_invalid_rebuild_keeps_previous_generation(vault: Path) -> None:
    """Keep the published pointer when validation rejects provider output."""

    configure(vault)
    rebuild_derived_memories(vault, provider=FixedProvider())
    before = current_generation(vault)
    page = vault / "wiki" / "archive.md"
    page.write_text(page.read_text(encoding="utf-8") + "A changed source line.\n", encoding="utf-8")

    with pytest.raises(DerivedMemoryError, match="does not occur verbatim"):
        rebuild_derived_memories(vault, provider=InvalidQuoteProvider())

    assert current_generation(vault) == before
    assert check_derived_memories(vault)["status"] == "fail"


def test_pointer_failure_removes_unreferenced_final_generation(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Remove a completed generation when its pointer cannot be published."""

    configure(vault)
    provider = FixedProvider()
    first = rebuild_derived_memories(vault, provider=provider)
    generations = vault / ".generated" / "indexes" / "derived-memory" / "generations"
    before = {path.name for path in generations.iterdir()}

    def fail_pointer(base: Path, generation_id: str, published_at: str) -> None:
        raise OSError("pointer publication failed")

    monkeypatch.setattr(derived_memory_module, "_publish_pointer", fail_pointer)

    with pytest.raises(OSError, match="pointer publication failed"):
        rebuild_derived_memories(vault, provider=provider)

    assert current_generation(vault) == first["generation_id"]
    assert {path.name for path in generations.iterdir()} == before


def test_search_reports_stale_source_without_generation(vault: Path) -> None:
    """Do not call a model or use stale evidence during normal search."""

    configure(vault)
    provider = FixedProvider()
    rebuild_derived_memories(vault, provider=provider)
    page = vault / "wiki" / "archive.md"
    page.write_text(page.read_text(encoding="utf-8") + "The source changed.\n", encoding="utf-8")

    result = search_derived_memories(vault, "Cedar")

    assert result["status"] == "stale"
    assert result["results"] == []
    assert provider.calls == 1


def test_remote_provider_requires_separate_double_opt_in(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject an injected remote provider unless both permissions are present."""

    configure(vault, allow_remote=True)
    monkeypatch.delenv("MEMORY_STORE_ALLOW_REMOTE_DERIVED_MEMORY", raising=False)
    provider = RemoteProvider()

    with pytest.raises(DerivedMemoryError, match="MEMORY_STORE_ALLOW_REMOTE_DERIVED_MEMORY"):
        rebuild_derived_memories(vault, provider=provider)

    assert provider.calls == 0


def test_remote_generation_skips_secret_like_source(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep secret-like source text out of remote generation prompts."""

    configure(vault, allow_remote=True)
    monkeypatch.setenv("MEMORY_STORE_ALLOW_REMOTE_DERIVED_MEMORY", "true")
    page = vault / "wiki" / "archive.md"
    page.write_text(
        "# Archive\n\nThe archive service uses Cedar.\n\napi_key=abcdefghijklmnopqrstuvwxyz123456\n",
        encoding="utf-8",
    )
    provider = RemoteProvider()

    rebuilt = rebuild_derived_memories(vault, provider=provider)

    assert rebuilt["status"] == "ok"
    assert rebuilt["memories"] == 0
    assert rebuilt["skipped_remote_secrets"] == 1
    assert provider.calls == 0


def test_remote_generation_applies_the_sensitivity_ceiling(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep passages above the remote sensitivity ceiling out of prompts."""

    config = load_config(vault)
    config["memory"]["default_sensitivity"] = "private"
    (vault / "memory.yaml").write_text(
        dump_yaml({key: value for key, value in config.items() if not key.startswith("_")}),
        encoding="utf-8",
    )
    configure(vault, allow_remote=True, remote_max_sensitivity="public")
    monkeypatch.setenv("MEMORY_STORE_ALLOW_REMOTE_DERIVED_MEMORY", "true")
    provider = RemoteProvider()

    rebuilt = rebuild_derived_memories(vault, provider=provider)

    assert rebuilt["status"] == "ok"
    assert rebuilt["memories"] == 0
    assert rebuilt["skipped_remote_sensitivity"] == 1
    assert provider.calls == 0


def test_strict_response_shape_rejects_extra_keys(vault: Path) -> None:
    """Reject provider metadata outside the documented response contract."""

    class ExtraKeyProvider(FixedProvider):
        def complete(self, *, system_prompt: str, user_prompt: str) -> str:
            self.calls += 1
            return '{"memories": [], "notes": "unsupported"}'

    configure(vault)

    with pytest.raises(DerivedMemoryError, match="only a memories array"):
        rebuild_derived_memories(vault, provider=ExtraKeyProvider())


def test_rebuild_rejects_a_whitespace_only_evidence_quote(vault: Path) -> None:
    """Require evidence quotes to contain source text."""

    class WhitespaceQuoteProvider(FixedProvider):
        def complete(self, *, system_prompt: str, user_prompt: str) -> str:
            del system_prompt, user_prompt
            self.calls += 1
            return json.dumps(
                {
                    "memories": [
                        {
                            "text": "Cedar is the archive service identifier.",
                            "evidence_quote": "   ",
                        }
                    ]
                }
            )

    configure(vault)

    with pytest.raises(DerivedMemoryError, match="nonempty strings"):
        rebuild_derived_memories(vault, provider=WhitespaceQuoteProvider())


def test_rebuild_excludes_pages_from_another_vault_scope(vault: Path) -> None:
    """Generate propositions only from pages in the selected vault scope."""

    other = vault / "wiki" / "other-scope.md"
    other.write_text(
        "---\n"
        "id: other_scope\n"
        "title: Other scope\n"
        "scope: other\n"
        "sensitivity: public\n"
        "---\n"
        "# Other scope\n\nThe archive service uses Cedar.\n",
        encoding="utf-8",
    )
    configure(vault)
    provider = FixedProvider()

    rebuilt = rebuild_derived_memories(vault, provider=provider)
    searched = search_derived_memories(vault, "Cedar", limit=10)

    assert rebuilt["source_chunks"] == 1
    assert provider.calls == 1
    assert {item["path"] for item in searched["results"]} == {"wiki/archive.md"}


def test_search_caps_results_per_source_path(vault: Path) -> None:
    """Keep derived candidate results diverse across source pages."""

    class PageProvider(FixedProvider):
        def complete(self, *, system_prompt: str, user_prompt: str) -> str:
            del system_prompt
            self.calls += 1
            source = json.loads(user_prompt)["source"]
            lines = [line for line in str(source["text"]).splitlines() if line and not line.startswith("#")]
            if not lines:
                return '{"memories": []}'
            quote = lines[0]
            return json.dumps(
                {
                    "memories": [
                        {
                            "text": f"{source['title']} contains the archive beacon.",
                            "evidence_quote": quote,
                        }
                    ]
                }
            )

    second = vault / "wiki" / "second.md"
    second.write_text("# Second\n\nThe second archive uses Maple.\n", encoding="utf-8")
    configure(vault)
    rebuild_derived_memories(vault, provider=PageProvider())

    searched = search_derived_memories(vault, "archive beacon", limit=2, max_per_path=1)

    assert len(searched["results"]) == 2
    assert len({item["path"] for item in searched["results"]}) == 2
