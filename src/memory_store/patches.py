"""Patch proposal, validation, and application workflow for vault writes."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import MemoryConfigError, dump_yaml, load_config, parse_yaml, to_posix_path
from .gitops import GitError, apply_diff, commit_paths, is_git_repo, porcelain_entries, run_git
from .indexer import rebuild_index
from .locking import create_branch_on_apply, vault_operation_lock
from .markdown import read_markdown, slugify
from .observability import EventSink, OperationReporter
from .relationships import (
    RELATIONSHIP_KEYS,
    normalize_predicate,
    normalize_relationships,
    relationship_assertion_id,
    relationship_records,
)
from .security import is_cross_vault_reference, is_denied_path, is_generated_path, scan_text_for_secrets
from .validate import normalize_relationship_review, validate_vault


WIKI_FOLDERS = {
    "concept": "wiki/concepts",
    "decision": "wiki/decisions",
    "person": "wiki/people",
    "project": "wiki/projects",
    "system": "wiki/systems",
    "preference": "wiki/preferences",
    "question": "wiki/questions",
    "summary": "wiki/summaries",
    "contradiction": "wiki/questions",
}

PATCH_LIFECYCLE_STATES = {"pending", "applied", "superseded", "rejected"}


@dataclass
class PreparedDiff:
    """A diff prepared for Git application.

    Attributes:
        text: Unified Git diff text.
        files: Vault-relative changed files.
        converted: Whether the diff was converted from Codex apply_patch format.
        error: Conversion error, if conversion failed.
    """

    text: str
    files: list[str]
    converted: bool = False
    error: str | None = None


def normalize_patch_text(text: str) -> str:
    """Normalize patch text to LF line endings.

    Args:
        text: Patch or proposal text.

    Returns:
        Text with Windows and old Mac line endings converted to ``\n``.
    """

    return text.replace("\r\n", "\n").replace("\r", "\n")


def write_text_lf(path: Path, text: str) -> None:
    """Write UTF-8 text with LF line endings on every platform.

    Args:
        path: Destination file path.
        text: Text to write.
    """

    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(normalize_patch_text(text))


def append_text_lf(path: Path, text: str) -> None:
    """Append UTF-8 text with LF line endings on every platform.

    Args:
        path: Destination file path.
        text: Text to append.
    """

    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(normalize_patch_text(text))


@vault_operation_lock("proposal", "patch.propose")
def create_patch(
    vault_path: str | Path,
    summary: str,
    sources: list[str] | None = None,
    diff_text: str = "",
    rationale: str = "",
    risk_level: str = "medium",
) -> dict[str, Any]:
    """Create a reviewable patch proposal.

    Args:
        vault_path: Path to the memory vault.
        summary: Human-readable patch summary.
        sources: Source paths or references supporting the change.
        diff_text: Unified Git diff text or Codex apply_patch-style text.
        rationale: Markdown rationale text.
        risk_level: Risk label for review.

    Returns:
        Patch creation result with patch id and path.
    """
    root = Path(vault_path).resolve()
    config = load_config(root)
    now = datetime.now(timezone.utc)
    patch_id = unique_patch_id(root, f"patch_{now.strftime('%Y_%m_%d_%H%M%S')}_{slugify(summary)}")
    patch_dir = root / "inbox" / "proposed-patches" / patch_id
    patch_dir.mkdir(parents=True, exist_ok=False)
    prepared = prepare_diff(root, diff_text)
    files_changed = prepared.files
    patch_yaml = {
        "patch_id": patch_id,
        "created": now.isoformat(),
        "created_by": "agent",
        "scope": config["vault"]["scope"],
        "risk_level": risk_level,
        "summary": summary,
        "sources": sources or [],
        "files_changed": files_changed,
        "base_commit": current_head(root),
        "base_files": file_snapshots(root, files_changed),
        "validation_status": "pending",
        "lifecycle_status": "pending",
        "requires_user_approval": True,
    }
    write_text_lf(patch_dir / "patch.yaml", dump_yaml(patch_yaml))
    write_text_lf(patch_dir / "rationale.md", rationale or f"# Rationale\n\n{summary}\n")
    write_text_lf(patch_dir / "changes.diff", prepared.text)
    write_text_lf(patch_dir / "validation.json", json.dumps({"status": "pending"}, indent=2))
    write_patch_summary(patch_dir, patch_yaml)
    return {"status": "ok", "patch_id": patch_id, "path": to_posix_path(patch_dir.relative_to(root))}


@vault_operation_lock("proposal", "patch.propose-note")
def create_note_patch(
    vault_path: str | Path,
    title: str,
    content: str,
    memory_type: str,
    path: str | None = None,
    sources: list[str] | None = None,
    evidence: str | None = None,
    status: str | None = None,
    confidence: str = "medium",
    sensitivity: str | None = None,
    owners: list[str] | None = None,
    relationships: list[dict[str, Any]] | None = None,
    rationale: str = "",
    relationship_review: dict[str, Any] | None = None,
    expected_content_sha256: str | None = None,
    reject_pending_overlap: bool = False,
) -> dict[str, Any]:
    """Create and validate a structured durable-memory proposal.

    This is the normal agent write path. It builds schema-complete Markdown
    and a unified diff so callers do not need to understand the vault schema
    or author patch syntax. Durable files are still changed only by the
    separate, explicitly approved apply step.

    Args:
        vault_path: Path to the memory vault.
        title: Human-readable page title.
        content: Markdown content for the page.
        memory_type: Durable page type, such as ``project`` or ``preference``.
        path: Optional existing or new path below ``wiki/``.
        sources: Existing vault-local raw source paths.
        evidence: Optional session evidence to preserve as a proposed raw page.
        status: Optional page status. A safe valid status is selected when omitted.
        confidence: Confidence label for the durable page.
        sensitivity: Optional sensitivity label. Defaults to the vault policy.
        owners: Optional owners for decision pages.
        relationships: Optional typed relationships from this page to other pages.
        rationale: Optional proposal rationale.
        relationship_review: Optional relationship-review status, date, and reason.
        expected_content_sha256: Optional audited page hash that must still match.
        reject_pending_overlap: Whether to stop when another pending proposal targets the page.

    Returns:
        Proposal metadata and immediate validation results.

    Raises:
        ValueError: If the requested path, type, source, or status is unsafe.
    """

    root = Path(vault_path).resolve()
    config = load_config(root)
    note_type = memory_type.strip().lower()
    if note_type not in WIKI_FOLDERS:
        choices = ", ".join(sorted(WIKI_FOLDERS))
        raise ValueError(f"memory_type must be one of: {choices}.")
    title_text = title.strip()
    if not title_text:
        raise ValueError("title must not be empty.")
    if not content.strip():
        raise ValueError("content must not be empty.")

    rel = structured_note_path(root, path, note_type, title_text)
    existing_sources: list[str] = []
    existing_frontmatter: dict[str, Any] = {}
    target = root / rel
    if target.exists():
        from .markdown import read_markdown

        existing_frontmatter, _ = read_markdown(target)
        existing_type = existing_frontmatter.get("type")
        if existing_type and existing_type != note_type:
            raise ValueError(f"Existing page `{rel}` has type `{existing_type}`, not `{note_type}`.")
        existing_sources = [str(item) for item in existing_frontmatter.get("sources") or []]

    if expected_content_sha256 is not None:
        expected_hash = expected_content_sha256.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
            raise ValueError("expected_content_sha256 must contain 64 hexadecimal characters.")
        if not target.is_file():
            raise ValueError("expected_content_sha256 requires an existing target page.")
        current_hash = hashlib.sha256(target.read_bytes()).hexdigest()
        if current_hash != expected_hash:
            raise ValueError(f"Audited page `{rel}` changed. Run the relationship audit again.")
    if reject_pending_overlap:
        overlaps = overlapping_pending_patches(root, "", [rel])
        if overlaps:
            joined = ", ".join(overlaps)
            raise ValueError(f"Pending proposals already target `{rel}`: {joined}.")

    source_paths = normalize_source_paths(root, [*existing_sources, *(sources or [])])
    evidence_diff = ""
    evidence_rel = ""
    if evidence and evidence.strip():
        evidence_rel, evidence_diff = proposed_evidence_diff(root, rel, title_text, evidence, config)
        source_paths.append(evidence_rel)
    source_paths = list(dict.fromkeys(source_paths))

    requested_status = status.strip().lower() if status else None
    page_status = requested_status or ("active" if source_paths else "draft")
    if page_status not in {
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
    }:
        raise ValueError(f"Unsupported status: {page_status}.")
    require_sources = config.get("memory", {}).get("require_sources_for_facts", True)
    if requested_status and page_status not in {"draft", "candidate"} and require_sources and not source_paths:
        raise ValueError("Active durable memory requires a vault-local source or evidence. Omit status to create a draft instead.")
    owner_list = list(dict.fromkeys(item.strip() for item in owners or [] if item.strip()))
    if note_type == "decision" and config.get("vault", {}).get("scope") == "work" and page_status not in {"draft", "candidate"} and not owner_list:
        raise ValueError("Active work decisions require at least one owner. Omit status to create a draft instead.")
    existing_relationships = normalize_relationships(existing_frontmatter.get("relationships") or [])
    requested_relationships = normalize_relationships(relationships or [])
    if evidence_rel:
        requested_relationships = [
            {
                **relationship,
                **({"evidence": evidence_rel} if relationship.get("statement") and not relationship.get("evidence") else {}),
            }
            for relationship in requested_relationships
        ]
    relationship_list = merge_note_relationships(rel, existing_relationships, requested_relationships)
    validate_note_relationship_targets(root, relationship_list, config, rel, pending_paths={evidence_rel} if evidence_rel else set())
    review_metadata = normalize_relationship_review(relationship_review) if relationship_review is not None else None
    if not target.exists() and review_metadata is None:
        review_metadata = {"status": "pending", "reviewed_at": None}

    now = datetime.now(timezone.utc)
    date_text = now.date().isoformat()
    frontmatter = dict(existing_frontmatter)
    frontmatter.update(
        {
            "id": frontmatter.get("id") or f"{note_type}_{slugify(title_text)}",
            "type": note_type,
            "scope": config["vault"]["scope"],
            "status": page_status,
            "title": title_text,
            "created": frontmatter.get("created") or date_text,
            "updated": date_text,
            "last_verified": date_text,
            "confidence": confidence,
            "sensitivity": sensitivity or frontmatter.get("sensitivity") or config.get("memory", {}).get("default_sensitivity", "private"),
            "sources": source_paths,
            "relationships": relationship_list,
            "review_after": frontmatter.get("review_after"),
        }
    )
    if review_metadata is not None:
        frontmatter["relationship_review"] = review_metadata
    if note_type == "decision":
        frontmatter["owners"] = owner_list or frontmatter.get("owners") or []
        frontmatter["supersedes"] = frontmatter.get("supersedes") or []
        frontmatter["superseded_by"] = frontmatter.get("superseded_by") or []

    body = structured_note_body(title_text, content, note_type)
    rendered = f"---\n{dump_yaml(frontmatter)}---\n\n{body}"
    before = target.read_text(encoding="utf-8").splitlines() if target.exists() else []
    note_diff = render_unified_diff(rel, before, rendered.splitlines(), new_file=not target.exists())
    diff_text = evidence_diff + note_diff
    action = "Update" if target.exists() else "Create"
    proposal = create_patch(
        root,
        f"{action} {title_text}",
        sources=source_paths,
        diff_text=diff_text,
        rationale=rationale or f"# Rationale\n\n{action} `{rel}` through the structured memory proposal workflow.\n",
    )
    validation = validate_patch(root, proposal["patch_id"])
    return {
        **proposal,
        "status": validation["status"],
        "validation_status": validation["status"],
        "files_changed": validation["files_changed"],
        "errors": validation["errors"],
        "warnings": validation["warnings"],
    }


def merge_note_relationships(
    source_path: str,
    existing: list[dict[str, Any]],
    requested: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge structured-note relationships without creating shadow edges.

    A first enrichment of one unique legacy structural edge replaces that edge
    and persists its projected identifier. Changes to an existing factual
    assertion must use the dedicated update or supersession workflow so intent
    is explicit.

    Args:
        source_path: Vault-relative page containing the assertions.
        existing: Existing normalized relationship mappings.
        requested: Newly requested relationship mappings.

    Returns:
        Normalized merged relationship mappings.

    Raises:
        ValueError: If a requested factual change is ambiguous.
    """

    merged = [dict(item) for item in existing]
    for candidate in requested:
        projected = relationship_records(source_path, merged)
        requested_id = str(candidate.get("relationship_id") or "")
        if requested_id:
            matches = [index for index, item in enumerate(projected) if item["relationship_id"] == requested_id]
            if len(matches) > 1:
                raise ValueError("Relationship id is ambiguous; use the dedicated relationship update workflow.")
            if matches:
                replacement = {**projected[matches[0]], **candidate}
                merged[matches[0]] = normalize_relationships([replacement])[0]
                continue
        exact = normalize_relationships([*merged, candidate])
        if len(exact) == len(merged):
            merged = exact
            continue
        anchor_matches = relationship_anchor_matches(projected, candidate)
        if not anchor_matches:
            merged.append(candidate)
            continue
        if len(anchor_matches) > 1:
            raise ValueError("Relationship anchor is ambiguous; use a relationship id to update it.")
        index = anchor_matches[0]
        current = projected[index]
        if not current.get("statement") and candidate.get("statement"):
            replacement = {**current, **candidate}
            merged[index] = normalize_relationships([replacement])[0]
            continue
        raise ValueError(
            "A factual relationship with this predicate and target already exists; use the relationship update or supersede workflow."
        )
    return normalize_relationships(merged)


