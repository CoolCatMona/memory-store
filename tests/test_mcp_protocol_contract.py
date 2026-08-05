"""Focused protocol contract tests for the Memory Store MCP server."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

import memory_store.mcp_server as mcp_server
from memory_store.graph import enable_graph
from memory_store.mcp_server import (
    LATEST_PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    MemoryMcpServer,
    build_http_server,
)
from memory_store.scaffold import scaffold_vault


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """Create a small vault for MCP contract tests."""

    return scaffold_vault(tmp_path / "vault", "personal", "Protocol Test Vault", init_git=False)


@pytest.fixture
def http_endpoint(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, int]]:
    """Run a local stateless HTTP MCP endpoint for one test."""

    monkeypatch.delenv("MEMORY_STORE_MCP_TOKEN", raising=False)
    httpd = build_http_server(vault, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield "127.0.0.1", int(httpd.server_address[1])
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def rpc(server: MemoryMcpServer, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
    """Send one in-process JSON-RPC request."""

    response = server.handle({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    assert response is not None
    return response


def http_request(
    endpoint: tuple[str, int],
    method: str,
    payload: object | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Send one request to the local HTTP MCP endpoint."""

    connection = http.client.HTTPConnection(*endpoint, timeout=5)
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request_headers = dict(headers or {})
    if body is not None:
        request_headers.setdefault("Content-Type", "application/json")
    try:
        connection.request(method, "/mcp", body=body, headers=request_headers)
        response = connection.getresponse()
        return response.status, {key.lower(): value for key, value in response.getheaders()}, response.read()
    finally:
        connection.close()


def sse_messages(body: bytes) -> list[dict[str, object]]:
    """Decode JSON-RPC messages from a small SSE response body.

    Args:
        body: Raw HTTP response body.

    Returns:
        Decoded JSON-RPC message dictionaries.
    """

    messages: list[dict[str, object]] = []
    for block in body.decode("utf-8").split("\n\n"):
        data_lines = [line.removeprefix("data: ") for line in block.splitlines() if line.startswith("data: ")]
        if data_lines:
            messages.append(json.loads("\n".join(data_lines)))
    return messages


@pytest.mark.parametrize("protocol_version", SUPPORTED_PROTOCOL_VERSIONS)
def test_initialize_negotiates_supported_protocol_versions(vault: Path, protocol_version: str) -> None:
    """Echo every supported client protocol revision during initialization."""

    server = MemoryMcpServer(vault)
    response = rpc(server, "initialize", {"protocolVersion": protocol_version})

    assert response["result"]["protocolVersion"] == protocol_version


def test_initialize_falls_back_to_latest_but_keeps_legacy_empty_params(vault: Path) -> None:
    """Use the latest revision for mismatches without breaking old empty requests."""

    server = MemoryMcpServer(vault)

    unsupported = rpc(server, "initialize", {"protocolVersion": "2099-01-01"})
    legacy = rpc(server, "initialize")

    assert unsupported["result"]["protocolVersion"] == LATEST_PROTOCOL_VERSION
    assert legacy["result"]["protocolVersion"] == "2024-11-05"


def test_prompts_can_be_listed_and_rendered(vault: Path) -> None:
    """Expose prompt metadata and render each advertised prompt through prompts/get."""

    server = MemoryMcpServer(vault)
    listed = rpc(server, "prompts/list")["result"]["prompts"]

    assert listed
    for prompt in listed:
        rendered = rpc(server, "prompts/get", {"name": prompt["name"], "arguments": {}})
        assert rendered["result"]["description"] == prompt["description"]
        assert rendered["result"]["messages"][0]["role"] == "user"
        assert rendered["result"]["messages"][0]["content"]["type"] == "text"
        assert rendered["result"]["messages"][0]["content"]["text"].startswith("# ")

    query = rpc(
        server,
        "prompts/get",
        {"name": "memory-query", "arguments": {"query": "Which decisions are still active?"}},
    )
    assert "Which decisions are still active?" in query["result"]["messages"][0]["content"]["text"]

    missing = rpc(server, "prompts/get", {"name": "not-a-prompt"})
    assert missing["error"]["code"] == -32602


