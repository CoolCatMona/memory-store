"""End-to-end tests for the Memory Store CLI support modules."""

from __future__ import annotations

import json
import sys
import threading
import types
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from memory_store.config import load_config, parse_yaml
from memory_store.doctor import local_only_config, run_doctor
from memory_store.env import load_env_file
from memory_store.gitops import run_git, working_tree_clean
from memory_store.graph import check_graph, enable_graph, export_graph, graph_insights, graphiti_export, rebuild_graph, related_nodes, temporal_events
from memory_store.indexer import check_index, rebuild_index
from memory_store.ingestion import ingest_source
from memory_store.linting import lint_memory
from memory_store.mcp_server import McpEventLogger, MemoryMcpServer, build_http_server, serve_stdio
from memory_store.obsidian import init_obsidian, obsidian_doctor, obsidian_open_uri, rebuild_obsidian_views
from memory_store.patches import apply_patch, create_patch, validate_patch
from memory_store.retrieval import read_page, search
from memory_store.scaffold import scaffold_vault
from memory_store.security import is_cross_vault_reference, is_generated_path
from memory_store.setup import TerminalMenu, setup_agent, wizard_dry_run
from memory_store.validate import validate_vault
from memory_store.vectors import OpenAICompatibleEmbeddingProvider, embedding_provider, enable_vector, rebuild_vectors, search_vectors, vector_doctor, vector_stats


@pytest.fixture
def personal_vault(tmp_path: Path) -> Path:
    """Create a temporary personal vault fixture."""
    return scaffold_vault(tmp_path / "vault", "personal", "Personal Memory", init_git=False)


@pytest.fixture
def git_personal_vault(tmp_path: Path) -> Path:
    """Create a temporary personal vault fixture with Git history."""
    return scaffold_vault(
        tmp_path / "vault",
        "personal",
        "Personal Memory",
        init_git=True,
        install_git_hooks=False,
        initial_commit=True,
    )


def test_scaffold_personal_and_work_vaults(tmp_path: Path) -> None:
    """Scaffold default profile examples and validate them."""
    general = scaffold_vault(tmp_path / "main-memory", "general", "Main Memory", init_git=False)
    personal = scaffold_vault(tmp_path / "personal-memory", "personal", "Personal Memory", init_git=True)
    work = scaffold_vault(tmp_path / "work-memory", "work", "Work Memory", init_git=True)

    assert load_config(general)["vault"]["scope"] == "general"
    assert load_config(personal)["vault"]["scope"] == "personal"
    assert load_config(work)["vault"]["scope"] == "work"
    assert (personal / ".git").exists()
    assert (work / ".git").exists()
    assert validate_vault(personal)["status"] == "pass"
    assert validate_vault(work)["status"] == "pass"
    assert "sensitivity: internal" in (work / "templates" / "decision.md").read_text(encoding="utf-8")


def test_cli_imports() -> None:
    """Import the CLI module after optional feature wiring."""
    import memory_store.cli

    assert memory_store.cli.build_parser().prog == "mem"


def test_scaffold_allows_custom_scope(tmp_path: Path) -> None:
    """Allow arbitrary normalized vault scopes beyond profile names."""
    vault = scaffold_vault(tmp_path / "family-history", "general", "Family History", scope="family history", init_git=False)
    config = load_config(vault)

    assert config["vault"]["profile"] == "general"
    assert config["vault"]["scope"] == "family-history"
    assert validate_vault(vault)["status"] == "pass"
    assert "scope: family-history" in (vault / "templates" / "concept.md").read_text(encoding="utf-8")


def test_validation_catches_missing_sources_and_secrets(tmp_path: Path) -> None:
    """Reject unsupported durable pages and obvious secret patterns."""
    vault = scaffold_vault(tmp_path / "vault", "work", "Work Memory", init_git=False)
    page = vault / "wiki" / "decisions" / "missing-source.md"
    page.write_text(
        """---
id: decision_2026_06_25_missing_source
type: decision
scope: work
status: active
title: Missing source
created: 2026-06-25
updated: 2026-06-25
last_verified: 2026-06-25
confidence: high
sensitivity: internal
owners: []
sources: []
supersedes: []
superseded_by: []
---

# Missing source

## Decision

Use the thing.

## Rationale

Because.

## Consequences

Unknown.

## Sources

## Open questions
""",
        encoding="utf-8",
    )
    secret = vault / "wiki" / "concepts" / "secret.md"
    secret.write_text("password = supersecretvalue\n", encoding="utf-8")

    report = validate_vault(vault)
    codes = {item["code"] for item in report["errors"]}
    assert "missing_source" in codes
    assert "secret_pattern" in codes


def test_ingest_candidate_index_and_search(tmp_path: Path, personal_vault: Path) -> None:
    """Ingest a source, create a candidate, index it, and retrieve it."""
    source = tmp_path / "meeting.md"
    source.write_text("# Planning Notes\n\nThe memory store should keep personal and work vaults separate.\n", encoding="utf-8")

    ingest = ingest_source(personal_vault, source, "meeting", title="Planning Notes", create_candidate=True)
    assert (personal_vault / ingest["source"]).exists()
    assert (personal_vault / ingest["candidate"]).exists()
    source_text = (personal_vault / ingest["source"]).read_text(encoding="utf-8")
    assert "origin: file:meeting.md" in source_text
    assert str(tmp_path) not in source_text
    assert validate_vault(personal_vault)["status"] == "pass"

    index = rebuild_index(personal_vault)
    assert index["documents"] >= 1
    assert check_index(personal_vault)["status"] == "pass"
    bundle = search(personal_vault, "separate vaults", limit=5)
    assert any(result["path"] == ingest["source"] for result in bundle["results"])


def test_ingest_csv_normalizes_to_markdown_table(tmp_path: Path, personal_vault: Path) -> None:
    """Convert CSV sources into Markdown tables with provenance metadata."""
    source = tmp_path / "metrics.csv"
    source.write_text("name,value\nAlpha,1\nBeta,2\n", encoding="utf-8")

    ingest = ingest_source(personal_vault, source, "csv", title="Metrics")
    text = (personal_vault / ingest["source"]).read_text(encoding="utf-8")

    assert "source_type: csv" in text
    assert "source_format: csv" in text
    assert "extractor: python-csv" in text
    assert "| name | value |" in text
    assert "| Alpha | 1 |" in text
    assert validate_vault(personal_vault)["status"] == "pass"


def test_ingest_json_transcript_normalizes_turns(tmp_path: Path, personal_vault: Path) -> None:
    """Convert structured transcript JSON into readable Markdown turns."""
    source = tmp_path / "conversation.json"
    source.write_text(
        json.dumps(
            {
                "messages": [
                    {"speaker": "Mona", "timestamp": "00:00", "text": "We need durable memory."},
                    {"speaker": "Agent", "timestamp": "00:05", "text": "Use reviewed patches."},
                ]
            }
        ),
        encoding="utf-8",
    )

    ingest = ingest_source(personal_vault, source, "transcript", title="Conversation")
    text = (personal_vault / ingest["source"]).read_text(encoding="utf-8")

    assert "source_format: json-transcript" in text
    assert "- **Mona** [00:00]: We need durable memory." in text
    assert "- **Agent** [00:05]: Use reviewed patches." in text
    assert validate_vault(personal_vault)["status"] == "pass"