@vault_operation_lock("proposal", "patch.propose-relationship")
def create_relationship_patch(
    vault_path: str | Path,
    *,
    source_path: str,
    operation: str,
    relationship: dict[str, Any],
    match_id: str | None = None,
    effective_date: str | None = None,
    evidence: str | None = None,
    clear_fields: list[str] | None = None,
    rationale: str = "",
) -> dict[str, Any]:
    """Create a proposal that adds, updates, or supersedes one relationship.

    The page body is preserved verbatim. Existing relationships without stable
    identifiers remain valid and receive a persisted identifier only when that
    exact assertion is changed through an approved proposal.

    Args:
        vault_path: Path to the memory vault.
        source_path: Vault-relative durable page containing the relationship.
        operation: One of ``add``, ``update``, or ``supersede``.
        relationship: New relationship fields. Add and supersede operations
            require a predicate and target; update may provide only changed
            fields when ``match_id`` is supplied.
        match_id: Stable or projected relationship id to update.
        effective_date: Date on which a superseding assertion becomes valid.
            Relationship validity uses a half-open interval, so the old
            assertion's ``valid_to`` may equal the successor's ``valid_from``.
        evidence: Optional session evidence to preserve as a new raw page.
        clear_fields: Optional qualifier fields to remove during an update.
        rationale: Optional proposal rationale.

    Returns:
        Proposal metadata and immediate validation results.

    Raises:
        ValueError: If the source, operation, match, or relationship is unsafe
            or ambiguous.
    """

    root = Path(vault_path).resolve()
    config = load_config(root)
    source_rel = validated_relationship_source_path(root, source_path, config)
    source_file = root / source_rel
    frontmatter, body = read_markdown(source_file)
    raw_relationships = normalize_relationships(frontmatter.get("relationships") or [])
    projected = relationship_records(source_rel, raw_relationships)
    operation_name = operation.strip().lower()
    if operation_name not in {"add", "update", "supersede"}:
        raise ValueError("Relationship operation must be add, update, or supersede.")
    if not isinstance(relationship, dict):
        raise ValueError("relationship must be a mapping.")

    requested = {key: value for key, value in relationship.items() if key in RELATIONSHIP_KEYS}
    unknown = sorted(set(relationship) - RELATIONSHIP_KEYS)
    if unknown:
        raise ValueError(f"Unsupported relationship fields: {', '.join(unknown)}.")
    cleared = set(clear_fields or [])
    clearable = RELATIONSHIP_KEYS - {"relationship_id", "predicate", "target"}
    unsupported_clears = sorted(cleared - clearable)
    if unsupported_clears:
        raise ValueError(f"Unsupported relationship clear fields: {', '.join(unsupported_clears)}.")
    if evidence and "evidence" in cleared:
        raise ValueError("New relationship evidence cannot also be cleared.")

    evidence_diff = ""
    evidence_rel = ""
    if evidence and evidence.strip():
        title = str(frontmatter.get("title") or source_file.stem)
        evidence_rel, evidence_diff = proposed_evidence_diff(root, source_rel, title, evidence, config)
        requested["evidence"] = evidence_rel

    today = datetime.now(timezone.utc).date().isoformat()
    updated_relationships = [dict(item) for item in raw_relationships]
    match_index: int | None = None
    if operation_name in {"update", "supersede"}:
        match_index = find_relationship_match(projected, requested, match_id)

    if operation_name == "add":
        candidate = prepare_new_relationship(source_rel, requested, today)
        anchor_matches = relationship_anchor_matches(projected, candidate)
        if anchor_matches:
            ids = ", ".join(projected[index]["relationship_id"] for index in anchor_matches)
            raise ValueError(f"A relationship with this predicate and target already exists ({ids}); use update.")
        updated_relationships.append(candidate)
        changed_id = candidate["relationship_id"]
    elif operation_name == "update":
        assert match_index is not None
        existing = dict(projected[match_index])
        for field in cleared:
            existing.pop(field, None)
        existing.update(requested)
        if existing.get("statement"):
            existing.setdefault("status", "active")
            existing.setdefault("recorded_at", today)
        replacement = normalize_relationships([existing])[0]
        updated_relationships[match_index] = replacement
        changed_id = replacement["relationship_id"]
    else:
        assert match_index is not None
        if not effective_date:
            raise ValueError("Superseding a relationship requires effective_date in YYYY-MM-DD format.")
        existing = dict(projected[match_index])
        old_id = existing["relationship_id"]
        old_update = {**existing, "status": "superseded", "valid_to": effective_date}
        updated_relationships[match_index] = normalize_relationships([old_update])[0]
        successor = {
            **requested,
            "status": "active",
            "valid_from": requested.get("valid_from") or effective_date,
            "recorded_at": requested.get("recorded_at") or today,
            "supersedes": old_id,
        }
        successor = prepare_new_relationship(source_rel, successor, today)
        if successor["relationship_id"] == old_id:
            raise ValueError("A superseding relationship must differ from the assertion it replaces.")
        updated_relationships.append(successor)
        changed_id = successor["relationship_id"]

    normalized_relationships = normalize_relationships(updated_relationships)
    pending = {evidence_rel} if evidence_rel else set()
    validate_note_relationship_targets(root, normalized_relationships, config, source_rel, pending_paths=pending)
    sources = normalize_source_paths(root, [str(item) for item in frontmatter.get("sources") or []])
    if evidence_rel:
        sources.append(evidence_rel)
    sources = list(dict.fromkeys(sources))
    updated_frontmatter = dict(frontmatter)
    updated_frontmatter["relationships"] = normalized_relationships
    updated_frontmatter["sources"] = sources
    updated_frontmatter["updated"] = today
    updated_frontmatter["last_verified"] = today
    rendered = f"---\n{dump_yaml(updated_frontmatter)}---\n\n{body}"
    before = source_file.read_text(encoding="utf-8").splitlines()
    note_diff = render_unified_diff(source_rel, before, rendered.splitlines())
    action = {"add": "Add", "update": "Update", "supersede": "Supersede"}[operation_name]
    summary = f"{action} relationship {changed_id}"
    proposal = create_patch(
        root,
        summary,
        sources=sources,
        diff_text=evidence_diff + note_diff,
        rationale=rationale or f"# Rationale\n\n{action} one reviewed relationship assertion on `{source_rel}`.\n",
    )
    validation = validate_patch(root, proposal["patch_id"])
    return {
        **proposal,
        "status": validation["status"],
        "validation_status": validation["status"],
        "operation": operation_name,
        "relationship_id": changed_id,
        "files_changed": validation["files_changed"],
        "errors": validation["errors"],
        "warnings": validation["warnings"],
    }


