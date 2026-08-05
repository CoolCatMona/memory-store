"""Relationship fact, entity, and temporal retrieval behavior."""

from __future__ import annotations

from pathlib import Path

from memory_store.indexer import rebuild_index
from memory_store.retrieval import search
from memory_store.scaffold import scaffold_vault
from memory_store.vectors import enable_vector, rebuild_vectors, search_vectors


def write_source(path: Path) -> None:
    """Write a small valid raw evidence page.

    Args:
        path: Destination evidence path.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        "id: source_fact_retrieval\n"
        "type: source\n"
        "scope: general\n"
        "source_type: test\n"
        "title: Fact retrieval evidence\n"
        "created: 2026-07-21\n"
        "imported_at: 2026-07-21T00:00:00+00:00\n"
        "sensitivity: private\n"
        "hash: null\n"
        "origin: test\n"
        "related_pages: []\n"
        "relationships: []\n"
        "---\n\n# Evidence\n",
        encoding="utf-8",
    )


def write_page(
    path: Path,
    *,
    page_id: str,
    title: str,
    aliases: list[str] | None = None,
    relationship_yaml: str = "relationships: []",
    sensitivity: str = "private",
) -> None:
    """Write a valid durable page with optional relationship YAML.

    Args:
        path: Destination page path.
        page_id: Stable page identifier.
        title: Page title.
        aliases: Optional entity aliases.
        relationship_yaml: Complete relationships frontmatter block.
        sensitivity: Page sensitivity label.
    """

    alias_yaml = "aliases: []"
    if aliases:
        alias_yaml = "aliases:\n" + "\n".join(f"  - {alias}" for alias in aliases)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"id: {page_id}\n"
        "type: project\n"
        "scope: general\n"
        "status: active\n"
        f"title: {title}\n"
        "created: 2026-07-01\n"
        "updated: 2026-07-21\n"
        "last_verified: 2026-07-21\n"
        "confidence: high\n"
        f"sensitivity: {sensitivity}\n"
        "sources:\n"
        "  - raw/imports/fact-evidence.md\n"
        f"{alias_yaml}\n"
        f"{relationship_yaml}\n"
        "review_after: null\n"
        "---\n\n"
        f"# {title}\n\nThe body intentionally omits the asserted fact.\n",
        encoding="utf-8",
    )


def fact_relationship(
    *,
    relationship_id: str,
    target: str,
    statement: str,
    valid_from: str,
    valid_to: str | None = None,
    status: str = "active",
) -> str:
    """Render one relationship fact block.

    Args:
        relationship_id: Stable assertion identifier.
        target: Target page path.
        statement: Factual statement.
        valid_from: Inclusive validity start.
        valid_to: Optional exclusive validity end.
        status: Assertion lifecycle status.

    Returns:
        YAML relationship block.
    """

    lines = [
        "relationships:",
        f"  - relationship_id: {relationship_id}",
        "    predicate: DEPENDS_ON",
        f"    target: {target}",
        f"    statement: {statement}",
        "    evidence: raw/imports/fact-evidence.md",
        "    confidence: high",
        f"    valid_from: {valid_from}",
        "    recorded_at: 2026-07-21",
        f"    status: {status}",
    ]
    if valid_to:
        lines.insert(-2, f"    valid_to: {valid_to}")
    return "\n".join(lines)


def test_relationship_statement_and_target_alias_are_retrieval_signals(tmp_path: Path) -> None:
    """Retrieve a page through a fact statement and a linked entity alias."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    write_source(vault / "raw" / "imports" / "fact-evidence.md")
    target = vault / "wiki" / "projects" / "kuzu.md"
    subject = vault / "wiki" / "projects" / "memory-store.md"
    write_page(target, page_id="project_kuzu", title="Kuzu Database", aliases=["embedded graph engine"])
    write_page(
        subject,
        page_id="project_memory_store",
        title="Memory Store",
        relationship_yaml=fact_relationship(
            relationship_id="rel_memory_uses_kuzu",
            target="project_kuzu",
            statement="Memory Store uses Kuzu for traversable local graph queries.",
            valid_from="2026-07-01",
        ),
    )
    rebuild_index(vault)

    statement_result = search(vault, "traversable local graph queries", mode="full-text", explain=True)
    alias_result = search(vault, "embedded graph engine", mode="full-text")

    assert statement_result["results"][0]["path"] == "wiki/projects/memory-store.md"
    assert statement_result["results"][0]["matched_facts"][0]["relationship_id"] == "rel_memory_uses_kuzu"
    assert "fact-entity" in statement_result["explain"]["retrieval"]["signals"]
    linked = next(item for item in alias_result["results"] if item["path"] == "wiki/projects/memory-store.md")
    assert linked["matched_facts"][0]["relationship_id"] == "rel_memory_uses_kuzu"
    assert linked["matched_facts"][0]["kind"] == "fact"