def test_ingest_pdf_uses_optional_reader(tmp_path: Path, personal_vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Normalize PDF pages through the optional pypdf reader."""

    class FakePage:
        """Small fake PDF page for ingestion tests."""

        def __init__(self, text: str) -> None:
            """Store fake extracted text."""
            self.text = text

        def extract_text(self) -> str:
            """Return fake extracted page text."""
            return self.text

    class FakePdfReader:
        """Small fake pypdf reader for ingestion tests."""

        def __init__(self, path: str) -> None:
            """Ignore path and expose fake pages."""
            self.pages = [FakePage("First page text."), FakePage("Second page text.")]

    monkeypatch.setitem(sys.modules, "pypdf", types.SimpleNamespace(PdfReader=FakePdfReader))
    source = tmp_path / "paper.pdf"
    source.write_bytes(b"%PDF fake")

    ingest = ingest_source(personal_vault, source, "pdf", title="Paper")
    text = (personal_vault / ingest["source"]).read_text(encoding="utf-8")

    assert "source_type: pdf" in text
    assert "source_format: pdf" in text
    assert "extractor: pypdf" in text
    assert "## Page 1" in text
    assert "First page text." in text
    assert validate_vault(personal_vault)["status"] == "pass"


def test_denied_read_is_blocked(personal_vault: Path) -> None:
    """Block reads from denied paths and cross-vault references."""
    blocked = personal_vault / "credentials"
    blocked.mkdir()
    (blocked / "note.md").write_text("secret note\n", encoding="utf-8")

    with pytest.raises(PermissionError):
        read_page(personal_vault, "credentials/note.md")
    with pytest.raises(PermissionError):
        read_page(personal_vault, "../other-vault/note.md")


def test_search_filters_policy_changes_after_index(personal_vault: Path) -> None:
    """Apply current access policy even when an old index contains the page."""
    page = personal_vault / "wiki" / "concepts" / "policy-hidden.md"
    page.write_text(valid_concept("policy_hidden", "Policy Hidden", []), encoding="utf-8")
    rebuild_index(personal_vault)

    config = personal_vault / "memory.yaml"
    config.write_text(
        config.read_text(encoding="utf-8")
        + "\n# Test policy update\naccess:\n  denied_paths:\n    - wiki/concepts\n  excluded_from_index:\n    - wiki/concepts\n",
        encoding="utf-8",
    )

    bundle = search(personal_vault, "Policy Hidden", limit=5)
    assert all(result["path"] != "wiki/concepts/policy-hidden.md" for result in bundle["results"])


def test_path_guards_preserve_unsafe_prefixes() -> None:
    """Detect unsafe paths without normalizing away the evidence."""
    assert is_cross_vault_reference("../work-memory/wiki/page.md")
    assert is_cross_vault_reference("/tmp/work-memory/wiki/page.md")
    assert is_cross_vault_reference("C:/memory/work-memory/wiki/page.md")
    assert is_generated_path(".generated/indexes/catalog.sqlite")


def test_changed_only_scans_staged_non_markdown_secrets(git_personal_vault: Path) -> None:
    """Scan staged non-Markdown files for secrets during changed-only validation."""
    secret = git_personal_vault / "notes.txt"
    secret.write_text("token = supersecretvalue\n", encoding="utf-8")
    run_git(git_personal_vault, ["add", "notes.txt"])

    report = validate_vault(git_personal_vault, changed_only=True)
    codes = {item["code"] for item in report["errors"]}
    assert "secret_pattern" in codes


def test_patch_workflow_applies_git_commit_and_log(tmp_path: Path, git_personal_vault: Path) -> None:
    """Apply a valid patch, commit it, and append the durable log."""
    ingest = ingest_test_source(tmp_path, git_personal_vault)
    target = "wiki/decisions/test-decision.md"
    diff = make_new_file_diff(target, valid_decision("decision_2026_06_25_test_decision", "Test Decision", ingest["source"]))
    created = create_patch(git_personal_vault, "Add test decision", sources=[ingest["source"]], diff_text=diff)
    patch_page = git_personal_vault / created["path"] / "patch.md"
    assert patch_page.exists()
    assert "validation_status: pending" in (git_personal_vault / created["path"] / "patch.yaml").read_text(encoding="utf-8")

    validation = validate_patch(git_personal_vault, created["patch_id"])
    assert validation["status"] == "pass", validation
    assert "Validation: `pass`" in patch_page.read_text(encoding="utf-8")
    applied = apply_patch(git_personal_vault, created["patch_id"], create_branch=False)
    assert applied["status"] == "ok", applied
    assert (git_personal_vault / target).exists()
    assert created["patch_id"] in (git_personal_vault / "log.md").read_text(encoding="utf-8")
    metadata = parse_yaml((git_personal_vault / created["path"] / "patch.yaml").read_text(encoding="utf-8"))
    assert metadata["lifecycle_status"] == "applied"
    assert working_tree_clean(git_personal_vault)


def test_patch_commit_preserves_unrelated_staged_changes(tmp_path: Path, git_personal_vault: Path) -> None:
    """Applying memory should not commit a user's separately staged file."""

    ingest = ingest_test_source(tmp_path, git_personal_vault)
    unrelated = git_personal_vault / "unrelated.md"
    unrelated.write_text("User-staged content.\n", encoding="utf-8")
    run_git(git_personal_vault, ["add", "--", "unrelated.md"])
    target = "wiki/concepts/isolated-commit.md"
    proposal = create_patch(
        git_personal_vault,
        "Add isolated commit memory",
        sources=[ingest["source"]],
        diff_text=make_new_file_diff(target, valid_concept("concept_isolated_commit", "Isolated Commit", [ingest["source"]])),
    )

    result = apply_patch(git_personal_vault, proposal["patch_id"], create_branch=False, check_dirty=False)

    committed = run_git(git_personal_vault, ["show", "--format=", "--name-only", str(result["commit"])]).stdout.splitlines()
    staged = run_git(git_personal_vault, ["diff", "--cached", "--name-only"]).stdout.splitlines()
    assert result["status"] == "ok", result
    assert "unrelated.md" not in committed
    assert staged == ["unrelated.md"]


def test_commit_paths_stages_many_files_in_chunks(git_personal_vault: Path) -> None:
    """Committing many proposal files should not exceed Windows argument limits."""

    from memory_store.gitops import commit_paths

    paths: list[str] = []
    for index in range(40):
        path = git_personal_vault / "inbox" / "proposed-patches" / f"patch_{index:02d}" / "patch.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# Proposal {index}\n", encoding="utf-8")
        paths.append(path.relative_to(git_personal_vault).as_posix())

    commit = commit_paths(git_personal_vault, paths, "memory(personal): reconcile proposal lifecycle")

    assert commit
    committed = run_git(git_personal_vault, ["show", "--format=", "--name-only", str(commit)]).stdout.splitlines()
    assert len(committed) == 40


def test_patch_validation_rejects_generated_and_invalid_result(tmp_path: Path) -> None:
    """Reject patches that touch generated paths or produce invalid vault state."""
    vault = scaffold_vault(tmp_path / "vault", "work", "Work Memory", init_git=True, install_git_hooks=False, initial_commit=True)
    invalid_page = valid_decision("decision_2026_06_25_invalid", "Invalid Work Decision", "", scope="work", sensitivity="internal", owners=False)
    patch = create_patch(vault, "Invalid work decision", diff_text=make_new_file_diff("wiki/decisions/invalid-work-decision.md", invalid_page))

    result = validate_patch(vault, patch["patch_id"])
    codes = {item["code"] for item in result["errors"]}
    assert "patched_missing_decision_owner" in codes
    assert not (vault / "wiki" / "decisions" / "invalid-work-decision.md").exists()

    generated = create_patch(vault, "Touch generated index", diff_text=make_new_file_diff(".generated/indexes/oops.txt", "no\n"))
    generated_result = validate_patch(vault, generated["patch_id"])
    generated_codes = {item["code"] for item in generated_result["errors"]}
    assert "generated_path" in generated_codes


def test_patch_validation_rejects_log_edits(git_personal_vault: Path) -> None:
    """Keep log.md owned by the apply-patch audit step."""
    patch = create_patch(git_personal_vault, "Touch log", diff_text=make_new_file_diff("log.md", "# Log\n\nmanual\n"))

    result = validate_patch(git_personal_vault, patch["patch_id"])

    codes = {item["code"] for item in result["errors"]}
    assert result["status"] == "fail"
    assert "log_edit" in codes


