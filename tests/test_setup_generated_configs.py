"""Regression tests for generated agent integration files."""

from __future__ import annotations

import json
from pathlib import Path

from memory_store.setup import agent_files, agents_block, claude_block, merge_json, pi_readme, render_content


def test_codex_config_preserves_toml_and_sets_local_only(tmp_path: Path) -> None:
    """Keep unmanaged TOML while adding a local-only MCP server block."""
    generated = agent_files(
        tmp_path,
        {"vault": {"scope": "personal"}},
        "codex",
        "mcp",
        "project",
    )
    config = next(item for item in generated if item.path.name == "config.toml")
    existing = 'model = "existing"\n'

    rendered = render_content(existing, config)

    assert rendered.startswith(existing)
    assert "# BEGIN LOCAL_MEMORY_STORE" in rendered
    assert "<!-- BEGIN LOCAL_MEMORY_STORE" not in rendered
    assert 'command = "mem"' in rendered
    assert 'env = { MEMORY_LOCAL_ONLY = "1" }' in rendered
    assert render_content(rendered, config) == rendered


def test_opencode_config_preserves_json_and_emits_complete_command(tmp_path: Path) -> None:
    """Keep unrelated JSON while adding a complete local-only MCP command."""
    generated = agent_files(
        tmp_path,
        {"vault": {"scope": "personal"}},
        "opencode",
        "mcp",
        "project",
    )
    config = next(item for item in generated if item.path.name == "opencode.jsonc")
    existing = json.dumps(
        {
            "theme": "dark",
            "mcp": {"existing-server": {"type": "local", "command": ["existing"]}},
        }
    )

    rendered = render_content(existing, config)
    merged = json.loads(rendered)
    server = merged["mcp"]["local-memory"]

    assert merged["theme"] == "dark"
    assert merged["mcp"]["existing-server"]["command"] == ["existing"]
    assert server["command"][:2] == ["mem", "mcp"]
    assert server["environment"] == {"MEMORY_LOCAL_ONLY": "1"}
    assert render_content(rendered, config) == rendered


def test_json_merge_preserves_exact_text_when_configuration_is_current() -> None:
    """Avoid reserializing unrelated global settings during setup refresh."""

    existing = '{"label":"Fable 5 - most capable","mcpServers":{"memory":{"command":"mem"}}}'
    generated = {"mcpServers": {"memory": {"command": "mem"}}}

    assert merge_json(existing, generated) == existing


def test_claude_instructions_use_note_proposals_for_single_page_writes(tmp_path: Path) -> None:
    """Direct one-page Claude writes through the structured note proposal paths."""
    instructions = claude_block("mcp", tmp_path)

    assert "`memory_propose_note`" in instructions
    assert "`mem propose-note" in instructions
    assert "one durable memory page" in instructions
    assert "`mem propose --vault" not in instructions
    assert f'mem search "<query>" --vault "{tmp_path.as_posix()}" --explain --json' in instructions
    assert f'mem search "<query>" --vault "{tmp_path.as_posix()}" --knowledge-only' in instructions


def test_pi_instructions_use_note_proposals_for_single_page_writes(tmp_path: Path) -> None:
    """Direct one-page Pi writes through the structured note proposal paths."""
    instructions = pi_readme("mcp-adapter", tmp_path)

    assert "`memory_propose_note`" in instructions
    assert "`mem propose-note" in instructions
    assert "one durable memory page" in instructions
    assert "`mem propose --vault" not in instructions
    assert 'mem search "<query>" --vault' in instructions


def test_generated_agent_instructions_explain_relationship_lifecycle(tmp_path: Path) -> None:
    """Tell agents how to inspect and revise graph facts without direct writes."""

    instructions = agents_block("codex", "mcp", tmp_path)

    assert "stable `relationship_id`" in instructions
    assert "Model-assisted relationship extraction returns candidates only" in instructions
    assert "Do not edit Kuzu" in instructions
    assert "`mem graph relationships" in instructions
    assert f'mem search "<query>" --vault "{tmp_path.as_posix()}" --explain --json' in instructions
    assert f'mem search "<query>" --vault "{tmp_path.as_posix()}" --knowledge-only' in instructions