def test_fact_only_search_spends_a_small_budget_on_the_matched_fact(tmp_path: Path) -> None:
    """Do not replace a relationship-only match with an unrelated body opening."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    write_source(vault / "raw" / "imports" / "fact-evidence.md")
    write_page(
        vault / "wiki" / "projects" / "target.md",
        page_id="project_fact_target",
        title="Recovery Target",
    )
    write_page(
        vault / "wiki" / "projects" / "subject.md",
        page_id="project_fact_subject",
        title="Recovery Subject",
        relationship_yaml=fact_relationship(
            relationship_id="rel_recovery_code",
            target="project_fact_target",
            statement="The emergency recovery code is cobalt lantern.",
            valid_from="2026-07-01",
        ),
    )
    rebuild_index(vault)

    bundle = search(
        vault,
        "cobalt lantern",
        mode="full-text",
        limit=5,
        max_evidence_tokens=5,
    )

    result = next(item for item in bundle["results"] if item["path"] == "wiki/projects/subject.md")
    assert result["passages"] == []
    assert result["snippet"] == ""
    assert "cobalt lantern" in result["matched_facts"][0]["statement"]
    assert bundle["evidence"]["estimated_tokens"] <= 5


def test_structural_relationship_matches_are_labeled(tmp_path: Path) -> None:
    """Distinguish entity-link signals from evidence-backed fact assertions."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    write_source(vault / "raw" / "imports" / "fact-evidence.md")
    write_page(
        vault / "wiki" / "projects" / "target.md",
        page_id="project_structural_target",
        title="Structural Lantern Target",
    )
    write_page(
        vault / "wiki" / "projects" / "subject.md",
        page_id="project_structural_subject",
        title="Structural Subject",
        relationship_yaml=(
            "relationships:\n"
            "  - predicate: RELATED_TO\n"
            "    target: project_structural_target"
        ),
    )
    rebuild_index(vault)

    result = search(vault, "Structural Lantern Target", mode="full-text", limit=20)
    subject = next(item for item in result["results"] if item["path"] == "wiki/projects/subject.md")

    assert subject["matched_facts"][0]["kind"] == "structural"
    assert subject["matched_facts"][0]["statement"] == ""


