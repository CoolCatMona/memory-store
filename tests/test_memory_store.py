from __future__ import annotations

import json
from pathlib import Path

import pytest

from memory_store.config import load_config
from memory_store.doctor import run_doctor
from memory_store.gitops import run_git, working_tree_clean
from memory_store.indexer import check_index, rebuild_index
from memory_store.ingestion import ingest_source
from memory_store.mcp_server import MemoryMcpServer
from memory_store.patches import apply_patch, create_patch, validate_patch
from memory_store.retrieval import read_page, search
from memory_store.scaffold import scaffold_vault
from memory_store.security import is_cross_vault_reference, is_generated_path
from memory_store.setup import setup_agent, wizard_dry_run
from memory_store.validate import validate_vault


@pytest.fixture
def personal_vault(tmp_path: Path) -> Path:
    return scaffold_vault(tmp_path / "vault", "personal", "Personal Memory", init_git=False)


@pytest.fixture
def git_personal_vault(tmp_path: Path) -> Path:
    return scaffold_vault(
        tmp_path / "vault",
        "personal",
        "Personal Memory",
        init_git=True,
        install_git_hooks=False,
        initial_commit=True,
    )


def test_scaffold_personal_and_work_vaults(tmp_path: Path) -> None:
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


def test_scaffold_allows_custom_scope(tmp_path: Path) -> None:
    vault = scaffold_vault(tmp_path / "family-history", "general", "Family History", scope="family history", init_git=False)
    config = load_config(vault)

    assert config["vault"]["profile"] == "general"
    assert config["vault"]["scope"] == "family-history"
    assert validate_vault(vault)["status"] == "pass"
    assert "scope: family-history" in (vault / "templates" / "concept.md").read_text(encoding="utf-8")


def test_validation_catches_missing_sources_and_secrets(tmp_path: Path) -> None:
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


def test_denied_read_is_blocked(personal_vault: Path) -> None:
    blocked = personal_vault / "credentials"
    blocked.mkdir()
    (blocked / "note.md").write_text("secret note\n", encoding="utf-8")

    with pytest.raises(PermissionError):
        read_page(personal_vault, "credentials/note.md")
    with pytest.raises(PermissionError):
        read_page(personal_vault, "../other-vault/note.md")


def test_search_filters_policy_changes_after_index(personal_vault: Path) -> None:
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
    assert is_cross_vault_reference("../work-memory/wiki/page.md")
    assert is_cross_vault_reference("/tmp/work-memory/wiki/page.md")
    assert is_cross_vault_reference("C:/memory/work-memory/wiki/page.md")
    assert is_generated_path(".generated/indexes/catalog.sqlite")


def test_changed_only_scans_staged_non_markdown_secrets(git_personal_vault: Path) -> None:
    secret = git_personal_vault / "notes.txt"
    secret.write_text("token = supersecretvalue\n", encoding="utf-8")
    run_git(git_personal_vault, ["add", "notes.txt"])

    report = validate_vault(git_personal_vault, changed_only=True)
    codes = {item["code"] for item in report["errors"]}
    assert "secret_pattern" in codes


def test_patch_workflow_applies_git_commit_and_log(tmp_path: Path, git_personal_vault: Path) -> None:
    ingest = ingest_test_source(tmp_path, git_personal_vault)
    target = "wiki/decisions/test-decision.md"
    diff = make_new_file_diff(target, valid_decision("decision_2026_06_25_test_decision", "Test Decision", ingest["source"]))
    created = create_patch(git_personal_vault, "Add test decision", sources=[ingest["source"]], diff_text=diff)

    validation = validate_patch(git_personal_vault, created["patch_id"])
    assert validation["status"] == "pass", validation
    applied = apply_patch(git_personal_vault, created["patch_id"], create_branch=False)
    assert applied["status"] == "ok", applied
    assert (git_personal_vault / target).exists()
    assert created["patch_id"] in (git_personal_vault / "log.md").read_text(encoding="utf-8")
    assert working_tree_clean(git_personal_vault)


def test_patch_validation_rejects_generated_and_invalid_result(tmp_path: Path) -> None:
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


def test_apply_patch_blocks_unrelated_dirty_tree(tmp_path: Path, git_personal_vault: Path) -> None:
    ingest = ingest_test_source(tmp_path, git_personal_vault)
    patch = create_patch(
        git_personal_vault,
        "Add dirty tree test",
        sources=[ingest["source"]],
        diff_text=make_new_file_diff("wiki/concepts/dirty-tree-test.md", valid_concept("concept_dirty_tree_test", "Dirty Tree Test", [ingest["source"]])),
    )
    unrelated = git_personal_vault / "wiki" / "concepts" / "unrelated.md"
    unrelated.write_text("unrelated\n", encoding="utf-8")

    result = apply_patch(git_personal_vault, patch["patch_id"], create_branch=False)
    codes = {item["code"] for item in result["errors"]}
    assert result["status"] == "fail"
    assert "dirty_working_tree" in codes
    assert not (git_personal_vault / "wiki" / "concepts" / "dirty-tree-test.md").exists()


def test_doctor_and_setup_agent_cli(tmp_path: Path, git_personal_vault: Path) -> None:
    doctor = run_doctor(git_personal_vault, offline=True)
    assert doctor["status"] in {"pass", "warn"}
    assert any(check["code"] == "sqlite_fts5" for check in doctor["checks"])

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


def test_setup_agent_merges_existing_json_config(git_personal_vault: Path) -> None:
    existing = git_personal_vault / ".claude" / "settings.json"
    existing.parent.mkdir()
    existing.write_text(json.dumps({"theme": "dark", "permissions": {"allow": ["Bash(existing*)"]}}), encoding="utf-8")

    setup_agent(git_personal_vault, "claude", mode="cli")
    merged = json.loads(existing.read_text(encoding="utf-8"))

    assert merged["theme"] == "dark"
    assert "Bash(existing*)" in merged["permissions"]["allow"]
    assert "Bash(mem search*)" in merged["permissions"]["allow"]


def test_setup_agent_rejects_unimplemented_user_scope(git_personal_vault: Path) -> None:
    with pytest.raises(ValueError, match="user-scoped agent setup"):
        setup_agent(git_personal_vault, "codex", mode="mcp", scope="user")


def test_setup_wizard_dry_run(personal_vault: Path) -> None:
    result = wizard_dry_run(personal_vault)
    assert result["status"] == "ok"
    assert result["steps"]
    assert not (personal_vault / ".codex").exists()


def test_mcp_minimal_profile_search_read_and_denied_path(tmp_path: Path, personal_vault: Path) -> None:
    source = tmp_path / "meeting.md"
    source.write_text("# Planning Notes\n\nThe memory MCP server should search local memory.\n", encoding="utf-8")
    ingest = ingest_source(personal_vault, source, "meeting", title="MCP Planning", create_candidate=False)
    rebuild_index(personal_vault)
    server = MemoryMcpServer(personal_vault, tool_profile="minimal")

    init = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "local-memory-store"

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


def ingest_test_source(tmp_path: Path, vault: Path) -> dict:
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
