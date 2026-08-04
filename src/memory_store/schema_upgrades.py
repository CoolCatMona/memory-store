"""Reviewable, additive schema upgrades for existing memory vaults."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from .locking import vault_operation_lock
from .patches import create_patch, overlapping_pending_patches, render_unified_diff, validate_patch
from .scaffold import template_root

FRONTMATTER_SCHEMA_PATH = ".memory/schema/frontmatter.schema.json"
RELATIONSHIP_REVIEW_PROPERTY = "relationship_review"


def relationship_review_schema_status(vault_path: str | Path) -> dict[str, Any]:
    """Report whether a vault schema recognizes relationship-review metadata."""

    root = Path(vault_path).resolve()
    schema_path = root / FRONTMATTER_SCHEMA_PATH
    if not schema_path.is_file():
        return {
            "status": "missing_schema",
            "supported": False,
            "path": FRONTMATTER_SCHEMA_PATH,
            "message": "The vault frontmatter schema is missing.",
        }
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {
            "status": "invalid_schema",
            "supported": False,
            "path": FRONTMATTER_SCHEMA_PATH,
            "message": f"The vault frontmatter schema is not valid JSON: {exc}",
        }
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(properties, dict):
        return {
            "status": "invalid_schema",
            "supported": False,
            "path": FRONTMATTER_SCHEMA_PATH,
            "message": "The vault frontmatter schema has no properties object.",
        }
    required = schema.get("required", [])
    if not isinstance(required, list):
        return {
            "status": "invalid_schema",
            "supported": False,
            "path": FRONTMATTER_SCHEMA_PATH,
            "message": "The vault frontmatter schema has an invalid required field list.",
        }
    if RELATIONSHIP_REVIEW_PROPERTY in required:
        return {
            "status": "custom_definition",
            "supported": False,
            "path": FRONTMATTER_SCHEMA_PATH,
            "message": "The vault requires relationship-review metadata. Review this custom rule manually.",
        }
    if RELATIONSHIP_REVIEW_PROPERTY in properties:
        expected = packaged_relationship_review_property()
        if properties[RELATIONSHIP_REVIEW_PROPERTY] != expected:
            return {
                "status": "custom_definition",
                "supported": False,
                "path": FRONTMATTER_SCHEMA_PATH,
                "message": (
                    "The vault has a different relationship-review schema definition. "
                    "Review it manually before backfill."
                ),
            }
        return {
            "status": "supported",
            "supported": True,
            "path": FRONTMATTER_SCHEMA_PATH,
            "message": "The vault schema recognizes relationship-review metadata.",
        }
    return {
        "status": "upgrade_available",
        "supported": False,
        "path": FRONTMATTER_SCHEMA_PATH,
        "message": "Add the optional relationship-review property before review backfill.",
    }


@vault_operation_lock("proposal", "schema.propose-relationship-review")
def propose_relationship_review_schema_upgrade(vault_path: str | Path) -> dict[str, Any]:
    """Create one additive schema proposal without changing the schema directly."""

    root = Path(vault_path).resolve()
    state = relationship_review_schema_status(root)
    if state["status"] == "supported":
        return {"status": "ok", "action": "unchanged", "schema": state}
    if state["status"] != "upgrade_available":
        raise ValueError(str(state["message"]))

    overlaps = overlapping_pending_patches(root, "", [FRONTMATTER_SCHEMA_PATH])
    if overlaps:
        joined = ", ".join(overlaps)
        raise ValueError(f"Pending proposals already target the frontmatter schema: {joined}.")

    schema_path = root / FRONTMATTER_SCHEMA_PATH
    current_text = schema_path.read_text(encoding="utf-8")
    current = json.loads(current_text)
    updated = copy.deepcopy(current)
    property_schema = copy.deepcopy(packaged_relationship_review_property())
    updated["properties"][RELATIONSHIP_REVIEW_PROPERTY] = property_schema
    updated_text = insert_json_object_property(
        current_text,
        object_property="properties",
        property_name=RELATIONSHIP_REVIEW_PROPERTY,
        property_value=property_schema,
    )
    if json.loads(updated_text) != updated:
        raise RuntimeError("The additive schema edit did not preserve the existing schema.")
    diff_text = render_unified_diff(
        FRONTMATTER_SCHEMA_PATH,
        current_text.splitlines(),
        updated_text.splitlines(),
    )
    proposal = create_patch(
        root,
        "Add optional relationship review schema",
        diff_text=diff_text,
        rationale=(
            "# Rationale\n\n"
            "Add the optional `relationship_review` property for a gradual relationship audit.\n\n"
            "This proposal does not change existing memory pages. Existing pages remain valid.\n"
        ),
        risk_level="low",
    )
    validation = validate_patch(root, proposal["patch_id"])
    return {
        **proposal,
        "status": validation["status"],
        "action": "proposed",
        "validation_status": validation["status"],
        "files_changed": validation["files_changed"],
        "errors": validation["errors"],
        "warnings": validation["warnings"],
        "schema": state,
    }


def packaged_relationship_review_property() -> dict[str, Any]:
    """Return the installed relationship-review schema property."""

    packaged_path = template_root() / "default" / FRONTMATTER_SCHEMA_PATH
    packaged = json.loads(packaged_path.read_text(encoding="utf-8"))
    packaged_properties = packaged.get("properties") if isinstance(packaged, dict) else None
    if not isinstance(packaged_properties, dict):
        raise RuntimeError("The installed template has no schema properties object.")
    property_schema = packaged_properties.get(RELATIONSHIP_REVIEW_PROPERTY)
    if not isinstance(property_schema, dict):
        raise RuntimeError("The installed template has no relationship-review schema property.")
    return property_schema


def insert_json_object_property(
    text: str,
    *,
    object_property: str,
    property_name: str,
    property_value: Any,
) -> str:
    """Insert one property without reformatting the surrounding JSON text."""

    matches = re.finditer(rf'"{re.escape(object_property)}"\s*:\s*\{{', text)
    match = next((item for item in matches if json_nesting_at(text, item.start()) == (1, 0)), None)
    if match is None:
        raise ValueError(f"The JSON document has no `{object_property}` object.")
    opening = text.find("{", match.start())
    closing = matching_json_object_end(text, opening)
    before_closing = text[:closing]
    stripped = before_closing.rstrip()
    has_properties = bool(text[opening + 1 : closing].strip())
    closing_line = text.rfind("\n", 0, closing)
    closing_indent = text[closing_line + 1 : closing] if closing_line >= 0 else ""

    value_lines = json.dumps(property_value, indent=2, ensure_ascii=False).splitlines()
    rendered = f'    {json.dumps(property_name)}: {value_lines[0]}'
    if len(value_lines) > 1:
        rendered += "\n" + "\n".join(f"    {line}" for line in value_lines[1:])
    separator = "," if has_properties else ""
    newline = "\r\n" if "\r\n" in text else "\n"
    return stripped + separator + newline + rendered.replace("\n", newline) + newline + closing_indent + text[closing:]


def matching_json_object_end(text: str, opening: int) -> int:
    """Return the matching closing brace for one JSON object."""

    depth = 0
    in_string = False
    escaped = False
    for index in range(opening, len(text)):
        character = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth == 0:
                return index
    raise ValueError("The JSON object is not closed.")


def json_nesting_at(text: str, stop: int) -> tuple[int, int]:
    """Return object and array nesting before one JSON character."""

    object_depth = 0
    array_depth = 0
    in_string = False
    escaped = False
    for character in text[:stop]:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character == "{":
            object_depth += 1
        elif character == "}":
            object_depth -= 1
        elif character == "[":
            array_depth += 1
        elif character == "]":
            array_depth -= 1
    return object_depth, array_depth
