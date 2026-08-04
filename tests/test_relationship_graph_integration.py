"""Integration tests for safe relationship audits and focused graph views."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import memory_store.cli as cli
import memory_store.mcp_server as mcp_server
from memory_store.graph import enable_graph, rebuild_graph
from memory_store.graph_views import create_graph_canvas
from memory_store.indexer import rebuild_index
from memory_store.ingestion import ingest_source
from memory_store.mcp_server import MemoryMcpServer, tool_schema
from memory_store.patches import apply_patch as apply_memory_patch
from memory_store.scaffold import scaffold_vault
from memory_store.schema_upgrades import (
    insert_json_object_property,
    propose_relationship_review_schema_upgrade,
    relationship_review_schema_status,
)


SCHEMA_PATH = ".memory/schema/frontmatter.schema.json"


def make_vault(tmp_path: Path, name: str = "vault") -> Path:
    """Create one isolated test vault."""

    return scaffold_vault(tmp_path / name, "general", "Relationship Test", init_git=False)


def make_legacy_schema(vault: Path, *, custom_property: bool = False) -> bytes:
    """Remove relationship review support from one temporary vault schema."""

    path = vault / SCHEMA_PATH
    schema = json.loads(path.read_text(encoding="utf-8"))
    schema["properties"].pop("relationship_review")
    if custom_property:
        schema["properties"]["custom_extension"] = {"type": "string"}
    path.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path.read_bytes()


def write_concept(
    vault: Path,
    name: str,
    *,
    page_id: str,
    relationships: list[dict[str, str]] | None = None,
    include_review: bool = False,
    sources: list[str] | None = None,
) -> Path:
    """Write one valid concept page in a temporary vault."""

    path = vault / "wiki" / "concepts" / f"{name}.md"
    relationship_lines = "relationships: []\n"
    if relationships:
        rendered = ["relationships:"]
        for relationship in relationships:
            rendered.extend(
                [
                    f"  - predicate: {relationship['predicate']}",
                    f"    target: {relationship['target']}",
                ]
            )
        relationship_lines = "\n".join(rendered) + "\n"
    review_lines = ""
    if include_review:
        review_lines = "relationship_review:\n  status: pending\n  reviewed_at: null\n"
    path.write_text(
        "---\n"
        f"id: {page_id}\n"
        "type: concept\n"
        "scope: general\n"
        "status: active\n"
        f"title: {name.title()}\n"
        "created: 2026-08-04\n"
        "updated: 2026-08-04\n"
        "last_verified: 2026-08-04\n"
        "confidence: high\n"
        "sensitivity: private\n"
        "aliases: []\n"
        f"sources: {json.dumps(sources or [])}\n"
        f"{relationship_lines}"
        f"{review_lines}"
        "review_after: null\n"
        "---\n\n"
        f"# {name.title()}\n\n"
        "Test content.\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


def test_schema_upgrade_is_additive_reviewable_and_overlap_safe(tmp_path: Path) -> None:
    """Keep the local schema unchanged until its validated proposal is applied."""

    vault = make_vault(tmp_path)
    schema_path = vault / SCHEMA_PATH
    before = make_legacy_schema(vault, custom_property=True)

    proposal = propose_relationship_review_schema_upgrade(vault)

    assert proposal["status"] == "pass"
    assert proposal["action"] == "proposed"
    assert proposal["files_changed"] == [SCHEMA_PATH]
    assert schema_path.read_bytes() == before
    diff_lines = (vault / proposal["path"] / "changes.diff").read_text(encoding="utf-8").splitlines()
    removed_lines = [line for line in diff_lines if line.startswith("-") and not line.startswith("---")]
    assert len(removed_lines) <= 1
    with pytest.raises(ValueError, match="Pending proposals already target"):
        propose_relationship_review_schema_upgrade(vault)

    applied = apply_memory_patch(
        vault,
        proposal["patch_id"],
        create_branch=False,
        check_dirty=False,
    )
    upgraded = json.loads(schema_path.read_text(encoding="utf-8"))

    assert applied["status"] == "ok"
    assert "relationship_review" in upgraded["properties"]
    assert upgraded["properties"]["custom_extension"] == {"type": "string"}


def test_schema_upgrade_is_unchanged_when_schema_support_exists(tmp_path: Path) -> None:
    """Do not create a proposal for a schema that already supports reviews."""

    vault = make_vault(tmp_path)
    proposals = vault / "inbox" / "proposed-patches"
    before = sorted(path.name for path in proposals.iterdir())

    result = propose_relationship_review_schema_upgrade(vault)

    assert result["status"] == "ok"
    assert result["action"] == "unchanged"
    assert result["schema"]["supported"] is True
    assert sorted(path.name for path in proposals.iterdir()) == before


def test_schema_upgrade_stops_for_a_custom_relationship_review_definition(tmp_path: Path) -> None:
    """Never replace an existing custom schema property automatically."""

    vault = make_vault(tmp_path)
    schema_path = vault / SCHEMA_PATH
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema["properties"]["relationship_review"] = {"type": "string"}
    schema_path.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8", newline="\n")

    state = relationship_review_schema_status(vault)

    assert state["status"] == "custom_definition"
    assert state["supported"] is False
    with pytest.raises(ValueError, match="different relationship-review schema"):
        propose_relationship_review_schema_upgrade(vault)


def test_schema_property_insertion_preserves_nested_definitions_and_formatting() -> None:
    """Add only to the root properties object when nested properties appear first."""

    original = (
        '{\n  "$defs": {"nested": {"properties": {"old": {"type": "string"}}}},\n'
        '  "properties": {\n    "id": {"type": "string"}\n  }\n}\n'
    )

    updated = insert_json_object_property(
        original,
        object_property="properties",
        property_name="relationship_review",
        property_value={"type": "object"},
    )
    parsed = json.loads(updated)

    assert parsed["$defs"]["nested"]["properties"] == {"old": {"type": "string"}}
    assert parsed["properties"]["relationship_review"] == {"type": "object"}
    assert '"id": {"type": "string"},' in updated


def test_cli_prompt_requires_and_then_uses_schema_upgrade(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Block review prompts until the user applies the schema-only proposal."""

    vault = make_vault(tmp_path)
    make_legacy_schema(vault)
    page = write_concept(vault, "subject", page_id="concept_subject")

    blocked_code = cli.main(
        ["graph", "relationship-audit", "--vault", str(vault), "--prompt", "--json"]
    )
    blocked = json.loads(capsys.readouterr().out)

    assert blocked_code == 1
    assert blocked["status"] == "fail"
    assert blocked["errors"][0]["code"] == "relationship_review_schema_required"

    proposal_code = cli.main(
        [
            "graph",
            "relationship-audit",
            "--vault",
            str(vault),
            "--propose-schema-upgrade",
            "--json",
        ]
    )
    proposal = json.loads(capsys.readouterr().out)
    assert proposal_code == 0
    assert proposal["action"] == "proposed"

    applied = apply_memory_patch(
        vault,
        proposal["patch_id"],
        create_branch=False,
        check_dirty=False,
    )
    assert applied["status"] == "ok"

    prompt_code = cli.main(
        ["graph", "relationship-audit", "--vault", str(vault), "--prompt", "--json"]
    )
    prompt = json.loads(capsys.readouterr().out)

    assert prompt_code == 0
    assert prompt["status"] == "ok"
    assert prompt["schema"]["supported"] is True
    assert page.relative_to(vault).as_posix() in prompt["agent_prompt"]
    assert "Do not run an apply command." in prompt["agent_prompt"]


