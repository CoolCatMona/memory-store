"""Typed knowledge-graph relationship behavior."""

from __future__ import annotations

import json
from pathlib import Path

from memory_store.cli import build_parser, cmd_propose_note
from memory_store.graph import export_graph, rebuild_graph
from memory_store.indexer import rebuild_index
from memory_store.linting import lint_memory
from memory_store.obsidian import init_obsidian
from memory_store.patches import create_note_patch
from memory_store.scaffold import scaffold_vault
from memory_store.validate import validate_vault


def write_source(path: Path, related_pages: list[str]) -> None:
    """Write a valid source page for graph tests."""

    related = "\n".join(f"  - {item}" for item in related_pages)
    related_field = f"\n{related}" if related else " []"
    path.write_text(
        "---\n"
        "id: source_typed_graph\n"
        "type: source\n"
        "scope: general\n"
        "source_type: test\n"
        "title: Typed graph evidence\n"
        "created: 2026-07-14\n"
        "imported_at: 2026-07-14T00:00:00+00:00\n"
        "sensitivity: private\n"
        "hash: null\n"
        "origin: test\n"
        f"related_pages:{related_field}\n"
        "relationships: []\n"
        "---\n\n"
        "# Typed graph evidence\n",
        encoding="utf-8",
    )


def write_wiki_page(
    path: Path,
    *,
    page_id: str,
    page_type: str,
    title: str,
    sources: list[str] | None = None,
    relationships: list[tuple[str, str]] | None = None,
) -> None:
    """Write a valid draft wiki page with optional typed relationships."""

    source_lines = "\n".join(f"  - {item}" for item in sources or [])
    relationship_lines = "\n".join(
        f"  - predicate: {predicate}\n    target: {target}" for predicate, target in relationships or []
    )
    source_block = f"\n{source_lines}" if source_lines else " []"
    relationship_block = f"\n{relationship_lines}" if relationship_lines else " []"
    frontmatter = (
        "---\n"
        f"id: {page_id}\n"
        f"type: {page_type}\n"
        "scope: general\n"
        "status: draft\n"
        f"title: {title}\n"
        "created: 2026-07-14\n"
        "updated: 2026-07-14\n"
        "last_verified: 2026-07-14\n"
        "confidence: high\n"
        "sensitivity: private\n"
        f"sources:{source_block}\n"
        f"relationships:{relationship_block}\n"
        "review_after: null\n"
    )
    if page_type == "decision":
        frontmatter += "owners: []\nsupersedes: []\nsuperseded_by: []\n"
    body = f"---\n\n# {title}\n\n## Summary\n\nTyped graph test.\n"
    if page_type == "decision":
        body = (
            f"---\n\n# {title}\n\n## Decision\n\nUse typed edges.\n\n## Rationale\n\nClear semantics.\n\n"
            "## Consequences\n\nQueryable relationships.\n\n## Sources\n\nTest evidence.\n\n## Open questions\n\nNone.\n"
        )
    path.write_text(frontmatter + body, encoding="utf-8")


