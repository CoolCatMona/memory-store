from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from .config import load_config, to_posix_path
from .gitops import generated_staged_files, raw_staged_modifications, staged_files
from .markdown import extract_links, read_markdown
from .security import is_cross_vault_reference, is_denied_path, scan_file_for_secrets

REQUIRED_FILES = [
    "README.md",
    "AGENTS.md",
    "MEMORY_POLICY.md",
    "memory.yaml",
    "index.md",
    "log.md",
    "CHANGELOG.md",
    ".gitignore",
]

REQUIRED_DIRS = [
    "raw/chats",
    "raw/meetings",
    "raw/documents",
    "raw/articles",
    "raw/imports",
    "inbox/unprocessed",
    "inbox/candidates",
    "inbox/proposed-patches",
    "wiki/concepts",
    "wiki/decisions",
    "wiki/people",
    "wiki/projects",
    "wiki/systems",
    "wiki/preferences",
    "wiki/questions",
    "wiki/summaries",
    "registry",
    "templates",
    ".memory/schema",
    ".memory/hooks",
    ".memory/prompts",
]

REQUIRED_WIKI_FIELDS = [
    "id",
    "type",
    "scope",
    "title",
    "status",
    "created",
    "updated",
    "last_verified",
    "confidence",
    "sensitivity",
    "sources",
]

REQUIRED_SOURCE_FIELDS = [
    "id",
    "type",
    "scope",
    "source_type",
    "title",
    "created",
    "imported_at",
    "sensitivity",
    "hash",
    "origin",
    "related_pages",
]

VALID_SCOPES = {"personal", "work", "client", "research"}
VALID_TYPES = {
    "source",
    "concept",
    "decision",
    "person",
    "project",
    "system",
    "preference",
    "question",
    "summary",
    "contradiction",
    "candidate",
}
VALID_STATUSES = {
    "active",
    "draft",
    "candidate",
    "superseded",
    "deprecated",
    "archived",
    "unresolved",
    "resolved",
    "proposed",
    "paused",
    "completed",
    "blocked",
}
VALID_CONFIDENCE = {"low", "medium", "high", "unknown"}
VALID_SENSITIVITY = {"public", "private", "internal", "confidential", "restricted"}


@dataclass
class Finding:
    code: str
    path: str
    message: str


@dataclass
class ValidationReport:
    errors: list[Finding] = field(default_factory=list)
    warnings: list[Finding] = field(default_factory=list)

    @property
    def status(self) -> str:
        return "fail" if self.errors else "pass"

    def error(self, code: str, path: str, message: str) -> None:
        self.errors.append(Finding(code, path, message))

    def warning(self, code: str, path: str, message: str) -> None:
        self.warnings.append(Finding(code, path, message))

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "errors": [finding.__dict__ for finding in self.errors],
            "warnings": [finding.__dict__ for finding in self.warnings],
        }


def validate_vault(vault_path: str | Path, changed_only: bool = False, strict: bool = False, write_report: bool = True) -> dict[str, Any]:
    root = Path(vault_path).resolve()
    report = ValidationReport()
    config: dict[str, Any] = {}
    try:
        config = load_config(root)
    except Exception as exc:  # noqa: BLE001 - actionable validation error
        report.error("invalid_config", "memory.yaml", str(exc))

    check_structure(root, report)
    denied_paths = config.get("access", {}).get("denied_paths", []) if config else []

    for status, path in staged_files(root):
        if is_denied_path(path, denied_paths):
            report.error("denied_path_staged", path, f"Staged path is denied by memory.yaml ({status}).")
        staged_path = root / path
        if staged_path.is_file() and not path.startswith(".git/"):
            for code in scan_file_for_secrets(staged_path):
                report.error("secret_pattern", path, f"Potential secret matched pattern: {code}.")

    for path in generated_staged_files(root):
        report.error("generated_staged", path, "Generated files must not be committed.")

    for path in raw_staged_modifications(root):
        report.error("raw_modified", path, "Existing raw files must not be modified without an explicit override.")

    files = markdown_files_to_validate(root, changed_only)
    for path in files:
        rel = to_posix_path(path.relative_to(root))
        if is_denied_path(rel, denied_paths):
            report.error("denied_path", rel, "Denied paths cannot be validated or indexed.")
            continue
        for code in scan_file_for_secrets(path):
            report.error("secret_pattern", rel, f"Potential secret matched pattern: {code}.")
        if rel.startswith("wiki/"):
            validate_wiki_page(root, rel, config, report, strict)
        elif rel.startswith("raw/"):
            validate_source_page(root, rel, config, report)
        elif rel.startswith("inbox/candidates/"):
            validate_candidate_page(root, rel, config, report)

    if write_report:
        reports_dir = root / ".generated" / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        (reports_dir / "lint-report.json").write_text(json.dumps(report.as_dict(), indent=2), encoding="utf-8")
    return report.as_dict()