def test_cli_relationship_review_flags_reach_structured_note_proposal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Forward all relationship review flags as one structured value."""

    vault = make_vault(tmp_path)
    captured: dict[str, Any] = {}

    def fake_create(vault_path: str | Path, **kwargs: Any) -> dict[str, str]:
        captured["vault"] = Path(vault_path).resolve()
        captured.update(kwargs)
        return {"status": "pass", "patch_id": "patch_test"}

    monkeypatch.setattr(cli, "create_note_patch", fake_create)
    args = cli.build_parser().parse_args(
        [
            "propose-note",
            "--vault",
            str(vault),
            "--title",
            "Reviewed subject",
            "--type",
            "concept",
            "--content",
            "Reviewed content.",
            "--relationship-review-status",
            "no_supported_relationship",
            "--relationship-reviewed-at",
            "2026-08-04",
            "--relationship-review-reason",
            "No supported relationship was found.",
            "--expected-content-sha256",
            "a" * 64,
            "--reject-pending-overlap",
        ]
    )

    result = args.func(args)

    assert result["status"] == "pass"
    assert captured["vault"] == vault.resolve()
    assert captured["relationship_review"] == {
        "status": "no_supported_relationship",
        "reviewed_at": "2026-08-04",
        "reason": "No supported relationship was found.",
    }
    assert captured["expected_content_sha256"] == "a" * 64
    assert captured["reject_pending_overlap"] is True


def test_cli_knowledge_only_search_keeps_source_excerpts(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Hide raw top-level results without removing cited evidence excerpts."""

    vault = make_vault(tmp_path)
    import_path = tmp_path / "evidence.md"
    import_path.write_text(
        "# Evidence\n\nKnowledge-only recall keeps this cited evidence excerpt.\n",
        encoding="utf-8",
    )
    ingested = ingest_source(vault, import_path, "manual_note", title="Evidence")
    page = write_concept(
        vault,
        "subject",
        page_id="concept_subject",
        sources=[ingested["source"]],
    )
    page.write_text(
        page.read_text(encoding="utf-8") + "\nKnowledge-only recall keeps this cited evidence excerpt.\n",
        encoding="utf-8",
    )
    rebuild_index(vault)

    exit_code = cli.main(
        [
            "search",
            "knowledge only recall cited evidence excerpt",
            "--vault",
            str(vault),
            "--knowledge-only",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["results"]
    assert all(item["path"].startswith("wiki/") for item in payload["results"])
    subject = next(item for item in payload["results"] if item["path"].endswith("subject.md"))
    assert subject["source_snippets"][0]["path"] == ingested["source"]


def test_graph_canvas_uses_safe_defaults_and_preserves_edge_direction(tmp_path: Path) -> None:
    """Write a focused Canvas below canvases without losing edge meaning."""

    vault = make_vault(tmp_path)
    write_concept(vault, "target", page_id="concept_target", include_review=True)
    write_concept(
        vault,
        "subject",
        page_id="concept_subject",
        relationships=[{"predicate": "DEPENDS_ON", "target": "concept_target"}],
        include_review=True,
    )
    enable_graph(vault)
    assert rebuild_graph(vault)["status"] == "ok"

    result = create_graph_canvas(vault, "wiki/concepts/subject.md")
    target = vault / result["path"]
    payload = json.loads(target.read_text(encoding="utf-8"))
    node_ids = {item["file"]: item["id"] for item in payload["nodes"] if item["type"] == "file"}

    assert result["status"] == "ok"
    assert result["layer"] == "memory"
    assert result["projection"] == "knowledge"
    assert result["active_only"] is True
    assert target.is_relative_to(vault / "canvases")
    assert {
        "fromNode": node_ids["wiki/concepts/subject.md"],
        "toNode": node_ids["wiki/concepts/target.md"],
        "label": "DEPENDS_ON",
    }.items() <= payload["edges"][0].items()

    target.write_text("{}\n", encoding="utf-8", newline="\n")
    refused = create_graph_canvas(vault, "wiki/concepts/subject.md")
    assert refused["status"] == "fail"
    assert refused["errors"][0]["code"] == "modified_graph_canvas"
    assert target.read_text(encoding="utf-8") == "{}\n"

    with pytest.raises(ValueError, match="below canvases"):
        create_graph_canvas(
            vault,
            "wiki/concepts/subject.md",
            output_path="views/subject.canvas",
        )


def test_mcp_contract_exposes_graph_controls_audit_and_review_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expose and forward the new MCP graph and relationship controls."""

    vault = make_vault(tmp_path)
    write_concept(vault, "subject", page_id="concept_subject", include_review=True)
    enable_graph(vault)
    captured: dict[str, Any] = {}

    def fake_graph_call(name: str):
        def call(vault_path: str | Path, *args: Any, **kwargs: Any) -> dict[str, Any]:
            captured[name] = {
                "vault": Path(vault_path).resolve(),
                "args": args,
                "kwargs": kwargs,
            }
            return {"status": "ok", "nodes": [], "edges": []}

        return call

    def fake_create(vault_path: str | Path, **kwargs: Any) -> dict[str, str]:
        captured["propose_note"] = {
            "vault": Path(vault_path).resolve(),
            "kwargs": kwargs,
        }
        return {"status": "pass", "patch_id": "patch_mcp"}

    monkeypatch.setattr(mcp_server, "search_graph_nodes", fake_graph_call("search"))
    monkeypatch.setattr(mcp_server, "related_nodes", fake_graph_call("related"))
    monkeypatch.setattr(mcp_server, "graph_subgraph", fake_graph_call("subgraph"))
    monkeypatch.setattr(mcp_server, "shortest_path", fake_graph_call("path"))
    monkeypatch.setattr(mcp_server, "create_note_patch", fake_create)

    server = MemoryMcpServer(vault, tool_profile="standard")
    schemas = {name: tool_schema(name) for name in server.enabled_tools()}

    assert "memory_graph_subgraph" in schemas
    assert "memory_graph_relationship_audit" in schemas
    assert schemas["memory_search"]["inputSchema"]["properties"]["knowledge_only"]["default"] is False
    for name in (
        "memory_graph_search",
        "memory_graph_related",
        "memory_graph_subgraph",
        "memory_graph_path",
    ):
        properties = schemas[name]["inputSchema"]["properties"]
        assert {"layer", "projection", "active_only"} <= properties.keys()
        assert properties["projection"]["enum"] == ["all", "audit", "code", "knowledge", "provenance"]
    review_schema = schemas["memory_propose_note"]["inputSchema"]["properties"]["relationship_review"]
    assert review_schema["required"] == ["status", "reviewed_at"]
    assert "no_supported_relationship" in review_schema["properties"]["status"]["enum"]
    note_properties = schemas["memory_propose_note"]["inputSchema"]["properties"]
    assert note_properties["expected_content_sha256"]["minLength"] == 64
    assert note_properties["reject_pending_overlap"]["default"] is False

    controls = {"layer": "memory", "projection": "knowledge", "active_only": True}
    server.call_tool(
        "memory_graph_search",
        {"query": "subject", **controls},
    )
    server.call_tool(
        "memory_graph_related",
        {"node": "wiki/concepts/subject.md", **controls},
    )
    server.call_tool(
        "memory_graph_subgraph",
        {"node": "wiki/concepts/subject.md", **controls},
    )
    server.call_tool(
        "memory_graph_path",
        {
            "source": "wiki/concepts/subject.md",
            "target": "wiki/concepts/subject.md",
            **controls,
        },
    )
    for name in ("search", "related", "subgraph", "path"):
        assert captured[name]["vault"] == vault.resolve()
        assert captured[name]["kwargs"]["layer"] == "memory"
        assert captured[name]["kwargs"]["projection"] == "knowledge"
        assert captured[name]["kwargs"]["active_only"] is True

    audit = server.call_tool(
        "memory_graph_relationship_audit",
        {"page_path": "wiki/concepts/subject.md", "include_prompt": True},
    )["structuredContent"]
    assert audit["status"] == "ok"
    assert "agent_prompt" in audit
    assert "memory_graph_relationship_audit" in audit["agent_prompt"]

    review = {
        "status": "no_supported_relationship",
        "reviewed_at": "2026-08-04",
        "reason": "No supported relationship was found.",
    }
    proposed = server.call_tool(
        "memory_propose_note",
        {
            "title": "Reviewed page",
            "memory_type": "concept",
            "content": "Reviewed content.",
            "relationship_review": review,
            "expected_content_sha256": "b" * 64,
            "reject_pending_overlap": True,
        },
    )["structuredContent"]
    assert proposed["status"] == "pass"
    assert captured["propose_note"]["kwargs"]["relationship_review"] == review
    assert captured["propose_note"]["kwargs"]["expected_content_sha256"] == "b" * 64
    assert captured["propose_note"]["kwargs"]["reject_pending_overlap"] is True
