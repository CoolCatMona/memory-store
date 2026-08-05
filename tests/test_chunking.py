"""Tests for structure-aware Markdown passages and catalog passage search."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from memory_store.chunking import (
    CHUNKER_NAME,
    CHUNKER_VERSION,
    chunk_markdown,
    estimate_tokens,
    passage_config,
)
from memory_store.config import MemoryConfigError
from memory_store.indexer import CATALOG_SCHEMA_VERSION, check_index, rebuild_index, search_document_chunks


def test_chunk_markdown_preserves_exact_text_and_source_coordinates() -> None:
    body = (
        "# Project\n"
        "\n"
        "First paragraph has  two spaces.  \n"
        "\n"
        "Second paragraph keeps its text.\n"
        "\n"
        "## Decision\n"
        "\n"
        "The selected value is seven.\n"
    )
    metadata = {
        "document_type": "decision",
        "document_status": "accepted",
        "scope": "team",
        "sensitivity": "internal",
    }

    chunks = chunk_markdown(
        body,
        path="wiki\\project.md",
        title="Project record",
        source_hash="a" * 64,
        metadata=metadata,
    )

    assert len(chunks) == 2
    first, second = chunks
    assert first.path == "wiki/project.md"
    assert first.text == "# Project\n\nFirst paragraph has  two spaces.  \n\nSecond paragraph keeps its text.\n"
    assert body[first.start_char : first.end_char] == first.text
    assert first.heading_path == ("Project",)
    assert first.start_line == 1
    assert first.end_line == 5
    assert first.embedding_text.endswith(first.text)
    assert "Document: Project record" in first.embedding_text
    assert "Section: Project" in first.embedding_text
    assert second.heading_path == ("Project", "Decision")
    assert body[second.start_char : second.end_char] == second.text
    assert second.text == "## Decision\n\nThe selected value is seven.\n"
    assert second.start_line == 7
    assert second.end_line == 9
    assert second.source_hash == "a" * 64
    assert second.metadata["document_type"] == "decision"
    assert second.metadata["document_status"] == "accepted"
    assert second.metadata["scope"] == "team"
    assert second.metadata["sensitivity"] == "internal"
    assert second.metadata["chunker"] == CHUNKER_NAME
    assert second.metadata["chunker_version"] == CHUNKER_VERSION
    assert second.estimated_tokens == estimate_tokens(second.text)
    assert second.to_dict()["heading_path"] == ["Project", "Decision"]
    json.dumps(second.to_dict())


def test_structural_blocks_remain_whole_when_they_fit() -> None:
    body = (
        "# Lists\n\n"
        "- first\n"
        "- second\n\n"
        "# Table\n\n"
        "| Name | Value |\n"
        "| --- | --- |\n"
        "| alpha | 1 |\n\n"
        "# Code\n\n"
        "```python\n"
        "value = 7\n"
        "print(value)\n"
        "```\n"
    )

    chunks = chunk_markdown(body, path="wiki/structures.md", title="Structures")

    assert [chunk.metadata["block_kinds"] for chunk in chunks] == [
        ["heading", "list"],
        ["heading", "table"],
        ["heading", "code"],
    ]
    assert chunks[0].text == "# Lists\n\n- first\n- second\n"
    assert chunks[1].text == "# Table\n\n| Name | Value |\n| --- | --- |\n| alpha | 1 |\n"
    assert chunks[2].text == "# Code\n\n```python\nvalue = 7\nprint(value)\n```\n"
    for chunk in chunks:
        assert body[chunk.start_char : chunk.end_char] == chunk.text


def test_heading_uses_hard_limit_to_keep_its_first_evidence_block() -> None:
    body = "# Scope\n\n" + "This paragraph gives the section evidence. " * 3 + "\n"
    limits = {
        "target_chars": 80,
        "max_chars": 240,
        "target_tokens": 24,
        "max_tokens": 80,
    }

    chunks = chunk_markdown(body, path="wiki/scope.md", title="Scope", config=limits)

    assert len(chunks) == 1
    assert chunks[0].text == body
    assert chunks[0].metadata["block_kinds"] == ["heading", "paragraph"]
    assert len(chunks[0].embedding_text) > limits["target_chars"]
    assert len(chunks[0].embedding_text) <= limits["max_chars"]


def test_loose_lists_and_setext_headings_keep_structure() -> None:
    body = "Main\n====\n\n- first\n\n- second\n\nDetail\n------\n\nText.\n"

    chunks = chunk_markdown(body, path="wiki/setext.md", title="Setext")

    assert len(chunks) == 2
    assert chunks[0].heading_path == ("Main",)
    assert chunks[0].text == "Main\n====\n\n- first\n\n- second\n"
    assert chunks[0].metadata["block_kinds"] == ["heading", "list"]
    assert chunks[1].heading_path == ("Main", "Detail")
    assert chunks[1].text == "Detail\n------\n\nText.\n"


def test_oversized_blocks_obey_hard_character_and_token_limits() -> None:
    paragraph = " ".join(f"statement-{index}." for index in range(80)) + "\n"
    body = f"# Limits\n\n{paragraph}"
    limits = {
        "target_chars": 72,
        "max_chars": 84,
        "target_tokens": 16,
        "max_tokens": 20,
    }

    chunks = chunk_markdown(body, path="wiki/limits.md", title="Bounded passage", config=limits)

    assert len(chunks) > 10
    joined = "".join(chunk.text for chunk in chunks)
    assert joined.replace("\n\n", "\n") == body.replace("\n\n", "\n")
    assert all(len(chunk.embedding_text) <= limits["max_chars"] for chunk in chunks)
    assert all(estimate_tokens(chunk.embedding_text) <= limits["max_tokens"] for chunk in chunks)
    assert all(body[chunk.start_char : chunk.end_char] == chunk.text for chunk in chunks)
    assert [chunk.start_char for chunk in chunks] == sorted(chunk.start_char for chunk in chunks)
    assert all(
        not body[left.end_char : right.start_char].strip()
        for left, right in zip(chunks, chunks[1:])
    )


def test_long_unbroken_text_uses_deterministic_character_splits() -> None:
    body = "x" * 400
    limits = {"target_chars": 40, "max_chars": 48, "target_tokens": 16, "max_tokens": 20}

    first = chunk_markdown(body, path="raw/value.md", title="Long", config=limits)
    second = chunk_markdown(body, path="raw/value.md", title="Long", config=limits)

    assert "".join(chunk.text for chunk in first) == body
    assert [chunk.chunk_id for chunk in first] == [chunk.chunk_id for chunk in second]
    assert all(len(chunk.embedding_text) <= 48 for chunk in first)
    assert all(estimate_tokens(chunk.embedding_text) <= 20 for chunk in first)


def test_chunk_identifiers_include_path_position_and_source_hash() -> None:
    body = "Repeated text.\n\nRepeated text.\n"
    chunks = chunk_markdown(
        body,
        path="wiki/a.md",
        title="A",
        source_hash="1" * 64,
        config={"target_chars": 16, "max_chars": 64, "target_tokens": 16, "max_tokens": 32},
    )
    other_path = chunk_markdown(
        body,
        path="wiki/b.md",
        title="A",
        source_hash="1" * 64,
        config={"target_chars": 16, "max_chars": 64, "target_tokens": 16, "max_tokens": 32},
    )
    other_hash = chunk_markdown(
        body,
        path="wiki/a.md",
        title="A",
        source_hash="2" * 64,
        config={"target_chars": 16, "max_chars": 64, "target_tokens": 16, "max_tokens": 32},
    )

    assert len(chunks) == 2
    assert chunks[0].text == chunks[1].text
    assert chunks[0].chunk_id != chunks[1].chunk_id
    assert chunks[0].chunk_id != other_path[0].chunk_id
    assert chunks[0].chunk_id != other_hash[0].chunk_id


def test_passage_config_supports_current_and_legacy_vector_settings() -> None:
    legacy = passage_config(
        {
            "retrieval": {
                "vector": {
                    "chunk_chars": 777,
                    "chunk_target_tokens": 123,
                    "chunk_max_tokens": 222,
                }
            }
        }
    )
    current = passage_config(
        {
            "retrieval": {
                "vector": {"chunk_chars": 777, "chunk_max_tokens": 222},
                "chunking": {
                    "target_chars": 500,
                    "max_chars": 700,
                    "target_tokens": 100,
                    "max_tokens": 200,
                },
            }
        }
    )

    assert legacy == {
        "target_chars": 777,
        "max_chars": 777,
        "target_tokens": 123,
        "max_tokens": 222,
    }
    assert current == {
        "target_chars": 500,
        "max_chars": 700,
        "target_tokens": 100,
        "max_tokens": 200,
    }


@pytest.mark.parametrize(
    "settings",
    [
        {"target_chars": 101, "max_chars": 100},
        {"target_tokens": 101, "max_tokens": 100},
        {"max_chars": "100"},
    ],
)
def test_passage_config_rejects_invalid_limits(settings: dict[str, object]) -> None:
    with pytest.raises(MemoryConfigError):
        passage_config({"retrieval": {"chunking": settings}})


def test_catalog_stores_shared_passages_and_supports_lexical_search(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / "wiki").mkdir(parents=True)
    (vault / "memory.yaml").write_text(
        "vault:\n  scope: team\nretrieval:\n  vector:\n    chunk_chars: 1200\n",
        encoding="utf-8",
    )
    (vault / "wiki" / "alpha.md").write_text(
        "---\nid: alpha\ntitle: Alpha\ntype: decision\nscope: team\nstatus: accepted\nsensitivity: internal\n---\n"
        "# Result\n\nThe calibrated threshold is seventeen units. 校准值为十七。\n",
        encoding="utf-8",
    )
    (vault / "wiki" / "other.md").write_text(
        "---\nid: other\ntitle: Other\nscope: private\n---\n# Other\n\nSeventeen appears elsewhere.\n",
        encoding="utf-8",
    )

    result = rebuild_index(vault)

    assert result["document_chunks"] == 2
    catalog = vault / ".generated" / "indexes" / "catalog.sqlite"
    conn = sqlite3.connect(catalog)
    conn.row_factory = sqlite3.Row
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == CATALOG_SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM documents_fts").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM document_chunks").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM document_chunks_fts").fetchone()[0] == 2
        rows = search_document_chunks(conn, "calibrated seventeen", "team", 5)
        unicode_rows = search_document_chunks(conn, "校准值为十七", "team", 5)
    finally:
        conn.close()

    assert len(rows) == 1
    row = rows[0]
    assert row["path"] == "wiki/alpha.md"
    assert row["title"] == "Alpha"
    assert row["type"] == "decision"
    assert row["status"] == "accepted"
    assert row["scope"] == "team"
    assert row["sensitivity"] == "internal"
    assert row["text"] == "# Result\n\nThe calibrated threshold is seventeen units. 校准值为十七。\n"
    assert json.loads(row["heading_path_json"]) == ["Result"]
    assert row["start_char"] < row["end_char"]
    assert isinstance(row["fts_rank"], float)
    assert [item["path"] for item in unicode_rows] == ["wiki/alpha.md"]


def test_heading_only_documents_create_exact_heading_evidence() -> None:
    chunks = chunk_markdown("# One\n\n## Two\n", path="wiki/headings.md", title="Headings")

    assert [chunk.text for chunk in chunks] == ["# One\n", "## Two\n"]
    assert [chunk.heading_path for chunk in chunks] == [("One",), ("One", "Two")]


def test_catalog_check_detects_passage_artifact_corruption(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / "wiki").mkdir(parents=True)
    (vault / "memory.yaml").write_text("vault:\n  scope: team\n", encoding="utf-8")
    (vault / "wiki" / "page.md").write_text("# Page\n\nExact evidence.\n", encoding="utf-8")
    rebuild_index(vault)
    catalog = vault / ".generated" / "indexes" / "catalog.sqlite"

    conn = sqlite3.connect(catalog)
    try:
        conn.execute("UPDATE document_chunks SET text = 'changed'")
        conn.commit()
    finally:
        conn.close()

    report = check_index(vault)

    assert report["status"] == "fail"
    assert "invalid_catalog_chunk" in {item["code"] for item in report["errors"]}


def test_catalog_check_detects_changed_passage_configuration(tmp_path: Path) -> None:
    """Require a catalog rebuild after a passage limit changes."""

    vault = tmp_path / "vault"
    (vault / "wiki").mkdir(parents=True)
    config = vault / "memory.yaml"
    config.write_text("vault:\n  scope: team\n", encoding="utf-8")
    (vault / "wiki" / "page.md").write_text("# Page\n\nExact evidence.\n", encoding="utf-8")
    rebuild_index(vault)
    config.write_text(
        "vault:\n"
        "  scope: team\n"
        "retrieval:\n"
        "  chunking:\n"
        "    target_chars: 600\n"
        "    max_chars: 1200\n"
        "    target_tokens: 128\n"
        "    max_tokens: 384\n",
        encoding="utf-8",
    )

    report = check_index(vault)

    assert report["status"] == "fail"
    assert "stale_catalog_configuration" in {item["code"] for item in report["errors"]}


def test_catalog_check_detects_false_passage_line_coordinates(tmp_path: Path) -> None:
    """Verify stored line positions against the normalized Markdown body."""

    vault = tmp_path / "vault"
    (vault / "wiki").mkdir(parents=True)
    (vault / "memory.yaml").write_text("vault:\n  scope: team\n", encoding="utf-8")
    (vault / "wiki" / "page.md").write_text("# Page\n\nExact evidence.\n", encoding="utf-8")
    rebuild_index(vault)
    catalog = vault / ".generated" / "indexes" / "catalog.sqlite"
    with sqlite3.connect(catalog) as conn:
        conn.execute("UPDATE document_chunks SET start_line = start_line + 1")
        conn.commit()

    report = check_index(vault)

    assert report["status"] == "fail"
    assert "invalid_catalog_chunk" in {item["code"] for item in report["errors"]}
