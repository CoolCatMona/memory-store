"""Focused tests for generated-index freshness and retrieval quality."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import memory_store.retrieval as retrieval
import memory_store.vectors as vectors
from memory_store.config import load_config, save_config
from memory_store.graph import check_graph, enable_graph, rebuild_graph, related_nodes
from memory_store.indexer import check_index, rebuild_index
from memory_store.retrieval import search, source_snippets
from memory_store.scaffold import scaffold_vault
from memory_store.vectors import check_vectors, enable_vector, rebuild_vectors, search_vectors


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """Create a small personal vault without Git."""

    return scaffold_vault(tmp_path / "vault", "personal", "Personal Memory", init_git=False)


def write_page(vault: Path, relative_path: str, text: str) -> Path:
    """Write one indexable Markdown page.

    Args:
        vault: Vault root.
        relative_path: Vault-relative Markdown path.
        text: Page contents.

    Returns:
        Written page path.
    """

    path = vault / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def error_codes(report: dict[str, Any]) -> set[str]:
    """Return error codes from a generated-layer check.

    Args:
        report: Check result.

    Returns:
        Set of error code strings.
    """

    return {str(error["code"]) for error in report.get("errors", [])}


def test_catalog_check_and_search_handle_added_changed_deleted_files(vault: Path) -> None:
    """Detect every source mutation and rebuild the catalog before searching."""

    rebuild_index(vault)
    page = write_page(vault, "wiki/concepts/freshness.md", "# Freshness\n\norchidfreshness added\n")

    assert "unindexed_document" in error_codes(check_index(vault))
    assert any(item["path"] == "wiki/concepts/freshness.md" for item in search(vault, "orchidfreshness", mode="full-text")["results"])
    assert check_index(vault)["status"] == "pass"

    page.write_text("# Freshness\n\ncedarfreshness changed\n", encoding="utf-8")

    assert "stale_document" in error_codes(check_index(vault))
    assert any(item["path"] == "wiki/concepts/freshness.md" for item in search(vault, "cedarfreshness", mode="full-text")["results"])
    assert check_index(vault)["status"] == "pass"

    page.unlink()

    assert "missing_document" in error_codes(check_index(vault))
    assert all(item["path"] != "wiki/concepts/freshness.md" for item in search(vault, "cedarfreshness", mode="full-text")["results"])
    assert check_index(vault)["status"] == "pass"


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("added", "unindexed_document"),
        ("changed", "stale_document"),
        ("deleted", "missing_document"),
    ],
)
def test_vector_and_graph_checks_detect_source_coverage_changes(
    vault: Path,
    mutation: str,
    expected_code: str,
) -> None:
    """Use the same source coverage rules for vector and graph checks."""

    page = write_page(vault, "wiki/concepts/original.md", "# Original\n\ninitial coverage\n")
    enable_vector(vault, backend="sqlite", embedder="local-hash", dimensions=64)
    enable_graph(vault)
    rebuild_vectors(vault)
    rebuild_graph(vault)

    if mutation == "added":
        write_page(vault, "wiki/concepts/added.md", "# Added\n\nnew coverage\n")
    elif mutation == "changed":
        page.write_text("# Original\n\nchanged coverage\n", encoding="utf-8")
    else:
        page.unlink()

    assert expected_code in error_codes(check_vectors(vault))
    assert expected_code in error_codes(check_graph(vault))


def test_searches_rebuild_stale_catalog_vector_and_graph_layers(vault: Path) -> None:
    """Refresh each disposable generated layer when a query observes staleness."""

    page = write_page(vault, "wiki/concepts/rebuild.md", "# Rebuild\n\nold generated state\n")
    enable_vector(vault, backend="sqlite", embedder="local-hash", dimensions=64)
    enable_graph(vault)
    rebuild_index(vault)
    rebuild_vectors(vault)
    rebuild_graph(vault)
    page.write_text("# Rebuild\n\nmaplerefresh query state\n", encoding="utf-8")

    lexical = search(vault, "maplerefresh", mode="full-text", limit=10)
    semantic = search_vectors(vault, "maplerefresh", limit=10)
    graph = related_nodes(vault, "wiki/concepts/rebuild.md")

    assert any(item["path"] == "wiki/concepts/rebuild.md" for item in lexical["results"])
    assert any(item["path"] == "wiki/concepts/rebuild.md" for item in semantic["results"])
    assert graph["node"]["id"] == "wiki/concepts/rebuild.md"
    assert check_index(vault)["status"] == "pass"
    assert check_vectors(vault)["status"] == "pass"
    assert check_graph(vault)["status"] == "pass"


def test_lexical_search_alias_and_invalid_mode(vault: Path) -> None:
    """Support the intuitive lexical alias and reject silent mode typos."""

    write_page(vault, "wiki/concepts/lexical-alias.md", "# Lexical Alias\n\nfindthisalias\n")

    bundle = search(vault, "findthisalias", mode="lexical", limit=5)

    assert bundle["mode"] == "full-text"
    assert bundle["results"][0]["path"] == "wiki/concepts/lexical-alias.md"
    with pytest.raises(ValueError, match="Unsupported search mode"):
        search(vault, "findthisalias", mode="typo")


def test_embedding_provider_reuses_a_loaded_model_in_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Construct one provider for repeated requests with the same model config."""

    constructed: list[str] = []

    class FakeSentenceTransformersProvider:
        """Minimal provider that records model construction."""

        name = vectors.DEFAULT_EMBEDDER
        dimensions = 3

        def __init__(self, model: str) -> None:
            """Record the requested model.

            Args:
                model: Model name.
            """

            self.model = model
            constructed.append(model)

        def encode(self, texts: list[str]) -> list[list[float]]:
            """Return fixed test vectors.

            Args:
                texts: Text inputs.

            Returns:
                One fixed vector per input.
            """

            return [[1.0, 0.0, 0.0] for _ in texts]

    monkeypatch.setattr(vectors, "SentenceTransformersProvider", FakeSentenceTransformersProvider)
    vectors._EMBEDDING_PROVIDER_CACHE.clear()
    config = {"embedder": vectors.DEFAULT_EMBEDDER, "model": "reuse-test-model"}
    try:
        first = vectors.embedding_provider(config)
        second = vectors.embedding_provider(dict(config))
    finally:
        vectors._EMBEDDING_PROVIDER_CACHE.clear()

    assert first is second
    assert constructed == ["reuse-test-model"]


