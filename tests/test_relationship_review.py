"""Tests for optional page-level relationship-review metadata."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from memory_store.patches import create_note_patch
from memory_store.scaffold import scaffold_vault
from memory_store.validate import validate_vault


def write_legacy_concept(path: Path, *, relationship_review: str = "") -> None:
    """Write a valid concept page without requiring review metadata.

    Args:
        path: Destination page path.
        relationship_review: Optional complete YAML block.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        "id: concept_legacy\n"
        "type: concept\n"
        "scope: general\n"
        "title: Legacy concept\n"
        "status: draft\n"
        "created: 2026-08-04\n"
        "updated: 2026-08-04\n"
        "last_verified: 2026-08-04\n"
        "confidence: medium\n"
        "sensitivity: private\n"
        "sources: []\n"
        "relationships: []\n"
        f"{relationship_review}"
        "---\n\n"
        "# Legacy concept\n\n"
        "A valid page from before relationship reviews existed.\n",
        encoding="utf-8",
    )


def test_existing_page_without_relationship_review_remains_valid(tmp_path: Path) -> None:
    """Keep legacy pages valid when they do not contain review metadata."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    write_legacy_concept(vault / "wiki" / "concepts" / "legacy.md")

    assert validate_vault(vault)["status"] == "pass"


def test_existing_structured_note_does_not_gain_implicit_review_metadata(tmp_path: Path) -> None:
    """Preserve a legacy page when an update omits relationship-review metadata."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=True)
    page = vault / "wiki" / "concepts" / "legacy.md"
    write_legacy_concept(page)

    proposal = create_note_patch(
        vault,
        title="Legacy concept",
        memory_type="concept",
        path="wiki/concepts/legacy.md",
        content="A revised legacy concept.",
    )
    diff = (vault / proposal["path"] / "changes.diff").read_text(encoding="utf-8")

    assert proposal["status"] == "pass"
    assert "relationship_review" not in diff


def test_structured_note_checks_audit_hash_before_proposal_creation(tmp_path: Path) -> None:
    """Stop when an audited page changed before its proposal."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    page = vault / "wiki" / "concepts" / "legacy.md"
    write_legacy_concept(page)
    audited_hash = hashlib.sha256(page.read_bytes()).hexdigest()
    page.write_text(page.read_text(encoding="utf-8") + "\nNew content.\n", encoding="utf-8")

    with pytest.raises(ValueError, match="changed"):
        create_note_patch(
            vault,
            title="Legacy concept",
            memory_type="concept",
            path="wiki/concepts/legacy.md",
            content="A revised legacy concept.",
            expected_content_sha256=audited_hash,
        )

    assert list((vault / "inbox" / "proposed-patches").iterdir()) == []


def test_structured_note_can_reject_a_pending_target_overlap(tmp_path: Path) -> None:
    """Stop before proposal creation when another proposal owns the subject."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    page = vault / "wiki" / "concepts" / "legacy.md"
    write_legacy_concept(page)
    pending = vault / "inbox" / "proposed-patches" / "patch_pending"
    pending.mkdir(parents=True)
    (pending / "patch.yaml").write_text(
        "patch_id: patch_pending\n"
        "lifecycle_status: pending\n"
        "files_changed: [wiki/concepts/legacy.md]\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Pending proposals already target"):
        create_note_patch(
            vault,
            title="Legacy concept",
            memory_type="concept",
            path="wiki/concepts/legacy.md",
            content="A revised legacy concept.",
            reject_pending_overlap=True,
        )

    assert sorted(path.name for path in (vault / "inbox" / "proposed-patches").iterdir()) == ["patch_pending"]


def test_new_structured_note_defaults_relationship_review_to_pending(tmp_path: Path) -> None:
    """Mark a new structured note for a later relationship review."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=True)

    proposal = create_note_patch(
        vault,
        title="New concept",
        memory_type="concept",
        content="A concept that still needs relationship review.",
    )
    diff = (vault / proposal["path"] / "changes.diff").read_text(encoding="utf-8")

    assert proposal["status"] == "pass"
    assert "relationship_review:" in diff
    assert "  status: pending" in diff
    assert "  reviewed_at: null" in diff


@pytest.mark.parametrize("review_status", ["linked", "no_supported_relationship"])
def test_structured_note_accepts_completed_review_without_minimum_edge(
    tmp_path: Path,
    review_status: str,
) -> None:
    """Accept a completed review without requiring an outgoing relationship."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=True)

    proposal = create_note_patch(
        vault,
        title="Reviewed concept",
        memory_type="concept",
        content="A concept with a completed relationship review.",
        relationship_review={
            "status": review_status,
            "reviewed_at": "2026-08-04",
            "reason": "The reviewer checked the available evidence.",
        },
    )
    diff = (vault / proposal["path"] / "changes.diff").read_text(encoding="utf-8")

    assert proposal["status"] == "pass"
    assert f"  status: {review_status}" in diff
    assert "  reviewed_at: 2026-08-04" in diff
    assert "relationships: []" in diff


@pytest.mark.parametrize(
    "relationship_review",
    [
        {"status": "linked"},
        {"status": "linked", "reviewed_at": None},
        {"status": "unsupported", "reviewed_at": "2026-08-04"},
        {"status": "pending", "reviewed_at": "not-a-date"},
        {"status": "pending", "reviewed_at": None, "extra": True},
    ],
)
def test_structured_note_rejects_invalid_relationship_review(
    tmp_path: Path,
    relationship_review: dict[str, object],
) -> None:
    """Reject malformed review metadata before proposal creation."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)

    with pytest.raises(ValueError):
        create_note_patch(
            vault,
            title="Invalid review",
            memory_type="concept",
            content="This proposal has invalid review metadata.",
            relationship_review=relationship_review,
        )


def test_vault_validation_rejects_invalid_relationship_review(tmp_path: Path) -> None:
    """Report invalid relationship-review metadata on manually edited pages."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    write_legacy_concept(
        vault / "wiki" / "concepts" / "legacy.md",
        relationship_review=(
            "relationship_review:\n"
            "  status: linked\n"
            "  reviewed_at: null\n"
        ),
    )

    codes = {item["code"] for item in validate_vault(vault)["errors"]}

    assert "invalid_relationship_review" in codes


def test_schema_and_durable_templates_describe_relationship_review(tmp_path: Path) -> None:
    """Publish the optional review object and pending defaults in new vaults."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    schema = json.loads((vault / ".memory" / "schema" / "frontmatter.schema.json").read_text(encoding="utf-8"))
    review_schema = schema["properties"]["relationship_review"]

    assert "relationship_review" not in schema["required"]
    assert review_schema["required"] == ["status", "reviewed_at"]
    assert review_schema["properties"]["status"]["enum"] == [
        "linked",
        "no_supported_relationship",
        "pending",
    ]
    for name in ["concept", "contradiction", "decision", "person", "preference", "project"]:
        template = (vault / "templates" / f"{name}.md").read_text(encoding="utf-8")
        assert "relationship_review:\n  status: pending\n  reviewed_at: null" in template
    assert "relationship_review:" not in (vault / "templates" / "source.md").read_text(encoding="utf-8")