def test_graph_compiles_explicit_and_legacy_predicates(tmp_path: Path) -> None:
    """Compile Markdown metadata into a compact typed property graph."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    source = vault / "raw" / "imports" / "typed-graph.md"
    project = vault / "wiki" / "projects" / "typed-project.md"
    decision = vault / "wiki" / "decisions" / "typed-decision.md"
    concept = vault / "wiki" / "concepts" / "typed-concept.md"
    write_source(source, ["wiki/projects/typed-project.md", "wiki/concepts/typed-concept.md"])
    write_wiki_page(
        project,
        page_id="project_typed",
        page_type="project",
        title="Typed project",
        sources=["raw/imports/typed-graph.md"],
        relationships=[("HAS_DECISION", "decision_typed")],
    )
    write_wiki_page(
        decision,
        page_id="decision_typed",
        page_type="decision",
        title="Typed decision",
        sources=["raw/imports/typed-graph.md"],
        relationships=[("IS_FOR", "project_typed")],
    )
    write_wiki_page(
        concept,
        page_id="concept_typed",
        page_type="concept",
        title="Typed concept",
    )

    assert validate_vault(vault)["status"] == "pass"
    result = rebuild_graph(vault)
    graph = json.loads(Path(result["path"]).read_text(encoding="utf-8"))
    triples = {(edge["source"], edge["predicate"], edge["target"]) for edge in graph["edges"]}

    assert graph["schema_version"] == 5
    assert graph["model"] == "typed-property-graph"
    assert ("wiki/projects/typed-project.md", "HAS_DECISION", "wiki/decisions/typed-decision.md") in triples
    assert ("wiki/decisions/typed-decision.md", "IS_FOR", "wiki/projects/typed-project.md") in triples
    assert ("wiki/projects/typed-project.md", "CITES", "raw/imports/typed-graph.md") in triples
    assert ("raw/imports/typed-graph.md", "EVIDENCE_FOR", "wiki/concepts/typed-concept.md") in triples
    assert ("raw/imports/typed-graph.md", "EVIDENCE_FOR", "wiki/projects/typed-project.md") not in triples
    assert all(edge["label"] == edge["predicate"] for edge in graph["edges"])

    graphml = export_graph(vault, output_format="graphml")
    graphml_text = Path(graphml["path"]).read_text(encoding="utf-8")
    assert 'attr.name="predicate"' in graphml_text
    assert ">HAS_DECISION</data>" in graphml_text

    init_obsidian(vault)
    canvas = json.loads((vault / "canvases" / "Graph Overview.canvas").read_text(encoding="utf-8"))
    assert canvas["edges"]
    assert all(edge.get("label") and edge.get("toEnd") == "arrow" for edge in canvas["edges"])


def test_validation_rejects_loose_relationships(tmp_path: Path) -> None:
    """Require canonical predicates and resolvable path targets."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    page = vault / "wiki" / "concepts" / "invalid-relationship.md"
    write_wiki_page(
        page,
        page_id="concept_invalid_relationship",
        page_type="concept",
        title="Invalid relationship",
        relationships=[("is for", "wiki/projects/missing.md")],
    )

    report = validate_vault(vault)
    codes = {item["code"] for item in report["errors"]}

    assert "invalid_relationship_predicate" in codes


def test_structured_note_proposal_normalizes_relationship_predicates(tmp_path: Path) -> None:
    """Let safe note proposals author typed relations without hand-written YAML."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    project = vault / "wiki" / "projects" / "target.md"
    write_wiki_page(project, page_id="project_target", page_type="project", title="Target")

    proposal = create_note_patch(
        vault,
        title="Related concept",
        memory_type="concept",
        content="This concept belongs to the target project.",
        relationships=[
            {
                "predicate": "is for",
                "target": "wiki/projects/target.md",
                "statement": "Related concept belongs to the target project.",
                "confidence": "high",
                "valid_from": "2026-07-21",
            }
        ],
    )
    diff = (vault / proposal["path"] / "changes.diff").read_text(encoding="utf-8")

    assert proposal["status"] == "pass"
    assert "predicate: IS_FOR" in diff
    assert "target: wiki/projects/target.md" in diff
    assert "statement: Related concept belongs to the target project." in diff
    assert "confidence: high" in diff


def test_structured_note_relationship_uses_proposed_session_evidence(tmp_path: Path) -> None:
    """Attach session evidence to a new content-level relationship fact."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    target = vault / "wiki" / "projects" / "target.md"
    write_wiki_page(target, page_id="project_target", page_type="project", title="Target")

    proposal = create_note_patch(
        vault,
        title="Evidence-backed concept",
        memory_type="concept",
        content="This concept supports the target project.",
        evidence="The planning review linked the concept to the target project.",
        relationships=[
            {
                "predicate": "SUPPORTS",
                "target": "wiki/projects/target.md",
                "statement": "The concept supports the target project.",
                "confidence": "high",
            }
        ],
    )
    diff = (vault / proposal["path"] / "changes.diff").read_text(encoding="utf-8")

    assert proposal["status"] == "pass"
    assert "statement: The concept supports the target project." in diff
    assert "evidence: raw/imports/" in diff


