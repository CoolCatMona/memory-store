"""Path and secret-scan guards used by validators and readers."""

from __future__ import annotations

import re
from pathlib import Path

from .config import to_posix_path

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("pem_private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("ssh_private_key", re.compile(r"OPENSSH PRIVATE KEY")),
    ("openai_api_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b")),
    ("password_assignment", re.compile(r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key)\s*[:=]\s*[^\s#]{8,}")),
    ("recovery_code", re.compile(r"(?i)\brecovery code\b.*\b[A-Z0-9]{4,}(?:[-\s][A-Z0-9]{4,}){2,}\b")),
]


def normalize_rel(path: str | Path) -> str:
    """Normalize a relative path for policy checks.

    Args:
        path: Path-like value to normalize.

    Returns:
        Slash-separated path with leading ``./`` removed.
    """

    rel = to_posix_path(path)
    while rel.startswith("./"):
        rel = rel[2:]
    return rel


def is_cross_vault_reference(path: str | Path) -> bool:
    """Return whether a path escapes the current vault boundary.

    Args:
        path: Path-like value to check.

    Returns:
        ``True`` when the path is absolute, parent-relative, or drive-qualified.
    """

    rel = normalize_rel(path)
    parts = [part for part in rel.split("/") if part]
    return rel.startswith("../") or rel == ".." or ".." in parts or rel.startswith("/") or re.match(r"^[A-Za-z]:/", rel) is not None


def is_denied_path(path: str | Path, denied_paths: list[str] | None) -> bool:
    """Return whether a path falls under configured denied paths.

    Args:
        path: Path-like value to check.
        denied_paths: Denied path prefixes from ``memory.yaml``.

    Returns:
        ``True`` when the path is blocked.
    """

    rel = normalize_rel(path)
    parts = [part for part in rel.split("/") if part and part != "."]
    denied = [normalize_rel(item).strip("/") for item in denied_paths or []]
    for blocked in denied:
        blocked_parts = blocked.split("/")
        if parts[: len(blocked_parts)] == blocked_parts:
            return True
    return False


def is_generated_path(path: str | Path) -> bool:
    """Return whether a path points at generated artifacts.

    Args:
        path: Path-like value to check.

    Returns:
        ``True`` for ``.generated`` or its descendants.
    """

    rel = normalize_rel(path)
    return rel == ".generated" or rel.startswith(".generated/")


def scan_text_for_secrets(text: str) -> list[str]:
    """Scan text for configured secret-like patterns.

    Args:
        text: Text to scan.

    Returns:
        Secret pattern codes that matched.
    """

    return [code for code, pattern in SECRET_PATTERNS if pattern.search(text)]


def scan_file_for_secrets(path: str | Path) -> list[str]:
    """Scan a UTF-8 text file for secret-like patterns.

    Args:
        path: File path to scan.

    Returns:
        Secret pattern codes that matched. Binary files return an empty list.
    """

    try:
        text = Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return []
    return scan_text_for_secrets(text)