@vault_operation_lock("proposal", "patch.propose-relationships")
def create_relationships_patch(
    vault_path: str | Path,
    *,
    source_path: str,
    relationships: list[dict[str, Any]],
    rationale: str = "",
) -> dict[str, Any]:
    """Create one atomic proposal for multiple reviewed relationship facts.

    This is the bridge between read-only extraction and durable review. It
    creates one ordinary patch proposal and never applies it.

    Args:
        vault_path: Path to the memory vault.
        source_path: Vault-relative wiki page that owns the relationships.
        relationships: Reviewed relationship mappings to add or use to enrich
            unique legacy structural relationships.
        rationale: Optional proposal rationale.

    Returns:
        Proposal metadata and immediate validation results.

    Raises:
        ValueError: If the request is empty, ambiguous, or violates vault
            relationship policy.
    """

    if not isinstance(relationships, list) or not relationships:
        raise ValueError("At least one relationship is required.")
    root = Path(vault_path).resolve()
    config = load_config(root)
    source_rel = validated_relationship_source_path(root, source_path, config)
    source_file = root / source_rel
    frontmatter, body = read_markdown(source_file)
    existing = normalize_relationships(frontmatter.get("relationships") or [])
    today = datetime.now(timezone.utc).date().isoformat()
    requested = [
        prepare_new_relationship(source_rel, normalize_relationships([item])[0], today)
        for item in relationships
    ]
    merged = merge_note_relationships(source_rel, existing, requested)
    validate_note_relationship_targets(root, merged, config, source_rel)

    source_paths = normalize_source_paths(
        root,
        [str(item) for item in frontmatter.get("sources") or []],
    )
    for relationship in requested:
        evidence = str(relationship.get("evidence") or "")
        if evidence and evidence not in source_paths:
            source_paths.append(evidence)

    updated_frontmatter = dict(frontmatter)
    updated_frontmatter["relationships"] = merged
    updated_frontmatter["sources"] = source_paths
    updated_frontmatter["updated"] = today
    updated_frontmatter["last_verified"] = today
    rendered = f"---\n{dump_yaml(updated_frontmatter)}---\n\n{body}"
    before = source_file.read_text(encoding="utf-8").splitlines()
    diff_text = render_unified_diff(source_rel, before, rendered.splitlines())
    summary = f"Add {len(requested)} reviewed relationship assertion"
    if len(requested) != 1:
        summary += "s"
    proposal = create_patch(
        root,
        summary,
        sources=source_paths,
        diff_text=diff_text,
        rationale=rationale
        or (
            "# Rationale\n\n"
            f"Add {len(requested)} evidence-backed relationship assertion(s) to `{source_rel}` for review.\n"
        ),
    )
    validation = validate_patch(root, proposal["patch_id"])
    return {
        **proposal,
        "status": validation["status"],
        "validation_status": validation["status"],
        "relationship_ids": [item["relationship_id"] for item in requested],
        "files_changed": validation["files_changed"],
        "errors": validation["errors"],
        "warnings": validation["warnings"],
    }


def validated_relationship_source_path(root: Path, source_path: str, config: dict[str, Any]) -> str:
    """Resolve one writable durable relationship source page.

    Args:
        root: Resolved vault root.
        source_path: Requested vault-relative source path.
        config: Loaded vault configuration.

    Returns:
        Normalized vault-relative path.

    Raises:
        ValueError: If the page is outside the writable wiki area.
    """

    rel = to_posix_path(source_path.strip()).removeprefix("./")
    if is_cross_vault_reference(rel) or not rel.startswith("wiki/") or not rel.endswith(".md"):
        raise ValueError("Relationship source must be a vault-local Markdown page below `wiki/`.")
    if is_denied_path(rel, config.get("access", {}).get("denied_paths", [])):
        raise ValueError(f"Relationship source is denied by policy: {rel}")
    target = (root / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError("Relationship source escapes the configured vault.") from exc
    if not target.is_file():
        raise ValueError(f"Relationship source does not exist: {rel}")
    return to_posix_path(target.relative_to(root))


def find_relationship_match(
    relationships: list[dict[str, Any]],
    requested: dict[str, Any],
    match_id: str | None,
) -> int:
    """Resolve exactly one relationship for an update operation.

    Args:
        relationships: Existing relationships with projected identifiers.
        requested: Requested replacement fields.
        match_id: Optional stable or projected relationship identifier.

    Returns:
        Index of the uniquely matched relationship.

    Raises:
        ValueError: If no relationship or more than one relationship matches.
    """

    if match_id:
        matches = [index for index, item in enumerate(relationships) if item.get("relationship_id") == match_id]
    else:
        predicate = normalize_predicate(requested.get("predicate"))
        target = str(requested.get("target") or "").strip()
        if not target:
            raise ValueError("Update requires match_id or the existing predicate and target.")
        matches = [
            index
            for index, item in enumerate(relationships)
            if item.get("predicate") == predicate and item.get("target") == target
        ]
    if not matches:
        raise ValueError("No matching relationship assertion was found.")
    if len(matches) > 1:
        raise ValueError("Relationship match is ambiguous; supply match_id from the relationship list.")
    return matches[0]


def relationship_anchor_matches(
    relationships: list[dict[str, Any]],
    candidate: dict[str, Any],
) -> list[int]:
    """Return existing assertions with the same predicate and target.

    Args:
        relationships: Existing relationships.
        candidate: New normalized relationship.

    Returns:
        Matching relationship indexes.
    """

    return [
        index
        for index, item in enumerate(relationships)
        if item.get("predicate") == candidate.get("predicate") and item.get("target") == candidate.get("target")
    ]


def prepare_new_relationship(source_path: str, requested: dict[str, Any], recorded_at: str) -> dict[str, Any]:
    """Normalize a new assertion and assign its durable identifier.

    Args:
        source_path: Vault-relative source page.
        requested: Requested relationship fields.
        recorded_at: Default capture date for factual assertions.

    Returns:
        Normalized relationship with ``relationship_id``.
    """

    candidate = dict(requested)
    if candidate.get("statement"):
        candidate.setdefault("status", "active")
        candidate.setdefault("recorded_at", recorded_at)
    normalized = normalize_relationships([candidate])[0]
    normalized.setdefault("relationship_id", relationship_assertion_id(source_path, normalized))
    return normalize_relationships([normalized])[0]


def unique_patch_id(root: Path, base: str) -> str:
    """Return a patch id that does not collide with an existing proposal.

    Args:
        root: Resolved vault root.
        base: Preferred patch id.

    Returns:
        The base id or a numeric-suffixed variant.
    """

    proposals = root / "inbox" / "proposed-patches"
    candidate = base
    suffix = 2
    while (proposals / candidate).exists():
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def current_head(root: Path) -> str | None:
    """Return the current Git commit for proposal provenance.

    Args:
        root: Resolved vault root.

    Returns:
        The current commit hash, or ``None`` outside a Git repository.
    """

    if not is_git_repo(root):
        return None
    result = run_git(root, ["rev-parse", "--verify", "HEAD"], check=False)
    return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else None


def file_snapshots(root: Path, paths: list[str]) -> dict[str, str | None]:
    """Hash proposal target files before review.

    Args:
        root: Resolved vault root.
        paths: Vault-relative proposal target paths.

    Returns:
        Mapping of paths to SHA-256 hashes, with ``None`` for new files.
    """

    snapshots: dict[str, str | None] = {}
    for rel in sorted(set(paths)):
        path = root / rel
        snapshots[rel] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    return snapshots


def stale_patch_paths(root: Path, patch_data: dict[str, Any], paths: list[str]) -> list[str]:
    """Return targets that changed since a proposal was created.

    Legacy proposals without ``base_files`` remain supported and rely on the
    normal patch applicability check.

    Args:
        root: Resolved vault root.
        patch_data: Parsed proposal metadata.
        paths: Effective patch target paths.

    Returns:
        Sorted vault-relative paths whose current state differs from the
        proposal snapshot.
    """

    snapshots = patch_data.get("base_files")
    if not isinstance(snapshots, dict):
        return []
    stale: list[str] = []
    for rel in sorted(set(paths)):
        if rel not in snapshots:
            continue
        path = root / rel
        current = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        expected = snapshots.get(rel)
        if expected is not None and not isinstance(expected, str):
            stale.append(rel)
        elif current != expected:
            stale.append(rel)
    return stale


def pending_proposal_paths(root: Path, *, exclude_patch_id: str | None = None) -> set[str]:
    """Return files targeted by pending proposals.

    Args:
        root: Resolved vault root.
        exclude_patch_id: Optional proposal id to omit.

    Returns:
        Set of vault-relative target paths.
    """

    paths: set[str] = set()
    proposals = root / "inbox" / "proposed-patches"
    if not proposals.exists():
        return paths
    for patch_dir in proposals.iterdir():
        if not patch_dir.is_dir() or patch_dir.name == exclude_patch_id:
            continue
        metadata_path = patch_dir / "patch.yaml"
        if not metadata_path.exists():
            continue
        data = read_patch_metadata(patch_dir)
        if patch_lifecycle_status(data) != "pending":
            continue
        changed = data.get("files_changed") or []
        if isinstance(changed, list):
            paths.update(str(item) for item in changed if isinstance(item, str))
    return paths


def overlapping_pending_patches(root: Path, patch_id: str, paths: list[str]) -> list[str]:
    """Return pending proposal ids that target any of the same files.

    Args:
        root: Resolved vault root.
        patch_id: Proposal being inspected.
        paths: Effective target paths for that proposal.

    Returns:
        Sorted overlapping proposal identifiers.
    """

    targets = set(paths)
    if not targets:
        return []
    overlaps: list[str] = []
    proposals = root / "inbox" / "proposed-patches"
    if not proposals.exists():
        return overlaps
    for patch_dir in proposals.iterdir():
        if not patch_dir.is_dir() or patch_dir.name == patch_id:
            continue
        metadata_path = patch_dir / "patch.yaml"
        if not metadata_path.exists():
            continue
        data = read_patch_metadata(patch_dir)
        if patch_lifecycle_status(data) != "pending":
            continue
        changed = data.get("files_changed") or []
        if isinstance(changed, list) and targets.intersection(str(item) for item in changed):
            overlaps.append(str(data.get("patch_id") or patch_dir.name))
    return sorted(overlaps)


def structured_note_path(root: Path, path: str | None, memory_type: str, title: str) -> str:
    """Return and validate the wiki path for a structured proposal.

    Args:
        root: Resolved vault root.
        path: Optional caller-provided path.
        memory_type: Valid memory page type.
        title: Page title used for the default slug.

    Returns:
        Safe vault-relative POSIX path.

    Raises:
        ValueError: If the path escapes the vault or is outside ``wiki/``.
    """

    rel = to_posix_path(path.strip()) if path else f"{WIKI_FOLDERS[memory_type]}/{slugify(title)}.md"
    rel = rel.removeprefix("./")
    candidate = (root / rel).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("path must remain inside the configured vault.") from exc
    if not rel.startswith("wiki/") or not rel.endswith(".md"):
        raise ValueError("path must be a Markdown file below `wiki/`.")
    return to_posix_path(candidate.relative_to(root))


def validate_note_relationship_targets(
    root: Path,
    relationships: list[dict[str, Any]],
    config: dict[str, Any],
    note_path: str,
    pending_paths: set[str] | None = None,
) -> None:
    """Reject unsafe or missing path targets in structured note relationships.

    Args:
        root: Resolved vault root.
        relationships: Normalized relationship mappings.
        config: Loaded vault configuration.
        note_path: Vault-relative path of the proposed note.
        pending_paths: Vault-relative raw evidence paths created by this proposal.

    Raises:
        ValueError: If a relationship target or evidence path is unsafe or missing.
    """

    denied_paths = config.get("access", {}).get("denied_paths", [])
    proposed_paths = pending_paths or set()
    for relationship in relationships:
        target = to_posix_path(relationship["target"])
        if is_cross_vault_reference(target):
            raise ValueError(f"Relationship target escapes the configured vault: {target}")
        if is_denied_path(target, denied_paths):
            raise ValueError(f"Relationship target is denied by policy: {target}")
        if "/" in target:
            if not target.startswith(("wiki/", "raw/", "inbox/candidates/")) or not target.endswith(".md"):
                raise ValueError(
                    "Relationship paths must point to a Markdown page under wiki/, raw/, or inbox/candidates/."
                )
            if target != note_path and not (root / target).is_file():
                raise ValueError(f"Relationship target does not exist: {target}")
        evidence = relationship.get("evidence")
        if not evidence:
            continue
        evidence_path = to_posix_path(str(evidence).strip()).removeprefix("./")
        if not evidence_path.startswith("raw/") or is_cross_vault_reference(evidence_path):
            raise ValueError("Relationship evidence must be a vault-local path below `raw/`.")
        if is_denied_path(evidence_path, denied_paths):
            raise ValueError(f"Relationship evidence is denied by policy: {evidence_path}")
        if evidence_path not in proposed_paths and not (root / evidence_path).is_file():
            raise ValueError(f"Relationship evidence does not exist: {evidence_path}")


def normalize_source_paths(root: Path, sources: list[str]) -> list[str]:
    """Validate and deduplicate existing raw evidence paths.

    Args:
        root: Resolved vault root.
        sources: Candidate vault-relative source paths.

    Returns:
        Safe, unique source paths.

    Raises:
        ValueError: If a source is outside ``raw/`` or does not exist.
    """

    normalized: list[str] = []
    for item in sources:
        rel = to_posix_path(str(item).strip()).removeprefix("./")
        if not rel:
            continue
        if not rel.startswith("raw/") or is_cross_vault_reference(rel):
            raise ValueError(f"Source `{item}` must be a vault-local path below `raw/`.")
        candidate = (root / rel).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"Source `{item}` escapes the configured vault.") from exc
        if not candidate.is_file():
            raise ValueError(f"Source `{rel}` does not exist in the vault.")
        normalized.append(to_posix_path(candidate.relative_to(root)))
    return list(dict.fromkeys(normalized))


