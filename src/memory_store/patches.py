from __future__ import annotations

import json
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import dump_yaml, load_config, parse_yaml, to_posix_path
from .gitops import GitError, apply_diff, commit_paths, is_git_repo, porcelain_paths, run_git
from .indexer import rebuild_index
from .markdown import slugify
from .security import is_cross_vault_reference, is_denied_path, is_generated_path, scan_text_for_secrets
from .validate import validate_vault


def create_patch(
    vault_path: str | Path,
    summary: str,
    sources: list[str] | None = None,
    diff_text: str = "",
    rationale: str = "",
    risk_level: str = "medium",
) -> dict[str, Any]:
    root = Path(vault_path).resolve()
    config = load_config(root)
    now = datetime.now(timezone.utc)
    patch_id = f"patch_{now.strftime('%Y_%m_%d_%H%M%S')}_{slugify(summary)}"
    patch_dir = root / "inbox" / "proposed-patches" / patch_id
    patch_dir.mkdir(parents=True, exist_ok=False)
    files_changed = files_from_diff(diff_text)
    patch_yaml = {
        "patch_id": patch_id,
        "created": now.isoformat(),
        "created_by": "agent",
        "scope": config["vault"]["scope"],
        "risk_level": risk_level,
        "summary": summary,
        "sources": sources or [],
        "files_changed": files_changed,
        "validation_status": "pending",
        "requires_user_approval": True,
    }
    (patch_dir / "patch.yaml").write_text(dump_yaml(patch_yaml), encoding="utf-8")
    (patch_dir / "rationale.md").write_text(rationale or f"# Rationale\n\n{summary}\n", encoding="utf-8")
    (patch_dir / "changes.diff").write_text(diff_text, encoding="utf-8")
    (patch_dir / "validation.json").write_text(json.dumps({"status": "pending"}, indent=2), encoding="utf-8")
    return {"status": "ok", "patch_id": patch_id, "path": to_posix_path(patch_dir.relative_to(root))}


