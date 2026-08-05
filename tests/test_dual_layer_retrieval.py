"""Integration tests for exact source passages and derived proposition retrieval."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from memory_store.chunking import estimate_tokens
from memory_store.config import load_config, save_config
from memory_store.derived_memory import rebuild_derived_memories
from memory_store.markdown import read_markdown
from memory_store.retrieval import (
    bound_result_context,
    ranked_passage_candidates,
    search,
    unique_passages,
)
from memory_store.scaffold import scaffold_vault
from memory_store.vectors import check_vectors, enable_vector, rebuild_vectors


class PropositionProvider:
    """Deterministic local proposition provider for integration tests."""

    name = "test-proposition"
    model = "test-proposition-v1"
    is_remote = False

    def complete(self, *, system_prompt: str, user_prompt: str) -> str:
        """Return one exact-quote proposition for each source passage."""

        del system_prompt
        request = json.loads(user_prompt)
        source = request["source"]
        source_text = str(source["text"])
        quote = next((line for line in source_text.splitlines() if line.strip()), source_text)
        proposition = (
            "The recovery identifier is zephyr protocol."
            if source["path"] == "wiki/concepts/recovery.md"
            else f"Source information for {source['title']}."
        )
        return json.dumps({"memories": [{"text": proposition, "evidence_quote": quote}]})


def make_vault(tmp_path: Path) -> Path:
    """Create a vector-enabled vault with multi-section source text."""

    root = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    page = root / "wiki" / "concepts" / "recovery.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        "# Recovery\n\n"
        "Routine deployment notes describe ordinary service restarts.\n\n"
        "## Emergency procedure\n\n"
        "The emergency codename is cobalt lantern. Keep this exact value for recovery.\n",
        encoding="utf-8",
    )
    other = root / "wiki" / "concepts" / "unrelated.md"
    other.write_text("# Unrelated\n\nOffice supply inventory and meeting room notes.\n", encoding="utf-8")
    enable_vector(root, backend="sqlite", embedder="local-hash", dimensions=128)
    config = load_config(root)
    config["retrieval"]["vector"].update(
        {
            "chunk_chars": 120,
            "chunk_target_tokens": 24,
            "chunk_max_tokens": 48,
            "derived_memory": {
                "mode": "active",
                "provider": "ollama",
                "model": "test-proposition-v1",
                "max_memories_per_chunk": 2,
                "max_memory_chars": 240,
                "allow_remote": False,
                "remote_max_sensitivity": "public",
            },
        }
    )
    save_config(root, config)
    rebuild_vectors(root)
    return root


def test_semantic_search_returns_the_exact_matched_source_passage(tmp_path: Path) -> None:
    """Keep the vector passage instead of reconstructing a page-level excerpt."""

    vault = make_vault(tmp_path)

    bundle = search(vault, "cobalt lantern", mode="semantic", limit=2)

    result = next(item for item in bundle["results"] if item["path"] == "wiki/concepts/recovery.md")
    passage = result["passages"][0]
    _, body = read_markdown(vault / result["path"])
    assert "cobalt lantern" in passage["text"]
    assert result["snippet"] == passage["text"]
    assert body[passage["start_char"] : passage["end_char"]] == passage["text"]
    assert passage["source_hash"]
    assert passage["heading_path"] == ["Recovery", "Emergency procedure"]


def test_active_derived_retrieval_returns_only_its_exact_source_quote(tmp_path: Path) -> None:
    """Use a proposition for rank and its source quote for returned evidence."""

    vault = make_vault(tmp_path)
    rebuilt = rebuild_derived_memories(vault, provider=PropositionProvider())
    assert rebuilt["status"] == "ok"

    bundle = search(vault, "zephyr protocol", mode="semantic", limit=5)

    result = next(item for item in bundle["results"] if item["path"] == "wiki/concepts/recovery.md")
    passage = result["passages"][0]
    _, body = read_markdown(vault / result["path"])
    assert passage["derived_memory_id"]
    assert passage["text"] in body
    assert "zephyr protocol" not in passage["text"].lower()
    assert "derived_text" not in result
    assert result["snippet"] == passage["text"]

    explained = search(vault, "zephyr protocol", mode="semantic", limit=5, explain=True)
    assert any(
        item["text"] == "The recovery identifier is zephyr protocol."
        for item in explained["explain"]["derived_matches"]
    )


def test_shadow_mode_reports_derived_matches_without_using_their_evidence(tmp_path: Path) -> None:
    """Keep shadow propositions outside ranking and passage selection."""

    vault = make_vault(tmp_path)
    rebuild_derived_memories(vault, provider=PropositionProvider())
    config = load_config(vault)
    config["retrieval"]["vector"]["derived_memory"]["mode"] = "shadow"
    save_config(vault, config)

    bundle = search(vault, "zephyr protocol", mode="semantic", limit=5, explain=True)

    assert bundle["explain"]["retrieval"]["derived_memory_mode"] == "shadow"
    assert bundle["explain"]["derived_matches"]
    assert all(
        "derived_memory_id" not in passage
        for result in bundle["results"]
        for passage in result["passages"]
    )


def test_search_enforces_the_estimated_evidence_token_budget(tmp_path: Path) -> None:
    """Bound exact evidence after ranking without losing source coordinates."""

    vault = make_vault(tmp_path)

    bundle = search(vault, "service recovery", mode="hybrid", limit=5, max_evidence_tokens=12)

    passage_tokens = sum(
        estimate_tokens(passage["text"])
        for result in bundle["results"]
        for passage in result["passages"]
    )
    assert bundle["evidence"]["estimated_tokens"] <= 12
    assert passage_tokens <= 12
    assert bundle["evidence"]["token_measurement"] == "estimated"


def test_search_rejects_an_excessive_evidence_token_budget(tmp_path: Path) -> None:
    """Reject a direct search budget above the shared upper bound."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)

    with pytest.raises(ValueError, match="between 1 and 100000"):
        search(vault, "query", max_evidence_tokens=100_001)