def proposed_evidence_diff(
    root: Path,
    page_path: str,
    title: str,
    evidence: str,
    config: dict[str, Any],
) -> tuple[str, str]:
    """Build a proposed immutable raw evidence page and its diff.

    Args:
        root: Resolved vault root.
        page_path: Wiki page that will cite the evidence.
        title: Durable page title.
        evidence: Session evidence text.
        config: Loaded vault configuration.

    Returns:
        A tuple containing the evidence path and unified diff.
    """

    now = datetime.now(timezone.utc)
    date_text = now.date().isoformat()
    stem = f"{date_text}-{slugify(title)}-evidence"
    rel = f"raw/imports/{stem}.md"
    suffix = 2
    reserved_paths = pending_proposal_paths(root)
    while (root / rel).exists() or rel in reserved_paths:
        rel = f"raw/imports/{stem}-{suffix}.md"
        suffix += 1
    evidence_text = normalize_patch_text(evidence).strip()
    source_id = f"source_{Path(rel).stem.replace('-', '_')}"
    frontmatter = {
        "id": source_id,
        "type": "source",
        "scope": config["vault"]["scope"],
        "source_type": "agent_session",
        "title": f"Evidence for {title}",
        "created": date_text,
        "imported_at": now.isoformat(),
        "sensitivity": config.get("memory", {}).get("default_sensitivity", "private"),
        "hash": f"sha256:{hashlib.sha256(evidence_text.encode('utf-8')).hexdigest()}",
        "origin": "agent-session",
        "related_pages": [page_path],
    }
    rendered = f"---\n{dump_yaml(frontmatter)}---\n\n# Evidence for {title}\n\n{evidence_text}\n"
    evidence_diff = render_unified_diff(rel, [], rendered.splitlines(), new_file=True)

    return rel, evidence_diff


def structured_note_body(title: str, content: str, memory_type: str) -> str:
    """Render normalized Markdown for a structured durable page.

    Args:
        title: Page title.
        content: Caller-provided Markdown content.
        memory_type: Durable page type.

    Returns:
        Markdown with a title and required decision sections.
    """

    body = normalize_patch_text(content).strip()
    if not body.startswith("# "):
        body = f"# {title}\n\n{body}"
    if memory_type == "decision":
        for section in ["## Decision", "## Rationale", "## Consequences", "## Sources", "## Open questions"]:
            if section not in body:
                body += f"\n\n{section}\n"
    return body.rstrip() + "\n"


@vault_operation_lock("proposal", "patch.validate")
def validate_patch(vault_path: str | Path, patch_id: str, check_apply: bool = True) -> dict[str, Any]:
    """Validate a proposed patch without applying it permanently.

    Args:
        vault_path: Path to the memory vault.
        patch_id: Patch directory id.
        check_apply: Whether to test diff application and validate the result.

    Returns:
        Patch validation report.
    """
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
    diff_path = patch_dir / "changes.diff"
    diff_text = normalize_patch_text(diff_path.read_text(encoding="utf-8")) if diff_path.exists() else ""
    if diff_path.exists():
        write_text_lf(diff_path, diff_text)
    for code in scan_text_for_secrets(diff_text):
        errors.append({"code": "secret_pattern", "path": "changes.diff", "message": f"Potential secret matched pattern: {code}."})
    prepared, mechanical_registry = prepare_diff_for_apply(root, diff_text)
    if prepared.converted:
        warnings.append(
            {
                "code": "converted_apply_patch_diff",
                "path": "changes.diff",
                "message": "Converted Codex apply_patch-style content to a unified Git diff for validation and apply.",
            }
        )
    if mechanical_registry:
        warnings.append(
            {
                "code": "mechanical_source_registry_update",
                "path": "registry/sources.yml",
                "message": "The append-only source registry change will be applied mechanically after the reviewed raw source passes validation.",
            }
        )
    diff_files = prepared.files
    if prepared.error:
        errors.append({"code": "invalid_diff_format", "path": "changes.diff", "message": prepared.error})
    elif diff_text.strip() and not diff_files:
        errors.append(
            {
                "code": "invalid_diff_format",
                "path": "changes.diff",
                "message": (
                    "changes.diff must be a unified Git diff with file headers such as "
                    "`diff --git a/path b/path` and `+++ b/path`, or a Codex apply_patch-style block "
                    "that starts with `*** Begin Patch`. Put prose in rationale.md, not changes.diff."
                ),
            }
        )
    metadata_files = patch_data.get("files_changed") or []
    if mechanical_registry and isinstance(metadata_files, list):
        metadata_files = [item for item in metadata_files if item != "registry/sources.yml"]
    files_changed = sorted(set(diff_files) | set(metadata_files))
    if metadata_files and sorted(metadata_files) != diff_files:
        warnings.append(
            {
                "code": "files_changed_mismatch",
                "path": "patch.yaml",
                "message": "patch.yaml files_changed did not match paths derived from changes.diff.",
            }
        )
    overlaps = overlapping_pending_patches(root, patch_id, files_changed)
    if overlaps:
        warnings.append(
            {
                "code": "overlapping_pending_patches",
                "path": "patch.yaml",
                "message": "Other pending proposals target the same files: " + ", ".join(overlaps) + ". Apply or resolve them in order.",
            }
        )
    for rel in files_changed:
        if is_cross_vault_reference(rel):
            errors.append({"code": "cross_vault_path", "path": rel, "message": "Patch references a cross-vault path."})
        if is_generated_path(rel):
            errors.append({"code": "generated_path", "path": rel, "message": "Patch must not change generated files."})
        if rel == "log.md":
            errors.append(
                {
                    "code": "log_edit",
                    "path": rel,
                    "message": "Patch proposals must not edit log.md; mem apply-patch appends the audit log automatically.",
                }
            )
        if is_denied_path(rel, config.get("access", {}).get("denied_paths", [])):
            errors.append({"code": "denied_path", "path": rel, "message": "Patch references a denied path."})
        if rel.startswith("raw/") and (root / rel).exists():
            errors.append({"code": "raw_edit", "path": rel, "message": "Patch must not edit an existing raw file without override."})
    if check_apply and prepared.text.strip() and diff_files and is_git_repo(root):
        try:
            apply_diff(root, prepared.text, check_only=True)
        except GitError as exc:
            errors.append({"code": "diff_apply_failed", "path": "changes.diff", "message": str(exc)})
    if check_apply and prepared.text.strip() and not errors:
        patched_report = validate_patched_result(root, prepared.text, files_changed)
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
    patch_rel = to_posix_path(patch_dir.relative_to(root))
    result = {
        "status": status,
        "patch_id": patch_id,
        "path": patch_rel,
        "summary_path": f"{patch_rel}/patch.md",
        "diff_path": f"{patch_rel}/changes.diff",
        "files_changed": files_changed,
        "errors": errors,
        "warnings": warnings,
    }
    write_text_lf(patch_dir / "validation.json", json.dumps(result, indent=2))
    patch_data["validation_status"] = status
    patch_data["lifecycle_status"] = patch_lifecycle_status(patch_data)
    patch_data["files_changed"] = files_changed
    write_text_lf(patch_yaml_path, dump_yaml(patch_data))
    write_patch_summary(patch_dir, patch_data)
    return result