def test_patch_validation_rejects_malformed_diff(git_personal_vault: Path) -> None:
    """Explain malformed proposal diffs before Git emits a low-level error."""
    patch = create_patch(git_personal_vault, "Malformed diff", diff_text="This is a note, not a diff.\n")

    result = validate_patch(git_personal_vault, patch["patch_id"])

    codes = {item["code"] for item in result["errors"]}
    messages = "\n".join(item["message"] for item in result["errors"])
    assert result["status"] == "fail"
    assert "invalid_diff_format" in codes
    assert "No valid patches in input" not in messages
    assert result["diff_path"].endswith("/changes.diff")


def test_patch_metadata_preserves_sources_with_colons(git_personal_vault: Path) -> None:
    """Keep colon-bearing source strings as strings in proposal YAML."""
    source_ref = "raw/imports/source: planning.md"
    patch = create_patch(git_personal_vault, "Colon source metadata", sources=[source_ref])

    metadata = parse_yaml((git_personal_vault / patch["path"] / "patch.yaml").read_text(encoding="utf-8"))
    summary = parse_yaml((git_personal_vault / patch["path"] / "patch.md").read_text(encoding="utf-8").split("---", 2)[1])

    assert metadata["sources"] == [source_ref]
    assert summary["sources"] == [source_ref]


def test_patch_workflow_normalizes_crlf_diff_input(tmp_path: Path, git_personal_vault: Path) -> None:
    """Store and apply CRLF input diffs with LF line endings."""
    ingest = ingest_test_source(tmp_path, git_personal_vault)
    target = "wiki/concepts/crlf-input-memory.md"
    diff = make_new_file_diff(target, valid_concept("concept_crlf_input_memory", "CRLF Input Memory", [ingest["source"]]))
    patch = create_patch(git_personal_vault, "Add CRLF input memory", sources=[ingest["source"]], diff_text=diff.replace("\n", "\r\n"))
    patch_dir = git_personal_vault / patch["path"]

    validation = validate_patch(git_personal_vault, patch["patch_id"])
    applied = apply_patch(git_personal_vault, patch["patch_id"], create_branch=False)

    assert b"\r" not in (patch_dir / "changes.diff").read_bytes()
    assert validation["status"] == "pass", validation
    assert applied["status"] == "ok", applied
    assert (git_personal_vault / target).exists()


def test_validate_patch_normalizes_existing_crlf_diff(tmp_path: Path, git_personal_vault: Path) -> None:
    """Normalize old proposal diffs that were written with CRLF endings."""
    ingest = ingest_test_source(tmp_path, git_personal_vault)
    target = "wiki/concepts/existing-crlf-memory.md"
    diff = make_new_file_diff(target, valid_concept("concept_existing_crlf_memory", "Existing CRLF Memory", [ingest["source"]]))
    patch = create_patch(git_personal_vault, "Add existing CRLF memory", sources=[ingest["source"]])
    patch_dir = git_personal_vault / patch["path"]
    (patch_dir / "changes.diff").write_bytes(diff.replace("\n", "\r\n").encode("utf-8"))

    validation = validate_patch(git_personal_vault, patch["patch_id"])
    applied = apply_patch(git_personal_vault, patch["patch_id"], create_branch=False)

    assert b"\r" not in (patch_dir / "changes.diff").read_bytes()
    assert validation["status"] == "pass", validation
    assert applied["status"] == "ok", applied
    assert (git_personal_vault / target).exists()


def test_patch_workflow_accepts_apply_patch_add_file_format(tmp_path: Path, git_personal_vault: Path) -> None:
    """Normalize Codex apply_patch add-file proposals into Git diffs."""
    ingest = ingest_test_source(tmp_path, git_personal_vault)
    target = "wiki/concepts/apply-format-memory.md"
    patch = create_patch(
        git_personal_vault,
        "Add apply format memory",
        sources=[ingest["source"]],
        diff_text=make_apply_patch_add_file(
            target,
            valid_concept("concept_apply_format_memory", "Apply Format Memory", [ingest["source"]]),
        ),
    )

    stored_diff = (git_personal_vault / patch["path"] / "changes.diff").read_text(encoding="utf-8")
    validation = validate_patch(git_personal_vault, patch["patch_id"])
    applied = apply_patch(git_personal_vault, patch["patch_id"], create_branch=False)

    assert stored_diff.startswith("diff --git")
    assert validation["status"] == "pass", validation
    assert applied["status"] == "ok", applied
    assert (git_personal_vault / target).exists()


def test_patch_workflow_accepts_legacy_apply_patch_format(tmp_path: Path, git_personal_vault: Path) -> None:
    """Validate and apply existing proposals that still store apply_patch syntax."""
    ingest = ingest_test_source(tmp_path, git_personal_vault)
    target = "wiki/concepts/legacy-apply-format-memory.md"
    patch = create_patch(git_personal_vault, "Add legacy apply format memory", sources=[ingest["source"]])
    patch_dir = git_personal_vault / patch["path"]
    (patch_dir / "changes.diff").write_text(
        make_apply_patch_add_file(
            target,
            valid_concept("concept_legacy_apply_format_memory", "Legacy Apply Format Memory", [ingest["source"]]),
        ),
        encoding="utf-8",
    )

    validation = validate_patch(git_personal_vault, patch["patch_id"])
    applied = apply_patch(git_personal_vault, patch["patch_id"], create_branch=False)

    warning_codes = {item["code"] for item in validation["warnings"]}
    assert validation["status"] == "pass", validation
    assert "converted_apply_patch_diff" in warning_codes
    assert validation["files_changed"] == [target]
    assert applied["status"] == "ok", applied
    assert (git_personal_vault / target).exists()


def test_apply_patch_allows_unrelated_untracked_files(tmp_path: Path, git_personal_vault: Path) -> None:
    """Allow local untracked notes that do not collide with patch targets."""
    ingest = ingest_test_source(tmp_path, git_personal_vault)
    target = "wiki/concepts/untracked-safe-test.md"
    patch = create_patch(
        git_personal_vault,
        "Add untracked safe test",
        sources=[ingest["source"]],
        diff_text=make_new_file_diff(target, valid_concept("concept_untracked_safe_test", "Untracked Safe Test", [ingest["source"]])),
    )
    unrelated = git_personal_vault / "wiki" / "concepts" / "unrelated.md"
    unrelated.write_text("unrelated\n", encoding="utf-8")

    result = apply_patch(git_personal_vault, patch["patch_id"], create_branch=False)

    assert result["status"] == "ok", result
    assert (git_personal_vault / target).exists()
    assert unrelated.exists()


def test_apply_patch_blocks_unrelated_tracked_dirty_tree(tmp_path: Path, git_personal_vault: Path) -> None:
    """Refuse patch application when unrelated tracked files are dirty."""
    ingest = ingest_test_source(tmp_path, git_personal_vault)
    patch = create_patch(
        git_personal_vault,
        "Add dirty tree test",
        sources=[ingest["source"]],
        diff_text=make_new_file_diff("wiki/concepts/dirty-tree-test.md", valid_concept("concept_dirty_tree_test", "Dirty Tree Test", [ingest["source"]])),
    )
    index = git_personal_vault / "index.md"
    index.write_text(index.read_text(encoding="utf-8") + "\nUnrelated local edit.\n", encoding="utf-8")

    result = apply_patch(git_personal_vault, patch["patch_id"], create_branch=False)

    codes = {item["code"] for item in result["errors"]}
    assert result["status"] == "fail"
    assert "dirty_working_tree" in codes
    assert not (git_personal_vault / "wiki" / "concepts" / "dirty-tree-test.md").exists()


