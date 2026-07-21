"""Reviewable updates and lifecycle handling for relationship assertions."""

from __future__ import annotations

import json
from pathlib import Path

from memory_store.graph import list_relationships, rebuild_graph, related_nodes
from memory_store.markdown import read_markdown
from memory_store.patches import apply_patch, create_relationship_patch, create_relationships_patch
from memory_store.relationships import relationship_records
from memory_store.scaffold import scaffold_vault
from memory_store.validate import validate_vault


def write_page(
    path: Path,
    *,
    page_id: str,
    page_type: str,
    title: str,
    relationships: str = "relationships: []",
) -> None:
    """Write one schema-valid durable page for relationship tests.

    Args:
        path: Destination Markdown path.
        page_id: Stable page identifier.
        page_type: Durable memory type.
        title: Human-readable page title.
        relationships: YAML block for explicit relationships.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"id: {page_id}\n"
        f"type: {page_type}\n"
        "scope: general\n"
        "status: draft\n"
        f"title: {title}\n"
        "created: 2026-07-01\n"
        "updated: 2026-07-01\n"
        "last_verified: 2026-07-01\n"
        "confidence: high\n"
        "sensitivity: private\n"
        "sources: []\n"
        f"{relationships}\n"
        "review_after: null\n"
        "---\n\n"
        f"# {title}\n\nOriginal body text that must be preserved.\n",
        encoding="utf-8",
    )


def test_legacy_relationships_receive_stable_generated_ids(tmp_path: Path) -> None:
    """Keep two-field relationships valid while exposing stable assertion ids."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    target = vault / "wiki" / "projects" / "target.md"
    subject = vault / "wiki" / "concepts" / "subject.md"
    write_page(target, page_id="project_target", page_type="project", title="Target")
    write_page(
        subject,
        page_id="concept_subject",
        page_type="concept",
        title="Subject",
        relationships=(
            "relationships:\n"
            "  - predicate: DEPENDS_ON\n"
            "    target: wiki/projects/target.md"
        ),
    )

    assert validate_vault(vault)["status"] == "pass"
    first = relationship_records(
        "wiki/concepts/subject.md",
        read_markdown(subject)[0]["relationships"],
    )
    second = relationship_records(
        "wiki/concepts/subject.md",
        read_markdown(subject)[0]["relationships"],
    )
    graph = rebuild_graph(vault)

    assert first == second
    assert first[0]["relationship_id"].startswith("rel_")
    assert graph["status"] == "ok"
    generated = next(
        edge
        for edge in rebuild_graph_data(vault)
        if edge.get("source") == "wiki/concepts/subject.md"
        and edge.get("predicate") == "DEPENDS_ON"
    )
    assert generated["relationship_id"] == first[0]["relationship_id"]


def rebuild_graph_data(vault: Path) -> list[dict[str, object]]:
    """Return generated graph edges after a rebuild.

    Args:
        vault: Memory vault path.

    Returns:
        Generated edge dictionaries.
    """

    rebuild_graph(vault)
    graph = json.loads((vault / ".generated" / "indexes" / "graph.json").read_text(encoding="utf-8"))
    return graph["edges"]


def test_relationship_update_replaces_bare_edge_and_preserves_body(tmp_path: Path) -> None:
    """Enrich one legacy edge through a valid proposal without duplicating it."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=True)
    target = vault / "wiki" / "projects" / "target.md"
    subject = vault / "wiki" / "concepts" / "subject.md"
    write_page(target, page_id="project_target", page_type="project", title="Target")
    write_page(
        subject,
        page_id="concept_subject",
        page_type="concept",
        title="Subject",
        relationships=(
            "relationships:\n"
            "  - predicate: DEPENDS_ON\n"
            "    target: wiki/projects/target.md"
        ),
    )

    proposal = create_relationship_patch(
        vault,
        source_path="wiki/concepts/subject.md",
        operation="update",
        relationship={
            "predicate": "DEPENDS_ON",
            "target": "wiki/projects/target.md",
            "statement": "Subject depends on Target for release planning.",
            "confidence": "high",
            "valid_from": "2026-07-21",
        },
        evidence="The reviewed release plan explicitly records this dependency.",
    )

    assert proposal["status"] == "pass"
    applied = apply_patch(vault, proposal["patch_id"], create_branch=False, check_dirty=False)
    assert applied["status"] == "ok"
    frontmatter, body = read_markdown(subject)
    relationships = frontmatter["relationships"]

    assert len(relationships) == 1
    assert relationships[0]["relationship_id"].startswith("rel_")
    assert relationships[0]["statement"] == "Subject depends on Target for release planning."
    assert relationships[0]["evidence"].startswith("raw/imports/")
    assert relationships[0]["confidence"] == "high"
    assert relationships[0]["valid_from"] == "2026-07-21"
    assert "Original body text that must be preserved." in body


def test_relationship_supersession_preserves_history(tmp_path: Path) -> None:
    """Close an old assertion and add its reviewed successor atomically."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=True)
    old_target = vault / "wiki" / "projects" / "old-target.md"
    new_target = vault / "wiki" / "projects" / "new-target.md"
    subject = vault / "wiki" / "concepts" / "subject.md"
    write_page(old_target, page_id="project_old", page_type="project", title="Old Target")
    write_page(new_target, page_id="project_new", page_type="project", title="New Target")
    write_page(
        subject,
        page_id="concept_subject",
        page_type="concept",
        title="Subject",
        relationships=(
            "relationships:\n"
            "  - relationship_id: rel_old_dependency\n"
            "    predicate: DEPENDS_ON\n"
            "    target: wiki/projects/old-target.md\n"
            "    statement: Subject depends on the old target.\n"
            "    confidence: high\n"
            "    valid_from: 2026-07-01\n"
            "    status: active"
        ),
    )

    proposal = create_relationship_patch(
        vault,
        source_path="wiki/concepts/subject.md",
        operation="supersede",
        match_id="rel_old_dependency",
        effective_date="2026-07-21",
        relationship={
            "predicate": "DEPENDS_ON",
            "target": "wiki/projects/new-target.md",
            "statement": "Subject now depends on the new target.",
            "confidence": "high",
        },
        evidence="The reviewed migration record moved the dependency to the new target.",
    )

    assert proposal["status"] == "pass"
    applied = apply_patch(vault, proposal["patch_id"], create_branch=False, check_dirty=False)
    assert applied["status"] == "ok"
    relationships = read_markdown(subject)[0]["relationships"]
    old = next(item for item in relationships if item["relationship_id"] == "rel_old_dependency")
    new = next(item for item in relationships if item.get("supersedes") == "rel_old_dependency")

    assert old["status"] == "superseded"
    assert old["valid_to"] == "2026-07-21"
    assert new["status"] == "active"
    assert new["valid_from"] == "2026-07-21"
    assert new["relationship_id"] != old["relationship_id"]
    assert new["evidence"].startswith("raw/imports/")
    assert validate_vault(vault)["status"] == "pass"