def write_patch_summary(patch_dir: Path, patch_data: dict[str, Any]) -> None:
    """Write an Obsidian-friendly patch summary page.

    Args:
        patch_dir: Patch proposal directory.
        patch_data: Patch metadata.
    """

    patch_id = str(patch_data.get("patch_id") or patch_dir.name)
    lifecycle_status = patch_lifecycle_status(patch_data)
    frontmatter = {
        "id": f"{patch_id}_summary",
        "type": "patch",
        "scope": patch_data.get("scope"),
        "status": patch_data.get("validation_status", "pending"),
        "lifecycle_status": lifecycle_status,
        "title": patch_data.get("summary", patch_id),
        "created": patch_data.get("created"),
        "risk_level": patch_data.get("risk_level", "medium"),
        "sources": patch_data.get("sources") or [],
        "files_changed": patch_data.get("files_changed") or [],
    }
    if patch_data.get("metadata_error"):
        frontmatter["metadata_status"] = "invalid"
    files = patch_data.get("files_changed") or []
    sources = patch_data.get("sources") or []
    body = [
        f"# {patch_data.get('summary', patch_id)}",
        "",
        f"- Patch id: `{patch_id}`",
        f"- Validation: `{patch_data.get('validation_status', 'pending')}`",
        f"- Lifecycle: `{lifecycle_status}`",
        f"- Risk: `{patch_data.get('risk_level', 'medium')}`",
        f"- Requires approval: `{patch_data.get('requires_user_approval', True)}`",
        "",
        "## Files changed",
        "",
        *(f"- `{item}`" for item in files),
        "",
        "## Sources",
        "",
        *(f"- `{item}`" for item in sources),
    ]
    if patch_data.get("resolution_reason"):
        body.extend(["", "## Resolution", "", str(patch_data["resolution_reason"])])
    if patch_data.get("superseded_by_patch"):
        body.extend(["", f"- Superseded by: `{patch_data['superseded_by_patch']}`"])
    if patch_data.get("metadata_error"):
        body.extend(["", "## Legacy metadata", "", str(patch_data["metadata_error"])])
    write_text_lf(patch_dir / "patch.md", f"---\n{dump_yaml(frontmatter)}---\n\n" + "\n".join(body).rstrip() + "\n")


def patch_lifecycle_status(patch_data: dict[str, Any]) -> str:
    """Return a supported lifecycle state for a patch metadata dictionary.

    Older proposal folders did not record lifecycle state. They are treated as
    pending until explicitly reconciled.

    Args:
        patch_data: Parsed patch metadata.

    Returns:
        One of the supported lifecycle states.
    """

    status = str(patch_data.get("lifecycle_status") or "pending").strip().lower()
    return status if status in PATCH_LIFECYCLE_STATES else "pending"


def legacy_patch_metadata(patch_dir: Path, error: MemoryConfigError) -> dict[str, Any]:
    """Build safe display metadata for a legacy malformed patch file.

    Args:
        patch_dir: Directory that contains the malformed ``patch.yaml`` file.
        error: YAML parser error explaining why structured metadata was unavailable.

    Returns:
        Minimal metadata that keeps the proposal visible and reviewable.
    """

    fields = {"patch_id", "created", "scope", "risk_level", "summary", "validation_status"}
    recovered: dict[str, Any] = {
        "patch_id": patch_dir.name,
        "summary": patch_dir.name,
        "validation_status": "invalid_metadata",
        "metadata_status": "invalid",
        "metadata_error": f"Legacy patch.yaml could not be parsed: {error}",
        "sources": [],
        "files_changed": [],
    }
    metadata_path = patch_dir / "patch.yaml"
    for line in metadata_path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$", line)
        if not match or match.group(1) not in fields:
            continue
        key, value = match.groups()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if value:
            recovered[key] = value
    recovered["validation_status"] = "invalid_metadata"
    return recovered


def read_patch_metadata(patch_dir: Path) -> dict[str, Any]:
    """Load a patch record, including a resolution for malformed legacy metadata.

    Args:
        patch_dir: Patch proposal directory.

    Returns:
        Parsed patch metadata or a safe fallback for legacy invalid YAML.
    """

    metadata_path = patch_dir / "patch.yaml"
    try:
        parsed = parse_yaml(metadata_path.read_text(encoding="utf-8"))
    except MemoryConfigError as exc:
        data = legacy_patch_metadata(patch_dir, exc)
    else:
        data = parsed if isinstance(parsed, dict) else {}
        sources = data.get("sources") or []
        if not isinstance(sources, list) or any(not isinstance(source, str) for source in sources):
            data["metadata_status"] = "invalid"
            data["metadata_error"] = "Legacy patch.yaml contains non-string source metadata."
            data["validation_status"] = "invalid_metadata"
            data["sources"] = []

    resolution_path = patch_dir / "resolution.yaml"
    if resolution_path.exists():
        try:
            resolution = parse_yaml(resolution_path.read_text(encoding="utf-8"))
        except MemoryConfigError as exc:
            data["metadata_error"] = f"{data.get('metadata_error', '')} Resolution metadata could not be parsed: {exc}".strip()
        else:
            if isinstance(resolution, dict):
                for key in {
                    "lifecycle_status",
                    "resolved_at",
                    "resolution_reason",
                    "superseded_by_patch",
                    "metadata_status",
                    "metadata_error",
                }:
                    if key in resolution:
                        data[key] = resolution[key]
    return data


@vault_operation_lock("write", "patch.list")
def list_patches(vault_path: str | Path, lifecycle_status: str | None = None) -> dict[str, Any]:
    """List patch proposals with validation and lifecycle state.

    Args:
        vault_path: Path to the memory vault.
        lifecycle_status: Optional lifecycle state used to filter results.

    Returns:
        Patch metadata ordered by patch id.

    Raises:
        ValueError: If the requested lifecycle state is unsupported.
    """

    requested = lifecycle_status.strip().lower() if lifecycle_status else None
    if requested and requested not in PATCH_LIFECYCLE_STATES:
        choices = ", ".join(sorted(PATCH_LIFECYCLE_STATES))
        raise ValueError(f"lifecycle_status must be one of: {choices}.")
    root = Path(vault_path).resolve()
    proposals = root / "inbox" / "proposed-patches"
    patches: list[dict[str, Any]] = []
    if not proposals.exists():
        return {"status": "ok", "patches": patches}
    for patch_dir in sorted((path for path in proposals.iterdir() if path.is_dir()), key=lambda path: path.name):
        metadata_path = patch_dir / "patch.yaml"
        data: dict[str, Any] = {}
        if metadata_path.exists():
            data = read_patch_metadata(patch_dir)
        lifecycle = patch_lifecycle_status(data)
        if requested and lifecycle != requested:
            continue
        patches.append(
            {
                "patch_id": str(data.get("patch_id") or patch_dir.name),
                "summary": str(data.get("summary") or patch_dir.name),
                "created": data.get("created"),
                "validation_status": str(data.get("validation_status") or "pending"),
                "lifecycle_status": lifecycle,
                "files_changed": data.get("files_changed") or [],
                "metadata_status": data.get("metadata_status", "valid"),
                "metadata_error": data.get("metadata_error"),
            }
        )
    return {"status": "ok", "patches": patches}