def test_apply_patch_can_skip_dirty_check_for_unrelated_tracked_edits(tmp_path: Path, git_personal_vault: Path) -> None:
    """Allow an explicit apply mode when unrelated tracked vault edits exist."""
    ingest = ingest_test_source(tmp_path, git_personal_vault)
    target = "wiki/concepts/skip-dirty-check-memory.md"
    patch = create_patch(
        git_personal_vault,
        "Add skip dirty check memory",
        sources=[ingest["source"]],
        diff_text=make_new_file_diff(target, valid_concept("concept_skip_dirty_check_memory", "Skip Dirty Check Memory", [ingest["source"]])),
    )
    index = git_personal_vault / "index.md"
    index.write_text(index.read_text(encoding="utf-8") + "\nUnrelated local edit.\n", encoding="utf-8")

    result = apply_patch(git_personal_vault, patch["patch_id"], create_branch=False, check_dirty=False)

    assert result["status"] == "ok", result
    assert (git_personal_vault / target).exists()
    assert "Unrelated local edit." in index.read_text(encoding="utf-8")


def test_apply_patch_ignores_unrelated_preexisting_invalid_page(tmp_path: Path, git_personal_vault: Path) -> None:
    """Validate patched files without blocking on unrelated legacy validation debt."""
    ingest = ingest_test_source(tmp_path, git_personal_vault)
    legacy = git_personal_vault / "wiki" / "projects" / "projectlocal-v72a.md"
    legacy.write_text("# Legacy Page\n\nThis old page has no frontmatter.\n", encoding="utf-8")
    run_git(git_personal_vault, ["add", "wiki/projects/projectlocal-v72a.md"])
    run_git(
        git_personal_vault,
        [
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-m",
            "memory(personal): add legacy page",
        ],
    )
    assert validate_vault(git_personal_vault)["status"] == "fail"
    target = "wiki/concepts/valid-with-legacy-page.md"
    patch = create_patch(
        git_personal_vault,
        "Add valid page despite legacy page",
        sources=[ingest["source"]],
        diff_text=make_new_file_diff(target, valid_concept("concept_valid_with_legacy_page", "Valid With Legacy Page", [ingest["source"]])),
    )

    validation = validate_patch(git_personal_vault, patch["patch_id"])
    applied = apply_patch(git_personal_vault, patch["patch_id"], create_branch=False)

    assert validation["status"] == "pass", validation
    assert applied["status"] == "ok", applied
    assert (git_personal_vault / target).exists()


def test_apply_patch_scopes_git_operations_inside_parent_worktree(tmp_path: Path) -> None:
    """Apply vault-relative patches when the vault lives inside a larger Git repo."""
    parent = tmp_path / "parent"
    parent.mkdir()
    result = run_git(parent, ["init", "-b", "main"], check=False)
    if result.returncode != 0:
        run_git(parent, ["init"])
    vault = scaffold_vault(
        parent / "agent-memory",
        "personal",
        "Agent Memory",
        init_git=False,
        install_git_hooks=False,
        initial_commit=False,
    )
    run_git(parent, ["add", "agent-memory"])
    run_git(parent, ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "add vault"])

    source = tmp_path / "nested-source.md"
    source.write_text("# Nested Source\n\nNested vault patches should apply inside the vault.\n", encoding="utf-8")
    ingest = ingest_source(vault, source, "manual_note", title="Nested Source")
    run_git(parent, ["add", "agent-memory"])
    run_git(parent, ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "add source"])

    outside = parent / "outside.txt"
    outside.write_text("tracked\n", encoding="utf-8")
    run_git(parent, ["add", "outside.txt"])
    run_git(parent, ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "add outside"])
    outside.write_text("tracked dirty\n", encoding="utf-8")
    (parent / "scratch.txt").write_text("untracked outside vault\n", encoding="utf-8")

    target = "wiki/concepts/nested-worktree-memory.md"
    patch = create_patch(
        vault,
        "Add nested worktree memory",
        sources=[ingest["source"]],
        diff_text=make_new_file_diff(
            target,
            valid_concept("concept_nested_worktree_memory", "Nested Worktree Memory", [ingest["source"]]),
        ),
    )

    validation = validate_patch(vault, patch["patch_id"])
    applied = apply_patch(vault, patch["patch_id"], create_branch=False)

    assert validation["status"] == "pass", validation
    assert applied["status"] == "ok", applied
    assert (vault / target).exists()
    assert patch["patch_id"] in (vault / "log.md").read_text(encoding="utf-8")
    assert working_tree_clean(vault)
    parent_status = run_git(parent, ["status", "--porcelain"], check=False).stdout
    assert "outside.txt" in parent_status
    assert "scratch.txt" in parent_status


def test_doctor_and_setup_agent_cli(tmp_path: Path, git_personal_vault: Path) -> None:
    """Check doctor output and project-scoped Codex setup."""
    doctor = run_doctor(git_personal_vault, offline=True)
    assert doctor["status"] in {"pass", "warn"}
    assert any(check["code"] == "sqlite_fts5" for check in doctor["checks"])
    assert any(check["code"] == "remote_provider_config" and check["status"] == "pass" for check in doctor["checks"])

    dry = setup_agent(git_personal_vault, "codex", mode="mcp", dry_run=True)
    assert dry["status"] == "ok"
    assert any(item["path"] == ".codex/config.toml" and item["changed"] for item in dry["files"])
    assert not (git_personal_vault / ".codex" / "config.toml").exists()

    written = setup_agent(git_personal_vault, "codex", mode="mcp")
    assert written["status"] == "ok"
    assert (git_personal_vault / ".codex" / "config.toml").exists()
    assert "BEGIN LOCAL_MEMORY_STORE" in (git_personal_vault / "AGENTS.md").read_text(encoding="utf-8")
    assert "BEGIN LOCAL_MEMORY_STORE" in (git_personal_vault / ".codex" / "config.toml").read_text(encoding="utf-8")

    second = setup_agent(git_personal_vault, "codex", mode="mcp")
    assert all(not item["changed"] for item in second["files"])
    agent_doctor = run_doctor(git_personal_vault, agent="codex")
    assert any(check["code"] == "agent_config" and check["status"] == "pass" for check in agent_doctor["checks"])


@pytest.mark.parametrize(
    "config",
    [
        {"retrieval": {"vector": {"allow_remote": True}}},
        {"retrieval": {"external_embeddings_allowed": True}},
        {"extraction": {"allow_remote": True}},
    ],
)
def test_doctor_detects_remote_provider_permissions(config: dict[str, object]) -> None:
    """Report each current configuration path that permits a remote provider."""
    assert local_only_config(config) is False


def test_setup_agent_merges_existing_json_config(git_personal_vault: Path) -> None:
    """Merge generated Claude settings into existing JSON."""
    existing = git_personal_vault / ".claude" / "settings.json"
    existing.parent.mkdir()
    existing.write_text(json.dumps({"theme": "dark", "permissions": {"allow": ["Bash(existing*)"]}}), encoding="utf-8")

    setup_agent(git_personal_vault, "claude", mode="cli")
    merged = json.loads(existing.read_text(encoding="utf-8"))

    assert merged["theme"] == "dark"
    assert "Bash(existing*)" in merged["permissions"]["allow"]
    assert "Bash(mem search*)" in merged["permissions"]["allow"]


def test_setup_agent_merges_existing_opencode_jsonc(git_personal_vault: Path) -> None:
    """Merge generated OpenCode settings into existing JSONC."""
    existing = git_personal_vault / "opencode.jsonc"
    existing.write_text(
        """{
  // Existing user setting
  "theme": "dark",
}
""",
        encoding="utf-8",
    )

    setup_agent(git_personal_vault, "opencode", mode="mcp")
    merged = json.loads(existing.read_text(encoding="utf-8"))

    assert merged["theme"] == "dark"
    assert "local-memory" in merged["mcp"]


