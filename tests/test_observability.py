"""Focused tests for operation progress, explanations, and compatibility."""

from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

import memory_store.patches as patches
from memory_store.cli import main
from memory_store.indexer import rebuild_index
from memory_store.mcp_server import McpEventLogger, MemoryMcpServer, serve_stdio
from memory_store.observability import OperationEvent, OperationReporter
from memory_store.patches import apply_patch, create_note_patch
from memory_store.retrieval import search
from memory_store.scaffold import scaffold_vault


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """Create a small non-Git vault."""

    root = scaffold_vault(tmp_path / "vault", "personal", "Observability", init_git=False)
    page = root / "wiki" / "concepts" / "observability.md"
    page.write_text("# Observability\n\nA private-canary phrase appears in this note.\n", encoding="utf-8")
    return root


def durable_snapshot(root: Path) -> dict[str, str]:
    """Hash durable files while excluding rebuildable generated artifacts.

    Args:
        root: Vault root.

    Returns:
        Vault-relative file hashes.
    """

    result: dict[str, str] = {}
    for path in root.rglob("*"):
        if not path.is_file() or ".generated" in path.parts:
            continue
        relative = path.relative_to(root).as_posix()
        result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def test_search_explanation_is_additive_content_free_and_monotonic(vault: Path) -> None:
    """Explain retrieval without changing default output or leaking the query."""

    events: list[OperationEvent] = []
    normal = search(vault, "private-canary", mode="full-text")
    explained = search(vault, "private-canary", mode="full-text", explain=True, progress=events.append)

    assert "explain" not in normal
    assert explained["results"] == normal["results"]
    assert explained["explain"]["candidates"]["returned"] == len(explained["results"])
    assert explained["explain"]["retrieval"]["strategy"] == "lexical"
    assert "private-canary" not in json.dumps(explained["explain"])
    progress = [event.current / event.total for event in events if event.current is not None and event.total]
    assert progress == sorted(progress)
    assert events[-1].status == "completed"


def test_rebuild_reports_real_counts_without_modifying_durable_files(vault: Path) -> None:
    """Use the upgraded indexer against an existing vault without migration."""

    before = durable_snapshot(vault)
    result = rebuild_index(vault, explain=True)
    after = durable_snapshot(vault)

    assert before == after
    assert result["status"] == "ok"
    assert result["operation"]["timeline"][-1]["items_total"] == result["documents"]
    assert result["operation"]["timeline"][-1]["status"] == "completed"


def test_cli_verbose_progress_stays_off_json_stdout(vault: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Render live progress on stderr while preserving machine-readable stdout."""

    exit_code = main(
        [
            "search",
            "private-canary",
            "--vault",
            str(vault),
            "--mode",
            "full-text",
            "--explain",
            "-v",
            "--json",
        ]
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert json.loads(captured.out)["explain"]["retrieval"]["strategy"] == "lexical"
    assert "[search" in captured.err
    assert "private-canary" not in captured.err


def test_cli_accepts_verbose_before_the_subcommand(vault: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Accept the global verbosity form used by common CLI conventions."""

    exit_code = main(
        [
            "-v",
            "index",
            "rebuild",
            "--vault",
            str(vault),
            "--json",
        ]
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert json.loads(captured.out)["status"] == "ok"
    assert "[index.rebuild" in captured.err


def test_operation_sink_failure_does_not_break_work() -> None:
    """Treat progress rendering as best-effort instrumentation."""

    def fail(_event: OperationEvent) -> None:
        """Raise from a deliberately broken observer.

        Args:
            _event: Ignored operation event.
        """

        raise RuntimeError("broken observer")

    reporter = OperationReporter("test", sink=fail)

    event = reporter.emit("work", "Safe progress message.", current=1, total=1)

    assert event.phase == "work"
    assert len(reporter.events) == 1


def test_mcp_progress_and_debug_logging_are_correlated(vault: Path) -> None:
    """Honor integer-zero progress tokens and log metadata-only phase timing."""

    notifications: list[dict[str, Any]] = []
    stream = io.StringIO()
    logger = McpEventLogger("debug", stream=stream)
    server = MemoryMcpServer(vault, tool_profile="minimal", logger=logger)

    response = server.handle(
        {
            "jsonrpc": "2.0",
            "id": "request-private-value",
            "method": "tools/call",
            "params": {
                "name": "memory_search",
                "arguments": {"query": "private-canary", "mode": "full-text", "explain": True},
                "_meta": {"progressToken": 0},
            },
        },
        notification_sink=notifications.append,
    )

    assert response is not None and "result" in response
    values = [item["params"]["progress"] for item in notifications]
    assert values == sorted(values)
    assert values[0] == 0.0
    assert values[-1] == 1.0
    assert {item["params"]["progressToken"] for item in notifications} == {0}
    log_text = stream.getvalue()
    assert "mcp.tool.progress" in log_text
    assert "duration_ms=" in log_text
    assert "operation_id=" in log_text
    assert "request-private-value" not in log_text
    assert "private-canary" not in log_text


def test_broken_mcp_log_stream_does_not_break_tool_calls(vault: Path) -> None:
    """Keep logger I/O failures isolated from MCP execution."""

    class BrokenStream:
        """Text stream that always fails writes."""

        def write(self, _text: str) -> int:
            """Reject a write.

            Args:
                _text: Ignored text.

            Raises:
                OSError: Always.
            """

            raise OSError("closed")

        def flush(self) -> None:
            """Provide the text-stream flush interface."""

    server = MemoryMcpServer(vault, tool_profile="minimal", logger=McpEventLogger("debug", stream=BrokenStream()))

    response = server.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "memory_status", "arguments": {}}}
    )

    assert response is not None and "result" in response


