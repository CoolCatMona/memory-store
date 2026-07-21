"""Focused graph coverage for Markdown and Obsidian link resolution."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from memory_store.graph import check_graph, rebuild_graph, related_nodes
from memory_store.indexer import rebuild_index
from memory_store.scaffold import scaffold_vault


def write_page(vault: Path, relative_path: str, title: str, body: str = "") -> Path:
    """Write a small indexed Markdown page.

    Args:
        vault: Vault root.
        relative_path: Vault-relative page path.
        title: Page heading.
        body: Optional Markdown body.

    Returns:
        Path to the written page.
    """

    path = vault / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {title}\n\n{body}\n", encoding="utf-8")
    return path


def test_short_relative_and_qualified_links_reach_indexed_pages(tmp_path: Path) -> None:
    """Resolve ordinary local links without changing qualified targets."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    write_page(
        vault,
        "wiki/concepts/alpha.md",
        "Alpha",
        "\n".join(
            [
                "[[Beta]]",
                "[[Display Beta]]",
                "[Gamma](gamma.md)",
                "[[../systems/Delta]]",
                "[[wiki/decisions/epsilon.md]]",
            ]
        ),
    )
    write_page(vault, "wiki/concepts/beta.md", "Beta")
    write_page(vault, "wiki/projects/project-beta.md", "Display Beta")
    write_page(vault, "wiki/concepts/gamma.md", "Gamma")
    write_page(vault, "wiki/systems/delta.md", "Delta")
    write_page(vault, "wiki/decisions/epsilon.md", "Epsilon")

    index_result = rebuild_index(vault)
    rebuild_graph(vault)

    assert index_result["link_issues"] == []
    graph = json.loads((vault / ".generated" / "indexes" / "graph.json").read_text(encoding="utf-8"))
    alpha_targets = {
        edge["target"]
        for edge in graph["edges"]
        if edge["source"] == "wiki/concepts/alpha.md"
    }
    assert alpha_targets == {
        "wiki/concepts/beta.md",
        "wiki/projects/project-beta.md",
        "wiki/concepts/gamma.md",
        "wiki/systems/delta.md",
        "wiki/decisions/epsilon.md",
    }

    related = related_nodes(vault, "wiki/concepts/alpha.md")
    assert {item["node"]["id"] for item in related["related"]} == alpha_targets
    assert check_graph(vault)["warnings"] == []


def test_ambiguous_and_unresolved_links_are_reported_without_guessing(tmp_path: Path) -> None:
    """Keep unsafe short-link matches dangling and report why."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    write_page(
        vault,
        "wiki/concepts/alpha.md",
        "Alpha",
        "[[Shared]]\n[[Common title]]\n[[Missing Page]]",
    )
    write_page(vault, "wiki/concepts/shared.md", "Concept Shared")
    write_page(vault, "wiki/projects/shared.md", "Project Shared")
    write_page(vault, "wiki/systems/first.md", "Common title")
    write_page(vault, "wiki/decisions/second.md", "Common title")

    index_result = rebuild_index(vault)
    issues = {item["target"]: item for item in index_result["link_issues"]}

    assert issues["Shared"]["status"] == "ambiguous"
    assert issues["Shared"]["candidates"] == [
        "wiki/concepts/shared.md",
        "wiki/projects/shared.md",
    ]
    assert issues["Common title"]["status"] == "ambiguous"
    assert issues["Common title"]["candidates"] == [
        "wiki/decisions/second.md",
        "wiki/systems/first.md",
    ]
    assert issues["Missing Page"] == {
        "source": "wiki/concepts/alpha.md",
        "target": "Missing Page",
        "status": "unresolved",
        "candidates": [],
    }

    rebuild_graph(vault)
    graph = json.loads((vault / ".generated" / "indexes" / "graph.json").read_text(encoding="utf-8"))
    issue_edges = {
        edge["original_target"]: edge
        for edge in graph["edges"]
        if edge["source"] == "wiki/concepts/alpha.md"
    }
    assert issue_edges["Shared"]["resolution_status"] == "ambiguous"
    assert issue_edges["Common title"]["resolution_status"] == "ambiguous"
    assert issue_edges["Missing Page"]["resolution_status"] == "unresolved"
    assert related_nodes(vault, "wiki/concepts/alpha.md")["related"] == []

    report = check_graph(vault)
    warnings_by_target: dict[str, dict[str, Any]] = {
        warning["target"]: warning for warning in report["warnings"]
    }
    assert report["status"] == "pass"
    assert warnings_by_target["Shared"]["code"] == "ambiguous_link_target"
    assert warnings_by_target["Common title"]["code"] == "ambiguous_link_target"
    assert warnings_by_target["Missing Page"]["code"] == "unresolved_link_target"