@vault_operation_lock("write", "patch.resolve")
def resolve_patch(
    vault_path: str | Path,
    patch_id: str,
    lifecycle_status: str,
    reason: str,
    superseded_by_patch: str | None = None,
    *,
    commit: bool = True,
) -> dict[str, Any]:
    """Record a reviewed patch lifecycle outcome without changing memory pages.

    This supports historic proposal reconciliation as well as explicit rejection
    or supersession. Normal successful application sets ``applied`` through
    :func:`apply_patch`.

    Args:
        vault_path: Path to the memory vault.
        patch_id: Proposal identifier to resolve.
        lifecycle_status: ``applied``, ``superseded``, or ``rejected``.
        reason: Human-readable explanation retained with the proposal.
        superseded_by_patch: Optional replacement proposal identifier.
        commit: Whether to create a Git commit for the metadata update.

    Returns:
        Resolution result and optional commit hash.

    Raises:
        FileNotFoundError: If the proposal directory does not exist.
        ValueError: If lifecycle status or reason is invalid.
    """

    status = lifecycle_status.strip().lower()
    allowed = PATCH_LIFECYCLE_STATES - {"pending"}
    if status not in allowed:
        choices = ", ".join(sorted(allowed))
        raise ValueError(f"lifecycle_status must be one of: {choices}.")
    if not reason.strip():
        raise ValueError("reason must not be empty.")
    root = Path(vault_path).resolve()
    patch_dir = root / "inbox" / "proposed-patches" / patch_id
    metadata_path = patch_dir / "patch.yaml"
    if not metadata_path.exists():
        raise FileNotFoundError(patch_id)
    parsed = read_patch_metadata(patch_dir)
    resolution = {
        "lifecycle_status": status,
        "resolved_at": datetime.now(timezone.utc).isoformat(),
        "resolution_reason": reason.strip(),
    }
    if superseded_by_patch:
        resolution["superseded_by_patch"] = superseded_by_patch.strip()
    if parsed.get("metadata_error"):
        resolution["metadata_status"] = "invalid"
        resolution["metadata_error"] = parsed["metadata_error"]
        resolution_path = patch_dir / "resolution.yaml"
        write_text_lf(resolution_path, dump_yaml({"patch_id": patch_id, **resolution}))
    else:
        parsed.update(resolution)
        write_text_lf(metadata_path, dump_yaml(parsed))
    parsed.update(resolution)
    write_patch_summary(patch_dir, parsed)
    commit_hash = None
    if commit and is_git_repo(root):
        config = load_config(root)
        message = f"memory({config['vault']['scope']}): mark patch {status}"
        commit_hash = commit_paths(root, patch_metadata_files(root, patch_id), message)
    return {
        "status": "ok",
        "patch_id": patch_id,
        "lifecycle_status": status,
        "commit": commit_hash,
    }


@vault_operation_lock("write", "patch.apply")
def apply_patch(
    vault_path: str | Path,
    patch_id: str,
    create_branch: bool | None = None,
    check_dirty: bool = True,
    *,
    progress: EventSink | None = None,
    explain: bool = False,
    operation_id: str | None = None,
) -> dict[str, Any]:
    """Apply a validated patch to the vault.

    Args:
        vault_path: Path to the memory vault.
        patch_id: Patch directory id.
        create_branch: Whether to create or reset a memory branch first. When
            omitted, the vault's concurrency setting is used and defaults to
            applying on the current branch.
        check_dirty: Whether to block on unrelated tracked working tree edits.
        progress: Optional metadata-only progress callback.
        explain: Whether to include the operation timeline in the result.
        operation_id: Optional correlation identifier.

    Returns:
        Patch application result with commits and rollback guidance.
    """
    reporter = OperationReporter("patch.apply", sink=progress, operation_id=operation_id)
    reporter.emit("prepare", "Preparing the approved patch.", status="started", current=0, total=8)

    def finish(result: dict[str, Any], *, success: bool, message: str) -> dict[str, Any]:
        """Complete the operation and optionally attach its timeline.

        Args:
            result: Patch application result.
            success: Whether patch application succeeded.
            message: Content-free terminal event description.

        Returns:
            Result with an optional operation explanation.
        """

        completed_steps = 8 if success else next(
            (event.current for event in reversed(reporter.events) if event.current is not None),
            0,
        )
        reporter.emit(
            "complete",
            message,
            status="completed" if success else "failed",
            current=completed_steps,
            total=8,
        )
        if explain:
            result["operation"] = reporter.explanation()
        return result

    root = Path(vault_path).resolve()
    config = load_config(root)
    should_create_branch = create_branch_on_apply(config) if create_branch is None else create_branch
    patch_dir = root / "inbox" / "proposed-patches" / patch_id
    if not patch_dir.exists():
        reporter.emit("prepare", "The requested patch proposal was not found.", status="failed", current=1, total=8)
        raise FileNotFoundError(patch_id)
    existing_patch_data = parse_yaml((patch_dir / "patch.yaml").read_text(encoding="utf-8"))
    if not isinstance(existing_patch_data, dict):
        return finish(
            {
                "status": "fail",
                "errors": [{"code": "invalid_patch_metadata", "path": "patch.yaml", "message": "Patch metadata is invalid."}],
            },
            success=False,
            message="Patch application stopped during metadata validation.",
        )
    lifecycle_status = patch_lifecycle_status(existing_patch_data)
    if lifecycle_status != "pending":
        return finish(
            {
                "status": "fail",
                "errors": [
                    {
                        "code": "patch_not_pending",
                        "path": "patch.yaml",
                        "message": f"Patch lifecycle is `{lifecycle_status}`, not `pending`.",
                    }
                ],
            },
            success=False,
            message="Patch application stopped because the proposal is already resolved.",
        )
    diff_text = normalize_patch_text((patch_dir / "changes.diff").read_text(encoding="utf-8")) if (patch_dir / "changes.diff").exists() else ""
    prepared, _ = prepare_diff_for_apply(root, diff_text)
    files_changed = prepared.files
    reporter.emit("preflight", "Inspected the proposed file changes.", current=1, total=8)
    stale_paths = stale_patch_paths(root, existing_patch_data, files_changed)
    if stale_paths:
        return finish(
            {
                "status": "fail",
                "errors": [
                    {
                        "code": "stale_patch_targets",
                        "path": ", ".join(stale_paths),
                        "message": "Patch targets changed after this proposal was created. Regenerate the proposal from current memory.",
                    }
                ],
            },
            success=False,
            message="Patch application stopped because its target files changed.",
        )
    if check_dirty and is_git_repo(root):
        unrelated = unrelated_dirty_paths(root, patch_id, files_changed)
        if unrelated:
            return finish(
                {
                    "status": "fail",
                    "errors": [
                        {
                            "code": "dirty_working_tree",
                            "path": ", ".join(unrelated),
                            "message": "Apply patch requires no unrelated working tree changes.",
                        }
                    ],
                },
                success=False,
                message="Patch application stopped during the working tree check.",
            )
    reporter.emit("working-tree", "Checked relevant Git working tree changes.", current=2, total=8)
    validation = validate_patch(root, patch_id)
    if validation["status"] != "pass":
        return finish(
            {"status": "fail", "errors": validation["errors"]},
            success=False,
            message="Patch application stopped during proposal validation.",
        )
    reporter.emit("proposal-validation", "Validated the patch proposal.", current=3, total=8)
    patch_data = parse_yaml((patch_dir / "patch.yaml").read_text(encoding="utf-8"))
    if is_git_repo(root) and should_create_branch:
        branch_name = f"memory/{patch_id}"
        run_git(root, ["checkout", "-B", branch_name])
    reporter.emit("branch", "Prepared the Git branch state.", current=4, total=8)
    registry_path = root / "registry" / "sources.yml"
    registry_before = registry_path.read_bytes() if registry_path.exists() else None
    if prepared.text.strip():
        apply_diff(root, prepared.text, check_only=False)
    reporter.emit("apply", "Applied the approved file changes.", current=5, total=8)
    changed_validation = validate_vault(root, paths=files_changed)
    if changed_validation["status"] != "pass":
        if prepared.text.strip():
            try:
                apply_diff(root, prepared.text, check_only=False, reverse=True)
            except GitError:
                pass
        return finish(
            {"status": "fail", "errors": changed_validation["errors"]},
            success=False,
            message="Patch application rolled back after vault validation failed.",
        )
    reporter.emit("vault-validation", "Validated the changed memory files.", current=6, total=8)
    try:
        registry_changed = register_applied_sources(root, files_changed)
    except (KeyError, MemoryConfigError, OSError, UnicodeError, ValueError) as exc:
        if prepared.text.strip():
            try:
                apply_diff(root, prepared.text, check_only=False, reverse=True)
            except GitError:
                pass
        restore_file_snapshot(registry_path, registry_before)
        return finish(
            {
                "status": "fail",
                "errors": [
                    {
                        "code": "source_registry_update_failed",
                        "path": "registry/sources.yml",
                        "message": str(exc),
                    }
                ],
            },
            success=False,
            message="Patch application rolled back after source registration failed.",
        )
    applied_files = sorted(set(files_changed + (["registry/sources.yml"] if registry_changed else [])))
    patch_data["lifecycle_status"] = "applied"
    patch_data["applied_at"] = datetime.now(timezone.utc).isoformat()
    patch_data["resolution_reason"] = "Applied after explicit user approval."
    patch_data["files_changed"] = applied_files
    patch_data.pop("superseded_by_patch", None)
    write_text_lf(patch_dir / "patch.yaml", dump_yaml(patch_data))
    write_patch_summary(patch_dir, patch_data)
    commit_hash = None
    log_commit_hash = None
    if is_git_repo(root):
        message = f"memory({config['vault']['scope']}): {patch_data.get('summary', patch_id)}"
        patch_files = patch_metadata_files(root, patch_id)
        commit_hash = commit_paths(root, sorted(set(applied_files + patch_files)), message)
        log_entry = format_log_entry(patch_id, patch_data, commit_hash)
        append_text_lf(root / "log.md", log_entry)
        log_commit_hash = commit_paths(root, ["log.md"], f"memory({config['vault']['scope']}): log {patch_id}")
    else:
        log_entry = format_log_entry(patch_id, patch_data, None)
        append_text_lf(root / "log.md", log_entry)
    reporter.emit("audit", "Recorded the patch and audit log.", current=7, total=8)
    index_refresh = refresh_retrieval_layers(root, config)
    refresh_warnings = [
        f"{name} refresh failed: {result.get('message') or result.get('error') or 'unknown error'}"
        for name, result in index_refresh.items()
        if result.get("status") in {"fail", "error"}
    ]
    reporter.emit("retrieval", "Refreshed enabled retrieval layers.", current=8, total=8)
    return finish(
        {
            "status": "ok",
            "patch_id": patch_id,
            "files_changed": applied_files,
            "commit": commit_hash,
            "log_commit": log_commit_hash,
            "indexes": index_refresh,
            "warnings": refresh_warnings,
            "rollback": rollback_instruction(commit_hash, log_commit_hash),
        },
        success=True,
        message="Patch application completed.",
    )


