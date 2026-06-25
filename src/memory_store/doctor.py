from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any

from .config import load_config
from .gitops import is_git_repo
from .validate import validate_vault


def run_doctor(vault_path: str | Path = ".", offline: bool = False, agent: str | None = None) -> dict[str, Any]:
    root = Path(vault_path).resolve()
    checks: list[dict[str, Any]] = []
    checks.append(check("git_available", shutil.which("git") is not None, "Git is available.", "Git was not found on PATH."))
    checks.append(check("sqlite_available", sqlite3.sqlite_version_info >= (3, 35), f"SQLite {sqlite3.sqlite_version} is available.", "SQLite is unavailable."))
    checks.append(check("sqlite_fts5", sqlite_supports_fts5(), "SQLite FTS5 is available.", "SQLite FTS5 is unavailable."))

    config: dict[str, Any] | None = None
    try:
        config = load_config(root)
        checks.append(check("vault_config", True, "memory.yaml loaded.", ""))
    except Exception as exc:  # noqa: BLE001
        checks.append(check("vault_config", False, "", f"Could not load memory.yaml: {exc}"))

    validation = None
    if config is not None:
        validation = validate_vault(root)
        checks.append(
            check(
                "vault_validation",
                validation["status"] == "pass",
                "Vault validation passed.",
                f"Vault validation failed with {len(validation['errors'])} error(s).",
                {"errors": validation["errors"], "warnings": validation["warnings"]},
            )
        )
        checks.append(check("git_repo", is_git_repo(root), "Vault is a Git repository.", "Vault is not a Git repository."))
        checks.append(check("git_hooks", hooks_installed(root), "Git hooks are installed.", "Git hooks are not fully installed.", required=False))
        checks.append(check("denied_paths_excluded", denied_paths_excluded(config), "Denied paths are excluded from indexes.", "Denied paths are not all excluded from indexes."))
        if offline:
            checks.append(check("offline_mode", local_only_config(config), "No remote providers are configured.", "Remote provider configuration was detected."))

    if agent:
        checks.append(agent_check(root, agent))

    status = "pass" if all(item["status"] == "pass" for item in checks) else "warn"
    if any(item["status"] == "fail" for item in checks if item["required"]):
        status = "fail"
    return {"status": status, "vault": str(root), "checks": checks}


def check(code: str, passed: bool, ok: str, fail: str, details: dict[str, Any] | None = None, required: bool = True) -> dict[str, Any]:
    return {
        "code": code,
        "status": "pass" if passed else "fail",
        "message": ok if passed else fail,
        "required": required,
        "details": details or {},
    }


def sqlite_supports_fts5() -> bool:
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE test_fts USING fts5(content)")
        conn.close()
        return True
    except sqlite3.Error:
        return False


def hooks_installed(root: Path) -> bool:
    if not is_git_repo(root):
        return False
    return (root / ".git" / "hooks" / "pre-commit").exists() and (root / ".git" / "hooks" / "pre-push").exists()


def denied_paths_excluded(config: dict[str, Any]) -> bool:
    denied = set(config.get("access", {}).get("denied_paths", []))
    excluded = set(config.get("access", {}).get("excluded_from_index", []))
    return denied.issubset(excluded)


def local_only_config(config: dict[str, Any]) -> bool:
    providers = config.get("providers", {})
    retrieval = config.get("retrieval", {})
    return not providers.get("hosted") and not retrieval.get("external_embeddings", False)


def agent_check(root: Path, agent: str) -> dict[str, Any]:
    agent = agent.lower()
    expected = {
        "claude": ["CLAUDE.md"],
        "codex": [".codex/config.toml", "AGENTS.md"],
        "opencode": ["opencode.jsonc", "AGENTS.md"],
        "pi": [".pi/README.md", ".pi/mcp.json"],
    }
    files = expected.get(agent)
    if not files:
        return check("agent_config", False, "", f"Unknown agent: {agent}", required=False)
    found = [path for path in files if (root / path).exists()]
    return check(
        "agent_config",
        bool(found),
        f"{agent} integration files detected: {', '.join(found)}.",
        f"No {agent} integration files detected.",
        {"expected": files, "found": found},
        required=False,
    )