def test_cli_accepts_detailed_relationship_json(tmp_path: Path) -> None:
    """Accept a detailed relationship object through the manual CLI path."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    target = vault / "wiki" / "projects" / "target.md"
    write_wiki_page(target, page_id="project_target", page_type="project", title="Target")
    parser = build_parser()
    args = parser.parse_args(
        [
            "propose-note",
            "--vault",
            str(vault),
            "--title",
            "Detailed relationship",
            "--type",
            "concept",
            "--content",
            "A relationship captured through the CLI.",
            "--relationship-json",
            '{"predicate":"IS_FOR","target":"wiki/projects/target.md","statement":"The concept is for the target project.","confidence":"medium"}',
        ]
    )

    proposal = cmd_propose_note(args)
    diff = (vault / proposal["path"] / "changes.diff").read_text(encoding="utf-8")

    assert proposal["status"] == "pass"
    assert "predicate: IS_FOR" in diff
    assert "statement: The concept is for the target project." in diff


def test_graph_preserves_provenance_aware_relationship_facts(tmp_path: Path) -> None:
    """Retain reviewed content facts and qualifiers on generated graph edges."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    source = vault / "raw" / "imports" / "typed-graph.md"
    target = vault / "wiki" / "projects" / "target.md"
    subject = vault / "wiki" / "concepts" / "subject.md"
    write_source(source, [])
    write_wiki_page(target, page_id="project_target", page_type="project", title="Target")
    write_wiki_page(subject, page_id="concept_subject", page_type="concept", title="Subject")
    subject.write_text(
        subject.read_text(encoding="utf-8").replace(
            "relationships: []",
            "relationships:\n"
            "  - predicate: DEPENDS_ON\n"
            "    target: wiki/projects/target.md\n"
            "    statement: Subject requires Target before release.\n"
            "    evidence: raw/imports/typed-graph.md\n"
            "    confidence: high\n"
            "    valid_from: 2026-07-21",
        ),
        encoding="utf-8",
    )

    assert validate_vault(vault)["status"] == "pass"
    graph = json.loads(Path(rebuild_graph(vault)["path"]).read_text(encoding="utf-8"))
    edge = next(
        item
        for item in graph["edges"]
        if item["source"] == "wiki/concepts/subject.md" and item["predicate"] == "DEPENDS_ON"
    )

    assert edge["statement"] == "Subject requires Target before release."
    assert edge["evidence"] == "raw/imports/typed-graph.md"
    assert edge["confidence"] == "high"
    assert edge["valid_from"] == "2026-07-21"
    assert edge["layer"] == "memory"


def test_validation_rejects_unexplained_relationship_qualifiers(tmp_path: Path) -> None:
    """Require a statement whenever a relationship has fact qualifiers."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    target = vault / "wiki" / "projects" / "target.md"
    subject = vault / "wiki" / "concepts" / "subject.md"
    write_wiki_page(target, page_id="project_target", page_type="project", title="Target")
    write_wiki_page(subject, page_id="concept_subject", page_type="concept", title="Subject")
    subject.write_text(
        subject.read_text(encoding="utf-8").replace(
            "relationships: []",
            "relationships:\n  - predicate: DEPENDS_ON\n    target: wiki/projects/target.md\n    confidence: high",
        ),
        encoding="utf-8",
    )

    codes = {item["code"] for item in validate_vault(vault)["errors"]}

    assert "invalid_relationship_detail" in codes


def test_graph_lint_flags_underspecified_content_relationship_facts(tmp_path: Path) -> None:
    """Warn when a documented fact lacks evidence or uses a generic predicate."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    target = vault / "wiki" / "projects" / "target.md"
    subject = vault / "wiki" / "concepts" / "subject.md"
    write_wiki_page(target, page_id="project_target", page_type="project", title="Target")
    write_wiki_page(subject, page_id="concept_subject", page_type="concept", title="Subject")
    subject.write_text(
        subject.read_text(encoding="utf-8").replace(
            "relationships: []",
            "relationships:\n"
            "  - predicate: RELATED_TO\n"
            "    target: wiki/projects/target.md\n"
            "    statement: Subject has a documented relationship with Target.\n",
        ),
        encoding="utf-8",
    )
    rebuild_index(vault)
    rebuild_graph(vault)

    report = lint_memory(vault)
    codes = {item["code"] for item in report["relationship_warnings"]}

    assert "relationship_fact_without_evidence" in codes
    assert "generic_relationship_fact" in codes
