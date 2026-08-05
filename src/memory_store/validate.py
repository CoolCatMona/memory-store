"""Vault validation rules for structure, frontmatter, links, paths, and known secrets."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any

from .config import load_config, to_posix_path
from .gitops import generated_staged_files, raw_staged_modifications, staged_files
from .markdown import extract_links, read_markdown
from .relationships import PREDICATE_RE, relationship_details, relationship_identity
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
    ".gitattributes",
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
RELATIONSHIP_REVIEW_STATUSES = {"linked", "no_supported_relationship", "pending"}
RELATIONSHIP_REVIEW_FIELDS = {"status", "reviewed_at", "reason"}


@dataclass
class Finding:
    """A validation finding."""

    code: str
    path: str
    message: str


@dataclass
class ValidationReport:
    """Accumulated validation report."""

    errors: list[Finding] = field(default_factory=list)
    warnings: list[Finding] = field(default_factory=list)

    @property
    def status(self) -> str:
        """Return pass/fail status for the report."""
        return "fail" if self.errors else "pass"

    def error(self, code: str, path: str, message: str) -> None:
        """Add an error finding.

        Args:
            code: Machine-readable finding code.
            path: Vault-relative path.
            message: Human-readable explanation.
        """
        self.errors.append(Finding(code, path, message))

    def warning(self, code: str, path: str, message: str) -> None:
        """Add a warning finding.

        Args:
            code: Machine-readable finding code.
            path: Vault-relative path.
            message: Human-readable explanation.
        """
        self.warnings.append(Finding(code, path, message))

    def as_dict(self) -> dict[str, Any]:
        """Serialize the report.

        Returns:
            Dictionary representation of errors, warnings, and status.
        """
        return {
            "status": self.status,
            "errors": [finding.__dict__ for finding in self.errors],
            "warnings": [finding.__dict__ for finding in self.warnings],
        }


def validate_vault(
    vault_path: str | Path,
    changed_only: bool = False,
    strict: bool = False,
    write_report: bool = True,
    paths: list[str] | None = None,
) -> dict[str, Any]:
    """Validate a memory vault.

    Args:
        vault_path: Path to the memory vault.
        changed_only: Whether to validate staged Markdown files only when possible.
        strict: Whether warnings such as broken links should become errors.
        write_report: Whether to write a generated lint report.
        paths: Optional vault-relative paths to validate instead of scanning every memory page.

    Returns:
        Validation report dictionary.
    """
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

    files = markdown_files_to_validate(root, changed_only, paths)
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
    """Check required vault files and directories.

    Args:
        root: Resolved vault root.
        report: Report to update.
    """
    for file_path in REQUIRED_FILES:
        if not (root / file_path).is_file():
            report.error("missing_file", file_path, f"Required file is missing: {file_path}")
    for dir_path in REQUIRED_DIRS:
        if not (root / dir_path).is_dir():
            report.error("missing_directory", dir_path, f"Required directory is missing: {dir_path}")


def markdown_files_to_validate(root: Path, changed_only: bool, paths: list[str] | None = None) -> list[Path]:
    """Select Markdown files that should be validated.

    Args:
        root: Resolved vault root.
        changed_only: Whether to prefer staged Markdown files.
        paths: Optional vault-relative paths to validate.

    Returns:
        Markdown file paths to validate.
    """
    if paths is not None:
        selected: list[Path] = []
        seen: set[str] = set()
        for item in paths:
            rel = to_posix_path(item)
            if rel in seen:
                continue
            seen.add(rel)
            if not is_validatable_markdown_path(rel):
                continue
            path = root / rel
            if path.exists():
                selected.append(path)
        return selected
    if changed_only:
        staged_markdown = [path for _, path in staged_files(root) if PurePosixPath(path).suffix.lower() == ".md"]
        if staged_markdown:
            return [
                root / path
                for path in staged_markdown
                if is_validatable_markdown_path(path) and (root / path).exists()
            ]
    files: list[Path] = []
    for base in ["wiki", "raw", "inbox/candidates"]:
        folder = root / base
        if folder.exists():
            files.extend(
                path
                for path in folder.rglob("*.md")
                if is_validatable_markdown_path(to_posix_path(path.relative_to(root)))
            )
    return files


def is_validatable_markdown_path(path: str) -> bool:
    """Return whether a vault-relative path is a memory page to validate.

    Args:
        path: Vault-relative path using either platform's separators.

    Returns:
        ``True`` for non-README Markdown pages in validated vault areas.
    """

    rel = PurePosixPath(to_posix_path(path))
    if rel.suffix.lower() != ".md" or rel.name.upper() == "README.MD":
        return False
    parts = rel.parts
    return bool(parts) and (parts[0] in {"wiki", "raw"} or parts[:2] == ("inbox", "candidates"))


def validate_wiki_page(root: Path, rel: str, config: dict[str, Any], report: ValidationReport, strict: bool) -> None:
    """Validate a durable wiki page.

    Args:
        root: Resolved vault root.
        rel: Vault-relative page path.
        config: Loaded vault configuration.
        report: Report to update.
        strict: Whether warnings such as broken links should become errors.
    """
    frontmatter, body = read_markdown(root / rel)
    if not frontmatter:
        report.error("missing_frontmatter", rel, "Durable wiki pages require YAML frontmatter.")
        return
    check_required_fields(frontmatter, REQUIRED_WIKI_FIELDS, rel, report)
    check_common_frontmatter(frontmatter, rel, config, report)
    check_relationships(root, frontmatter, rel, config, report)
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
    """Validate a raw source page.

    Args:
        root: Resolved vault root.
        rel: Vault-relative source path.
        config: Loaded vault configuration.
        report: Report to update.
    """
    frontmatter, _ = read_markdown(root / rel)
    if not frontmatter:
        report.error("missing_frontmatter", rel, "Raw source files require source frontmatter.")
        return
    check_required_fields(frontmatter, REQUIRED_SOURCE_FIELDS, rel, report)
    if frontmatter.get("type") != "source":
        report.error("invalid_source_type", rel, "Raw source frontmatter must use type: source.")
    check_common_frontmatter(frontmatter, rel, config, report, source=True)
    check_relationships(root, frontmatter, rel, config, report)


def validate_candidate_page(root: Path, rel: str, config: dict[str, Any], report: ValidationReport) -> None:
    """Validate a candidate memory page.

    Args:
        root: Resolved vault root.
        rel: Vault-relative candidate path.
        config: Loaded vault configuration.
        report: Report to update.
    """
    frontmatter, _ = read_markdown(root / rel)
    if not frontmatter:
        report.error("missing_frontmatter", rel, "Candidate memory files require frontmatter.")
        return
    for field_name in ["id", "scope", "type", "created", "sources", "status"]:
        if field_name not in frontmatter:
            report.error("missing_field", rel, f"Candidate file is missing `{field_name}`.")
    check_common_frontmatter(frontmatter, rel, config, report, candidate=True)
    check_relationships(root, frontmatter, rel, config, report)


def check_required_fields(frontmatter: dict[str, Any], required: list[str], rel: str, report: ValidationReport) -> None:
    """Check required frontmatter keys.

    Args:
        frontmatter: Parsed YAML frontmatter.
        required: Required field names.
        rel: Vault-relative page path.
        report: Report to update.
    """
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
    """Check fields shared across page types.

    Args:
        frontmatter: Parsed YAML frontmatter.
        rel: Vault-relative page path.
        config: Loaded vault configuration.
        report: Report to update.
        source: Whether the page is a raw source.
        candidate: Whether the page is a candidate page.
    """
    scope = frontmatter.get("scope")
    config_scope = config.get("vault", {}).get("scope")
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
    check_relationship_review(frontmatter, rel, report)


def normalize_relationship_review(value: Any) -> dict[str, Any]:
    """Return validated relationship-review metadata in a stable field order.

    Args:
        value: Relationship-review metadata from frontmatter or a structured proposal.

    Returns:
        Normalized metadata with an optional reason.

    Raises:
        ValueError: If the metadata has an invalid shape or value.
    """

    if not isinstance(value, dict):
        raise ValueError("`relationship_review` must be a mapping.")
    unexpected = sorted(set(value) - RELATIONSHIP_REVIEW_FIELDS)
    if unexpected:
        fields = ", ".join(unexpected)
        raise ValueError(f"`relationship_review` has unsupported fields: {fields}.")
    missing = [field for field in ("status", "reviewed_at") if field not in value]
    if missing:
        fields = ", ".join(missing)
        raise ValueError(f"`relationship_review` is missing required fields: {fields}.")

    status = value.get("status")
    if status not in RELATIONSHIP_REVIEW_STATUSES:
        choices = ", ".join(sorted(RELATIONSHIP_REVIEW_STATUSES))
        raise ValueError(f"`relationship_review.status` must be one of: {choices}.")

    reviewed_at = value.get("reviewed_at")
    if reviewed_at is not None:
        if not isinstance(reviewed_at, str):
            raise ValueError("`relationship_review.reviewed_at` must be an ISO date or null.")
        try:
            date.fromisoformat(reviewed_at)
        except ValueError as exc:
            raise ValueError("`relationship_review.reviewed_at` must be an ISO date or null.") from exc
    if status != "pending" and reviewed_at is None:
        raise ValueError("A completed relationship review requires `reviewed_at`.")

    normalized: dict[str, Any] = {"status": status, "reviewed_at": reviewed_at}
    if "reason" in value:
        reason = value.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("`relationship_review.reason` must be a non-empty string when supplied.")
        normalized["reason"] = reason.strip()
    return normalized


def check_relationship_review(frontmatter: dict[str, Any], rel: str, report: ValidationReport) -> None:
    """Validate optional page-level relationship-review metadata.

    Args:
        frontmatter: Parsed page frontmatter.
        rel: Vault-relative page path.
        report: Report to update.
    """

    if "relationship_review" not in frontmatter:
        return
    try:
        normalize_relationship_review(frontmatter["relationship_review"])
    except ValueError as exc:
        report.error("invalid_relationship_review", rel, str(exc))


def check_relationships(
    root: Path,
    frontmatter: dict[str, Any],
    rel: str,
    config: dict[str, Any],
    report: ValidationReport,
) -> None:
    """Validate explicit subject-predicate-object relationship entries."""

    relationships = frontmatter.get("relationships")
    if relationships is None:
        return
    if not isinstance(relationships, list):
        report.error("invalid_relationships", rel, "`relationships` must be a list of predicate/target mappings.")
        return

    denied_paths = config.get("access", {}).get("denied_paths", [])
    seen: set[tuple[str, ...]] = set()
    for index, item in enumerate(relationships):
        field = f"relationships[{index}]"
        if not isinstance(item, dict):
            report.error("invalid_relationship", rel, f"`{field}` must contain `predicate` and `target`.")
            continue
        predicate = item.get("predicate")
        target = item.get("target")
        if not isinstance(predicate, str) or not PREDICATE_RE.fullmatch(predicate):
            report.error(
                "invalid_relationship_predicate",
                rel,
                f"`{field}.predicate` must use UPPER_SNAKE_CASE, for example `IS_FOR`.",
            )
            continue
        if not isinstance(target, str) or not target.strip():
            report.error("invalid_relationship_target", rel, f"`{field}.target` must be a page id or vault-relative path.")
            continue
        try:
            details = relationship_details(item)
        except ValueError as exc:
            report.error("invalid_relationship_detail", rel, f"`{field}` is invalid: {exc}")
            continue
        target = to_posix_path(target.strip())
        if is_cross_vault_reference(target):
            report.error("cross_vault_relationship", rel, f"Relationship target escapes the vault: {target}")
            continue
        if is_denied_path(target, denied_paths):
            report.error("denied_relationship", rel, f"Relationship target is denied by policy: {target}")
            continue
        if "/" in target:
            if not target.startswith(("wiki/", "raw/", "inbox/candidates/")) or not target.endswith(".md"):
                report.error(
                    "invalid_relationship_target",
                    rel,
                    f"Relationship paths must point to a Markdown page under wiki/, raw/, or inbox/candidates/: {target}",
                )
                continue
            if not (root / target).is_file():
                report.error("missing_relationship_target", rel, f"Relationship target does not exist: {target}")
        evidence = details.get("evidence")
        if evidence:
            evidence_path = to_posix_path(evidence).removeprefix("./")
            if not evidence_path.startswith("raw/"):
                report.error("invalid_relationship_evidence", rel, f"`{field}.evidence` must point to a source under raw/.")
            else:
                check_source_reference(root, rel, evidence_path, config, report)
        key = relationship_identity({"predicate": predicate, "target": target, **details})
        if key in seen:
            report.warning("duplicate_relationship", rel, f"Duplicate relationship `{predicate}` -> `{target}`.")
        seen.add(key)


def check_source_reference(root: Path, rel: str, source: Any, config: dict[str, Any], report: ValidationReport) -> None:
    """Validate one source reference.

    Args:
        root: Resolved vault root.
        rel: Vault-relative page path that references the source.
        source: Source reference value.
        config: Loaded vault configuration.
        report: Report to update.
    """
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