def check_structure(root: Path, report: ValidationReport) -> None:
    for file_path in REQUIRED_FILES:
        if not (root / file_path).is_file():
            report.error("missing_file", file_path, f"Required file is missing: {file_path}")
    for dir_path in REQUIRED_DIRS:
        if not (root / dir_path).is_dir():
            report.error("missing_directory", dir_path, f"Required directory is missing: {dir_path}")


def markdown_files_to_validate(root: Path, changed_only: bool) -> list[Path]:
    if changed_only:
        staged = [root / path for _, path in staged_files(root) if path.endswith(".md")]
        if staged:
            return [path for path in staged if path.exists()]
    files: list[Path] = []
    for base in ["wiki", "raw", "inbox/candidates"]:
        folder = root / base
        if folder.exists():
            files.extend(path for path in folder.rglob("*.md") if path.name.upper() != "README.MD")
    return files


def validate_wiki_page(root: Path, rel: str, config: dict[str, Any], report: ValidationReport, strict: bool) -> None:
    frontmatter, body = read_markdown(root / rel)
    if not frontmatter:
        report.error("missing_frontmatter", rel, "Durable wiki pages require YAML frontmatter.")
        return
    check_required_fields(frontmatter, REQUIRED_WIKI_FIELDS, rel, report)
    check_common_frontmatter(frontmatter, rel, config, report)
    page_type = frontmatter.get("type")
    sources = frontmatter.get("sources") or []
    status = frontmatter.get("status")
    if page_type == "decision":
        for field_name in ["owners", "sources", "supersedes", "superseded_by"]:
            if field_name not in frontmatter:
                report.error("missing_decision_field", rel, f"Decision page is missing `{field_name}`.")
        if config.get("vault", {}).get("scope") == "work" and status not in {"draft", "candidate"}:
            if not frontmatter.get("owners"):
                report.error("missing_decision_owner", rel, "Active work decisions require at least one owner.")
            if not sources:
                report.error("missing_decision_source", rel, "Active work decisions require at least one source.")
            for field_name in ["created", "updated", "status"]:
                if not frontmatter.get(field_name):
                    report.error("missing_decision_field", rel, f"Active work decision is missing `{field_name}`.")
        required_sections = ["## Decision", "## Rationale", "## Consequences", "## Sources", "## Open questions"]
        for section in required_sections:
            if section not in body:
                report.error("missing_decision_section", rel, f"Decision page is missing `{section}`.")
    if status not in {"draft", "candidate"} and config.get("memory", {}).get("require_sources_for_facts", True) and not sources:
        report.error("missing_source", rel, "Durable factual page has no sources.")
    for source in sources:
        check_source_reference(root, rel, source, config, report)
    for link in extract_links(body):
        target = link["target"]
        if is_cross_vault_reference(target):
            report.error("cross_vault_link", rel, f"Cross-vault link is not allowed: {target}")
        if link["type"] == "markdown" and not (root / target).exists():
            (report.error if strict else report.warning)("broken_link", rel, f"Link target does not exist: {target}")
    review_after = frontmatter.get("review_after")
    if review_after and isinstance(review_after, str):
        try:
            if date.fromisoformat(review_after) < date.today():
                report.warning("stale_page", rel, "review_after is in the past.")
        except ValueError:
            report.warning("invalid_review_after", rel, "review_after should be an ISO date or null.")