def test_vector_check_rejects_a_passage_with_invalid_source_coordinates(tmp_path: Path) -> None:
    """Detect vector evidence that no longer round-trips to Markdown."""

    vault = make_vault(tmp_path)
    database = vault / ".generated" / "indexes" / "vector.sqlite"
    with sqlite3.connect(database) as conn:
        conn.execute(
            "UPDATE vector_chunks SET start_char = start_char + 1 WHERE chunk_kind = 'document' AND id = (SELECT MIN(id) FROM vector_chunks WHERE chunk_kind = 'document')"
        )
        conn.commit()

    report = check_vectors(vault)

    assert report["status"] == "fail"
    assert "invalid_vector_passage" in {item["code"] for item in report["errors"]}


def test_vector_enable_preserves_passage_and_derived_settings(tmp_path: Path) -> None:
    """Keep optional vector settings when the embedding provider changes."""

    vault = make_vault(tmp_path)
    before = load_config(vault)["retrieval"]["vector"]

    enable_vector(vault, backend="sqlite", embedder="local-hash", dimensions=64)

    after = load_config(vault)["retrieval"]["vector"]
    assert after["chunk_max_tokens"] == before["chunk_max_tokens"]
    assert after["derived_memory"] == before["derived_memory"]


def test_low_budget_passage_keeps_a_query_match_near_the_end() -> None:
    """Select a coordinate-correct query span instead of an unrelated prefix."""

    text = "Opening context contains routine notes. " * 4 + "The code is cobalt lantern."
    result = {
        "path": "wiki/recovery.md",
        "snippet": text,
        "passages": [
            {
                "chunk_id": "chunk_recovery",
                "path": "wiki/recovery.md",
                "text": text,
                "start_char": 20,
                "end_char": 20 + len(text),
                "start_line": 4,
                "end_line": 4,
            }
        ],
        "source_snippets": [],
        "matched_facts": [],
    }

    bounded, _ = bound_result_context(
        [result],
        30,
        maximum_tokens=8,
        query="cobalt lantern",
    )

    passage = bounded[0]["passages"][0]
    relative_start = passage["start_char"] - 20
    assert "cobalt lantern" in passage["text"]
    assert passage["text"] == text[relative_start : relative_start + len(passage["text"])]
    assert passage["truncated"] is True


def test_low_budget_semantic_passage_without_query_anchor_is_omitted() -> None:
    """Do not return an unrelated compatibility prefix after passage rejection."""

    text = "A long semantic passage without any literal query term. " * 8
    result = {
        "path": "wiki/semantic.md",
        "snippet": text,
        "passages": [
            {
                "chunk_id": "semantic_chunk",
                "path": "wiki/semantic.md",
                "text": text,
                "start_char": 0,
                "end_char": len(text),
                "start_line": 1,
                "end_line": 1,
                "retrieval": {"source": "vector", "score": 0.9},
            }
        ],
        "source_snippets": [],
        "matched_facts": [],
    }

    bounded, characters = bound_result_context(
        [result],
        24,
        maximum_tokens=6,
        query="cobalt lantern",
    )

    assert bounded == []
    assert characters == 0


