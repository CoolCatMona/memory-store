from __future__ import annotations

import shutil
from pathlib import Path

from .config import deep_merge, dump_yaml, load_profile, parse_yaml
from .gitops import init_repo, install_hooks, run_git
from .markdown import slugify


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def scaffold_vault(
    path: str | Path,
    profile: str,
    name: str | None = None,
    init_git: bool = True,
    install_git_hooks: bool = True,
    initial_commit: bool = False,
) -> Path:
    root = Path(path).resolve()
    template = project_root() / "memory_template" / "default"
    if not template.exists():
        raise RuntimeError(f"Missing template directory: {template}")
    root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(template, root, dirs_exist_ok=True)

    profile_data = load_profile(project_root(), profile)
    config_path = root / "memory.yaml"
    base_config = parse_yaml(config_path.read_text(encoding="utf-8"))
    config = deep_merge(base_config, profile_data)
    config["vault"]["profile"] = profile
    config["vault"]["scope"] = profile_data.get("vault", {}).get("scope", profile)
    config["vault"]["name"] = name or f"{profile.title()} Memory"
    config["vault"]["id"] = f"{slugify(config['vault']['name'])}_{profile}"
    config_path.write_text(dump_yaml(config), encoding="utf-8")

    update_profile_placeholders(root, config)
    for subdir in [".generated/indexes", ".generated/cache", ".generated/reports"]:
        (root / subdir).mkdir(parents=True, exist_ok=True)

    if init_git and config.get("git", {}).get("initialize_repo", True):
        init_repo(root, str(config.get("git", {}).get("default_branch", "main")))
        if install_git_hooks and config.get("git", {}).get("install_hooks", True):
            install_hooks(root)
        if initial_commit:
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


def update_profile_placeholders(root: Path, config: dict) -> None:
    scope = config["vault"]["scope"]
    sensitivity = config.get("memory", {}).get("default_sensitivity", "private")
    for path in (root / "templates").glob("*.md"):
        text = path.read_text(encoding="utf-8")
        text = text.replace("scope: personal", f"scope: {scope}")
        text = text.replace("sensitivity: private", f"sensitivity: {sensitivity}")
        path.write_text(text, encoding="utf-8")
