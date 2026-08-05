"""Configuration and YAML helpers for memory vaults.

This module intentionally implements a small YAML subset instead of depending on
PyYAML. The vault format stays human-editable while the base package remains
dependency-light.
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path, PurePosixPath
from typing import Any


class MemoryConfigError(RuntimeError):
    """Raised when a vault configuration cannot be loaded."""


SCALAR_TRUE = {"true", "yes", "on"}
SCALAR_FALSE = {"false", "no", "off"}
SCALAR_NULL = {"null", "none", "~"}
MAX_EVIDENCE_TOKENS = 100_000

RETRIEVAL_SETTING_DEFAULTS = {
    "default_limit": 6,
    "max_limit": 20,
    "candidate_multiplier": 3,
    "context_max_chars": 6000,
    "context_max_tokens": 1500,
    "passage_limit_per_result": 1,
    "snippet_chars": 240,
    "source_path_limit": 4,
    "source_snippet_limit": 1,
    "source_snippet_chars": 360,
    "fact_limit_per_result": 2,
    "fact_statement_chars": 240,
    "related_per_result": 2,
    "related_limit": 8,
}


def parse_yaml(text: str) -> Any:
    """Parse the small YAML subset used by this project.

    This parser intentionally supports only mappings, nested mappings, lists,
    inline scalar lists, strings, booleans, integers, and nulls. It keeps the
    first version dependency-light while preserving human-editable YAML files.

    Args:
        text: YAML text to parse.

    Returns:
        Parsed Python data made from dictionaries, lists, and scalar values.

    Raises:
        MemoryConfigError: If the text cannot be parsed as the supported subset.
    """

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines: list[tuple[int, str]] = []
    for raw in normalized.split("\n"):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        lines.append((indent, raw.strip()))

    if not lines:
        return {}

    def parse_block(index: int, indent: int) -> tuple[Any, int]:
        """Parse a nested mapping or list block.

        Args:
            index: Current line index.
            indent: Expected indentation level.

        Returns:
            A parsed value and the next unconsumed line index.
        """

        if index < len(lines) and lines[index][0] == indent and (
            lines[index][1] == "-" or lines[index][1].startswith("- ")
        ):
            return parse_list(index, indent)
        return parse_mapping(index, indent)

    def parse_mapping(index: int, indent: int) -> tuple[dict[str, Any], int]:
        """Parse a YAML mapping at a fixed indentation level.

        Args:
            index: Current line index.
            indent: Expected indentation level.

        Returns:
            A mapping and the next unconsumed line index.
        """

        data: dict[str, Any] = {}
        while index < len(lines):
            line_indent, content = lines[index]
            if line_indent < indent:
                break
            if line_indent > indent:
                raise MemoryConfigError(f"Unexpected indentation near: {content}")
            if content.startswith("- "):
                break
            if ":" not in content:
                raise MemoryConfigError(f"Expected key/value pair near: {content}")
            key, raw_value = content.split(":", 1)
            key = key.strip()
            raw_value = raw_value.strip()
            index += 1
            if raw_value:
                data[key] = parse_scalar(raw_value)
                continue
            if index >= len(lines) or lines[index][0] <= indent:
                data[key] = {}
                continue
            data[key], index = parse_block(index, lines[index][0])
        return data, index

    def parse_list(index: int, indent: int) -> tuple[list[Any], int]:
        """Parse a YAML list at a fixed indentation level.

        Args:
            index: Current line index.
            indent: Expected indentation level.

        Returns:
            A list and the next unconsumed line index.
        """

        items: list[Any] = []
        while index < len(lines):
            line_indent, content = lines[index]
            if line_indent < indent:
                break
            if line_indent != indent or not (content == "-" or content.startswith("- ")):
                break
            item = content[1:].strip()
            index += 1
            if not item:
                if index < len(lines) and lines[index][0] > indent:
                    value, index = parse_block(index, lines[index][0])
                else:
                    value = None
                items.append(value)
                continue
            if ":" in item and not is_quoted_scalar(item) and not item.startswith(("http://", "https://")):
                key, raw_value = item.split(":", 1)
                obj: dict[str, Any] = {key.strip(): parse_scalar(raw_value.strip()) if raw_value.strip() else {}}
                while index < len(lines) and lines[index][0] > indent:
                    nested_indent, nested_content = lines[index]
                    if nested_indent <= indent:
                        break
                    if ":" not in nested_content:
                        raise MemoryConfigError(f"Expected nested key/value near: {nested_content}")
                    nested_key, nested_value = nested_content.split(":", 1)
                    obj[nested_key.strip()] = parse_scalar(nested_value.strip()) if nested_value.strip() else {}
                    index += 1
                items.append(obj)
            else:
                items.append(parse_scalar(item))
        return items, index

    data, final_index = parse_block(0, lines[0][0])
    if final_index != len(lines):
        raise MemoryConfigError("Could not parse full YAML document.")
    return data


def parse_scalar(value: str) -> Any:
    """Parse a scalar value from the supported YAML subset.

    Args:
        value: Raw scalar text.

    Returns:
        A string, boolean, integer, list, dictionary, or ``None``.
    """

    value = value.strip()
    if value == "":
        return ""
    if value.startswith('"') and value.endswith('"'):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, str) else value[1:-1]
        except json.JSONDecodeError:
            return value[1:-1]
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    lower = value.lower()
    if lower in SCALAR_NULL:
        return None
    if lower in SCALAR_TRUE:
        return True
    if lower in SCALAR_FALSE:
        return False
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [parse_scalar(part.strip()) for part in inner.split(",")]
    if value.startswith("{") and value.endswith("}"):
        return {}
    try:
        if value.isdigit() or (value.startswith("-") and value[1:].isdigit()):
            return int(value)
    except ValueError:
        pass
    return value


def is_quoted_scalar(value: str) -> bool:
    """Return whether a YAML scalar is already quoted.

    Args:
        value: Raw scalar text.

    Returns:
        ``True`` when the value starts and ends with matching quotes.
    """

    return (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'"))


def dump_yaml(data: Any, indent: int = 0) -> str:
    """Serialize supported Python data into deterministic YAML text.

    Args:
        data: Data to serialize.
        indent: Initial indentation level.

    Returns:
        YAML text ending with a newline.
    """

    lines: list[str] = []
    emit_yaml(data, lines, indent)
    return "\n".join(lines) + "\n"


def emit_yaml(data: Any, lines: list[str], indent: int) -> None:
    """Append YAML lines for supported Python data.

    Args:
        data: Data to serialize.
        lines: Mutable output line buffer.
        indent: Current indentation level.
    """

    pad = " " * indent
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, dict):
                lines.append(f"{pad}{key}:")
                emit_yaml(value, lines, indent + 2)
            elif isinstance(value, list):
                if not value:
                    lines.append(f"{pad}{key}: []")
                else:
                    lines.append(f"{pad}{key}:")
                    for item in value:
                        if isinstance(item, dict):
                            lines.append(f"{pad}  -")
                            emit_yaml(item, lines, indent + 4)
                        else:
                            lines.append(f"{pad}  - {format_scalar(item, list_item=True)}")
            else:
                lines.append(f"{pad}{key}: {format_scalar(value)}")
        return
    if isinstance(data, list):
        for item in data:
            lines.append(f"{pad}- {format_scalar(item, list_item=True)}")
        return
    lines.append(f"{pad}{format_scalar(data)}")


def format_scalar(value: Any, list_item: bool = False) -> str:
    """Format a scalar value for the project YAML subset.

    Args:
        value: Scalar or inline list value.
        list_item: Whether the value is emitted as a YAML list item.

    Returns:
        YAML-safe scalar text.
    """

    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(format_scalar(item, list_item=True) for item in value) + "]"
    text = str(value)
    if (
        text == ""
        or text != text.strip()
        or text.startswith(("-", "{", "[", "#", "!", "&", "*", "|", ">", "@", "`"))
        or (":" in text if list_item else ": " in text)
        or "#" in text
        or "\n" in text
        or "\r" in text
    ):
        return json.dumps(text, ensure_ascii=False)
    return text


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Merge two dictionaries recursively without mutating either input.

    Args:
        base: Base dictionary.
        override: Values that should replace or extend ``base``.

    Returns:
        A merged dictionary.
    """

    merged = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def retrieval_settings(config: dict[str, Any]) -> dict[str, int]:
    """Return validated, bounded retrieval settings from a vault configuration.

    Existing vaults may not have the newer limits yet. In that case their
    configured ``default_limit`` remains valid and is used as the implicit
    maximum instead of silently changing search behavior during an upgrade.

    Args:
        config: Parsed vault configuration.

    Returns:
        Integer retrieval settings with bounded defaults.

    Raises:
        MemoryConfigError: If a configured setting is not an integer or is out
            of its supported range.
    """

    retrieval = config.get("retrieval", {})
    if not isinstance(retrieval, dict):
        raise MemoryConfigError("retrieval in memory.yaml must be a mapping.")

    default_limit = config_int(
        retrieval.get("default_limit"),
        "retrieval.default_limit",
        RETRIEVAL_SETTING_DEFAULTS["default_limit"],
        minimum=1,
        maximum=50,
    )
    max_limit = config_int(
        retrieval.get("max_limit"),
        "retrieval.max_limit",
        max(default_limit, RETRIEVAL_SETTING_DEFAULTS["max_limit"]),
        minimum=1,
        maximum=100,
    )
    if default_limit > max_limit:
        raise MemoryConfigError("retrieval.default_limit must not exceed retrieval.max_limit.")

    return {
        "default_limit": default_limit,
        "max_limit": max_limit,
        "candidate_multiplier": config_int(
            retrieval.get("candidate_multiplier"),
            "retrieval.candidate_multiplier",
            RETRIEVAL_SETTING_DEFAULTS["candidate_multiplier"],
            minimum=1,
            maximum=10,
        ),
        "context_max_chars": config_int(
            retrieval.get("context_max_chars"),
            "retrieval.context_max_chars",
            RETRIEVAL_SETTING_DEFAULTS["context_max_chars"],
            minimum=500,
            maximum=100_000,
        ),
        "context_max_tokens": config_int(
            retrieval.get("context_max_tokens"),
            "retrieval.context_max_tokens",
            RETRIEVAL_SETTING_DEFAULTS["context_max_tokens"],
            minimum=64,
            maximum=MAX_EVIDENCE_TOKENS,
        ),
        "passage_limit_per_result": config_int(
            retrieval.get("passage_limit_per_result"),
            "retrieval.passage_limit_per_result",
            RETRIEVAL_SETTING_DEFAULTS["passage_limit_per_result"],
            minimum=1,
            maximum=10,
        ),
        "snippet_chars": config_int(
            retrieval.get("snippet_chars"),
            "retrieval.snippet_chars",
            RETRIEVAL_SETTING_DEFAULTS["snippet_chars"],
            minimum=80,
            maximum=2_000,
        ),
        "source_path_limit": config_int(
            retrieval.get("source_path_limit"),
            "retrieval.source_path_limit",
            RETRIEVAL_SETTING_DEFAULTS["source_path_limit"],
            minimum=0,
            maximum=25,
        ),
        "source_snippet_limit": config_int(
            retrieval.get("source_snippet_limit"),
            "retrieval.source_snippet_limit",
            RETRIEVAL_SETTING_DEFAULTS["source_snippet_limit"],
            minimum=0,
            maximum=10,
        ),
        "source_snippet_chars": config_int(
            retrieval.get("source_snippet_chars"),
            "retrieval.source_snippet_chars",
            RETRIEVAL_SETTING_DEFAULTS["source_snippet_chars"],
            minimum=80,
            maximum=2_000,
        ),
        "fact_limit_per_result": config_int(
            retrieval.get("fact_limit_per_result"),
            "retrieval.fact_limit_per_result",
            RETRIEVAL_SETTING_DEFAULTS["fact_limit_per_result"],
            minimum=0,
            maximum=10,
        ),
        "fact_statement_chars": config_int(
            retrieval.get("fact_statement_chars"),
            "retrieval.fact_statement_chars",
            RETRIEVAL_SETTING_DEFAULTS["fact_statement_chars"],
            minimum=80,
            maximum=2_000,
        ),
        "related_per_result": config_int(
            retrieval.get("related_per_result"),
            "retrieval.related_per_result",
            RETRIEVAL_SETTING_DEFAULTS["related_per_result"],
            minimum=0,
            maximum=10,
        ),
        "related_limit": config_int(
            retrieval.get("related_limit"),
            "retrieval.related_limit",
            RETRIEVAL_SETTING_DEFAULTS["related_limit"],
            minimum=0,
            maximum=100,
        ),
    }


