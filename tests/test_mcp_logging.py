"""Tests for bounded metadata-only MCP logs."""

from __future__ import annotations

from pathlib import Path

from memory_store.mcp_server import McpEventLogger


def test_mcp_log_rotates_without_interrupting_writes(tmp_path: Path) -> None:
    """Long-running agent integrations should not grow one file forever."""

    path = tmp_path / "mcp.log"
    logger = McpEventLogger("info", log_file=path, stream=None, max_bytes=180, backup_count=2)

    for index in range(12):
        logger.info("mcp.tool.done", tool="memory_search", status="ok", sequence=index)

    assert path.exists()
    assert path.with_name("mcp.log.1").exists()
    assert path.stat().st_size <= 180
