from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from .config import to_posix_path


class GitError(RuntimeError):
    """Raised when a Git operation fails."""


def run_git(vault_path: str | Path, args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args],
        cwd=Path(vault_path),
        text=True,
        capture_output=True,
        check=False,
    )
    if check and result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or "git command failed"
        raise GitError(message)
    return result


def is_git_repo(path: str | Path) -> bool:
    result = run_git(path, ["rev-parse", "--is-inside-work-tree"], check=False)
    return result.returncode == 0 and result.stdout.strip() == "true"


def init_repo(path: str | Path, default_branch: str = "main") -> None:
    if is_git_repo(path):
        return
    result = run_git(path, ["init", "-b", default_branch], check=False)
    if result.returncode != 0:
        run_git(path, ["init"])


def install_hooks(vault_path: str | Path) -> None:
    root = Path(vault_path)
    if not is_git_repo(root):
        return
    hooks_src = root / ".memory" / "hooks"
    hooks_dest = root / ".git" / "hooks"
    if not hooks_src.exists():
        return
    hooks_dest.mkdir(parents=True, exist_ok=True)
    for hook in hooks_src.iterdir():
        if hook.is_file():
            dest = hooks_dest / hook.name
            shutil.copy2(hook, dest)
            try:
                os.chmod(dest, 0o755)
            except OSError:
                pass


def staged_files(vault_path: str | Path) -> list[tuple[str, str]]:
    if not is_git_repo(vault_path):
        return []
    result = run_git(vault_path, ["diff", "--cached", "--name-status"], check=False)
    if result.returncode != 0:
        return []
    files: list[tuple[str, str]] = []
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0]
        path = parts[-1]
        files.append((status, to_posix_path(path)))
    return files


def raw_staged_modifications(vault_path: str | Path) -> list[str]:
    blocked: list[str] = []
    for status, path in staged_files(vault_path):
        if path.startswith("raw/") and status[:1] in {"M", "D", "R"}:
            blocked.append(path)
    return blocked


def generated_staged_files(vault_path: str | Path) -> list[str]:
    return [path for _, path in staged_files(vault_path) if path == ".generated" or path.startswith(".generated/")]


def working_tree_clean(vault_path: str | Path) -> bool:
    if not is_git_repo(vault_path):
        return True
    result = run_git(vault_path, ["status", "--porcelain"], check=False)
    return result.returncode == 0 and result.stdout.strip() == ""


def porcelain_paths(vault_path: str | Path) -> list[str]:
    if not is_git_repo(vault_path):
        return []
    result = run_git(vault_path, ["status", "--porcelain", "-uall"], check=False)
    if result.returncode != 0:
        return []
    paths: list[str] = []
    for line in result.stdout.splitlines():
        if not line:
            continue
        raw = line[3:].strip()
        if " -> " in raw:
            raw = raw.split(" -> ", 1)[1]
        paths.append(to_posix_path(raw.strip('"')))
    return paths


def apply_diff(vault_path: str | Path, diff_text: str, check_only: bool = False, reverse: bool = False) -> None:
    args = ["apply"]
    if check_only:
        args.append("--check")
    if reverse:
        args.append("-R")
    result = subprocess.run(
        ["git", *args],
        cwd=Path(vault_path),
        input=diff_text,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise GitError(result.stderr.strip() or result.stdout.strip() or "git apply failed")


def commit_all(vault_path: str | Path, message: str) -> str:
    run_git(vault_path, ["add", "-A"])
    result = run_git(
        vault_path,
        [
            "-c",
            "user.name=Memory Store",
            "-c",
            "user.email=memory-store@example.invalid",
            "commit",
            "-m",
            message,
        ],
        check=False,
    )
    if result.returncode != 0:
        raise GitError(result.stderr.strip() or result.stdout.strip() or "git commit failed")
    rev = run_git(vault_path, ["rev-parse", "HEAD"])
    return rev.stdout.strip()


def commit_paths(vault_path: str | Path, paths: list[str], message: str) -> str | None:
    if not paths:
        return None
    run_git(vault_path, ["add", *paths])
    result = run_git(
        vault_path,
        [
            "-c",
            "user.name=Memory Store",
            "-c",
            "user.email=memory-store@example.invalid",
            "commit",
            "-m",
            message,
        ],
        check=False,
    )
    if result.returncode != 0:
        if "nothing to commit" in (result.stderr + result.stdout).lower():
            return None
        raise GitError(result.stderr.strip() or result.stdout.strip() or "git commit failed")
    rev = run_git(vault_path, ["rev-parse", "HEAD"])
    return rev.stdout.strip()