def config_int(value: Any, name: str, default: int, *, minimum: int, maximum: int) -> int:
    """Read one bounded integer setting from ``memory.yaml``.

    Args:
        value: Parsed setting value or ``None`` when omitted.
        name: Fully-qualified configuration setting name.
        default: Value to use when the setting is omitted.
        minimum: Inclusive supported minimum.
        maximum: Inclusive supported maximum.

    Returns:
        Validated integer value.

    Raises:
        MemoryConfigError: If the value is not an integer in range.
    """

    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise MemoryConfigError(f"{name} must be an integer.")
    if not minimum <= value <= maximum:
        raise MemoryConfigError(f"{name} must be between {minimum} and {maximum}.")
    return value


def load_config(vault_path: str | Path) -> dict[str, Any]:
    """Load ``memory.yaml`` from a vault.

    Args:
        vault_path: Path to a memory vault.

    Returns:
        Parsed configuration with ``_vault_path`` added.

    Raises:
        MemoryConfigError: If ``memory.yaml`` is missing or invalid.
    """

    root = Path(vault_path).resolve()
    config_path = root / "memory.yaml"
    if not config_path.exists():
        raise MemoryConfigError(f"Missing memory.yaml at {config_path}")
    data = parse_yaml(config_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise MemoryConfigError("memory.yaml must contain a mapping.")
    data["_vault_path"] = root
    return data


def save_config(vault_path: str | Path, config: dict[str, Any]) -> None:
    """Write vault configuration back to ``memory.yaml``.

    Args:
        vault_path: Path to a memory vault.
        config: Configuration mapping to write.
    """

    data = {key: value for key, value in config.items() if not key.startswith("_")}
    Path(vault_path, "memory.yaml").write_text(dump_yaml(data), encoding="utf-8")


def profile_path(project_root: str | Path, profile: str) -> Path:
    """Return the template profile path for a profile name.

    Args:
        project_root: Root of the tool repository.
        profile: Profile name.

    Returns:
        Path to the profile YAML file.
    """

    return Path(project_root) / "memory_template" / "profiles" / f"{profile}.yaml"


def load_profile(project_root: str | Path, profile: str) -> dict[str, Any]:
    """Load a profile override file from the template repository.

    Args:
        project_root: Root of the tool repository.
        profile: Profile name.

    Returns:
        Parsed profile mapping.

    Raises:
        MemoryConfigError: If the profile is missing or invalid.
    """

    path = profile_path(project_root, profile)
    if not path.exists():
        raise MemoryConfigError(f"Unknown profile '{profile}'. Expected {path}.")
    data = parse_yaml(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise MemoryConfigError(f"Profile {profile} must contain a mapping.")
    return data


def to_posix_path(path: str | Path) -> str:
    """Normalize a path string to slash-separated display form.

    Args:
        path: Path to normalize.

    Returns:
        A slash-separated path string.
    """

    return str(PurePosixPath(str(path).replace("\\", "/")))


def relative_path(vault_path: str | Path, path: str | Path) -> str:
    """Return a vault-relative path in slash-separated form.

    Args:
        vault_path: Root of the memory vault.
        path: Path inside the vault.

    Returns:
        Slash-separated relative path.
    """

    return to_posix_path(Path(path).resolve().relative_to(Path(vault_path).resolve()))
