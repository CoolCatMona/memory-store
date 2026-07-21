"""Vault scaffolding from the packaged memory template and profiles."""

from __future__ import annotations

from importlib import resources
import shutil
from pathlib import Path
from typing import Callable

from .config import deep_merge, dump_yaml, parse_yaml
from .gitops import init_repo, install_hooks, run_git
from .markdown import slugify

LogFn = Callable[[str], None]
GIT_ATTRIBUTES = "* text=auto eol=lf\n*.diff text eol=lf\n*.patch text eol=lf\n"


def project_root() -> Path:
    """Return the local source checkout root.

    Returns:
        Path to the project root inferred from this module location.
    """

    return Path(__file__).resolve().parents[2]


def template_root() -> Path:
    """Return the active memory template root.

    Returns:
        Checkout template path when available, otherwise packaged template path.
    """

    checkout_template = project_root() / "memory_template"
    if checkout_template.exists():
        return checkout_template
    return Path(str(resources.files("memory_store").joinpath("memory_template")))


def scaffold_vault(
    path: str | Path,
    profile: str,
    name: str | None = None,
    scope: str | None = None,
    init_git: bool = True,
    install_git_hooks: bool = True,
    initial_commit: bool = False,
    verbose: bool = False,
    log: LogFn | None = None,
) -> Path:
    """Create a new memory vault from a profile.

    Args:
        path: Destination directory for the vault.
        profile: Profile name to apply.
        name: Optional display name.
        scope: Optional vault scope identifier.
        init_git: Initialize a Git repository when true.
        install_git_hooks: Install validation hooks when true.
        initial_commit: Create an initial commit when true.
        verbose: Emit setup progress messages when true.
        log: Optional callback for progress messages.

    Returns:
        Resolved vault root path.

    Raises:
        FileExistsError: If the destination directory is not empty.
        RuntimeError: If the template or profile cannot be found.
    """

    root = Path(path).resolve()
    logs: list[str] = []

    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise FileExistsError(
            f"Vault destination is not empty: {root}. Choose a new directory; existing vaults should be used directly, not re-scaffolded."
        )

    def record(message: str) -> None:
        """Capture and optionally emit a scaffold progress message.

        Args:
            message: Progress message.
        """

        logs.append(message)
        if log:
            log(message)

    if verbose:
        record(f"Creating vault directory: {root}")
    templates = template_root()
    template = templates / "default"
    if not template.exists():
        raise RuntimeError(f"Missing template directory: {template}")
    root.mkdir(parents=True, exist_ok=True)
    if verbose:
        record(f"Copying template files from {template}.")
    shutil.copytree(template, root, dirs_exist_ok=True)
    (root / ".gitattributes").write_text(GIT_ATTRIBUTES, encoding="utf-8", newline="\n")
    ensure_empty_template_dirs(root)

    if verbose:
        record(f"Applying {profile} profile.")
    profile_data = load_profile_from_templates(templates, profile)
    config_path = root / "memory.yaml"
    base_config = parse_yaml(config_path.read_text(encoding="utf-8"))
    config = deep_merge(base_config, profile_data)
    config["vault"]["profile"] = profile
    config["vault"]["scope"] = slugify(scope) if scope else profile_data.get("vault", {}).get("scope", profile)
    config["vault"]["name"] = name or f"{profile.title()} Memory"
    config["vault"]["id"] = f"{slugify(config['vault']['name'])}_{profile}"
    config_path.write_text(dump_yaml(config), encoding="utf-8")

    update_profile_placeholders(root, config)
    for subdir in [".generated/indexes", ".generated/cache", ".generated/reports"]:
        (root / subdir).mkdir(parents=True, exist_ok=True)
        if verbose:
            record(f"Ensured generated directory: {subdir}.")

    if init_git and config.get("git", {}).get("initialize_repo", True):
        if verbose:
            record("Initializing Git repository.")
        init_repo(root, str(config.get("git", {}).get("default_branch", "main")))
        if install_git_hooks and config.get("git", {}).get("install_hooks", True):
            if verbose:
                record("Installing Git hooks.")
            install_hooks(root)
        if initial_commit:
            if verbose:
                record("Creating initial Git commit.")
            run_git(root, ["add", "-A"])
            run_git(
                root,
                [
                    "-c",
                    "user.name=Memory Store",
                    "-c",
                    "user.email=memory-store@example.invalid",
                    "commit",
                    "-m",
                    f"memory({config['vault']['scope']}): initialize vault",
                ],
                check=False,
            )
    return root


def ensure_empty_template_dirs(root: Path) -> None:
    """Create empty directories that Git templates cannot preserve.

    Args:
        root: Vault root path.
    """

    for rel in [
        "inbox/unprocessed",
        "inbox/candidates",
        "inbox/proposed-patches",
        ".generated/indexes",
        ".generated/cache",
        ".generated/reports",
    ]:
        (root / rel).mkdir(parents=True, exist_ok=True)


def load_profile_from_templates(templates: Path, profile: str) -> dict:
    """Load a profile override from a template root.

    Args:
        templates: Template root containing ``profiles``.
        profile: Profile name.

    Returns:
        Parsed profile mapping.

    Raises:
        RuntimeError: If the profile is missing or invalid.
    """

    profile_path = templates / "profiles" / f"{profile}.yaml"
    if not profile_path.exists():
        raise RuntimeError(f"Unknown profile '{profile}'. Expected {profile_path}.")
    from .config import parse_yaml

    data = parse_yaml(profile_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError(f"Profile {profile} must contain a mapping.")
    return data


def update_profile_placeholders(root: Path, config: dict) -> None:
    """Apply profile scope and sensitivity defaults to page templates.

    Args:
        root: Vault root path.
        config: Loaded and merged vault configuration.
    """

    scope = config["vault"]["scope"]
    sensitivity = config.get("memory", {}).get("default_sensitivity", "private")
    for path in (root / "templates").glob("*.md"):
        text = path.read_text(encoding="utf-8")
        text = text.replace("scope: personal", f"scope: {scope}")
        text = text.replace("scope: general", f"scope: {scope}")
        text = text.replace("sensitivity: private", f"sensitivity: {sensitivity}")
        path.write_text(text, encoding="utf-8")
