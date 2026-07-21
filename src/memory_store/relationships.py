"""Typed relationship helpers shared by graph and write workflows."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from typing import Any


PREDICATE_PATTERN = r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*$"
PREDICATE_RE = re.compile(PREDICATE_PATTERN)
RELATIONSHIP_CONFIDENCE = {"low", "medium", "high", "unknown"}
RELATIONSHIP_STATUSES = {"active", "superseded", "contradicted", "expired"}
RELATIONSHIP_ID_PATTERN = r"^[A-Za-z][A-Za-z0-9._:-]{2,127}$"
RELATIONSHIP_ID_RE = re.compile(RELATIONSHIP_ID_PATTERN)
RELATIONSHIP_KEYS = {
    "relationship_id",
    "predicate",
    "target",
    "statement",
    "evidence",
    "confidence",
    "valid_from",
    "valid_to",
    "recorded_at",
    "status",
    "supersedes",
}


def normalize_predicate(value: Any) -> str:
    """Return a graph-safe ``UPPER_SNAKE_CASE`` predicate.

    Args:
        value: Raw predicate value.

    Returns:
        Normalized predicate.

    Raises:
        ValueError: If the value contains no usable characters.
    """

    text = str(value or "").strip()
    predicate = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_").upper()
    if not predicate:
        raise ValueError("Relationship predicate must not be empty.")
    if not predicate[0].isalpha():
        predicate = f"REL_{predicate}"
    return predicate


def normalize_relationships(value: Any) -> list[dict[str, Any]]:
    """Validate, normalize, and deduplicate relationship mappings.

    Args:
        value: Relationship mapping list from a structured proposal.

    Returns:
        Canonical predicate/target mappings with optional fact qualifiers.

    Raises:
        ValueError: If a mapping is incomplete or contains invalid qualifiers.
    """

    if value is None or value == "":
        return []
    if not isinstance(value, list):
        raise ValueError("Relationships must be a list of predicate/target mappings.")

    relationships: list[dict[str, Any]] = []
    seen: set[tuple[str, ...]] = set()
    ids: dict[str, tuple[str, ...]] = {}
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Each relationship must be a mapping with `predicate` and `target`.")
        predicate = normalize_predicate(item.get("predicate"))
        target = str(item.get("target") or "").strip()
        if not target:
            raise ValueError("Relationship target must not be empty.")
        relationship = {"predicate": predicate, "target": target, **relationship_details(item)}
        key = relationship_identity(relationship)
        relationship_id = str(relationship.get("relationship_id") or "")
        if relationship_id:
            previous = ids.get(relationship_id)
            if previous is not None and previous != key:
                raise ValueError(f"Relationship id `{relationship_id}` is used by more than one assertion.")
            ids[relationship_id] = key
        if key in seen:
            continue
        seen.add(key)
        relationships.append(relationship)
    return relationships


def relationship_details(item: dict[str, Any]) -> dict[str, str]:
    """Validate optional provenance and temporal fields on one relationship.

    Args:
        item: Raw relationship mapping.

    Returns:
        Normalized optional detail fields.

    Raises:
        ValueError: If a detail field is unknown or invalid.
    """

    unknown = sorted(set(item) - RELATIONSHIP_KEYS)
    if unknown:
        raise ValueError(f"Unsupported relationship fields: {', '.join(unknown)}.")

    details: dict[str, str] = {}
    relationship_id = optional_text(item.get("relationship_id"), "Relationship id", maximum=128)
    statement = optional_text(item.get("statement"), "Relationship statement", maximum=1_000, collapse=True)
    evidence = optional_text(item.get("evidence"), "Relationship evidence", maximum=1_000)
    confidence = optional_text(item.get("confidence"), "Relationship confidence", maximum=32)
    valid_from = optional_date(item.get("valid_from"), "Relationship valid_from")
    valid_to = optional_date(item.get("valid_to"), "Relationship valid_to")
    recorded_at = optional_date(item.get("recorded_at"), "Relationship recorded_at")
    status = optional_text(item.get("status"), "Relationship status", maximum=32)
    supersedes = optional_text(item.get("supersedes"), "Relationship supersedes", maximum=128)

    if relationship_id and not RELATIONSHIP_ID_RE.fullmatch(relationship_id):
        raise ValueError("Relationship id contains unsupported characters.")
    if confidence and confidence not in RELATIONSHIP_CONFIDENCE:
        choices = ", ".join(sorted(RELATIONSHIP_CONFIDENCE))
        raise ValueError(f"Relationship confidence must be one of: {choices}.")
    if status and status not in RELATIONSHIP_STATUSES:
        choices = ", ".join(sorted(RELATIONSHIP_STATUSES))
        raise ValueError(f"Relationship status must be one of: {choices}.")
    if supersedes and not RELATIONSHIP_ID_RE.fullmatch(supersedes):
        raise ValueError("Relationship supersedes must name a valid relationship id.")
    if relationship_id and supersedes == relationship_id:
        raise ValueError("A relationship cannot supersede itself.")
    if valid_from and valid_to and valid_to < valid_from:
        raise ValueError("Relationship valid_to must not precede valid_from.")
    if any((evidence, confidence, valid_from, valid_to, recorded_at, status, supersedes)) and not statement:
        raise ValueError("Relationship fact qualifiers require a statement.")

    if relationship_id:
        details["relationship_id"] = relationship_id
    if statement:
        details["statement"] = statement
    if evidence:
        details["evidence"] = evidence
    if confidence:
        details["confidence"] = confidence
    if valid_from:
        details["valid_from"] = valid_from
    if valid_to:
        details["valid_to"] = valid_to
    if recorded_at:
        details["recorded_at"] = recorded_at
    if status:
        details["status"] = status
    if supersedes:
        details["supersedes"] = supersedes
    return details


def relationship_records(source_path: str, value: Any) -> list[dict[str, Any]]:
    """Return normalized assertions with stable relationship identifiers.

    Existing vaults do not need to be migrated before graph or retrieval use.
    A deterministic identifier is projected for a legacy relationship until a
    reviewed update persists that identifier in Markdown.

    Args:
        source_path: Vault-relative page containing the relationships.
        value: Relationship mappings from page frontmatter.

    Returns:
        Normalized relationships containing ``relationship_id``.
    """

    records: list[dict[str, Any]] = []
    used: set[str] = set()
    for relationship in normalize_relationships(value):
        record = dict(relationship)
        relationship_id = str(record.get("relationship_id") or relationship_assertion_id(source_path, record))
        if relationship_id in used:
            suffix = 2
            candidate = f"{relationship_id}_{suffix}"
            while candidate in used:
                suffix += 1
                candidate = f"{relationship_id}_{suffix}"
            relationship_id = candidate
        used.add(relationship_id)
        record["relationship_id"] = relationship_id
        records.append(record)
    return records


def relationship_assertion_id(source_path: str, relationship: dict[str, Any]) -> str:
    """Build a deterministic identifier for a legacy relationship assertion.

    Args:
        source_path: Vault-relative page containing the assertion.
        relationship: Normalized relationship mapping.

    Returns:
        Stable identifier prefixed with ``rel_``.
    """

    canonical = {
        key: relationship[key]
        for key in sorted(relationship)
        if key != "relationship_id" and relationship.get(key) not in {None, ""}
    }
    payload = f"{source_path.replace('\\\\', '/')}\n{json.dumps(canonical, sort_keys=True, separators=(',', ':'))}"
    return f"rel_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:20]}"


def relationship_identity(relationship: dict[str, Any]) -> tuple[str, ...]:
    """Return a stable identity for one relationship assertion.

    Args:
        relationship: Normalized relationship mapping.

    Returns:
        Tuple used for deduplication without collapsing temporal assertions.
    """

    return tuple(str(relationship.get(field) or "") for field in sorted(RELATIONSHIP_KEYS))


def optional_text(value: Any, label: str, *, maximum: int, collapse: bool = False) -> str:
    """Validate one optional relationship text field.

    Args:
        value: Raw field value.
        label: Human-readable field name for errors.
        maximum: Maximum accepted character count.
        collapse: Whether internal whitespace should be normalized.

    Returns:
        Trimmed text or an empty string when omitted.

    Raises:
        ValueError: If the value is not a bounded non-empty string.
    """

    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string.")
    text = " ".join(value.split()) if collapse else value.strip()
    if not text:
        raise ValueError(f"{label} must not be empty.")
    if len(text) > maximum:
        raise ValueError(f"{label} must not exceed {maximum} characters.")
    return text


def optional_date(value: Any, label: str) -> str:
    """Validate one optional ISO date relationship field.

    Args:
        value: Raw field value.
        label: Human-readable field name for errors.

    Returns:
        ISO date text or an empty string when omitted.

    Raises:
        ValueError: If the value is not an ISO date string.
    """

    text = optional_text(value, label, maximum=10)
    if not text:
        return ""
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label} must use YYYY-MM-DD.") from exc
    return text
