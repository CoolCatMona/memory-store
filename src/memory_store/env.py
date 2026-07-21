"""Small .env loading helpers for optional provider configuration."""

from __future__ import annotations

import os
from pathlib import Path


def load_env_file(path: str | Path | None = None) -> dict[str, str]:
    """Load key/value pairs from a dotenv-style file.

    Args:
        path: Optional .env path. Defaults to ``MEMORY_STORE_ENV_FILE`` or ``.env``.

    Returns:
        Mapping of parsed environment values. Process environment values win.
    """

    target = Path(path or os.environ.get("MEMORY_STORE_ENV_FILE", ".env")).expanduser()
    values: dict[str, str] = {}
    if target.exists():
        for raw in target.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            values[key] = strip_quotes(value.strip())
    for key, value in os.environ.items():
        if key in values or key.startswith(("MEMORY_STORE_", "OPENAI_", "AZURE_OPENAI_", "OLLAMA_", "OPENAI_COMPATIBLE_")):
            values[key] = value
    return values


def strip_quotes(value: str) -> str:
    """Remove matching single or double quotes from a dotenv value.

    Args:
        value: Raw value.

    Returns:
        Unquoted value.
    """

    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def truthy(value: str | None) -> bool:
    """Return whether a string value should be treated as true.

    Args:
        value: Environment value.

    Returns:
        True for common true values.
    """

    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}
