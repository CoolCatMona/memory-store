"""Tests for schema-valid structured memory proposals."""

from __future__ import annotations

from pathlib import Path

from memory_store.config import dump_yaml, parse_yaml
from memory_store.mcp_server import MemoryMcpServer
from memory_store.patches import apply_patch, create_note_patch, list_patches, resolve_patch, unrelated_dirty_paths
from memory_store.scaffold import scaffold_vault


def test_structured_note_creates_evidence_and_valid_patch(tmp_path: Path) -> None:
    """Structured writes should hide frontmatter and diff construction."""

    vault = tmp_path / "vault"
    scaffold_vault(vault, "general", scope="general", init_git=True)

    result = create_note_patch(
        vault,
        title="Preferred test runner",
        memory_type="preference",
        content="## Preference\n\nUse pytest for Python tests.",
        evidence="The user explicitly selected pytest as the testing framework.",
    )

    assert result["status"] == "pass"
    assert result["validation_status"] == "pass"
    assert "wiki/preferences/preferred-test-runner.md" in result["files_changed"]
    assert any(path.startswith("raw/imports/") for path in result["files_changed"])
    assert "registry/sources.yml" not in result["files_changed"]

    applied = apply_patch(vault, result["patch_id"], create_branch=False)

    assert applied["status"] == "ok"
    assert "registry/sources.yml" in applied["files_changed"]
    registry = parse_yaml((vault / "registry" / "sources.yml").read_text(encoding="utf-8"))
    assert any(item["path"].startswith("raw/imports/") for item in registry["sources"])


def test_structured_note_without_source_defaults_to_draft(tmp_path: Path) -> None:
    """Unsourced notes should remain reviewable drafts instead of failing."""

    vault = tmp_path / "vault"
    scaffold_vault(vault, "general", scope="general", init_git=True)

    result = create_note_patch(
        vault,
        title="Unverified idea",
        memory_type="concept",
        content="This still needs supporting evidence.",
    )

    assert result["status"] == "pass"
    diff = (vault / result["path"] / "changes.diff").read_text(encoding="utf-8")
    assert "status: draft" in diff


def test_yaml_round_trips_list_of_mappings() -> None:
    """Registry-style list mappings should round-trip through the local YAML subset."""

    data = {
        "sources": [
            {
                "id": "source_example",
                "path": "raw/imports/example.md",
                "hash": "sha256:example",
            }
        ]
    }

    assert parse_yaml(dump_yaml(data)) == data


def test_other_proposal_metadata_does_not_block_apply(tmp_path: Path) -> None:
    """Concurrent proposal bookkeeping should not count as durable dirt."""

    vault = tmp_path / "vault"
    scaffold_vault(vault, "general", scope="general", init_git=True)
    other = vault / "inbox" / "proposed-patches" / "patch_other"
    other.mkdir(parents=True)
    (other / "validation.json").write_text('{"status":"pending"}\n', encoding="utf-8")

    assert unrelated_dirty_paths(vault, "patch_current", ["wiki/concepts/example.md"]) == []


def test_patch_resolution_records_lifecycle_without_applying(tmp_path: Path) -> None:
    """Resolved historical proposals should remain auditable but leave the queue."""

    vault = tmp_path / "vault"
    scaffold_vault(vault, "general", scope="general", init_git=True)
    proposal = create_note_patch(
        vault,
        title="Temporary implementation detail",
        memory_type="concept",
        content="This proposal is replaced by a later durable page.",
        evidence="The original proposal was superseded before approval.",
    )

    result = resolve_patch(
        vault,
        proposal["patch_id"],
        "superseded",
        "Replaced by a consolidated proposal.",
        superseded_by_patch="patch_consolidated",
        commit=False,
    )

    assert result["lifecycle_status"] == "superseded"
    listed = list_patches(vault)["patches"]
    record = next(item for item in listed if item["patch_id"] == proposal["patch_id"])
    assert record["lifecycle_status"] == "superseded"
    summary = (vault / proposal["path"] / "patch.md").read_text(encoding="utf-8")
    assert "Lifecycle: `superseded`" in summary
    assert "Superseded by: `patch_consolidated`" in summary


def test_patch_resolution_tolerates_legacy_invalid_metadata(tmp_path: Path) -> None:
    """Malformed historical patch metadata should remain auditable and resolvable."""

    vault = tmp_path / "vault"
    scaffold_vault(vault, "general", scope="general", init_git=True)
    patch_id = "patch_legacy_invalid"
    patch_dir = vault / "inbox" / "proposed-patches" / patch_id
    patch_dir.mkdir(parents=True)
    invalid_metadata = """patch_id: patch_legacy_invalid
summary: Legacy malformed metadata
sources:
  -
    C: /legacy/source.md
validation_status: fail
"""
    (patch_dir / "patch.yaml").write_text(invalid_metadata, encoding="utf-8")

    before = list_patches(vault)["patches"]
    record = next(item for item in before if item["patch_id"] == patch_id)
    assert record["validation_status"] == "invalid_metadata"
    assert record["lifecycle_status"] == "pending"
    assert record["metadata_error"]

    resolved = resolve_patch(vault, patch_id, "rejected", "Malformed legacy metadata.", commit=False)

    after = list_patches(vault)["patches"]
    record = next(item for item in after if item["patch_id"] == patch_id)
    assert resolved["lifecycle_status"] == "rejected"
    assert record["lifecycle_status"] == "rejected"
    assert (patch_dir / "resolution.yaml").exists()
    assert (patch_dir / "patch.yaml").read_text(encoding="utf-8") == invalid_metadata
    assert "sources: []" in (patch_dir / "patch.md").read_text(encoding="utf-8")


def test_mcp_structured_write_is_available_in_minimal_profile(tmp_path: Path) -> None:
    """Agents should have a schema-valid write path without full privileges."""

    vault = tmp_path / "vault"
    scaffold_vault(vault, "general", scope="general", init_git=True)
    server = MemoryMcpServer(vault, tool_profile="minimal")
    tool_names = {item["name"] for item in server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}

    assert "memory_propose_note" in tool_names
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "memory_propose_note",
                "arguments": {
                    "title": "Preferred test runner",
                    "memory_type": "preference",
                    "content": "Use pytest for Python tests.",
                    "evidence": "The user explicitly selected pytest.",
                },
            },
        }
    )

    assert response["result"]["structuredContent"]["status"] == "pass"
