"""Tests for read-only relationship coverage audits and agent prompts."""

from __future__ import annotations

from pathlib import Path

import pytest

from memory_store.relationship_audit import (
    audit_relationship_coverage,
    render_relationship_audit_prompt,
)
from memory_store.scaffold import scaffold_vault


def write_page(
    path: Path,
    *,
    page_id: str,
    title: str,
    sources: str = "sources: []",
    relationships: str = "relationships: []",
    relationship_review: str = "",
) -> None:
    """Write one durable concept page for audit tests."""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"id: {page_id}\n"
        "type: concept\n"
        "scope: general\n"
        "status: active\n"
        f"title: {title}\n"
        "created: 2026-08-04\n"
        "updated: 2026-08-04\n"
        "last_verified: 2026-08-04\n"
        "confidence: high\n"
        "sensitivity: private\n"
        f"{sources}\n"
        f"{relationships}\n"
        f"{relationship_review}"
        "review_after: null\n"
        "---\n\n"
        f"# {title}\n\n"
        "Durable test content.\n",
        encoding="utf-8",
    )


def test_audit_distinguishes_review_states_and_inventories_relationships(tmp_path: Path) -> None:
    """Separate reviewed no-edge pages from unreviewed legacy pages."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    evidence = vault / "raw" / "imports" / "evidence.md"
    evidence.write_text("Evidence text.\n", encoding="utf-8")
    write_page(
        vault / "wiki" / "concepts" / "a-subject.md",
        page_id="concept_subject",
        title="Subject",
        sources="sources: [raw/imports/evidence.md]",
        relationships=(
            "relationships:\n"
            "  - predicate: RELATED_TO\n"
            "    target: concept_target\n"
            "  - relationship_id: rel_supported_fact\n"
            "    predicate: DEPENDS_ON\n"
            "    target: concept_target\n"
            "    statement: Subject depends on Target.\n"
            "    evidence: raw/imports/evidence.md\n"
            "    confidence: high"
        ),
    )
    write_page(
        vault / "wiki" / "concepts" / "b-target.md",
        page_id="concept_target",
        title="Target",
        relationship_review=(
            "relationship_review:\n"
            "  status: linked\n"
            "  reviewed_at: 2026-08-04\n"
        ),
    )
    write_page(
        vault / "wiki" / "concepts" / "c-isolated.md",
        page_id="concept_isolated",
        title="Isolated",
        relationship_review=(
            "relationship_review:\n"
            "  status: no_supported_relationship\n"
            "  reviewed_at: 2026-08-04\n"
            "  reason: No supported relationship was found.\n"
        ),
    )

    first = audit_relationship_coverage(vault)
    second = audit_relationship_coverage(vault)
    pages = {page["path"]: page for page in first["pages"]}

    assert first == second
    assert first["summary"]["pages"] == 3
    assert first["summary"]["unreviewed"] == 1
    assert first["summary"]["reviewed_linked"] == 1
    assert first["summary"]["reviewed_no_supported_relationship"] == 1
    assert first["summary"]["explicit_relationships"] == 2
    assert first["summary"]["structural_relationships"] == 1
    assert first["summary"]["factual_relationships"] == 1
    assert first["summary"]["generic_relationships"] == 1
    assert first["summary"]["relationships_with_persisted_ids"] == 1
    assert pages["wiki/concepts/b-target.md"]["relationships"]["incoming"] == 2
    assert pages["wiki/concepts/c-isolated.md"]["needs_review"] is False
    related = next(item for item in first["predicate_inventory"] if item["predicate"] == "RELATED_TO")
    assert related == {
        "predicate": "RELATED_TO",
        "explicit": 1,
        "structural": 1,
        "factual": 0,
        "generic": True,
    }


def test_audit_reports_pending_target_conflicts_without_writing(tmp_path: Path) -> None:
    """Block proposals when another pending patch targets the same page."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    page = vault / "wiki" / "concepts" / "subject.md"
    write_page(page, page_id="concept_subject", title="Subject")
    pending = vault / "inbox" / "proposed-patches" / "patch_pending"
    pending.mkdir(parents=True)
    (pending / "patch.yaml").write_text(
        "patch_id: patch_pending\n"
        "lifecycle_status: pending\n"
        "files_changed: [wiki/concepts/subject.md]\n",
        encoding="utf-8",
    )
    resolved = vault / "inbox" / "proposed-patches" / "patch_applied"
    resolved.mkdir(parents=True)
    (resolved / "patch.yaml").write_text(
        "patch_id: patch_applied\n"
        "lifecycle_status: applied\n"
        "files_changed: [wiki/concepts/subject.md]\n",
        encoding="utf-8",
    )
    before = page.read_bytes()

    report = audit_relationship_coverage(vault)
    item = report["work_items"][0]

    assert page.read_bytes() == before
    assert report["pending_patch_conflicts"] == [
        {"path": "wiki/concepts/subject.md", "patch_ids": ["patch_pending"]}
    ]
    assert item["pending_patches"] == ["patch_pending"]
    assert item["safe_to_propose"] is False
    assert item["recommended_action"] == "wait_for_pending_patch"
    assert "pending_patch_conflict" in item["issues"]