def validate_source_page(root: Path, rel: str, config: dict[str, Any], report: ValidationReport) -> None:
    frontmatter, _ = read_markdown(root / rel)
    if not frontmatter:
        report.error("missing_frontmatter", rel, "Raw source files require source frontmatter.")
        return
    check_required_fields(frontmatter, REQUIRED_SOURCE_FIELDS, rel, report)
    if frontmatter.get("type") != "source":
        report.error("invalid_source_type", rel, "Raw source frontmatter must use type: source.")
    check_common_frontmatter(frontmatter, rel, config, report, source=True)


def validate_candidate_page(root: Path, rel: str, config: dict[str, Any], report: ValidationReport) -> None:
    frontmatter, _ = read_markdown(root / rel)
    if not frontmatter:
        report.error("missing_frontmatter", rel, "Candidate memory files require frontmatter.")
        return
    for field_name in ["id", "scope", "type", "created", "sources", "status"]:
        if field_name not in frontmatter:
            report.error("missing_field", rel, f"Candidate file is missing `{field_name}`.")
    check_common_frontmatter(frontmatter, rel, config, report, candidate=True)


def check_required_fields(frontmatter: dict[str, Any], required: list[str], rel: str, report: ValidationReport) -> None:
    for field_name in required:
        if field_name not in frontmatter:
            report.error("missing_field", rel, f"Missing required frontmatter field `{field_name}`.")


def check_common_frontmatter(
    frontmatter: dict[str, Any],
    rel: str,
    config: dict[str, Any],
    report: ValidationReport,
    source: bool = False,
    candidate: bool = False,
) -> None:
    scope = frontmatter.get("scope")
    config_scope = config.get("vault", {}).get("scope")
    if scope and scope not in VALID_SCOPES:
        report.error("invalid_scope", rel, f"Invalid scope `{scope}`.")
    if scope and config_scope and scope != config_scope:
        report.error("scope_mismatch", rel, f"Page scope `{scope}` does not match vault scope `{config_scope}`.")
    page_type = frontmatter.get("type")
    if page_type and page_type not in VALID_TYPES:
        report.error("invalid_type", rel, f"Invalid page type `{page_type}`.")
    status = frontmatter.get("status")
    if status and status not in VALID_STATUSES:
        report.error("invalid_status", rel, f"Invalid status `{status}`.")
    confidence = frontmatter.get("confidence")
    if not source and not candidate and confidence and confidence not in VALID_CONFIDENCE:
        report.error("invalid_confidence", rel, f"Invalid confidence `{confidence}`.")
    sensitivity = frontmatter.get("sensitivity")
    if sensitivity and sensitivity not in VALID_SENSITIVITY:
        report.error("invalid_sensitivity", rel, f"Invalid sensitivity `{sensitivity}`.")
    if config.get("vault", {}).get("scope") == "work" and not sensitivity:
        report.error("missing_sensitivity", rel, "Work pages require a sensitivity label.")


def check_source_reference(root: Path, rel: str, source: Any, config: dict[str, Any], report: ValidationReport) -> None:
    if not isinstance(source, str):
        report.error("invalid_source", rel, "Sources must be path strings.")
        return
    if is_cross_vault_reference(source):
        report.error("cross_vault_source", rel, f"Cross-vault source is not allowed: {source}")
        return
    denied_paths = config.get("access", {}).get("denied_paths", [])
    if is_denied_path(source, denied_paths):
        report.error("denied_source", rel, f"Source path is denied by policy: {source}")
        return
    if not (root / source).exists():
        report.error("missing_source_file", rel, f"Referenced source does not exist: {source}")