def test_setup_agent_user_scope_writes_global_codex_config(tmp_path: Path, git_personal_vault: Path) -> None:
    """Write user-scoped Codex config without touching the vault-local config."""
    home = tmp_path / "home"
    existing = home / ".codex" / "AGENTS.md"
    existing.parent.mkdir(parents=True)
    existing.write_text("# Existing Instructions\n\nKeep this.\n", encoding="utf-8")

    result = setup_agent(git_personal_vault, "codex", mode="mcp", scope="user", home_path=home, verbose=True)

    assert result["status"] == "ok"
    assert result["scope"] == "user"
    assert result["logs"]
    assert not (git_personal_vault / ".codex" / "config.toml").exists()
    config = home / ".codex" / "config.toml"
    instructions = home / ".codex" / "AGENTS.md"
    assert config.exists()
    assert instructions.exists()
    assert "mcp_servers.local_memory_personal" in config.read_text(encoding="utf-8")
    assert "--log-file" in config.read_text(encoding="utf-8")
    text = instructions.read_text(encoding="utf-8")
    assert "# Existing Instructions" in text
    assert "BEGIN LOCAL_MEMORY_STORE:personal" in text
    assert str(git_personal_vault).replace("\\", "/") in text
    assert "When to propose memory" in text
    assert "stable preference" in text

    second = setup_agent(git_personal_vault, "codex", mode="mcp", scope="user", home_path=home)
    assert all(not item["changed"] for item in second["files"])

    agent_doctor = run_doctor(git_personal_vault, agent="codex", setup_scope="user", home_path=home)
    agent_check = next(check for check in agent_doctor["checks"] if check["code"] == "agent_config")
    assert agent_check["status"] == "pass"
    assert str(config) in agent_check["details"]["matching_vault"]


def test_setup_agent_user_scope_merges_global_mcp_configs(tmp_path: Path, git_personal_vault: Path) -> None:
    """Merge user-scoped MCP configs for all supported agents."""
    home = tmp_path / "home"
    claude = home / ".claude.json"
    claude.parent.mkdir(parents=True)
    claude.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")

    setup_agent(git_personal_vault, "all", mode="mcp", scope="user", home_path=home)

    claude_config = json.loads(claude.read_text(encoding="utf-8"))
    opencode_config = json.loads((home / ".config" / "opencode" / "opencode.json").read_text(encoding="utf-8"))
    pi_config = json.loads((home / ".config" / "mcp" / "mcp.json").read_text(encoding="utf-8"))

    assert claude_config["theme"] == "dark"
    assert "local-memory-personal" in claude_config["mcpServers"]
    assert "--log-file" in claude_config["mcpServers"]["local-memory-personal"]["args"]
    assert "local-memory-personal" in opencode_config["mcp"]
    assert "--log-file" in opencode_config["mcp"]["local-memory-personal"]["command"]
    assert "local-memory-personal" in pi_config["mcpServers"]
    assert "--log-file" in pi_config["mcpServers"]["local-memory-personal"]["args"]


def test_setup_wizard_dry_run(personal_vault: Path) -> None:
    """Return a non-writing setup plan for non-interactive wizard usage."""
    result = wizard_dry_run(personal_vault)
    assert result["status"] == "ok"
    assert result["kind"] == "installer_plan"
    assert result["steps"]
    assert not any("profile" in step.lower() for step in result["steps"])
    assert not (personal_vault / ".codex").exists()


def test_terminal_menu_renders_plain_ascii_when_not_interactive(capsys: pytest.CaptureFixture[str]) -> None:
    """Render installer boxes without ANSI when the UI is not interactive."""
    ui = TerminalMenu(title="Memory Store Installer", total_steps=2)
    ui.interactive = False
    ui.color = False

    ui.render("Vault", ["Choose where memory should live."])

    output = capsys.readouterr().out
    assert "+-" in output
    assert "Memory Store Installer" in output
    assert "\033[" not in output


def test_generated_vault_readme_explains_layout(personal_vault: Path) -> None:
    """Generated vault README should explain the vault map, not repeat setup."""
    text = (personal_vault / "README.md").read_text(encoding="utf-8")

    for expected in ["memory.yaml", "raw/", "wiki/", "inbox/", ".generated/", "MEMORY_POLICY.md", "AGENTS.md"]:
        assert expected in text
    assert "mem setup agent" not in text


def test_generated_agent_rules_include_memory_capture_policy(personal_vault: Path) -> None:
    """Generated vault instructions should tell agents when to propose memory."""
    text = (personal_vault / "AGENTS.md").read_text(encoding="utf-8")

    assert "Durable-memory proposals" in text
    assert "stable preference" in text
    assert "memory_propose_patch" in text
    assert "transient command output" in text


def test_checkout_and_packaged_templates_stay_in_sync() -> None:
    """Keep every checkout and packaged vault template file identical."""
    root = Path("memory_template")
    packaged = Path("src/memory_store/memory_template")
    root_files = {path.relative_to(root) for path in root.rglob("*") if path.is_file()}
    packaged_files = {path.relative_to(packaged) for path in packaged.rglob("*") if path.is_file()}

    assert root_files == packaged_files
    for relative_path in sorted(root_files):
        assert (root / relative_path).read_bytes() == (packaged / relative_path).read_bytes(), relative_path


def test_vector_search_with_local_hash_embedder(tmp_path: Path, personal_vault: Path) -> None:
    """Build and search a deterministic local vector index without model downloads."""
    source = tmp_path / "source.md"
    source.write_text("# Vector Source\n\nSemantic vector recall helps find memory boundaries and agent context.\n", encoding="utf-8")
    ingest = ingest_source(personal_vault, source, "manual_note", title="Vector Source")
    enable_vector(personal_vault, backend="sqlite", embedder="local-hash", dimensions=64)

    rebuilt = rebuild_vectors(personal_vault)
    assert rebuilt["status"] == "ok"
    assert rebuilt["chunks"] >= 1

    results = search_vectors(personal_vault, "semantic memory boundaries", limit=5)
    assert results["status"] == "ok"
    assert any(item["path"] == ingest["source"] for item in results["results"])

    hybrid = search(personal_vault, "semantic memory boundaries", mode="hybrid", limit=5)
    assert any(item["path"] == ingest["source"] for item in hybrid["results"])
    limited = search(personal_vault, "semantic memory boundaries", mode="hybrid", limit=1)
    assert len(limited["results"]) <= 1
    assert vector_stats(personal_vault)["chunks"] >= 1


def test_sqlite_vec_backend_when_available(tmp_path: Path, personal_vault: Path) -> None:
    """Exercise sqlite-vec KNN query syntax when the optional package is installed."""
    pytest.importorskip("sqlite_vec")
    source = tmp_path / "sqlite-vec-source.md"
    source.write_text("# Sqlite Vec Source\n\nVector recall can use sqlite vec acceleration locally.\n", encoding="utf-8")
    ingest = ingest_source(personal_vault, source, "manual_note", title="Sqlite Vec Source")
    enable_vector(personal_vault, backend="sqlite-vec", embedder="local-hash", dimensions=64)

    rebuilt = rebuild_vectors(personal_vault)
    assert rebuilt["manifest"]["sqlite_vec"] is True

    results = search_vectors(personal_vault, "sqlite vec acceleration", limit=5)
    assert any(item["path"] == ingest["source"] for item in results["results"])


def test_vector_doctor_warns_when_disabled(personal_vault: Path) -> None:
    """Report a warning when vector search is not enabled."""
    report = vector_doctor(personal_vault)

    assert report["status"] == "warn"
    assert any(check["code"] == "vector_enabled" and check["status"] == "warn" for check in report["checks"])


def test_env_loader_parses_dotenv_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Parse comments, quoted values, and empty dotenv values."""
    env_path = tmp_path / ".env"
    env_path.write_text(
        """
# comment
OPENAI_API_KEY="abc123"
EMPTY_VALUE=
OLLAMA_BASE_URL='http://127.0.0.1:11434'
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("MEMORY_STORE_ENV_FILE", str(env_path))

    values = load_env_file()

    assert values["OPENAI_API_KEY"] == "abc123"
    assert values["EMPTY_VALUE"] == ""
    assert values["OLLAMA_BASE_URL"] == "http://127.0.0.1:11434"


