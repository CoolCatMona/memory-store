"""Tests for coordinated multi-agent vault operations."""

from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from memory_store.config import dump_yaml, parse_yaml
from memory_store.gitops import run_git
from memory_store.locking import VaultBusyError, vault_lock
from memory_store.mcp_server import MemoryMcpServer
from memory_store.obsidian import init_obsidian
from memory_store.patches import apply_patch, create_note_patch, render_unified_diff, unrelated_dirty_paths, validate_patch
from memory_store.scaffold import scaffold_vault


def test_independent_agent_proposals_apply_without_shared_file_conflicts(tmp_path: Path) -> None:
    """Serialize applies while preserving independent evidence registry entries."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=True)

    def propose(number: int) -> dict:
        """Create one independent agent proposal."""

        return create_note_patch(
            vault,
            title=f"Concurrent fact {number}",
            memory_type="concept",
            content=f"Fact {number} should remain independently reviewable.",
            evidence=f"Agent {number} recorded this durable fact.",
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        proposals = list(executor.map(propose, [1, 2]))

    branch_before = run_git(vault, ["branch", "--show-current"]).stdout.strip()
    with ThreadPoolExecutor(max_workers=2) as executor:
        applied = list(executor.map(lambda item: apply_patch(vault, item["patch_id"]), proposals))

    assert all(item["status"] == "ok" for item in applied)
    assert run_git(vault, ["branch", "--show-current"]).stdout.strip() == branch_before
    registry = parse_yaml((vault / "registry" / "sources.yml").read_text(encoding="utf-8"))
    registered_paths = {item["path"] for item in registry["sources"]}
    proposed_sources = {
        path
        for proposal in proposals
        for path in proposal["files_changed"]
        if path.startswith("raw/")
    }
    assert proposed_sources <= registered_paths
    assert len(proposed_sources) == 2


def test_legacy_registry_diff_rebases_against_current_registry(tmp_path: Path) -> None:
    """Apply older append-only registry proposals after another source lands."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=True)
    legacy = create_note_patch(
        vault,
        title="Legacy registry proposal",
        memory_type="concept",
        content="This proposal uses the former shared registry diff shape.",
        evidence="The legacy proposal captured source-backed evidence.",
    )
    raw_path = next(path for path in legacy["files_changed"] if path.startswith("raw/"))
    registry_path = vault / "registry" / "sources.yml"
    registry_data = parse_yaml(registry_path.read_text(encoding="utf-8"))
    registry_data["sources"].append(
        {
            "id": "source_legacy_registry_proposal",
            "path": raw_path,
            "hash": "sha256:legacy",
            "source_type": "agent_session",
            "imported_at": "2026-07-21T00:00:00+00:00",
            "sensitivity": "private",
        }
    )
    registry_diff = render_unified_diff(
        "registry/sources.yml",
        registry_path.read_text(encoding="utf-8").splitlines(),
        dump_yaml(registry_data).splitlines(),
    )
    patch_dir = vault / legacy["path"]
    diff_path = patch_dir / "changes.diff"
    diff_path.write_text(diff_path.read_text(encoding="utf-8") + registry_diff, encoding="utf-8", newline="\n")
    metadata_path = patch_dir / "patch.yaml"
    metadata = parse_yaml(metadata_path.read_text(encoding="utf-8"))
    metadata["files_changed"] = sorted([*metadata["files_changed"], "registry/sources.yml"])
    metadata.pop("base_commit", None)
    metadata.pop("base_files", None)
    metadata_path.write_text(dump_yaml(metadata), encoding="utf-8", newline="\n")

    competing = create_note_patch(
        vault,
        title="New registry proposal",
        memory_type="concept",
        content="This source is approved before the legacy proposal.",
        evidence="A separate agent captured another source.",
    )
    assert apply_patch(vault, competing["patch_id"])["status"] == "ok"

    validation = validate_patch(vault, legacy["patch_id"])
    applied = apply_patch(vault, legacy["patch_id"])

    assert validation["status"] == "pass"
    assert "mechanical_source_registry_update" in {item["code"] for item in validation["warnings"]}
    assert applied["status"] == "ok"
    registered = parse_yaml(registry_path.read_text(encoding="utf-8"))["sources"]
    registered_paths = {item["path"] for item in registered}
    assert raw_path in registered_paths
    assert next(path for path in competing["files_changed"] if path.startswith("raw/")) in registered_paths