def validate_patch(vault_path: str | Path, patch_id: str, check_apply: bool = True) -> dict[str, Any]:
    root = Path(vault_path).resolve()
    config = load_config(root)
    patch_dir = root / "inbox" / "proposed-patches" / patch_id
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    if not patch_dir.exists():
        raise FileNotFoundError(patch_id)
    required = ["patch.yaml", "rationale.md", "changes.diff", "validation.json"]
    for name in required:
        if not (patch_dir / name).exists():
            errors.append({"code": "missing_patch_file", "path": to_posix_path(patch_dir / name), "message": f"Missing {name}."})
    patch_data: dict[str, Any] = {}
    patch_yaml_path = patch_dir / "patch.yaml"
    if patch_yaml_path.exists():
        parsed = parse_yaml(patch_yaml_path.read_text(encoding="utf-8"))
        if isinstance(parsed, dict):
            patch_data = parsed
    diff_text = (patch_dir / "changes.diff").read_text(encoding="utf-8") if (patch_dir / "changes.diff").exists() else ""
    for code in scan_text_for_secrets(diff_text):
        errors.append({"code": "secret_pattern", "path": "changes.diff", "message": f"Potential secret matched pattern: {code}."})
    diff_files = files_from_diff(diff_text)
    metadata_files = patch_data.get("files_changed") or []
    files_changed = sorted(set(diff_files) | set(metadata_files))
    if metadata_files and sorted(metadata_files) != diff_files:
        warnings.append(
            {
                "code": "files_changed_mismatch",
                "path": "patch.yaml",
                "message": "patch.yaml files_changed did not match paths derived from changes.diff.",
            }
        )
    for rel in files_changed:
        if is_cross_vault_reference(rel):
            errors.append({"code": "cross_vault_path", "path": rel, "message": "Patch references a cross-vault path."})
        if is_generated_path(rel):
            errors.append({"code": "generated_path", "path": rel, "message": "Patch must not change generated files."})
        if is_denied_path(rel, config.get("access", {}).get("denied_paths", [])):
            errors.append({"code": "denied_path", "path": rel, "message": "Patch references a denied path."})
        if rel.startswith("raw/") and (root / rel).exists():
            errors.append({"code": "raw_edit", "path": rel, "message": "Patch must not edit an existing raw file without override."})
    if check_apply and diff_text.strip() and is_git_repo(root):
        try:
            apply_diff(root, diff_text, check_only=True)
        except GitError as exc:
            errors.append({"code": "diff_apply_failed", "path": "changes.diff", "message": str(exc)})
    if check_apply and diff_text.strip() and not errors:
        patched_report = validate_patched_result(root, diff_text)
        if patched_report["status"] != "pass":
            for error in patched_report["errors"]:
                errors.append(
                    {
                        "code": f"patched_{error.get('code', 'validation_error')}",
                        "path": error.get("path", ""),
                        "message": error.get("message", "Patched vault validation failed."),
                    }
                )
    status = "fail" if errors else "pass"
    result = {"status": status, "errors": errors, "warnings": warnings}
    (patch_dir / "validation.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    patch_data["validation_status"] = status
    patch_yaml_path.write_text(dump_yaml(patch_data), encoding="utf-8")
    return result


def apply_patch(vault_path: str | Path, patch_id: str, create_branch: bool = True) -> dict[str, Any]:
    root = Path(vault_path).resolve()
    config = load_config(root)
    if is_git_repo(root):
        unrelated = unrelated_dirty_paths(root, patch_id)
        if unrelated:
            return {
                "status": "fail",
                "errors": [
                    {
                        "code": "dirty_working_tree",
                        "path": ", ".join(unrelated),
                        "message": "Apply patch requires no unrelated working tree changes.",
                    }
                ],
            }
    validation = validate_patch(root, patch_id)
    if validation["status"] != "pass":
        return {"status": "fail", "errors": validation["errors"]}
    patch_dir = root / "inbox" / "proposed-patches" / patch_id
    patch_data = parse_yaml((patch_dir / "patch.yaml").read_text(encoding="utf-8"))
    diff_text = (patch_dir / "changes.diff").read_text(encoding="utf-8")
    files_changed = files_from_diff(diff_text)
    if is_git_repo(root) and create_branch:
        branch_name = f"memory/{patch_id}"
        run_git(root, ["checkout", "-B", branch_name])
    if diff_text.strip():
        apply_diff(root, diff_text, check_only=False)
    full_validation = validate_vault(root)
    if full_validation["status"] != "pass":
        if is_git_repo(root) and diff_text.strip():
            try:
                apply_diff(root, diff_text, check_only=False, reverse=True)
            except GitError:
                pass
        return {"status": "fail", "errors": full_validation["errors"]}
    rebuild_index(root)
    commit_hash = None
    log_commit_hash = None
    if is_git_repo(root):
        message = f"memory({config['vault']['scope']}): {patch_data.get('summary', patch_id)}"
        patch_files = patch_metadata_files(root, patch_id)
        commit_hash = commit_paths(root, sorted(set(files_changed + patch_files)), message)
        log_entry = format_log_entry(patch_id, patch_data, commit_hash)
        with (root / "log.md").open("a", encoding="utf-8") as handle:
            handle.write(log_entry)
        log_commit_hash = commit_paths(root, ["log.md"], f"memory({config['vault']['scope']}): log {patch_id}")
    else:
        log_entry = format_log_entry(patch_id, patch_data, None)
        with (root / "log.md").open("a", encoding="utf-8") as handle:
            handle.write(log_entry)
    return {
        "status": "ok",
        "patch_id": patch_id,
        "commit": commit_hash,
        "log_commit": log_commit_hash,
        "rollback": rollback_instruction(commit_hash, log_commit_hash),
    }


def files_from_diff(diff_text: str) -> list[str]:
    files: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            files.append(line[6:].strip())
        elif line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4 and parts[3].startswith("b/"):
                files.append(parts[3][2:])
    return sorted(set(files))


def validate_patched_result(root: Path, diff_text: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        temp_root = Path(tmp) / "vault"
        ignore = shutil.ignore_patterns(".git", ".generated", "__pycache__")
        shutil.copytree(root, temp_root, ignore=ignore)
        apply_diff(temp_root, diff_text, check_only=False)
        return validate_vault(temp_root, write_report=False)


def unrelated_dirty_paths(root: Path, patch_id: str) -> list[str]:
    allowed_prefix = f"inbox/proposed-patches/{patch_id}/"
    unrelated: list[str] = []
    for path in porcelain_paths(root):
        if path.startswith(allowed_prefix):
            continue
        if path == ".generated" or path.startswith(".generated/"):
            continue
        unrelated.append(path)
    return unrelated


def patch_metadata_files(root: Path, patch_id: str) -> list[str]:
    patch_dir = root / "inbox" / "proposed-patches" / patch_id
    if not patch_dir.exists():
        return []
    return [to_posix_path(path.relative_to(root)) for path in patch_dir.rglob("*") if path.is_file()]


def rollback_instruction(commit_hash: str | None, log_commit_hash: str | None) -> str | None:
    commits = [item for item in [log_commit_hash, commit_hash] if item]
    if not commits:
        return None
    return "git revert " + " ".join(commits)


def format_log_entry(patch_id: str, patch_data: dict[str, Any], commit_hash: str | None) -> str:
    now = datetime.now(timezone.utc).isoformat()
    files_changed = patch_data.get("files_changed") or []
    sources = patch_data.get("sources") or []
    lines = [
        "",
        f"## {now} - {patch_id}",
        "",
        f"- Summary: {patch_data.get('summary', patch_id)}",
        f"- Files changed: {', '.join(files_changed) if files_changed else 'none'}",
        f"- Sources: {', '.join(sources) if sources else 'none'}",
        f"- Commit: {commit_hash or 'pending'}",
        "",
    ]
    return "\n".join(lines)