def test_relationship_statements_are_semantic_vector_chunks(tmp_path: Path) -> None:
    """Embed reviewed assertions without copying them into page bodies."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    write_source(vault / "raw" / "imports" / "fact-evidence.md")
    write_page(
        vault / "wiki" / "projects" / "target.md",
        page_id="project_target",
        title="Target",
    )
    write_page(
        vault / "wiki" / "projects" / "subject.md",
        page_id="project_subject",
        title="Subject",
        relationship_yaml=fact_relationship(
            relationship_id="rel_semantic_assertion",
            target="project_target",
            statement="Luminous zircon routing uses a reviewed relationship assertion.",
            valid_from="2026-07-01",
        ),
    )
    enable_vector(vault, backend="sqlite", embedder="local-hash", dimensions=64)

    rebuilt = rebuild_vectors(vault)
    result = search_vectors(vault, "luminous zircon routing", limit=20)

    assert rebuilt["manifest"]["schema_version"] == 3
    assertion = next(
        item for item in result["results"] if item["relationship_id"] == "rel_semantic_assertion"
    )
    assert assertion["path"] == "wiki/projects/subject.md"
    assert assertion["chunk_kind"] == "relationship"
    semantic = search(vault, "luminous zircon routing", mode="semantic", limit=20)
    subject = next(item for item in semantic["results"] if item["path"] == assertion["path"])
    assert subject["matched_facts"][0]["relationship_id"] == "rel_semantic_assertion"


def test_as_of_ranking_uses_half_open_relationship_validity(tmp_path: Path) -> None:
    """Prefer the assertion active at an explicit historical date."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    write_source(vault / "raw" / "imports" / "fact-evidence.md")
    target = vault / "wiki" / "projects" / "deployment.md"
    old = vault / "wiki" / "projects" / "old-plan.md"
    current = vault / "wiki" / "projects" / "current-plan.md"
    write_page(target, page_id="project_deployment", title="Deployment Target")
    write_page(
        old,
        page_id="project_old_plan",
        title="Old Plan",
        relationship_yaml=fact_relationship(
            relationship_id="rel_old_plan",
            target="project_deployment",
            statement="Deployment routing uses the historical copper plan.",
            valid_from="2024-01-01",
            valid_to="2025-01-01",
            status="superseded",
        ),
    )
    write_page(
        current,
        page_id="project_current_plan",
        title="Current Plan",
        relationship_yaml=fact_relationship(
            relationship_id="rel_current_plan",
            target="project_deployment",
            statement="Deployment routing uses the current copper plan.",
            valid_from="2025-01-01",
        ),
    )
    rebuild_index(vault)

    historical = search(vault, "copper plan", mode="full-text", as_of="2024-06-01", explain=True)
    present = search(vault, "current copper plan", mode="full-text", as_of="2026-07-21", explain=True)
    ordinary = search(vault, "copper plan", mode="full-text")

    assert historical["results"][0]["path"] == "wiki/projects/old-plan.md"
    assert historical["results"][0]["matched_facts"][0]["active_at_query"] is True
    assert present["results"][0]["path"] == "wiki/projects/current-plan.md"
    assert present["explain"]["retrieval"]["temporal_intent"] == "as_of"
    assert present["explain"]["retrieval"]["as_of"] == "2026-07-21"
    assert ordinary["results"][0]["path"] == "wiki/projects/current-plan.md"


def test_fact_statements_share_the_context_budget(tmp_path: Path) -> None:
    """Count relationship statements against the bounded evidence context."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    write_source(vault / "raw" / "imports" / "fact-evidence.md")
    target = vault / "wiki" / "projects" / "target.md"
    subject = vault / "wiki" / "projects" / "subject.md"
    write_page(target, page_id="project_target", title="Target")
    write_page(
        subject,
        page_id="project_subject",
        title="Subject",
        relationship_yaml=fact_relationship(
            relationship_id="rel_context_budget",
            target="project_target",
            statement="budgetfact " * 80,
            valid_from="2026-01-01",
        ),
    )
    rebuild_index(vault)

    result = search(vault, "budgetfact", mode="full-text", explain=True)

    assert result["explain"]["retrieval"]["context_chars_returned"] <= 6000
    assert result["results"][0]["matched_facts"]


def test_sensitivity_filter_applies_to_lexical_and_fact_candidates(tmp_path: Path) -> None:
    """Keep disallowed document sensitivity out of every retrieval signal."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    write_source(vault / "raw" / "imports" / "fact-evidence.md")
    write_page(
        vault / "wiki" / "projects" / "target.md",
        page_id="project_target",
        title="Target",
        sensitivity="public",
    )
    write_page(
        vault / "wiki" / "projects" / "public.md",
        page_id="project_public",
        title="Public saffron dependency",
        sensitivity="public",
        relationship_yaml=fact_relationship(
            relationship_id="rel_public_saffron",
            target="project_target",
            statement="The public plan uses the saffron dependency.",
            valid_from="2026-01-01",
        ),
    )
    write_page(
        vault / "wiki" / "projects" / "private.md",
        page_id="project_private",
        title="Private saffron dependency",
        sensitivity="private",
        relationship_yaml=fact_relationship(
            relationship_id="rel_private_saffron",
            target="project_target",
            statement="The private plan uses the saffron dependency.",
            valid_from="2026-01-01",
        ),
    )
    rebuild_index(vault)

    result = search(
        vault,
        "saffron dependency",
        mode="full-text",
        filters={"sensitivity": ["public"]},
    )

    paths = {item["path"] for item in result["results"]}
    assert "wiki/projects/public.md" in paths
    assert "wiki/projects/private.md" not in paths