def test_remote_embedding_provider_requires_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """Block hosted embedding endpoints unless remote embeddings are explicitly allowed."""
    monkeypatch.delenv("MEMORY_STORE_ALLOW_REMOTE_EMBEDDINGS", raising=False)

    with pytest.raises(RuntimeError, match="Remote embedding endpoints are disabled"):
        embedding_provider({"embedder": "openai", "model": "text-embedding-3-small", "dimensions": 1536, "allow_remote": False})

    monkeypatch.setenv("MEMORY_STORE_ALLOW_REMOTE_EMBEDDINGS", "true")
    provider = embedding_provider({"embedder": "openai", "model": "text-embedding-3-small", "dimensions": 1536, "allow_remote": False})

    assert provider.name == "openai-compatible"


def test_openai_compatible_provider_uses_embeddings_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """Send OpenAI-compatible embeddings requests to the configured endpoint."""
    calls = []

    def fake_post(self: OpenAICompatibleEmbeddingProvider, url: str, payload: dict, headers: dict | None = None) -> dict:
        """Capture the request and return fake embeddings."""
        calls.append({"url": url, "payload": payload, "headers": headers or {}})
        return {"data": [{"index": 0, "embedding": [1.0, 0.0]}, {"index": 1, "embedding": [0.0, 1.0]}]}

    monkeypatch.setattr(OpenAICompatibleEmbeddingProvider, "post_json", fake_post)
    provider = OpenAICompatibleEmbeddingProvider("local-model", 2, "http://127.0.0.1:8000/v1", api_key="secret")

    vectors = provider.encode(["alpha", "beta"])

    assert vectors == [[1.0, 0.0], [0.0, 1.0]]
    assert calls[0]["url"] == "http://127.0.0.1:8000/v1/embeddings"
    assert calls[0]["payload"]["model"] == "local-model"
    assert calls[0]["headers"]["Authorization"] == "Bearer secret"


@pytest.mark.parametrize(
    "indices",
    [
        [0, 0],
        [0, 2],
        [1, 2],
    ],
)
def test_openai_compatible_provider_rejects_noncontiguous_indices(
    monkeypatch: pytest.MonkeyPatch,
    indices: list[int],
) -> None:
    """Reject provider rows that cannot map one-to-one to request inputs."""

    def fake_post(
        self: OpenAICompatibleEmbeddingProvider,
        url: str,
        payload: dict,
        headers: dict | None = None,
    ) -> dict:
        return {
            "data": [
                {"index": index, "embedding": [1.0, 0.0]}
                for index in indices
            ]
        }

    monkeypatch.setattr(OpenAICompatibleEmbeddingProvider, "post_json", fake_post)
    provider = OpenAICompatibleEmbeddingProvider("local-model", 2, "http://127.0.0.1:8000/v1")

    with pytest.raises(RuntimeError, match="unique and contiguous"):
        provider.encode(["alpha", "beta"])


def test_search_returns_source_snippets(tmp_path: Path, personal_vault: Path) -> None:
    """Return cited source excerpts in search evidence bundles."""
    source = tmp_path / "snippet-source.md"
    source.write_text("# Snippet Source\n\nDurable provenance snippets should come from cited source evidence.\n", encoding="utf-8")
    ingest = ingest_source(personal_vault, source, "manual_note", title="Snippet Source")
    concept_path = personal_vault / "wiki" / "concepts" / "snippet-memory.md"
    concept_path.write_text(
        valid_concept("concept_snippet_memory", "Snippet Memory", [ingest["source"]])
        + "\nDurable provenance snippets should be visible in search results.\n",
        encoding="utf-8",
    )
    rebuild_index(personal_vault)

    bundle = search(personal_vault, "durable provenance snippets", limit=5)
    result = next(item for item in bundle["results"] if item["path"] == "wiki/concepts/snippet-memory.md")

    assert result["source_snippets"]
    assert result["source_snippets"][0]["path"] == ingest["source"]
    assert "Durable provenance snippets" in result["source_snippets"][0]["snippet"]


def test_graph_related_and_export(tmp_path: Path, personal_vault: Path) -> None:
    """Build graph relationships from source frontmatter and export GraphML."""
    source = tmp_path / "graph-source.md"
    source.write_text("# Graph Source\n\nGraph memory should cite raw sources.\n", encoding="utf-8")
    ingest = ingest_source(personal_vault, source, "manual_note", title="Graph Source")
    concept_path = personal_vault / "wiki" / "concepts" / "graph-memory.md"
    concept_path.write_text(valid_concept("concept_graph_memory", "Graph Memory", [ingest["source"]]), encoding="utf-8")
    enable_graph(personal_vault)

    rebuilt = rebuild_graph(personal_vault)
    assert rebuilt["status"] == "ok"
    assert rebuilt["nodes"] >= 2
    graph_check = check_graph(personal_vault)
    assert graph_check["status"] == "pass"
    assert graph_check["warnings"] == []

    related = related_nodes(personal_vault, "wiki/concepts/graph-memory.md", depth=1)
    related_ids = {item["node"]["id"] for item in related["related"]}
    assert ingest["source"] in related_ids

    exported = export_graph(personal_vault, output_format="graphml")
    assert exported["status"] == "ok"
    assert Path(exported["path"]).exists()


def test_graph_insights_temporal_and_graphiti_export(tmp_path: Path, personal_vault: Path) -> None:
    """Generate graph insight and temporal adapter artifacts."""
    source = tmp_path / "temporal-source.md"
    source.write_text("# Temporal Source\n\nTemporal graph exports should remain generated artifacts.\n", encoding="utf-8")
    ingest = ingest_source(personal_vault, source, "manual_note", title="Temporal Source")
    concept_path = personal_vault / "wiki" / "concepts" / "temporal-graph.md"
    concept_path.write_text(valid_concept("concept_temporal_graph", "Temporal Graph", [ingest["source"]]), encoding="utf-8")
    enable_graph(personal_vault)
    rebuild_graph(personal_vault)

    insights = graph_insights(personal_vault, limit=5)
    assert insights["status"] == "ok"
    assert any(item["id"] == ingest["source"] for item in insights["highly_cited_sources"])

    events = temporal_events(personal_vault)
    assert events["status"] == "ok"
    assert any(event["node"] == "wiki/concepts/temporal-graph.md" for event in events["events"])
    assert Path(events["path"]).exists()

    export = graphiti_export(personal_vault)
    assert export["status"] == "ok"
    payload = json.loads(Path(export["path"]).read_text(encoding="utf-8"))
    assert payload["episodes"]
    assert payload["nodes"]


def test_mcp_minimal_profile_search_read_and_denied_path(tmp_path: Path, personal_vault: Path) -> None:
    """Exercise minimal MCP status, search, read, and denied-path behavior."""
    source = tmp_path / "meeting.md"
    source.write_text("# Planning Notes\n\nThe memory MCP server should search local memory.\n", encoding="utf-8")
    ingest = ingest_source(personal_vault, source, "meeting", title="MCP Planning", create_candidate=False)
    rebuild_index(personal_vault)
    server = MemoryMcpServer(personal_vault, tool_profile="minimal")

    init = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "local-memory-store"
    assert "stable preference" in init["result"]["instructions"]

    tools = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    tool_names = {tool["name"] for tool in tools["result"]["tools"]}
    assert {"memory_status", "memory_search", "memory_read", "memory_propose_patch"}.issubset(tool_names)

    search_response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "memory_search", "arguments": {"query": "MCP Planning", "limit": 5}},
        }
    )
    payload = json.loads(search_response["result"]["content"][0]["text"])
    assert any(result["path"] == ingest["source"] for result in payload["results"])

    read_response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "memory_read", "arguments": {"path": ingest["source"]}},
        }
    )
    read_payload = json.loads(read_response["result"]["content"][0]["text"])
    assert read_payload["path"] == ingest["source"]

    denied = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "memory_read", "arguments": {"path": "../outside.md"}},
        }
    )
    assert "error" in denied