def test_lock_timeout_reports_retryable_owner(tmp_path: Path) -> None:
    """Return actionable retry metadata when another operation holds a lock."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)

    def contend() -> None:
        """Attempt a second lock acquisition from another thread."""

        with vault_lock(vault, "write", timeout_seconds=0.05, operation="second-write"):
            pass

    with vault_lock(vault, "write", operation="first-write"):
        with ThreadPoolExecutor(max_workers=1) as executor:
            with pytest.raises(VaultBusyError) as caught:
                executor.submit(contend).result()

    assert caught.value.as_dict()["retryable"] is True
    assert caught.value.owner["operation"] == "first-write"


def test_lock_coordinates_separate_processes(tmp_path: Path) -> None:
    """Coordinate independent stdio MCP-style processes through one lock file."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    source_root = Path(__file__).resolve().parents[1] / "src"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(source_root), environment.get("PYTHONPATH", "")]
    ).rstrip(os.pathsep)
    script = """
import sys
from memory_store.locking import vault_lock

with vault_lock(sys.argv[1], "write", operation="child-write"):
    print("LOCKED", flush=True)
    sys.stdin.readline()
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(vault)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "LOCKED"
        with pytest.raises(VaultBusyError) as caught:
            with vault_lock(vault, "write", timeout_seconds=0.1, operation="parent-write"):
                pass
        assert caught.value.owner["operation"] == "child-write"
    finally:
        try:
            process.communicate(input="\n", timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()

    assert process.returncode == 0


def test_mcp_returns_structured_retryable_busy_error(tmp_path: Path) -> None:
    """Expose lock contention as a distinct MCP error instead of a conflict."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=False)
    server = MemoryMcpServer(vault)

    def raise_busy(*args: object, **kwargs: object) -> dict:
        """Simulate a timed-out coordinated tool call."""

        raise VaultBusyError("write", 1, {"pid": 42, "operation": "patch.apply"})

    server.call_tool = raise_busy  # type: ignore[method-assign]
    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "memory_search", "arguments": {"query": "test"}},
        }
    )

    assert response is not None
    assert response["error"]["code"] == -32001
    assert response["error"]["data"]["code"] == "vault_busy"
    assert response["error"]["data"]["retryable"] is True


def test_stale_proposal_only_blocks_changed_targets(tmp_path: Path) -> None:
    """Reject an approved proposal when its own target changed after review."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=True)
    proposal = create_note_patch(
        vault,
        title="Shared target",
        memory_type="concept",
        content="The original proposed content.",
    )
    target = vault / "wiki" / "concepts" / "shared-target.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("A competing writer created this page.\n", encoding="utf-8")

    result = apply_patch(vault, proposal["patch_id"], check_dirty=False)

    assert result["status"] == "fail"
    assert result["errors"][0]["code"] == "stale_patch_targets"


def test_generated_obsidian_edits_do_not_block_durable_apply(tmp_path: Path) -> None:
    """Ignore tracked view-pack output when checking durable working-tree dirt."""

    vault = scaffold_vault(tmp_path / "vault", "general", scope="general", init_git=True)
    assert init_obsidian(vault)["status"] == "ok"
    run_git(vault, ["add", ".memory/obsidian", "views", "canvases"])
    run_git(
        vault,
        ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "Add generated views"],
    )
    view = vault / "views" / "Memory Home.md"
    view.write_text(view.read_text(encoding="utf-8") + "\nGenerated refresh.\n", encoding="utf-8")

    assert unrelated_dirty_paths(vault, "patch_example", ["wiki/concepts/example.md"]) == []
