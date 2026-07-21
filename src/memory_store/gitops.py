"""Small Git wrapper functions for vault setup, validation, and patches."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .config import to_posix_path


class GitError(RuntimeError):
    """Raised when a Git operation fails."""


def run_git(
    vault_path: str | Path,
    args: list[str],
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a Git command in a vault.

    Args:
        vault_path: Working directory for the Git command.
        args: Git arguments after the ``git`` executable.
        check: Raise on non-zero exit when ``True``.
        env: Optional environment values for this Git invocation.

    Returns:
        Completed subprocess result.

    Raises:
        GitError: If ``check`` is true and Git exits non-zero.
    """

    result = subprocess.run(
        ["git", *args],
        cwd=Path(vault_path),
        text=True,
        capture_output=True,
        check=False,
        env={**os.environ, **env} if env else None,
    )
    if check and result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or "git command failed"
        raise GitError(message)
    return result


def is_git_repo(path: str | Path) -> bool:
    """Return whether a path is inside a Git work tree.

    Args:
        path: Directory to inspect.

    Returns:
        ``True`` when Git reports a work tree.
    """

    result = run_git(path, ["rev-parse", "--is-inside-work-tree"], check=False)
    return result.returncode == 0 and result.stdout.strip() == "true"


def git_worktree_root(path: str | Path) -> Path | None:
    """Return the containing Git worktree root.

    Args:
        path: Directory to inspect.

    Returns:
        Resolved Git worktree root, or ``None`` when not inside a worktree.
    """

    result = run_git(path, ["rev-parse", "--show-toplevel"], check=False)
    if result.returncode != 0 or not result.stdout.strip():
        return None
    return Path(result.stdout.strip()).resolve()


def is_git_root(path: str | Path) -> bool:
    """Return whether a path is the root of its Git worktree.

    Args:
        path: Directory to inspect.

    Returns:
        ``True`` when ``path`` resolves to the Git worktree root.
    """

    worktree_root = git_worktree_root(path)
    return worktree_root is not None and worktree_root == Path(path).resolve()


def git_context(vault_path: str | Path) -> tuple[Path, str]:
    """Return Git execution root and vault prefix.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        ``(worktree_root, vault_prefix)`` where ``vault_prefix`` is the
        vault path relative to the Git root, using slash separators.

    Raises:
        GitError: If the vault path cannot be related to the Git worktree.
    """

    vault = Path(vault_path).resolve()
    worktree_root = git_worktree_root(vault)
    if worktree_root is None:
        return vault, ""
    try:
        relative = vault.relative_to(worktree_root)
    except ValueError as exc:
        raise GitError(f"Vault path is not inside Git worktree: {vault}") from exc
    prefix = "" if str(relative) == "." else to_posix_path(relative)
    return worktree_root, prefix


def prefix_path(prefix: str, path: str) -> str:
    """Prefix a vault-relative path for commands run at the Git root.

    Args:
        prefix: Vault prefix relative to the Git worktree root.
        path: Vault-relative path.

    Returns:
        Git-root-relative path.
    """

    normalized = to_posix_path(path)
    return f"{prefix}/{normalized}" if prefix else normalized


def strip_vault_prefix(prefix: str, path: str) -> str | None:
    """Strip a Git-root-relative path back to a vault-relative path.

    Args:
        prefix: Vault prefix relative to the Git worktree root.
        path: Git-root-relative path.

    Returns:
        Vault-relative path, or ``None`` when the path is outside the vault.
    """

    normalized = to_posix_path(path.strip('"'))
    if not prefix:
        return normalized
    if normalized == prefix:
        return ""
    marker = f"{prefix}/"
    if normalized.startswith(marker):
        return normalized[len(marker) :]
    return None


def init_repo(path: str | Path, default_branch: str = "main") -> None:
    """Initialize a Git repository if one is not already present.

    Args:
        path: Directory to initialize.
        default_branch: Preferred initial branch name.

    Raises:
        GitError: If Git does not make the directory its worktree root.
    """

    root = Path(path).resolve()
    if is_git_root(root):
        return
    result = run_git(root, ["init", "-b", default_branch], check=False)
    if result.returncode != 0:
        run_git(root, ["init"])
    if not is_git_root(root):
        raise GitError("Git initialization did not create a vault-local worktree.")


def install_hooks(vault_path: str | Path) -> None:
    """Install scaffolded Git hooks into a vault repository.

    Args:
        vault_path: Path to a memory vault.
    """

    root = Path(vault_path)
    if not is_git_root(root):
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
    """Return staged file statuses from Git.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        ``(status, path)`` tuples using slash-separated paths.
    """

    if not is_git_repo(vault_path):
        return []
    worktree_root, prefix = git_context(vault_path)
    pathspec = prefix or "."
    result = run_git(worktree_root, ["diff", "--cached", "--name-status", "--", pathspec], check=False)
    if result.returncode != 0:
        return []
    files: list[tuple[str, str]] = []
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0]
        path = strip_vault_prefix(prefix, parts[-1])
        if path:
            files.append((status, path))
    return files


def raw_staged_modifications(vault_path: str | Path) -> list[str]:
    """List staged edits that modify existing raw source files.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Raw file paths staged as modified, deleted, or renamed.
    """

    blocked: list[str] = []
    for status, path in staged_files(vault_path):
        if path.startswith("raw/") and status[:1] in {"M", "D", "R"}:
            blocked.append(path)
    return blocked