def test_resource_reads_preserve_advertised_mime_types(vault: Path) -> None:
    """Return Markdown and JSON resources with matching MIME types."""

    server = MemoryMcpServer(vault)
    for resource in server.resources():
        content = server.read_resource(resource["uri"])["contents"][0]
        assert content["mimeType"] == resource["mimeType"]

    page = server.read_resource("memory://page/index.md")["contents"][0]
    assert page["mimeType"] == "application/json"
    assert json.loads(page["text"])["path"] == "index.md"


def test_tools_publish_strict_inputs_annotations_and_structured_results(vault: Path) -> None:
    """Describe tool behavior and return both modern and legacy result forms."""

    server = MemoryMcpServer(vault, tool_profile="full")
    tools = rpc(server, "tools/list")["result"]["tools"]

    for tool in tools:
        assert tool["inputSchema"]["additionalProperties"] is False
        assert tool["outputSchema"]["type"] == "object"
        assert tool["annotations"]["openWorldHint"] is False
        for property_schema in tool["inputSchema"]["properties"].values():
            assert property_schema["description"]

    by_name = {tool["name"]: tool for tool in tools}
    assert by_name["memory_search"]["annotations"]["readOnlyHint"] is True
    assert by_name["memory_search"]["inputSchema"]["properties"]["explain"]["type"] == "boolean"
    assert by_name["memory_search"]["inputSchema"]["properties"]["as_of"]["maxLength"] == 10
    assert (
        by_name["memory_search"]["inputSchema"]["properties"]["max_evidence_tokens"]["maximum"]
        == 100_000
    )
    assert by_name["memory_graph_propose_relationship"]["annotations"]["readOnlyHint"] is False
    assert by_name["memory_graph_propose_relationship"]["annotations"]["destructiveHint"] is False
    relationship_schema = by_name["memory_graph_propose_relationship"]["inputSchema"]["properties"]["relationship"]
    assert relationship_schema["additionalProperties"] is False
    assert relationship_schema["properties"]["statement"]["maxLength"] == 1_000
    assert relationship_schema["properties"]["confidence"]["enum"] == ["high", "low", "medium", "unknown"]
    assert by_name["memory_retrieval_evaluate"]["inputSchema"]["required"] == ["suite"]
    assert by_name["memory_propose_patch"]["annotations"]["destructiveHint"] is False
    assert by_name["memory_apply_patch"]["annotations"]["destructiveHint"] is True

    called = rpc(server, "tools/call", {"name": "memory_status", "arguments": {}})["result"]
    assert called["structuredContent"] == json.loads(called["content"][0]["text"])


def test_relationship_tools_follow_profiles_and_graph_availability(vault: Path) -> None:
    """Keep proposals available while exposing graph reads only when enabled."""

    minimal = MemoryMcpServer(vault, tool_profile="minimal")
    minimal_names = {tool["name"] for tool in rpc(minimal, "tools/list")["result"]["tools"]}
    assert "memory_graph_propose_relationship" in minimal_names
    assert "memory_graph_relationships" not in minimal_names

    standard = MemoryMcpServer(vault, tool_profile="standard")
    disabled_names = {tool["name"] for tool in rpc(standard, "tools/list")["result"]["tools"]}
    assert "memory_graph_propose_relationship" in disabled_names
    assert "memory_graph_relationships" not in disabled_names
    assert "memory_retrieval_evaluate" not in disabled_names

    enable_graph(vault)
    enabled_names = {tool["name"] for tool in rpc(standard, "tools/list")["result"]["tools"]}
    assert {"memory_graph_relationships", "memory_graph_relationship"}.issubset(enabled_names)

    full = MemoryMcpServer(vault, tool_profile="full")
    full_names = {tool["name"] for tool in rpc(full, "tools/list")["result"]["tools"]}
    assert "memory_retrieval_evaluate" in full_names


