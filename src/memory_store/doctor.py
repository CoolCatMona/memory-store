"""Checks for vault structure, configured features, and agent integration files."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any

from .config import load_config
from .gitops import git_worktree_root, is_git_root
from .graph import check_graph
from .validate import validate_vault
from .vectors import vector_doctor


def run_doctor(
    vault_path: str | Path = ".",
    offline: bool = False,
    agent: str | None = None,
    setup_scope: str = "project",
    home_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run configured checks for a vault.

    Args:
        vault_path: Path to a memory vault.
        offline: Check remote-provider permissions in ``memory.yaml`` when true.
        agent: Optional agent name to verify.
        setup_scope: Agent setup scope to check, either ``project`` or ``user``.
        home_path: Optional home directory override for tests.

    Returns:
        Status dictionary with individual checks.
    """

    root = Path(vault_path).resolve()
    home = Path(home_path).resolve() if home_path else Path.home()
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
        default_branch = str(config.get("git", {}).get("default_branch", "main"))
        checks.append(git_repository_check(root, default_branch))
        checks.append(check("git_hooks", hooks_installed(root), "Git hooks are installed.", "Git hooks are not fully installed.", required=False))
        checks.append(check("denied_paths_excluded", denied_paths_excluded(config), "Denied paths are excluded from indexes.", "Denied paths are not all excluded from indexes."))
        if config.get("retrieval", {}).get("enable_vector", False):
            checks.append(feature_check("vector", vector_doctor(root)))
        if config.get("retrieval", {}).get("enable_graph", False):
            checks.append(feature_check("graph", check_graph(root)))
        if offline:
            checks.append(
                check(
                    "remote_provider_config",
                    local_only_config(config),
                    "memory.yaml does not grant remote provider permission.",
                    "memory.yaml grants remote provider permission.",
                )
            )

    if agent:
        checks.append(agent_check(root, agent, setup_scope=setup_scope, home_path=home))

    status = "pass" if all(item["status"] == "pass" for item in checks) else "warn"
    if any(item["status"] == "fail" for item in checks if item["required"]):
        status = "fail"
    return {"status": status, "vault": str(root), "checks": checks}


def check(code: str, passed: bool, ok: str, fail: str, details: dict[str, Any] | None = None, required: bool = True) -> dict[str, Any]:
    """Build a standard doctor check entry.

    Args:
        code: Stable check code.
        passed: Whether the check passed.
        ok: Message when passed.
        fail: Message when failed.
        details: Optional structured details.
        required: Whether failure should make overall status fail.

    Returns:
        Check dictionary.
    """

    return {
        "code": code,
        "status": "pass" if passed else "fail",
        "message": ok if passed else fail,
        "required": required,
        "details": details or {},
    }


def feature_check(code: str, result: dict[str, Any]) -> dict[str, Any]:
    """Convert a feature doctor result into a standard check.

    Args:
        code: Feature code.
        result: Feature check result.

    Returns:
        Standard doctor check dictionary.
    """

    status = result.get("status")
    passed = status in {"ok", "pass"}
    return check(
        f"{code}_ready",
        passed,
        f"{code} feature is ready.",
        f"{code} feature needs attention.",
        result,
        required=False,
    )


def sqlite_supports_fts5() -> bool:
    """Return whether the local SQLite build supports FTS5.

    Returns:
        ``True`` when an FTS5 virtual table can be created.
    """

    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE test_fts USING fts5(content)")
        conn.close()
        return True
    except sqlite3.Error:
        return False


def hooks_installed(root: Path) -> bool:
    """Return whether validation Git hooks are installed.

    Args:
        root: Vault root path.

    Returns:
        ``True`` when both pre-commit and pre-push hooks exist.
    """

    if not is_git_root(root):
        return False
    return (root / ".git" / "hooks" / "pre-commit").exists() and (root / ".git" / "hooks" / "pre-push").exists()