def register_applied_sources(root: Path, files_changed: list[str]) -> bool:
    """Register newly applied raw source pages under the write lock.

    Keeping this mechanical update out of proposal diffs prevents independent
    agents from conflicting on the shared source registry.

    Args:
        root: Resolved vault root.
        files_changed: Files included in the approved proposal.

    Returns:
        ``True`` when ``registry/sources.yml`` changed.
    """

    from .ingestion import update_sources_registry

    registry_path = root / "registry" / "sources.yml"
    before = registry_path.read_bytes() if registry_path.exists() else None
    for rel in sorted(set(files_changed)):
        if not rel.startswith("raw/") or not rel.endswith(".md"):
            continue
        path = root / rel
        if not path.is_file():
            continue
        frontmatter, _ = read_markdown(path)
        if frontmatter.get("type") != "source":
            continue
        source_id = str(frontmatter.get("id") or "").strip()
        if not source_id:
            raise ValueError(f"Applied source `{rel}` is missing its id.")
        update_sources_registry(root, source_id, rel, frontmatter)
    after = registry_path.read_bytes() if registry_path.exists() else None
    return before != after


def restore_file_snapshot(path: Path, content: bytes | None) -> None:
    """Restore one file after a failed mechanical apply step.

    Args:
        path: File to restore.
        content: Original bytes, or ``None`` if the file did not exist.
    """

    if content is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def refresh_retrieval_layers(root: Path, config: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Rebuild generated retrieval layers after durable files change.

    The durable patch remains applied if an optional local dependency is
    unavailable. The returned layer result makes that degraded state visible,
    and freshness-aware search will retry when the dependency is restored.

    Args:
        root: Resolved vault root.
        config: Optional loaded vault configuration.

    Returns:
        Per-layer refresh results.
    """

    current = config or load_config(root)
    results: dict[str, dict[str, Any]] = {}
    try:
        results["catalog"] = rebuild_index(root)
    except Exception as exc:  # noqa: BLE001 - durable apply must remain recoverable
        results["catalog"] = {"status": "error", "error": str(exc)}
    if current.get("retrieval", {}).get("enable_vector", False):
        try:
            from .vectors import rebuild_vectors

            results["vector"] = rebuild_vectors(root)
        except Exception as exc:  # noqa: BLE001 - durable apply must remain recoverable
            results["vector"] = {"status": "error", "error": str(exc)}
    if current.get("retrieval", {}).get("enable_graph", False):
        try:
            from .graph import rebuild_graph

            results["graph"] = rebuild_graph(root)
        except Exception as exc:  # noqa: BLE001 - durable apply must remain recoverable
            results["graph"] = {"status": "error", "error": str(exc)}
    return results


def files_from_diff(diff_text: str) -> list[str]:
    """Extract changed file paths from a unified diff.

    Args:
        diff_text: Unified diff text.

    Returns:
        Sorted unique file paths.
    """
    files: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            files.append(line[6:].strip())
        elif line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4 and parts[3].startswith("b/"):
                files.append(parts[3][2:])
    return sorted(set(files))


def prepare_diff(root: Path, diff_text: str) -> PreparedDiff:
    """Prepare a patch diff for validation and Git application.

    Args:
        root: Resolved vault root.
        diff_text: Git unified diff or Codex apply_patch-style text.

    Returns:
        Prepared diff details. Conversion errors are returned in ``error`` so
        validation can report them alongside other patch findings.
    """

    diff_text = normalize_patch_text(diff_text)
    if not diff_text.strip():
        return PreparedDiff("", [])
    if is_apply_patch_format(diff_text):
        try:
            converted = apply_patch_text_to_git_diff(root, diff_text)
        except ValueError as exc:
            return PreparedDiff(diff_text, files_from_apply_patch_headers(diff_text), error=str(exc))
        return PreparedDiff(converted, files_from_diff(converted), converted=True)
    return PreparedDiff(diff_text, files_from_diff(diff_text))


def prepare_diff_for_apply(root: Path, diff_text: str) -> tuple[PreparedDiff, bool]:
    """Prepare a diff and rebase legacy append-only source registration.

    Older structured proposals included an append to the shared source
    registry. Independent proposals then conflicted after the first registry
    append. When the registry section only registers raw files added by the
    same proposal, it is safe to perform that equivalent bookkeeping after the
    reviewed files are applied.

    Args:
        root: Resolved vault root.
        diff_text: Stored proposal diff.

    Returns:
        Effective diff and whether source registration became mechanical.
    """

    prepared = prepare_diff(root, diff_text)
    if prepared.error or "registry/sources.yml" not in prepared.files:
        return prepared, False
    sections = split_git_diff_sections(prepared.text)
    raw_targets = {path for path in prepared.files if path.startswith("raw/") and path.endswith(".md")}
    registry_sections = [section for section in sections if section.startswith("diff --git a/registry/sources.yml b/registry/sources.yml")]
    if len(registry_sections) != 1 or not append_only_source_registry_section(registry_sections[0], raw_targets):
        return prepared, False
    effective_text = "".join(
        section
        for section in sections
        if not section.startswith("diff --git a/registry/sources.yml b/registry/sources.yml")
    )
    return (
        PreparedDiff(
            text=effective_text,
            files=files_from_diff(effective_text),
            converted=prepared.converted,
            error=prepared.error,
        ),
        True,
    )


def split_git_diff_sections(diff_text: str) -> list[str]:
    """Split unified Git text into complete per-file sections.

    Args:
        diff_text: Unified Git diff text.

    Returns:
        Diff sections, including any preamble as the first section.
    """

    sections: list[list[str]] = []
    current: list[str] = []
    for line in diff_text.splitlines(keepends=True):
        if line.startswith("diff --git ") and current:
            sections.append(current)
            current = []
        current.append(line)
    if current:
        sections.append(current)
    return ["".join(section) for section in sections]


def append_only_source_registry_section(section: str, raw_targets: set[str]) -> bool:
    """Return whether a registry diff only adds entries for proposed sources.

    Args:
        section: One ``registry/sources.yml`` diff section.
        raw_targets: Raw Markdown files added by the same proposal.

    Returns:
        ``True`` when the section can be replaced by mechanical registration.
    """

    if not raw_targets or "--- a/registry/sources.yml" not in section or "+++ b/registry/sources.yml" not in section:
        return False
    added: list[str] = []
    removed: list[str] = []
    in_hunk = False
    for line in section.splitlines():
        if line.startswith("@@"):
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith("-"):
            removed.append(line[1:])
            continue
        if line.startswith("+"):
            added.append(line[1:])
    if removed and [line.strip() for line in removed if line.strip()] != ["sources: []"]:
        return False
    if not added:
        return False
    registry_text = "\n".join(added) + "\n"
    if not registry_text.lstrip().startswith("sources:"):
        registry_text = "sources:\n" + registry_text
    try:
        parsed = parse_yaml(registry_text)
    except MemoryConfigError:
        return False
    entries = parsed.get("sources") if isinstance(parsed, dict) else None
    if not isinstance(entries, list) or not entries:
        return False
    required = {"id", "path", "hash", "source_type", "imported_at", "sensitivity"}
    return all(
        isinstance(item, dict)
        and required <= set(item)
        and isinstance(item.get("path"), str)
        and item["path"] in raw_targets
        for item in entries
    )


def is_apply_patch_format(diff_text: str) -> bool:
    """Return whether text looks like Codex apply_patch format.

    Args:
        diff_text: Patch text to inspect.

    Returns:
        ``True`` when the text starts with the apply_patch sentinel.
    """

    return diff_text.lstrip().startswith("*** Begin Patch")


def files_from_apply_patch_headers(diff_text: str) -> list[str]:
    """Extract changed paths from Codex apply_patch-style headers.

    Args:
        diff_text: apply_patch-style patch text.

    Returns:
        Sorted unique changed paths.
    """

    files: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith("*** Add File: "):
            files.append(line.removeprefix("*** Add File: ").strip())
        elif line.startswith("*** Update File: "):
            files.append(line.removeprefix("*** Update File: ").strip())
        elif line.startswith("*** Delete File: "):
            files.append(line.removeprefix("*** Delete File: ").strip())
        elif line.startswith("*** Move to: "):
            files.append(line.removeprefix("*** Move to: ").strip())
    return sorted(set(files))


def apply_patch_text_to_git_diff(root: Path, diff_text: str) -> str:
    """Convert Codex apply_patch-style text into a unified Git diff.

    Args:
        root: Resolved vault root.
        diff_text: apply_patch-style patch text.

    Returns:
        Unified Git diff text.

    Raises:
        ValueError: If the patch syntax or target files cannot be converted.
    """

    lines = diff_text.splitlines()
    first = next((line.strip() for line in lines if line.strip()), "")
    last = next((line.strip() for line in reversed(lines) if line.strip()), "")
    if first != "*** Begin Patch" or last != "*** End Patch":
        raise ValueError("apply_patch-style content must start with `*** Begin Patch` and end with `*** End Patch`.")

    operations: list[dict[str, Any]] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.strip() in {"*** Begin Patch", "*** End Patch"}:
            index += 1
            continue
        if line.startswith("*** Add File: "):
            index = parse_add_operation(lines, index, operations)
        elif line.startswith("*** Delete File: "):
            operations.append({"kind": "delete", "path": line.removeprefix("*** Delete File: ").strip()})
            index += 1
        elif line.startswith("*** Update File: "):
            index = parse_update_operation(lines, index, operations)
        elif not line.strip():
            index += 1
        else:
            raise ValueError(f"Unsupported apply_patch line: {line}")

    if not operations:
        raise ValueError("apply_patch-style content did not contain any file operations.")

    rendered: list[str] = []
    for operation in operations:
        rendered.append(render_git_diff_for_operation(root, operation))
    return "\n".join(part.rstrip("\n") for part in rendered if part).rstrip() + "\n"


def parse_add_operation(lines: list[str], index: int, operations: list[dict[str, Any]]) -> int:
    """Parse one apply_patch add-file operation.

    Args:
        lines: Patch lines.
        index: Current header index.
        operations: Parsed operations to append to.

    Returns:
        Next unread line index.
    """

    path = lines[index].removeprefix("*** Add File: ").strip()
    index += 1
    content: list[str] = []
    while index < len(lines) and not lines[index].startswith("*** "):
        line = lines[index]
        if not line.startswith("+"):
            raise ValueError(f"Add file operation for `{path}` contains a line without `+` prefix.")
        content.append(line[1:])
        index += 1
    operations.append({"kind": "add", "path": path, "after": content})
    return index


def parse_update_operation(lines: list[str], index: int, operations: list[dict[str, Any]]) -> int:
    """Parse one apply_patch update-file operation.

    Args:
        lines: Patch lines.
        index: Current header index.
        operations: Parsed operations to append to.

    Returns:
        Next unread line index.
    """

    path = lines[index].removeprefix("*** Update File: ").strip()
    index += 1
    move_to: str | None = None
    changes: list[str] = []
    while index < len(lines) and not operation_header(lines[index]):
        line = lines[index]
        if line.startswith("*** Move to: "):
            move_to = line.removeprefix("*** Move to: ").strip()
        elif line.startswith(("@@", "+", "-", " ")):
            changes.append(line)
        elif not line.strip():
            changes.append(" " + line)
        else:
            raise ValueError(f"Unsupported update line for `{path}`: {line}")
        index += 1
    operations.append({"kind": "update", "path": path, "move_to": move_to, "changes": changes})
    return index


def operation_header(line: str) -> bool:
    """Return whether a line starts a new apply_patch operation.

    Args:
        line: Patch line.

    Returns:
        ``True`` for file operation headers or the end sentinel.
    """

    return line.startswith(("*** Add File: ", "*** Update File: ", "*** Delete File: ", "*** End Patch"))


def render_git_diff_for_operation(root: Path, operation: dict[str, Any]) -> str:
    """Render one parsed operation as a Git diff.

    Args:
        root: Resolved vault root.
        operation: Parsed operation dictionary.

    Returns:
        Unified Git diff text.

    Raises:
        ValueError: If the operation cannot be rendered safely.
    """

    kind = operation["kind"]
    path = str(operation["path"])
    if kind == "add":
        if (root / path).exists():
            raise ValueError(f"Cannot add `{path}` because it already exists.")
        return render_unified_diff(path, [], operation["after"], new_file=True)
    if kind == "delete":
        before = read_patch_target_lines(root, path)
        return render_unified_diff(path, before, [], deleted_file=True)
    if kind == "update":
        before = read_patch_target_lines(root, path)
        after = apply_update_lines(before, operation["changes"], path)
        move_to = operation.get("move_to")
        if move_to:
            if (root / move_to).exists():
                raise ValueError(f"Cannot move `{path}` to `{move_to}` because the destination exists.")
            return render_unified_diff(path, before, [], deleted_file=True) + "\n" + render_unified_diff(move_to, [], after, new_file=True)
        return render_unified_diff(path, before, after)
    raise ValueError(f"Unsupported apply_patch operation: {kind}")


def read_patch_target_lines(root: Path, path: str) -> list[str]:
    """Read target file lines for patch conversion.

    Args:
        root: Resolved vault root.
        path: Vault-relative file path.

    Returns:
        File lines without trailing newline markers.

    Raises:
        ValueError: If the target does not exist or is not a file.
    """

    target = root / path
    if not target.is_file():
        raise ValueError(f"Cannot update `{path}` because it does not exist.")
    return target.read_text(encoding="utf-8").splitlines()


def apply_update_lines(before: list[str], changes: list[str], path: str) -> list[str]:
    """Apply apply_patch update lines to an in-memory file.

    Args:
        before: Original file lines.
        changes: apply_patch update lines.
        path: Target path, used in error messages.

    Returns:
        Updated file lines.

    Raises:
        ValueError: If context or removed lines cannot be matched.
    """

    after = before[:]
    cursor = 0
    for hunk in split_apply_patch_hunks(changes):
        existing = [line[1:] for line in hunk if line[:1] in {" ", "-"}]
        replacement = [line[1:] for line in hunk if line[:1] in {" ", "+"}]
        if not existing:
            after[cursor:cursor] = replacement
            cursor += len(replacement)
            continue
        position = find_line_sequence(after, existing, cursor)
        if position is None:
            position = find_line_sequence(after, existing, 0)
        if position is None:
            raise ValueError(f"Could not match update context while converting apply_patch content for `{path}`.")
        after[position : position + len(existing)] = replacement
        cursor = position + len(replacement)
    return after


def split_apply_patch_hunks(changes: list[str]) -> list[list[str]]:
    """Split update lines into hunks.

    Args:
        changes: apply_patch update lines.

    Returns:
        Hunk line groups without ``@@`` markers.
    """

    hunks: list[list[str]] = []
    current: list[str] = []
    for line in changes:
        if line.startswith("@@"):
            if current:
                hunks.append(current)
                current = []
            continue
        if line[:1] in {" ", "+", "-"}:
            current.append(line)
    if current:
        hunks.append(current)
    return hunks


def find_line_sequence(lines: list[str], needle: list[str], start: int) -> int | None:
    """Find a sequence of lines.

    Args:
        lines: Candidate lines.
        needle: Sequence to find.
        start: Preferred starting index.

    Returns:
        Matching index or ``None``.
    """

    for index in range(start, len(lines) - len(needle) + 1):
        if lines[index : index + len(needle)] == needle:
            return index
    return None


def render_unified_diff(path: str, before: list[str], after: list[str], new_file: bool = False, deleted_file: bool = False) -> str:
    """Render file contents as a Git-style unified diff.

    Args:
        path: Vault-relative file path.
        before: Original file lines.
        after: Updated file lines.
        new_file: Whether this is a new file.
        deleted_file: Whether this deletes an existing file.

    Returns:
        Unified Git diff text.
    """

    header = [f"diff --git a/{path} b/{path}"]
    if new_file:
        header.append("new file mode 100644")
        fromfile = "/dev/null"
        tofile = f"b/{path}"
    elif deleted_file:
        header.append("deleted file mode 100644")
        fromfile = f"a/{path}"
        tofile = "/dev/null"
    else:
        fromfile = f"a/{path}"
        tofile = f"b/{path}"
    body = list(difflib.unified_diff(before, after, fromfile=fromfile, tofile=tofile, lineterm=""))
    return "\n".join(header + body) + "\n"


def validate_patched_result(root: Path, diff_text: str, files_changed: list[str]) -> dict[str, Any]:
    """Apply a diff in a temporary vault copy and validate the result.

    Args:
        root: Resolved vault root.
        diff_text: Unified diff text.
        files_changed: Vault-relative paths changed by the diff.

    Returns:
        Validation report for the patched copy.
    """
    with tempfile.TemporaryDirectory() as tmp:
        temp_root = Path(tmp) / "vault"
        ignore = shutil.ignore_patterns(".git", ".generated", "__pycache__")
        shutil.copytree(root, temp_root, ignore=ignore)
        apply_diff(temp_root, diff_text, check_only=False)
        return validate_vault(temp_root, paths=files_changed, write_report=False)


def unrelated_dirty_paths(root: Path, patch_id: str, files_changed: list[str] | None = None) -> list[str]:
    """Return dirty Git paths unrelated to a patch proposal.

    Args:
        root: Resolved vault root.
        patch_id: Patch directory id.
        files_changed: Patch target paths that must not already be dirty.

    Returns:
        Dirty paths outside the patch metadata and generated artifacts.
    """
    allowed_prefix = f"inbox/proposed-patches/{patch_id}/"
    patch_paths = set(files_changed or [])
    disposable_paths = obsidian_generated_paths(root)
    unrelated: list[str] = []
    for status, path in porcelain_entries(root):
        if path.startswith(allowed_prefix):
            continue
        if path.startswith("inbox/proposed-patches/"):
            continue
        if path == ".generated" or path.startswith(".generated/"):
            continue
        if path in disposable_paths or path == ".obsidian" or path.startswith(".obsidian/"):
            continue
        if status == "??" and path not in patch_paths:
            continue
        unrelated.append(path)
    return unrelated


def obsidian_generated_paths(root: Path) -> set[str]:
    """Return disposable view-pack paths recorded by the Obsidian manifest.

    Args:
        root: Resolved vault root.

    Returns:
        Vault-relative paths that can be regenerated from durable memory.
    """

    manifest_rel = ".memory/obsidian/generated-manifest.json"
    paths = {manifest_rel, ".memory/obsidian/view-pack.yaml"}
    manifest_path = root / manifest_rel
    if not manifest_path.exists():
        return paths
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return paths
    files = manifest.get("files") if isinstance(manifest, dict) else None
    if isinstance(files, dict):
        paths.update(to_posix_path(str(item)).removeprefix("./") for item in files)
    return paths


def patch_metadata_files(root: Path, patch_id: str) -> list[str]:
    """List files that belong to a patch proposal directory.

    Args:
        root: Resolved vault root.
        patch_id: Patch directory id.

    Returns:
        Vault-relative metadata file paths.
    """
    patch_dir = root / "inbox" / "proposed-patches" / patch_id
    if not patch_dir.exists():
        return []
    return [to_posix_path(path.relative_to(root)) for path in patch_dir.rglob("*") if path.is_file()]


def rollback_instruction(commit_hash: str | None, log_commit_hash: str | None) -> str | None:
    """Build rollback guidance for applied patch commits.

    Args:
        commit_hash: Patch content commit hash, if any.
        log_commit_hash: Log entry commit hash, if any.

    Returns:
        Git revert command text, or ``None`` when no commits exist.
    """
    commits = [item for item in [log_commit_hash, commit_hash] if item]
    if not commits:
        return None
    return "git revert " + " ".join(commits)


def format_log_entry(patch_id: str, patch_data: dict[str, Any], commit_hash: str | None) -> str:
    """Format a durable log entry for an applied patch.

    Args:
        patch_id: Patch directory id.
        patch_data: Parsed patch metadata.
        commit_hash: Commit hash for the applied patch.

    Returns:
        Markdown log entry text.
    """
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