def test_multiple_relationship_facts_use_one_reviewable_patch(tmp_path: Path) -> None:
    """Apply reviewed extraction output atomically without parallel proposals."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=True)
    subject = vault / "wiki" / "concepts" / "subject.md"
    first = vault / "wiki" / "projects" / "first.md"
    second = vault / "wiki" / "projects" / "second.md"
    evidence = vault / "raw" / "imports" / "relationship-evidence.md"
    write_page(subject, page_id="concept_subject", page_type="concept", title="Subject")
    write_page(first, page_id="project_first", page_type="project", title="First")
    write_page(second, page_id="project_second", page_type="project", title="Second")
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(
        "---\n"
        "id: source_relationship_evidence\n"
        "type: source\n"
        "scope: general\n"
        "source_type: test\n"
        "title: Relationship evidence\n"
        "created: 2026-07-21\n"
        "imported_at: 2026-07-21T00:00:00+00:00\n"
        "sensitivity: private\n"
        "hash: null\n"
        "origin: test\n"
        "related_pages: []\n"
        "relationships: []\n"
        "---\n\n"
        "# Evidence\n\nReviewed dependency record.\n",
        encoding="utf-8",
    )

    proposal = create_relationships_patch(
        vault,
        source_path="wiki/concepts/subject.md",
        relationships=[
            {
                "predicate": "DEPENDS_ON",
                "target": "wiki/projects/first.md",
                "statement": "Subject depends on First.",
                "evidence": "raw/imports/relationship-evidence.md",
                "confidence": "high",
            },
            {
                "predicate": "USES",
                "target": "wiki/projects/second.md",
                "statement": "Subject uses Second.",
                "evidence": "raw/imports/relationship-evidence.md",
                "confidence": "medium",
            },
        ],
    )

    assert proposal["status"] == "pass"
    assert len(proposal["relationship_ids"]) == 2
    applied = apply_patch(vault, proposal["patch_id"], create_branch=False, check_dirty=False)
    assert applied["status"] == "ok"
    frontmatter = read_markdown(subject)[0]
    assert len(frontmatter["relationships"]) == 2
    assert frontmatter["sources"] == ["raw/imports/relationship-evidence.md"]


def test_parallel_relationships_are_visible_and_stable(tmp_path: Path) -> None:
    """Return every assertion between neighbors without removing legacy via."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    target = vault / "wiki" / "projects" / "target.md"
    subject = vault / "wiki" / "concepts" / "subject.md"
    write_page(target, page_id="project_target", page_type="project", title="Target")
    write_page(
        subject,
        page_id="concept_subject",
        page_type="concept",
        title="Subject",
        relationships=(
            "relationships:\n"
            "  - relationship_id: rel_first\n"
            "    predicate: DEPENDS_ON\n"
            "    target: wiki/projects/target.md\n"
            "    statement: Subject previously depended on Target.\n"
            "  - relationship_id: rel_second\n"
            "    predicate: DEPENDS_ON\n"
            "    target: wiki/projects/target.md\n"
            "    statement: Subject currently depends on Target."
        ),
    )

    first_edges = rebuild_graph_data(vault)
    second_edges = rebuild_graph_data(vault)
    first_ids = [
        edge["edge_id"]
        for edge in first_edges
        if edge.get("source") == "wiki/concepts/subject.md" and edge.get("predicate") == "DEPENDS_ON"
    ]
    second_ids = [
        edge["edge_id"]
        for edge in second_edges
        if edge.get("source") == "wiki/concepts/subject.md" and edge.get("predicate") == "DEPENDS_ON"
    ]
    inventory = list_relationships(vault, source="wiki/concepts/subject.md")
    neighbor = related_nodes(vault, "wiki/concepts/subject.md")["related"][0]

    assert first_ids == second_ids
    assert len(set(first_ids)) == 2
    assert {item["relationship_id"] for item in inventory["relationships"]} == {"rel_first", "rel_second"}
    assert neighbor["via"] in neighbor["edges"]
    assert len(neighbor["edges"]) == 2