def generated_staged_files(vault_path: str | Path) -> list[str]:
    """List generated artifact paths staged in Git.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Staged paths under ``.generated``.
    """

    return [path for _, path in staged_files(vault_path) if path == ".generated" or path.startswith(".generated/")]


def working_tree_clean(vault_path: str | Path) -> bool:
    """Return whether a vault has no Git status changes.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        ``True`` when the work tree is clean or not a Git repo.
    """

    return not porcelain_entries(vault_path)


def porcelain_entries(vault_path: str | Path) -> list[tuple[str, str]]:
    """Return changed status entries reported by Git porcelain status.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        ``(status, path)`` tuples using slash-separated paths.
    """

    if not is_git_repo(vault_path):
        return []
    worktree_root, prefix = git_context(vault_path)
    pathspec = prefix or "."
    result = run_git(worktree_root, ["status", "--porcelain", "-uall", "--", pathspec], check=False)
    if result.returncode != 0:
        return []
    entries: list[tuple[str, str]] = []
    for line in result.stdout.splitlines():
        if not line:
            continue
        status = line[:2]
        raw = line[3:].strip()
        if " -> " in raw:
            raw = raw.split(" -> ", 1)[1]
        path = strip_vault_prefix(prefix, raw)
        if path:
            entries.append((status, path))
    return entries


def porcelain_paths(vault_path: str | Path) -> list[str]:
    """Return all changed paths reported by Git porcelain status.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Slash-separated changed paths.
    """

    return [path for _, path in porcelain_entries(vault_path)]


def apply_diff(vault_path: str | Path, diff_text: str, check_only: bool = False, reverse: bool = False) -> None:
    """Apply or validate a unified diff with Git.

    Args:
        vault_path: Path to a memory vault.
        diff_text: Unified diff text.
        check_only: Run ``git apply --check`` when true.
        reverse: Apply the diff in reverse when true.

    Raises:
        GitError: If Git cannot apply the diff.
    """

    args = ["apply", "--whitespace=nowarn"]
    if check_only:
        args.append("--check")
    if reverse:
        args.append("-R")
    cwd = Path(vault_path)
    if is_git_repo(cwd):
        worktree_root, prefix = git_context(cwd)
        cwd = worktree_root
        if prefix:
            args.append(f"--directory={prefix}")
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        input=normalize_diff_input(diff_text).encode("utf-8"),
        text=False,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        stdout = result.stdout.decode("utf-8", errors="replace").strip()
        raise GitError(stderr or stdout or "git apply failed")


def normalize_diff_input(diff_text: str) -> str:
    """Normalize diff text before sending it to Git.

    Args:
        diff_text: Unified diff text.

    Returns:
        Diff text with LF line endings.
    """

    return diff_text.replace("\r\n", "\n").replace("\r", "\n")


def commit_all(vault_path: str | Path, message: str) -> str:
    """Commit all current changes in a vault.

    Args:
        vault_path: Path to a memory vault.
        message: Commit message.

    Returns:
        New commit SHA.

    Raises:
        GitError: If commit creation fails.
    """

    worktree_root, prefix = git_context(vault_path) if is_git_repo(vault_path) else (Path(vault_path), "")
    pathspec = prefix or "."
    run_git(worktree_root, ["add", "-A", "--", pathspec])
    result = run_git(
        worktree_root,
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
    rev = run_git(worktree_root, ["rev-parse", "HEAD"])
    return rev.stdout.strip()


def commit_paths(vault_path: str | Path, paths: list[str], message: str) -> str | None:
    """Commit specific paths in a vault.

    Args:
        vault_path: Path to a memory vault.
        paths: Vault-relative paths to stage.
        message: Commit message.

    Returns:
        New commit SHA, or ``None`` when there is nothing to commit.

    Raises:
        GitError: If commit creation fails for a reason other than no changes.
    """

    if not paths:
        return None
    worktree_root, prefix = git_context(vault_path) if is_git_repo(vault_path) else (Path(vault_path), "")
    git_paths = [prefix_path(prefix, path) for path in paths]
    index_handle, index_path = tempfile.mkstemp(prefix="memory-store-index-")
    os.close(index_handle)
    Path(index_path).unlink(missing_ok=True)
    isolated_env = {"GIT_INDEX_FILE": index_path}
    try:
        head = run_git(worktree_root, ["rev-parse", "--verify", "HEAD"], check=False)
        if head.returncode == 0:
            run_git(worktree_root, ["read-tree", "HEAD"], env=isolated_env)
        else:
            run_git(worktree_root, ["read-tree", "--empty"], env=isolated_env)
        for start in range(0, len(git_paths), 32):
            run_git(worktree_root, ["add", "--", *git_paths[start : start + 32]], env=isolated_env)
        result = run_git(
            worktree_root,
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
            env=isolated_env,
        )
        if result.returncode != 0:
            if "nothing to commit" in (result.stderr + result.stdout).lower():
                return None
            raise GitError(result.stderr.strip() or result.stdout.strip() or "git commit failed")

        # Bring only committed paths forward in the user's real index. This
        # preserves unrelated files the user already staged for another commit.
        run_git(worktree_root, ["reset", "--quiet", "HEAD", "--", *git_paths])
        rev = run_git(worktree_root, ["rev-parse", "HEAD"])
        return rev.stdout.strip()
    finally:
        Path(index_path).unlink(missing_ok=True)