def test_audit_keeps_invalid_legacy_data_reviewable(tmp_path: Path) -> None:
    """Return bounded repair work instead of failing on malformed relationships."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    write_page(
        vault / "wiki" / "concepts" / "subject.md",
        page_id="concept_subject",
        title="Subject",
        relationships="relationships: not-a-list",
        relationship_review=(
            "relationship_review:\n"
            "  status: linked\n"
            "  reviewed_at: null\n"
        ),
    )

    report = audit_relationship_coverage(vault)
    page = report["pages"][0]

    assert page["relationship_review"]["state"] == "invalid"
    assert "invalid_relationship_review" in page["issues"]
    assert "relationship_parse_error" in page["issues"]
    assert page["safe_to_propose"] is False
    assert page["recommended_action"] == "repair_before_relationship_review"


def test_audit_blocks_page_without_frontmatter(tmp_path: Path) -> None:
    """Require page repair before an agent creates relationship proposals."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    page_path = vault / "wiki" / "concepts" / "plain.md"
    page_path.write_text("# Plain page\n\nNo frontmatter.\n", encoding="utf-8")

    report = audit_relationship_coverage(vault)
    page = report["pages"][0]

    assert "missing_frontmatter" in page["issues"]
    assert page["safe_to_propose"] is False
    assert page["recommended_action"] == "repair_before_relationship_review"


def test_prompt_defaults_to_one_page_and_enforces_proposal_only_work(tmp_path: Path) -> None:
    """Produce a bounded prompt with explicit safety and review outcomes."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    write_page(vault / "wiki" / "concepts" / "a.md", page_id="concept_a", title="A")
    write_page(vault / "wiki" / "concepts" / "b.md", page_id="concept_b", title="B")
    report = audit_relationship_coverage(vault)

    prompt = render_relationship_audit_prompt(report)

    assert "wiki/concepts/a.md" in prompt
    assert "wiki/concepts/b.md" not in prompt
    assert "<RELATIONSHIP_AUDIT_COMMAND>" in prompt
    assert "--page <PAGE_PATH>" in prompt
    assert "<PROPOSAL_COMMAND>" in prompt
    assert "Do not run an apply command." in prompt
    assert "Do not create an edge only to make the graph denser." in prompt
    assert "Use one proposal for the audited subject." in prompt
    assert "Never delete the original page as part of an automatic split." in prompt
    assert "no_supported_relationship" in prompt

    selected = render_relationship_audit_prompt(report, page_path="wiki/concepts/b.md")
    assert "wiki/concepts/b.md" in selected
    assert "wiki/concepts/a.md" not in selected


def test_prompt_rejects_unsafe_or_unknown_selection(tmp_path: Path) -> None:
    """Reject unbounded prompt requests and unknown page paths."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    write_page(vault / "wiki" / "concepts" / "a.md", page_id="concept_a", title="A")
    report = audit_relationship_coverage(vault)

    with pytest.raises(ValueError, match="max_pages"):
        render_relationship_audit_prompt(report, max_pages=0)
    with pytest.raises(ValueError, match="does not contain page"):
        render_relationship_audit_prompt(report, page_path="wiki/concepts/missing.md")


def test_completed_review_does_not_repeat_only_for_structural_quality_findings(tmp_path: Path) -> None:
    """Keep valid structural links visible without requeueing a completed page."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    write_page(
        vault / "wiki" / "concepts" / "subject.md",
        page_id="concept_subject",
        title="Subject",
        relationships=(
            "relationships:\n"
            "  - predicate: RELATED_TO\n"
            "    target: concept_target"
        ),
        relationship_review=(
            "relationship_review:\n"
            "  status: linked\n"
            "  reviewed_at: 2026-08-04\n"
        ),
    )
    write_page(
        vault / "wiki" / "concepts" / "target.md",
        page_id="concept_target",
        title="Target",
        relationship_review=(
            "relationship_review:\n"
            "  status: linked\n"
            "  reviewed_at: 2026-08-04\n"
        ),
    )

    report = audit_relationship_coverage(vault)
    subject = next(item for item in report["pages"] if item["id"] == "concept_subject")

    assert {"structural_relationship", "generic_predicate", "relationship_without_persisted_id"} <= set(
        subject["issues"]
    )
    assert subject["needs_review"] is False
    assert report["work_items"] == []
