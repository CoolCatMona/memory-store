"""Documentation structure checks."""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import unquote


PROJECT_ROOT = Path(__file__).parents[1]
MARKDOWN_LINK = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
OBSOLETE_HEADING = re.compile(
    r"^#{1,6}\s+(?:What This Is Not|What Is Here|Future Work|Backward Compatibility|Why Not\b.*)$",
    re.IGNORECASE | re.MULTILINE,
)
MARKDOWN_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")


def documentation_files() -> list[Path]:
    """Return maintained Markdown documentation and template prose."""
    files = [PROJECT_ROOT / name for name in ("README.md", "DESIGN.md", "CONTRIBUTING.md", "AGENTS.md")]
    for folder in ("docs", "integrations", "memory_template"):
        files.extend((PROJECT_ROOT / folder).rglob("*.md"))
    return sorted(path for path in files if path.is_file())


def markdown_anchors(document: Path) -> set[str]:
    """Return GitHub-style anchors for headings outside fenced code blocks."""
    anchors: set[str] = set()
    duplicate_counts: dict[str, int] = {}
    in_fence = False
    for line in document.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = MARKDOWN_HEADING.match(line)
        if not match:
            continue
        text = re.sub(r"<[^>]+>", "", match.group(1))
        text = re.sub(r"[`*~]", "", text).strip().lower()
        base = re.sub(r"[^\w\- ]", "", text)
        base = re.sub(r"\s+", "-", base)
        count = duplicate_counts.get(base, 0)
        duplicate_counts[base] = count + 1
        anchors.add(base if count == 0 else f"{base}-{count}")
    return anchors


def test_local_markdown_links_resolve() -> None:
    """Require each local Markdown link and heading anchor to resolve."""
    missing: list[str] = []
    for document in documentation_files():
        text = document.read_text(encoding="utf-8")
        for match in MARKDOWN_LINK.finditer(text):
            destination = match.group(1).strip().split(maxsplit=1)[0].strip("<>")
            if not destination or destination.startswith(("http://", "https://", "mailto:")):
                continue
            relative_target, separator, anchor = unquote(destination).partition("#")
            target = document.resolve() if not relative_target else (document.parent / relative_target).resolve()
            if not target.is_relative_to(PROJECT_ROOT.resolve()):
                missing.append(f"{document.relative_to(PROJECT_ROOT)} -> {destination} leaves the repository")
                continue
            if not target.exists():
                missing.append(f"{document.relative_to(PROJECT_ROOT)} -> {destination}")
                continue
            if separator and target.suffix.lower() == ".md" and anchor.lower() not in markdown_anchors(target):
                missing.append(f"{document.relative_to(PROJECT_ROOT)} -> {destination} has no matching heading")

    assert not missing, "Missing local documentation targets:\n" + "\n".join(missing)


def test_template_schema_documents_are_valid_json() -> None:
    """Require the editable schema documents in the vault template to parse."""
    schema_dir = PROJECT_ROOT / "memory_template" / "default" / ".memory" / "schema"
    for schema in sorted(schema_dir.glob("*.json")):
        json.loads(schema.read_text(encoding="utf-8"))


def test_current_documentation_omits_obsolete_section_headings() -> None:
    """Keep historical and negative product framing out of maintained guides."""
    findings: list[str] = []
    for document in documentation_files():
        for match in OBSOLETE_HEADING.finditer(document.read_text(encoding="utf-8")):
            findings.append(f"{document.relative_to(PROJECT_ROOT)}: {match.group(0)}")

    assert not findings, "Obsolete documentation headings:\n" + "\n".join(findings)


def test_integrations_use_generated_configuration_only() -> None:
    """Keep generated client configuration as the only integration reference."""
    files = {
        path.relative_to(PROJECT_ROOT / "integrations")
        for path in (PROJECT_ROOT / "integrations").rglob("*")
        if path.is_file()
    }

    assert files == {Path("README.md")}
