from __future__ import annotations

from pathlib import Path
from typing import Any

from .patches import create_patch, validate_patch
from .retrieval import read_page, search


def memory_search(vault_path: str | Path, query: str, limit: int = 12) -> dict[str, Any]:
    return search(vault_path, query, limit=limit)


def memory_read(vault_path: str | Path, path: str) -> dict[str, Any]:
    return read_page(vault_path, path)


def memory_propose_patch(vault_path: str | Path, summary: str, diff_text: str = "") -> dict[str, Any]:
    return create_patch(vault_path, summary=summary, diff_text=diff_text)


def memory_validate_patch(vault_path: str | Path, patch_id: str) -> dict[str, Any]:
    return validate_patch(vault_path, patch_id)


def memory_apply_patch(*_: Any, **__: Any) -> dict[str, Any]:
    return {
        "status": "approval_required",
        "message": "Patch application is intentionally not exposed as an automatic MCP write.",
    }
