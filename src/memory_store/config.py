from __future__ import annotations

from copy import deepcopy
from pathlib import Path, PurePosixPath
from typing import Any


class MemoryConfigError(RuntimeError):
    """Raised when a vault configuration cannot be loaded."""


SCALAR_TRUE = {"true", "yes", "on"}
SCALAR_FALSE = {"false", "no", "off"}
SCALAR_NULL = {"null", "none", "~"}


def parse_yaml(text: str) -> Any:
    """Parse the small YAML subset used by this project.

    This parser intentionally supports only mappings, nested mappings, lists,
    inline scalar lists, strings, booleans, integers, and nulls. It keeps the
    first version dependency-light while preserving human-editable YAML files.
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
        if index < len(lines) and lines[index][0] == indent and lines[index][1].startswith("- "):
            return parse_list(index, indent)
        return parse_mapping(index, indent)

    def parse_mapping(index: int, indent: int) -> tuple[dict[str, Any], int]:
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
            if ":" in item and not item.startswith(("http://", "https://")):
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
    value = value.strip()
    if value == "":
        return ""
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        return value[1:-1]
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


def dump_yaml(data: Any, indent: int = 0) -> str:
    lines: list[str] = []
    emit_yaml(data, lines, indent)
    return "\n".join(lines) + "\n"


def emit_yaml(data: Any, lines: list[str], indent: int) -> None:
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
                            lines.append(f"{pad}  - {format_scalar(item)}")
            else:
                lines.append(f"{pad}{key}: {format_scalar(value)}")
        return
    if isinstance(data, list):
        for item in data:
            lines.append(f"{pad}- {format_scalar(item)}")
        return
    lines.append(f"{pad}{format_scalar(data)}")


def format_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(format_scalar(item) for item in value) + "]"
    text = str(value)
    if text == "" or text.startswith((" ", "-", "{", "[", "#")) or ": " in text:
        escaped = text.replace('"', '\\"')
        return f'"{escaped}"'
    return text


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def load_config(vault_path: str | Path) -> dict[str, Any]:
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
    data = {key: value for key, value in config.items() if not key.startswith("_")}
    Path(vault_path, "memory.yaml").write_text(dump_yaml(data), encoding="utf-8")


def profile_path(project_root: str | Path, profile: str) -> Path:
    return Path(project_root) / "memory_template" / "profiles" / f"{profile}.yaml"


def load_profile(project_root: str | Path, profile: str) -> dict[str, Any]:
    path = profile_path(project_root, profile)
    if not path.exists():
        raise MemoryConfigError(f"Unknown profile '{profile}'. Expected {path}.")
    data = parse_yaml(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise MemoryConfigError(f"Profile {profile} must contain a mapping.")
    return data


def to_posix_path(path: str | Path) -> str:
    return str(PurePosixPath(str(path).replace("\\", "/")))


def relative_path(vault_path: str | Path, path: str | Path) -> str:
    return to_posix_path(Path(path).resolve().relative_to(Path(vault_path).resolve()))