def git_repository_check(root: Path, default_branch: str = "main") -> dict[str, Any]:
    """Describe the vault's relationship to its containing Git worktree.

    Args:
        root: Vault root path.
        default_branch: Branch name to use in remediation guidance.

    Returns:
        Standard doctor check with relationship details.
    """

    worktree_root = git_worktree_root(root)
    remediation = f"Run `git init -b {default_branch}` in the vault directory to create a vault-local repository."
    if worktree_root is None:
        return check(
            "git_repo",
            False,
            "",
            f"Vault is not in a Git worktree. {remediation}",
            {"relationship": "none", "worktree_root": None, "remediation": remediation},
        )
    if worktree_root != root.resolve():
        return check(
            "git_repo",
            False,
            "",
            f"Vault is nested in a parent Git worktree. {remediation}",
            {"relationship": "nested", "worktree_root": str(worktree_root), "remediation": remediation},
        )
    return check(
        "git_repo",
        True,
        "Vault is the Git worktree root.",
        "",
        {"relationship": "root", "worktree_root": str(worktree_root)},
    )


def denied_paths_excluded(config: dict[str, Any]) -> bool:
    """Return whether denied paths are also excluded from indexes.

    Args:
        config: Loaded vault configuration.

    Returns:
        ``True`` when denied paths are a subset of excluded paths.
    """

    denied = set(config.get("access", {}).get("denied_paths", []))
    excluded = set(config.get("access", {}).get("excluded_from_index", []))
    return denied.issubset(excluded)


def local_only_config(config: dict[str, Any]) -> bool:
    """Return whether ``memory.yaml`` omits remote-provider permission.

    Args:
        config: Loaded vault configuration.

    Returns:
        ``True`` when vector and extraction settings do not permit a remote
        endpoint. Process environment values are outside this check.
    """

    retrieval = config.get("retrieval", {})
    vector = retrieval.get("vector", {}) if isinstance(retrieval, dict) else {}
    extraction = config.get("extraction", {})
    return not bool(
        (isinstance(vector, dict) and vector.get("allow_remote"))
        or (isinstance(retrieval, dict) and retrieval.get("external_embeddings_allowed"))
        or (isinstance(extraction, dict) and extraction.get("allow_remote"))
    )


def agent_check(root: Path, agent: str, setup_scope: str = "project", home_path: Path | None = None) -> dict[str, Any]:
    """Check for project or user-scoped agent configuration.

    Args:
        root: Vault root path.
        agent: Agent name.
        setup_scope: Setup scope to inspect.
        home_path: Optional home directory override for user-scoped checks.

    Returns:
        Standard doctor check dictionary.
    """

    agent = agent.lower()
    setup_scope = setup_scope.lower()
    base = home_path or Path.home()
    if setup_scope == "user":
        expected = {
            "claude": [base / ".claude.json", base / ".claude" / "CLAUDE.md", base / ".claude" / "settings.json"],
            "codex": [base / ".codex" / "config.toml", base / ".codex" / "AGENTS.md"],
            "opencode": [base / ".config" / "opencode" / "opencode.json"],
            "pi": [base / ".config" / "mcp" / "mcp.json", base / ".pi" / "README.md"],
        }
    else:
        expected = {
            "claude": [root / "CLAUDE.md"],
            "codex": [root / ".codex" / "config.toml", root / "AGENTS.md"],
            "opencode": [root / "opencode.jsonc", root / "AGENTS.md"],
            "pi": [root / ".pi" / "README.md", root / ".pi" / "mcp.json"],
        }
    files = expected.get(agent)
    if not files:
        return check("agent_config", False, "", f"Unknown agent: {agent}", required=False)
    found = []
    matching = []
    root_text = str(root)
    root_posix = root_text.replace("\\", "/")
    root_escaped = root_text.replace("\\", "\\\\")
    for path in files:
        if path.exists():
            found.append(str(path))
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                text = ""
            if root_text in text or root_posix in text or root_escaped in text:
                matching.append(str(path))
    passed = bool(matching) if setup_scope == "user" else bool(found)
    return check(
        "agent_config",
        passed,
        f"{agent} {setup_scope} integration files detected: {', '.join(found)}.",
        f"No {agent} integration files detected.",
        {"expected": [str(path) for path in files], "found": found, "matching_vault": matching, "setup_scope": setup_scope},
        required=False,
    )
