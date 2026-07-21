"""Focused regressions for Git and validation hardening."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from memory_store.doctor import run_doctor
from memory_store.gitops import git_worktree_root, init_repo, run_git
from memory_store.scaffold import scaffold_vault
from memory_store.validate import validate_vault


def initialize_git_repo(path: Path) -> None:
    """Initialize a test Git repository.

    Args:
        path: Directory to initialize.
    """

    path.mkdir(parents=True, exist_ok=True)
    result = run_git(path, ["init", "-b", "main"], check=False)
    if result.returncode != 0:
        run_git(path, ["init"])


def doctor_check(report: dict[str, Any], code: str) -> dict[str, Any]:
    """Return one doctor check by code.

    Args:
        report: Doctor report.
        code: Check code to find.

    Returns:
        Matching doctor check.
    """

    return next(item for item in report["checks"] if item["code"] == code)


def commit_path(vault: Path, path: str, message: str) -> None:
    """Commit one vault-relative path for test setup.

    Args:
        vault: Vault repository root.
        path: Vault-relative path to commit.
        message: Commit message.
    """

    run_git(vault, ["add", "--", path])
    run_git(
        vault,
        [
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-m",
            message,
        ],
    )


def test_doctor_distinguishes_parent_worktree_from_vault_repo(tmp_path: Path) -> None:
    """Report a nested parent worktree separately from a vault-local repo."""

    parent = tmp_path / "parent"
    initialize_git_repo(parent)
    vault = scaffold_vault(parent / "vault", "personal", init_git=False)

    nested = doctor_check(run_doctor(vault), "git_repo")

    assert nested["status"] == "fail"
    assert nested["details"]["relationship"] == "nested"
    assert nested["details"]["worktree_root"] == str(parent.resolve())
    assert "git init" in nested["message"]

    init_repo(vault)
    local = doctor_check(run_doctor(vault), "git_repo")

    assert local["status"] == "pass"
    assert local["details"]["relationship"] == "root"
    assert local["details"]["worktree_root"] == str(vault.resolve())


def test_scaffold_initializes_local_repo_inside_parent_worktree(tmp_path: Path) -> None:
    """Create vault-local Git metadata even when a parent repo exists."""

    parent = tmp_path / "parent"
    initialize_git_repo(parent)

    vault = scaffold_vault(
        parent / "vault",
        "personal",
        init_git=True,
        install_git_hooks=False,
    )

    assert (vault / ".git").is_dir()
    assert git_worktree_root(vault) == vault.resolve()


def test_changed_only_validation_excludes_scaffold_readmes(tmp_path: Path) -> None:
    """Apply full-validation README exclusions to changed-only selection."""

    vault = scaffold_vault(
        tmp_path / "vault",
        "personal",
        init_git=True,
        install_git_hooks=False,
        initial_commit=True,
    )
    legacy = vault / "wiki" / "concepts" / "legacy.md"
    legacy.write_text("# Legacy page without frontmatter\n", encoding="utf-8")
    commit_path(vault, "wiki/concepts/legacy.md", "add legacy page")
    assert validate_vault(vault, write_report=False)["status"] == "fail"

    readme = vault / "wiki" / "projects" / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + "\nUpdated guide.\n", encoding="utf-8")
    run_git(vault, ["add", "--", "wiki/projects/README.md"])

    report = validate_vault(vault, changed_only=True, write_report=False)

    assert report["status"] == "pass", report


def test_scaffold_enforces_lf_for_text_and_patch_files(tmp_path: Path) -> None:
    """Scaffold Git attributes that normalize text and patches to LF."""

    vault = scaffold_vault(
        tmp_path / "vault",
        "personal",
        init_git=True,
        install_git_hooks=False,
    )
    attributes = (vault / ".gitattributes").read_bytes()

    assert b"\r" not in attributes
    assert attributes.decode("utf-8").splitlines() == [
        "* text=auto eol=lf",
        "*.diff text eol=lf",
        "*.patch text eol=lf",
    ]

    checked = run_git(
        vault,
        [
            "check-attr",
            "text",
            "eol",
            "--",
            "README.md",
            "inbox/proposed-patches/example.patch",
        ],
    ).stdout
    assert "README.md: text: auto" in checked
    assert "README.md: eol: lf" in checked
    assert "inbox/proposed-patches/example.patch: text: set" in checked
    assert "inbox/proposed-patches/example.patch: eol: lf" in checked