def test_evidence_allocator_visits_ranked_results_before_extra_passages() -> None:
    """Retain one passage for each result before a second passage."""

    results = []
    for rank, word in enumerate(("alpha", "bravo"), start=1):
        results.append(
            {
                "path": f"wiki/{word}.md",
                "snippet": "",
                "passages": [
                    {
                        "chunk_id": f"{word}_one",
                        "path": f"wiki/{word}.md",
                        "text": word,
                        "start_char": rank * 20,
                        "end_char": rank * 20 + len(word),
                        "start_line": 1,
                        "end_line": 1,
                    },
                    {
                        "chunk_id": f"{word}_two",
                        "path": f"wiki/{word}.md",
                        "text": "extra",
                        "start_char": rank * 20 + 10,
                        "end_char": rank * 20 + 15,
                        "start_line": 2,
                        "end_line": 2,
                    },
                ],
                "source_snippets": [],
                "matched_facts": [],
            }
        )

    bounded, _ = bound_result_context(
        results,
        10,
        maximum_tokens=10,
        query="alpha bravo",
    )

    assert [item["path"] for item in bounded] == ["wiki/alpha.md", "wiki/bravo.md"]
    assert [len(item["passages"]) for item in bounded] == [1, 1]


def test_fact_only_result_uses_the_matched_statement_as_primary_evidence() -> None:
    """Keep a matched fact when no body passage supplies the retrieval signal."""

    result = {
        "path": "wiki/recovery.md",
        "snippet": "",
        "passages": [],
        "source_snippets": [],
        "matched_facts": [
            {
                "kind": "fact",
                "statement": "The current recovery phrase is cobalt lantern.",
            }
        ],
    }

    bounded, _ = bound_result_context(
        [result],
        20,
        maximum_tokens=5,
        query="cobalt lantern",
    )

    assert bounded[0]["passages"] == []
    assert "cobalt lantern" in bounded[0]["matched_facts"][0]["statement"]
    assert bounded[0]["snippet"] == ""


def test_structural_fact_fields_obey_the_evidence_budget() -> None:
    """Count relationship predicate, target, and evidence as returned evidence."""

    oversized = {
        "path": "wiki/structural.md",
        "snippet": "",
        "passages": [],
        "source_snippets": [],
        "matched_facts": [
            {
                "kind": "structural",
                "predicate": "RELATED_TO",
                "target": "x" * 50_000,
                "statement": "",
                "evidence": "raw/source.md",
            }
        ],
    }

    bounded, characters = bound_result_context(
        [oversized],
        10,
        maximum_tokens=1,
        query="x",
    )

    assert bounded == []
    assert characters == 0

    compact = dict(oversized)
    compact["matched_facts"] = [
        {
            "kind": "structural",
            "predicate": "USES",
            "target": "Cedar",
            "statement": "",
            "evidence": "raw/source.md",
        }
    ]
    bounded, characters = bound_result_context(
        [compact],
        100,
        maximum_tokens=100,
        query="Cedar",
    )

    expected = "USES\nCedar\nraw/source.md"
    assert bounded[0]["matched_facts"] == compact["matched_facts"]
    assert characters == len(expected)


def test_search_closes_the_catalog_when_vector_search_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Release the catalog handle before a search error reaches the caller."""

    vault = make_vault(tmp_path)
    catalog = vault / ".generated" / "indexes" / "catalog.sqlite"

    def fail_vector_search(*args: object, **kwargs: object) -> dict[str, object]:
        del args, kwargs
        raise RuntimeError("injected vector failure")

    monkeypatch.setattr("memory_store.retrieval.search_vectors", fail_vector_search)

    with pytest.raises(RuntimeError, match="injected vector failure"):
        search(vault, "cobalt lantern", mode="semantic")

    catalog.unlink()
    assert not catalog.exists()


def test_equal_rank_lexical_passage_wins_an_overlapping_semantic_passage() -> None:
    """Use the direct query match when two lanes select the same source span."""

    common = {
        "path": "wiki/recovery.md",
        "text": "The exact code is cobalt lantern.",
        "start_char": 40,
        "end_char": 74,
        "start_line": 5,
        "end_line": 5,
    }
    lexical = {**common, "chunk_id": "lexical", "retrieval": {"source": "full-text"}}
    semantic = {**common, "chunk_id": "semantic", "retrieval": {"source": "vector"}}

    candidates = ranked_passage_candidates(
        "wiki/recovery.md",
        lexical_passages=[lexical],
        semantic_passages=[semantic],
        derived_passages=[],
        lexical_rank=1,
        semantic_rank=1,
        derived_rank=None,
    )
    selected = unique_passages(candidates, 1)

    assert selected[0]["chunk_id"] == "lexical"