def test_mcp_logs_lifecycle_tool_and_write_events(tmp_path: Path, personal_vault: Path) -> None:
    """Append metadata-only MCP events to a local log file."""
    log_file = tmp_path / "logs" / "mcp.log"
    logger = McpEventLogger("info", log_file=log_file, stream=None)
    server = MemoryMcpServer(personal_vault, tool_profile="minimal", logger=logger)
    logger.info("mcp.start", transport="stdio", vault=str(server.vault_path), scope=server.scope)

    server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "memory_status", "arguments": {}},
        }
    )
    patch = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "memory_propose_patch", "arguments": {"summary": "Log write event", "diff_text": ""}},
        }
    )

    patch_payload = json.loads(patch["result"]["content"][0]["text"])
    text = log_file.read_text(encoding="utf-8")
    assert "INFO mcp.start" in text
    assert "mcp.start" in text
    assert "mcp.tool.start" in text
    assert "mcp.tool.done" in text
    assert "mcp.write" in text
    assert patch_payload["patch_id"] in text
    assert "diff_text" not in text


def test_stdio_mcp_ctrl_c_logs_clean_stop(tmp_path: Path, personal_vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ctrl+C should stop stdio MCP cleanly and log the lifecycle."""

    class InterruptingStdin:
        """Iterator that behaves like Ctrl+C while waiting for input."""

        def __iter__(self) -> "InterruptingStdin":
            """Return the iterator."""
            return self

        def __next__(self) -> str:
            """Raise KeyboardInterrupt like an interactive Ctrl+C."""
            raise KeyboardInterrupt

    log_file = tmp_path / "mcp.log"
    monkeypatch.setattr(sys, "stdin", InterruptingStdin())

    exit_code = serve_stdio(personal_vault, log_file=log_file)

    text = log_file.read_text(encoding="utf-8")
    assert exit_code == 130
    assert 'state="STARTED"' in text
    assert 'state="STOPPED"' in text
    assert 'reason="ctrl_c"' in text


def test_mcp_graph_tools_require_enabled_graph(tmp_path: Path, personal_vault: Path) -> None:
    """Expose graph MCP tools in standard/full profiles only when graph is enabled."""
    source = tmp_path / "graph-mcp-source.md"
    source.write_text("# Graph MCP Source\n\nGraph MCP tools should expose related nodes.\n", encoding="utf-8")
    ingest = ingest_source(personal_vault, source, "manual_note", title="Graph MCP Source")
    concept_path = personal_vault / "wiki" / "concepts" / "graph-mcp.md"
    concept_path.write_text(valid_concept("concept_graph_mcp", "Graph MCP", [ingest["source"]]), encoding="utf-8")
    rebuild_index(personal_vault)

    minimal = MemoryMcpServer(personal_vault, tool_profile="minimal")
    minimal_tools = minimal.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})["result"]["tools"]
    assert "memory_graph_related" not in {tool["name"] for tool in minimal_tools}

    standard = MemoryMcpServer(personal_vault, tool_profile="standard")
    tools = standard.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})["result"]["tools"]
    assert {"memory_graph_search", "memory_graph_related", "memory_graph_path"}.isdisjoint({tool["name"] for tool in tools})
    disabled = standard.handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "memory_graph_related", "arguments": {"node": "wiki/concepts/graph-mcp.md"}},
        }
    )
    assert "error" in disabled
    assert "not enabled" in disabled["error"]["message"]

    enable_graph(personal_vault)
    enabled_tools = standard.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}})["result"]["tools"]
    assert {"memory_graph_search", "memory_graph_related", "memory_graph_path"}.issubset({tool["name"] for tool in enabled_tools})
    graph_search = standard.handle(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "memory_graph_search", "arguments": {"query": "Graph MCP"}},
        }
    )
    search_payload = json.loads(graph_search["result"]["content"][0]["text"])
    assert any(item["id"] == "wiki/concepts/graph-mcp.md" for item in search_payload["results"])
    related = standard.handle(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "memory_graph_related", "arguments": {"node": "wiki/concepts/graph-mcp.md", "depth": 1}},
        }
    )
    payload = json.loads(related["result"]["content"][0]["text"])
    assert any(item["node"]["id"] == ingest["source"] for item in payload["related"])

    full = MemoryMcpServer(personal_vault, tool_profile="full")
    full_tools = full.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/list", "params": {}})["result"]["tools"]
    assert {"memory_graph_check", "memory_graph_rebuild", "memory_graph_lint"}.issubset({tool["name"] for tool in full_tools})


def test_mcp_apply_patch_requires_full_profile_and_approval(tmp_path: Path, git_personal_vault: Path) -> None:
    """Apply approved patches through MCP only in the full profile."""
    ingest = ingest_test_source(tmp_path, git_personal_vault)
    target = "wiki/concepts/mcp-applied-memory.md"
    patch = create_patch(
        git_personal_vault,
        "Add MCP applied memory",
        sources=[ingest["source"]],
        diff_text=make_new_file_diff(target, valid_concept("concept_mcp_applied_memory", "MCP Applied Memory", [ingest["source"]])),
    )
    standard = MemoryMcpServer(git_personal_vault, tool_profile="standard")
    blocked = standard.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "memory_apply_patch", "arguments": {"patch_id": patch["patch_id"], "approval": f"APPLY {patch['patch_id']}"}},
        }
    )
    assert "error" in blocked

    full = MemoryMcpServer(git_personal_vault, tool_profile="full")
    tools = full.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})["result"]["tools"]
    assert "memory_apply_patch" in {tool["name"] for tool in tools}
    denied = full.handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "memory_apply_patch", "arguments": {"patch_id": patch["patch_id"], "approval": "yes"}},
        }
    )
    assert "error" in denied
    assert "requires approval" in denied["error"]["message"]

    applied = full.handle(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "memory_apply_patch",
                "arguments": {"patch_id": patch["patch_id"], "approval": f"APPLY {patch['patch_id']}", "no_branch": True},
            },
        }
    )
    payload = json.loads(applied["result"]["content"][0]["text"])

    assert payload["status"] == "ok", payload
    assert (git_personal_vault / target).exists()
    assert patch["patch_id"] in (git_personal_vault / "log.md").read_text(encoding="utf-8")


def test_mcp_http_transport_serves_json_rpc(personal_vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve JSON-RPC requests over the local HTTP MCP endpoint."""
    monkeypatch.delenv("MEMORY_STORE_MCP_TOKEN", raising=False)
    httpd = build_http_server(personal_vault, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = httpd.server_address[1]
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp",
            data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
        assert payload["result"]["serverInfo"]["name"] == "local-memory-store"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_mcp_http_transport_auth_origin_and_bind_guards(personal_vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Protect the HTTP MCP transport with local binding, origin checks, and optional bearer auth."""
    with pytest.raises(ValueError):
        build_http_server(personal_vault, host="0.0.0.0", port=0)

    monkeypatch.setenv("MEMORY_STORE_MCP_TOKEN", "test-token")
    httpd = build_http_server(personal_vault, port=0, auth_token_env="MEMORY_STORE_MCP_TOKEN")
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = httpd.server_address[1]
        url = f"http://127.0.0.1:{port}/mcp"
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode("utf-8")
        request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        with pytest.raises(urllib.error.HTTPError) as unauthorized:
            urllib.request.urlopen(request, timeout=5)
        assert unauthorized.value.code == 401

        bad_origin = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "Authorization": "Bearer test-token", "Origin": "https://example.com"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as forbidden:
            urllib.request.urlopen(bad_origin, timeout=5)
        assert forbidden.value.code == 403

        authorized = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "Authorization": "Bearer test-token", "Origin": "http://127.0.0.1:1234"},
            method="POST",
        )
        with urllib.request.urlopen(authorized, timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
        assert payload["result"]["tools"]
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_graph_lint_reports_duplicate_entities_and_relationships(tmp_path: Path, personal_vault: Path) -> None:
    """Report likely duplicate entities and relationship hygiene issues."""
    source = tmp_path / "lint-source.md"
    source.write_text("# Lint Source\n\nGraph linting should report review candidates.\n", encoding="utf-8")
    ingest = ingest_source(personal_vault, source, "manual_note", title="Lint Source")
    alpha = valid_concept("concept_alpha_memory", "Alpha Memory", [ingest["source"]]).replace(
        "sensitivity: private\n",
        "sensitivity: private\naliases:\n  - Shared Memory\nrelated_pages:\n  - wiki/concepts/beta-memory.md\n",
    )
    beta = valid_concept("concept_beta_memory", "Beta Memory", [ingest["source"]]).replace(
        "sensitivity: private\n",
        "sensitivity: private\naliases:\n  - Shared Memory\n",
    )
    (personal_vault / "wiki" / "concepts" / "alpha-memory.md").write_text(alpha, encoding="utf-8")
    (personal_vault / "wiki" / "concepts" / "beta-memory.md").write_text(beta, encoding="utf-8")
    old_decision = valid_decision("decision_old_lint", "Old Lint Decision", ingest["source"])
    new_decision = valid_decision("decision_new_lint", "New Lint Decision", ingest["source"]).replace(
        "supersedes: []",
        "supersedes:\n  - decision_old_lint",
    )
    (personal_vault / "wiki" / "decisions" / "old-lint-decision.md").write_text(old_decision, encoding="utf-8")
    (personal_vault / "wiki" / "decisions" / "new-lint-decision.md").write_text(new_decision, encoding="utf-8")
    enable_graph(personal_vault)
    rebuild_index(personal_vault)
    rebuild_graph(personal_vault)

    report = lint_memory(personal_vault)

    duplicate_codes = {item["code"] for item in report["duplicate_entities"]}
    relationship_codes = {item["code"] for item in report["relationship_warnings"]}
    assert "duplicate_alias" in duplicate_codes
    assert {"missing_superseded_by", "one_way_related_page"}.issubset(relationship_codes)
    assert Path(report["path"]).exists()


def test_graph_lint_is_quiet_for_fresh_vault(personal_vault: Path) -> None:
    """Avoid warning on template README links that are intentionally not indexed."""
    enable_graph(personal_vault)

    report = lint_memory(personal_vault)

    assert report["status"] == "pass"
    assert report["relationship_warnings"] == []


def test_obsidian_view_pack_manifest_and_force(personal_vault: Path) -> None:
    """Generate Obsidian views without touching .obsidian and protect user edits."""
    result = init_obsidian(personal_vault)

    assert result["status"] == "ok"
    assert (personal_vault / "views" / "Memory Home.md").exists()
    assert (personal_vault / "views" / "All Memory.base").exists()
    assert (personal_vault / "views" / "Patch History.base").exists()
    assert (personal_vault / "canvases" / "Memory Overview.canvas").exists()
    assert (personal_vault / ".memory" / "obsidian" / "generated-manifest.json").exists()
    assert not (personal_vault / ".obsidian").exists()
    assert str(personal_vault) not in (personal_vault / "canvases" / "Memory Overview.canvas").read_text(encoding="utf-8")
    json.loads((personal_vault / "canvases" / "Memory Overview.canvas").read_text(encoding="utf-8"))

    base_text = (personal_vault / "views" / "All Memory.base").read_text(encoding="utf-8")
    assert "views:" in base_text
    patch_queue = (personal_vault / "views" / "Patch Queue.base").read_text(encoding="utf-8")
    assert 'lifecycle_status == "pending"' in patch_queue
    assert '&& lifecycle_status == "pending"' in patch_queue
    patch_history = (personal_vault / "views" / "Patch History.base").read_text(encoding="utf-8")
    assert "&&" in patch_history
    assert "||" in patch_history
    for base_path in (personal_vault / "views").glob("*.base"):
        filters = parse_yaml(base_path.read_text(encoding="utf-8"))["views"][0]["filters"]
        assert set(filters) == {"and"}
        assert isinstance(filters["and"], list)

    graph_canvas = personal_vault / "canvases" / "Graph Overview.canvas"
    graph_canvas_before = graph_canvas.read_text(encoding="utf-8")
    (personal_vault / "views" / "All Memory.base").write_text(base_text + "\n# user edit\n", encoding="utf-8")
    blocked = rebuild_obsidian_views(personal_vault)
    assert blocked["status"] == "fail"
    assert graph_canvas.read_text(encoding="utf-8") == graph_canvas_before
    forced = rebuild_obsidian_views(personal_vault, force=True)
    assert forced["status"] == "ok"

    doctor = obsidian_doctor(personal_vault)
    assert doctor["status"] in {"pass", "warn"}


def test_obsidian_open_uri_is_encoded(personal_vault: Path) -> None:
    """Build an Obsidian URI without launching the app."""
    result = obsidian_open_uri(personal_vault)

    assert result["status"] == "ok"
    assert result["uri"].startswith("obsidian://open?")
    assert "path=" in result["uri"]


def ingest_test_source(tmp_path: Path, vault: Path) -> dict:
    """Ingest and commit a source fixture.

    Args:
        tmp_path: Temporary test directory.
        vault: Vault path.

    Returns:
        Ingestion result dictionary.
    """
    source = tmp_path / "source.md"
    source.write_text("# Source\n\nDecision source.\n", encoding="utf-8")
    ingest = ingest_source(vault, source, "manual_note", title="Decision Source")
    run_git(vault, ["add", "-A"])
    run_git(
        vault,
        [
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-m",
            "memory(personal): add source",
        ],
    )
    return ingest


def valid_concept(concept_id: str, title: str, sources: list[str]) -> str:
    """Build a valid concept page for tests.

    Args:
        concept_id: Frontmatter id.
        title: Page title.
        sources: Source paths.

    Returns:
        Markdown page text.
    """
    source_field = "sources:\n" + "\n".join(f"  - {source}" for source in sources) if sources else "sources: []"
    return f"""---
id: {concept_id}
type: concept
scope: personal
status: active
title: {title}
created: 2026-06-25
updated: 2026-06-25
last_verified: 2026-06-25
confidence: medium
sensitivity: private
{source_field}
---

# {title}

## Summary

Patch should be blocked when unrelated files are dirty.
"""


def valid_decision(decision_id: str, title: str, source: str, scope: str = "personal", sensitivity: str = "private", owners: bool = True) -> str:
    """Build a valid decision page for tests.

    Args:
        decision_id: Frontmatter id.
        title: Page title.
        source: Source path.
        scope: Vault scope.
        sensitivity: Sensitivity label.
        owners: Whether to include an owner.

    Returns:
        Markdown page text.
    """
    owners_field = "owners:\n  - user" if owners else "owners: []"
    sources_field = f"sources:\n  - {source}" if source else "sources: []"
    return f"""---
id: {decision_id}
type: decision
scope: {scope}
status: active
title: {title}
created: 2026-06-25
updated: 2026-06-25
last_verified: 2026-06-25
confidence: high
sensitivity: {sensitivity}
{owners_field}
{sources_field}
supersedes: []
superseded_by: []
---

# {title}

## Decision

Use patch workflow.

## Rationale

It keeps durable writes reviewable.

## Consequences

Patches can be diffed.

## Sources

{source}

## Open questions
"""


def make_new_file_diff(path: str, content: str) -> str:
    """Build a unified diff that creates one file.

    Args:
        path: Vault-relative file path.
        content: File content.

    Returns:
        Unified diff text.
    """
    lines = content.splitlines()
    plus_lines = "\n".join(f"+{line}" for line in lines)
    return f"""diff --git a/{path} b/{path}
new file mode 100644
index 0000000..1111111
--- /dev/null
+++ b/{path}
@@ -0,0 +1,{len(lines)} @@
{plus_lines}
"""


def make_apply_patch_add_file(path: str, content: str) -> str:
    """Build a Codex apply_patch-style add-file patch.

    Args:
        path: Vault-relative file path.
        content: File content.

    Returns:
        apply_patch-style patch text.
    """

    plus_lines = "\n".join(f"+{line}" for line in content.splitlines())
    return f"""*** Begin Patch
*** Add File: {path}
{plus_lines}
*** End Patch
"""