def test_stdio_progress_messages_precede_the_tool_response(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep stdio output valid JSON-RPC while sending requested progress."""

    request = {
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {
            "name": "memory_search",
            "arguments": {"query": "observability", "mode": "full-text"},
            "_meta": {"progressToken": "stdio-progress"},
        },
    }
    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request) + "\n"))
    monkeypatch.setattr(sys, "stdout", stdout)

    exit_code = serve_stdio(vault, log_level="off")
    messages = [json.loads(line) for line in stdout.getvalue().splitlines()]

    assert exit_code == 0
    assert all(message.get("jsonrpc") == "2.0" for message in messages)
    assert messages[0]["method"] == "notifications/progress"
    assert messages[-1]["id"] == 4
    assert "result" in messages[-1]


def test_patch_timeline_and_refresh_failure_remain_recoverable(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Report patch phases even when generated catalog refresh fails."""

    proposal = create_note_patch(
        vault,
        title="Observed Patch",
        content="A durable fact recorded through a reviewed patch.",
        memory_type="concept",
        evidence="Session evidence supporting the observed patch.",
    )

    def fail_rebuild(_vault_path: str | Path, **_kwargs: Any) -> dict[str, Any]:
        """Simulate an unavailable generated catalog refresh.

        Args:
            _vault_path: Ignored vault path.
            _kwargs: Ignored optional rebuild arguments.

        Raises:
            RuntimeError: Always.
        """

        raise RuntimeError("catalog unavailable")

    monkeypatch.setattr(patches, "rebuild_index", fail_rebuild)
    result = apply_patch(vault, proposal["patch_id"], create_branch=False, explain=True)

    assert result["status"] == "ok"
    assert result["indexes"]["catalog"]["status"] == "error"
    assert any("catalog refresh failed" in warning for warning in result["warnings"])
    phases = [event["phase"] for event in result["operation"]["timeline"]]
    assert phases[0] == "prepare"
    assert phases[-1] == "complete"
    durable_page = next(path for path in proposal["files_changed"] if path.startswith("wiki/"))
    assert (vault / durable_page).exists()


def test_scaffold_refuses_to_overwrite_existing_vault_files(tmp_path: Path) -> None:
    """Reject accidental re-scaffolding of a non-empty destination."""

    destination = tmp_path / "existing"
    destination.mkdir()
    sentinel = destination / "memory.yaml"
    sentinel.write_text("custom: true\n", encoding="utf-8")

    with pytest.raises(FileExistsError, match="not empty"):
        scaffold_vault(destination, "personal", init_git=False)

    assert sentinel.read_text(encoding="utf-8") == "custom: true\n"