def test_hybrid_search_fuses_lexical_and_semantic_rankings(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use semantic ranks even when lexical candidates already fill the limit."""

    write_page(vault, "wiki/concepts/lexical.md", "# fusionquery primary\n\nlexical leader\n")
    write_page(vault, "wiki/concepts/shared.md", "# Shared\n\nfusionquery shared candidate\n")
    write_page(vault, "wiki/concepts/semantic.md", "# Semantic\n\nsemantic-only candidate\n")
    enable_vector(vault, backend="sqlite", embedder="local-hash", dimensions=64)
    rebuild_index(vault)
    calls: list[str] = []

    def fake_vector_search(
        vault_path: str | Path,
        query: str,
        limit: int = 10,
        filters: dict[str, Any] | None = None,
        *,
        max_per_path: int | None = None,
    ) -> dict[str, Any]:
        """Return a semantic ranking that overlaps the lexical ranking.

        Args:
            vault_path: Ignored vault path.
            query: Search query.
            limit: Requested candidate limit.
            filters: Optional filters.

        Returns:
            Fake vector search bundle.
        """

        del vault_path, limit, filters, max_per_path
        calls.append(query)
        return {
            "status": "ok",
            "warnings": [],
            "results": [
                {
                    "path": "wiki/concepts/shared.md",
                    "title": "Shared",
                    "score": 0.99,
                    "snippet": "fusionquery shared candidate",
                    "sensitivity": None,
                    "match": {"mode": "vector", "model": "fake"},
                },
                {
                    "path": "wiki/concepts/semantic.md",
                    "title": "Semantic",
                    "score": 0.90,
                    "snippet": "semantic-only candidate",
                    "sensitivity": None,
                    "match": {"mode": "vector", "model": "fake"},
                },
            ],
        }

    monkeypatch.setattr(retrieval, "search_vectors", fake_vector_search)

    bundle = search(vault, "fusionquery", mode="hybrid", limit=2)

    assert calls == ["fusionquery"]
    assert bundle["results"][0]["path"] == "wiki/concepts/shared.md"
    assert bundle["results"][0]["match"]["lexical_rank"] == 2
    assert bundle["results"][0]["match"]["semantic_rank"] == 1


def test_source_snippets_select_the_most_query_relevant_source(vault: Path) -> None:
    """Choose relevant source evidence instead of the first cited source."""

    write_page(vault, "raw/imports/first.md", "# First\n\nGeneral unrelated notes.\n")
    write_page(vault, "raw/imports/relevant.md", "# Relevant\n\nNeutron evidence confirms the retrieval query.\n")

    snippets = source_snippets(
        vault,
        ["raw/imports/first.md", "raw/imports/relevant.md"],
        "neutron evidence",
        load_config(vault),
        limit=1,
    )

    assert snippets[0]["path"] == "raw/imports/relevant.md"
    assert "Neutron evidence" in snippets[0]["snippet"]


def test_memory_yaml_bounds_returned_search_context(vault: Path) -> None:
    """Enforce configured result and evidence limits for every search caller."""

    for index in range(4):
        write_page(
            vault,
            f"wiki/concepts/context-{index}.md",
            f"# Context {index}\n\n" + "boundedcontext " * 80,
        )
    config = load_config(vault)
    config["retrieval"].update(
        {
            "default_limit": 4,
            "max_limit": 4,
            "context_max_chars": 500,
            "snippet_chars": 240,
            "source_path_limit": 1,
            "source_snippet_limit": 0,
            "related_per_result": 0,
            "related_limit": 0,
        }
    )
    save_config(vault, config)

    bundle = search(vault, "boundedcontext", mode="full-text", explain=True)

    assert len(bundle["results"]) <= 4
    assert sum(len(item["snippet"]) for item in bundle["results"]) <= 500
    assert bundle["related"] == []
    assert bundle["explain"]["retrieval"]["context_max_chars"] == 500
    assert bundle["explain"]["retrieval"]["context_chars_returned"] <= 500
    with pytest.raises(ValueError, match="retrieval.max_limit"):
        search(vault, "boundedcontext", mode="full-text", limit=5)
