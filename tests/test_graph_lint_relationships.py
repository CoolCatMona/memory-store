"""Relationship-lint tests for source-backed memory links."""

from __future__ import annotations

from pathlib import Path

from memory_store.graph import enable_graph, rebuild_graph
from memory_store.indexer import rebuild_index
from memory_store.linting import lint_memory
from memory_store.scaffold import scaffold_vault


def test_source_related_page_is_reciprocal_when_target_cites_source(tmp_path: Path) -> None:
    """Treat a target citation as the reverse side of a source relationship."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    source_path = vault / "raw" / "imports" / "source.md"
    source_path.write_text(
        "---\n"
        "id: source_relationship_test\n"
        "title: Relationship Source\n"
        "type: source\n"
        "scope: general\n"
        "related_pages:\n"
        "  - wiki/concepts/target.md\n"
        "---\n\n"
        "# Relationship Source\n",
        encoding="utf-8",
    )
    target_path = vault / "wiki" / "concepts" / "target.md"
    target_path.write_text(
        "---\n"
        "id: concept_relationship_target\n"
        "title: Relationship Target\n"
        "type: concept\n"
        "scope: general\n"
        "sources:\n"
        "  - raw/imports/source.md\n"
        "---\n\n"
        "# Relationship Target\n",
        encoding="utf-8",
    )
    enable_graph(vault)
    rebuild_index(vault)
    rebuild_graph(vault)

    report = lint_memory(vault)

    assert not any(
        item["code"] == "one_way_related_page" and item["path"] == "raw/imports/source.md"
        for item in report["relationship_warnings"]
    )