def test_extraction_tools_are_opt_in_and_keep_proposals_separate(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expose model extraction only when enabled and propose candidates separately."""

    config_path = vault / "memory.yaml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8")
        + "\nextraction:\n  enabled: true\n  provider: ollama\n  model: test-model\n",
        encoding="utf-8",
    )
    captured: dict[str, object] = {}
    candidate = {
        "predicate": "DEPENDS_ON",
        "target": "wiki/projects/target.md",
        "statement": "Subject depends on Target.",
        "evidence": "raw/imports/evidence.md",
    }

    def fake_extract(*args: object, **kwargs: object) -> dict[str, object]:
        """Capture one read-only extraction call.

        Args:
            *args: Positional extraction arguments.
            **kwargs: Named extraction arguments.

        Returns:
            Candidate extraction result.
        """

        captured["extraction"] = (args, kwargs)
        return {
            "status": "ok",
            "resolved": [candidate],
            "unresolved": [],
            "conflicts": [],
            "duplicates": [],
        }

    def fake_bulk(vault_path: str | Path, **kwargs: object) -> dict[str, object]:
        """Capture one bulk relationship proposal.

        Args:
            vault_path: Proposed vault path.
            **kwargs: Bulk proposal arguments.

        Returns:
            Minimal proposal result.
        """

        captured["proposal"] = (vault_path, kwargs)
        return {"status": "pass", "patch_id": "patch_bulk"}

    monkeypatch.setattr(mcp_server, "extract_relationship_candidates", fake_extract)
    monkeypatch.setattr(mcp_server, "create_relationships_patch", fake_bulk)
    server = MemoryMcpServer(vault, tool_profile="standard")
    tools = {tool["name"]: tool for tool in rpc(server, "tools/list")["result"]["tools"]}

    assert tools["memory_graph_extract_relationships"]["annotations"]["readOnlyHint"] is True
    assert tools["memory_graph_extract_relationships"]["annotations"]["openWorldHint"] is True
    assert tools["memory_graph_propose_relationships"]["annotations"]["readOnlyHint"] is False
    assert tools["memory_graph_propose_relationships"]["inputSchema"]["properties"]["relationships"]["maxItems"] == 100

    extracted = rpc(
        server,
        "tools/call",
        {
            "name": "memory_graph_extract_relationships",
            "arguments": {
                "source_path": "raw/imports/evidence.md",
                "subject_path": "wiki/concepts/subject.md",
                "max_facts": 4,
            },
        },
    )
    proposed = rpc(
        server,
        "tools/call",
        {
            "name": "memory_graph_propose_relationships",
            "arguments": {
                "source_path": "wiki/concepts/subject.md",
                "relationships": [candidate],
            },
        },
    )

    assert extracted["result"]["isError"] is False
    assert proposed["result"]["isError"] is False
    assert captured["extraction"][1]["max_facts"] == 4
    assert captured["proposal"][1]["relationships"] == [candidate]


def test_mcp_forwards_search_relationship_and_evaluation_arguments(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Route temporal search, relationship proposals, graph reads, and evaluation."""

    captured: dict[str, object] = {}

    def fake_search(vault_path: str | Path, query: str, **kwargs: object) -> dict[str, object]:
        """Capture MCP search arguments.

        Args:
            vault_path: Searched vault path.
            query: Search query.
            **kwargs: Search options.

        Returns:
            Minimal successful search payload.
        """

        captured["search"] = {"vault_path": vault_path, "query": query, **kwargs}
        return {"status": "ok", "results": []}

    def fake_proposal(vault_path: str | Path, **kwargs: object) -> dict[str, object]:
        """Capture MCP relationship proposal arguments.

        Args:
            vault_path: Proposal vault path.
            **kwargs: Proposal options.

        Returns:
            Minimal validated proposal payload.
        """

        captured["proposal"] = {"vault_path": vault_path, **kwargs}
        return {"status": "pass", "patch_id": "patch_relationship", "relationship_id": "rel_new"}

    def fake_relationships(vault_path: str | Path, **kwargs: object) -> dict[str, object]:
        """Capture MCP relationship inventory arguments.

        Args:
            vault_path: Graph vault path.
            **kwargs: Inventory filters.

        Returns:
            Minimal relationship inventory.
        """

        captured["relationships"] = {"vault_path": vault_path, **kwargs}
        return {"status": "ok", "relationships": [], "summary": {}}

    def fake_relationship(vault_path: str | Path, relationship_id: str, **kwargs: object) -> dict[str, object]:
        """Capture one MCP relationship lookup.

        Args:
            vault_path: Graph vault path.
            relationship_id: Requested stable identifier.
            **kwargs: Lookup options.

        Returns:
            Minimal relationship payload.
        """

        captured["relationship"] = {"vault_path": vault_path, "relationship_id": relationship_id, **kwargs}
        return {"status": "ok", "relationship": {"relationship_id": relationship_id}}

    def fake_evaluate(
        vault_path: str | Path,
        suite_path: str | Path,
        output_path: str | Path | None,
    ) -> dict[str, object]:
        """Capture MCP retrieval evaluation arguments.

        Args:
            vault_path: Evaluated vault path.
            suite_path: Evaluation suite path.
            output_path: Optional generated report path.

        Returns:
            Minimal passing evaluation payload.
        """

        captured["evaluation"] = (vault_path, suite_path, output_path)
        return {
            "status": "pass",
            "passed": True,
            "summary": {"total_cases": 1, "passed_cases": 1, "failed_cases": 0},
        }

    monkeypatch.setattr(mcp_server, "search", fake_search)
    monkeypatch.setattr(mcp_server, "create_relationship_patch", fake_proposal)
    monkeypatch.setattr(mcp_server, "list_relationships", fake_relationships)
    monkeypatch.setattr(mcp_server, "relationship_by_id", fake_relationship)
    monkeypatch.setattr(mcp_server, "evaluate_retrieval", fake_evaluate)

    minimal = MemoryMcpServer(vault, tool_profile="minimal")
    search_result = rpc(
        minimal,
        "tools/call",
        {
            "name": "memory_search",
            "arguments": {
                "query": "historical dependency",
                "as_of": "2026-06-01",
                "explain": True,
                "max_evidence_tokens": 321,
            },
        },
    )
    proposal_result = rpc(
        minimal,
        "tools/call",
        {
            "name": "memory_graph_propose_relationship",
            "arguments": {
                "source_path": "wiki/concepts/subject.md",
                "operation": "update",
                "relationship": {"statement": "Subject depends on Target.", "confidence": "high"},
                "match_id": "rel_existing",
                "evidence": "Reviewed source evidence.",
                "clear_fields": ["valid_to"],
            },
        },
    )

    assert search_result["result"]["isError"] is False
    assert proposal_result["result"]["isError"] is False
    assert captured["search"]["as_of"] == "2026-06-01"
    assert captured["search"]["max_evidence_tokens"] == 321
    assert captured["proposal"]["match_id"] == "rel_existing"
    assert captured["proposal"]["clear_fields"] == ["valid_to"]

    enable_graph(vault)
    standard = MemoryMcpServer(vault, tool_profile="standard")
    rpc(
        standard,
        "tools/call",
        {
            "name": "memory_graph_relationships",
            "arguments": {"source": "wiki/concepts/subject.md", "limit": 5_000, "missing_details": True},
        },
    )
    rpc(
        standard,
        "tools/call",
        {
            "name": "memory_graph_relationship",
            "arguments": {"relationship_id": "rel_existing", "source": "wiki/concepts/subject.md"},
        },
    )

    assert captured["relationships"]["limit"] == 1_000
    assert captured["relationships"]["missing_details"] is True
    assert captured["relationship"]["relationship_id"] == "rel_existing"

    full = MemoryMcpServer(vault, tool_profile="full")
    evaluation_result = rpc(
        full,
        "tools/call",
        {
            "name": "memory_retrieval_evaluate",
            "arguments": {"suite": "evaluation/suite.json", "output_path": "nightly/report.json"},
        },
    )

    assert evaluation_result["result"]["isError"] is False
    assert captured["evaluation"] == (vault.resolve(), "evaluation/suite.json", "nightly/report.json")


def test_streamable_http_json_and_header_contract(http_endpoint: tuple[str, int]) -> None:
    """Validate modern headers while retaining headerless client compatibility."""

    modern_headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": LATEST_PROTOCOL_VERSION,
    }
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": LATEST_PROTOCOL_VERSION},
    }

    status, headers, body = http_request(http_endpoint, "POST", initialize, {"Accept": modern_headers["Accept"]})
    assert status == 200
    assert headers["content-type"] == "application/json"
    assert json.loads(body)["result"]["protocolVersion"] == LATEST_PROTOCOL_VERSION

    tools_request = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    status, _, body = http_request(http_endpoint, "POST", tools_request, modern_headers)
    assert status == 200
    assert json.loads(body)["result"]["tools"]

    legacy_status, _, _ = http_request(http_endpoint, "POST", tools_request)
    assert legacy_status == 200

    bad_accept, _, _ = http_request(
        http_endpoint,
        "POST",
        tools_request,
        {"Accept": "application/json", "MCP-Protocol-Version": LATEST_PROTOCOL_VERSION},
    )
    assert bad_accept == 406

    bad_version, _, body = http_request(
        http_endpoint,
        "POST",
        tools_request,
        {"Accept": modern_headers["Accept"], "MCP-Protocol-Version": "2099-01-01"},
    )
    assert bad_version == 400
    assert "Unsupported MCP-Protocol-Version" in json.loads(body)["error"]["message"]

    batch_status, _, _ = http_request(http_endpoint, "POST", [tools_request], modern_headers)
    assert batch_status == 400

    notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    notification_status, headers, body = http_request(http_endpoint, "POST", notification, modern_headers)
    assert notification_status == 202
    assert headers["content-length"] == "0"
    assert body == b""

    response_status, _, body = http_request(
        http_endpoint,
        "POST",
        {"jsonrpc": "2.0", "id": 9, "result": {}},
        modern_headers,
    )
    assert response_status == 202
    assert body == b""

    get_status, _, _ = http_request(
        http_endpoint,
        "GET",
        headers={"Accept": "text/event-stream", "MCP-Protocol-Version": LATEST_PROTOCOL_VERSION},
    )
    assert get_status == 405


def test_streamable_http_progress_uses_request_local_sse(http_endpoint: tuple[str, int]) -> None:
    """Stream requested progress before the final tool response."""

    request = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {
            "name": "memory_status",
            "arguments": {},
            "_meta": {"progressToken": "status-progress"},
        },
    }
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": LATEST_PROTOCOL_VERSION,
    }

    status, response_headers, body = http_request(http_endpoint, "POST", request, headers)
    messages = sse_messages(body)

    assert status == 200
    assert response_headers["content-type"] == "text/event-stream"
    progress = [message for message in messages if message.get("method") == "notifications/progress"]
    assert progress
    assert progress[0]["params"]["progress"] == 0.0
    assert progress[-1]["params"]["progress"] == 1.0
    assert progress[-1]["params"]["progressToken"] == "status-progress"
    assert messages[-1]["id"] == 7
    assert "result" in messages[-1]
