"""Markdown parsing helpers for frontmatter, titles, links, and slugs."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .config import parse_yaml

FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
HEADING_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)
WIKI_LINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]")
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
SLUG_RE = re.compile(r"[^a-z0-9]+")


def parse_markdown(text: str) -> tuple[dict[str, Any], str]:
    """Parse YAML frontmatter from Markdown text.

    Args:
        text: Markdown text that may begin with YAML frontmatter.

    Returns:
        A ``(frontmatter, body)`` tuple. Frontmatter is empty when absent.
    """

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    match = FRONTMATTER_RE.match(normalized)
    if not match:
        return {}, normalized
    frontmatter = parse_yaml(match.group(1))
    if not isinstance(frontmatter, dict):
        frontmatter = {}
    return frontmatter, normalized[match.end() :]


def read_markdown(path: str | Path) -> tuple[dict[str, Any], str]:
    """Read and parse a Markdown file.

    Args:
        path: Markdown file path.

    Returns:
        A ``(frontmatter, body)`` tuple.
    """

    return parse_markdown(Path(path).read_text(encoding="utf-8"))


def title_from_markdown(path: str | Path, frontmatter: dict[str, Any], body: str) -> str:
    """Resolve a display title for a Markdown page.

    Args:
        path: Markdown file path.
        frontmatter: Parsed frontmatter.
        body: Markdown body text.

    Returns:
        Frontmatter title, first H1, or a titleized filename.
    """

    title = frontmatter.get("title")
    if title:
        return str(title)
    heading = HEADING_RE.search(body)
    if heading:
        return heading.group(1).strip()
    return Path(path).stem.replace("-", " ").title()


def extract_links(body: str) -> list[dict[str, str]]:
    """Extract local Markdown and wiki links from a body.

    Args:
        body: Markdown body text.

    Returns:
        Link dictionaries with ``target``, ``text``, and ``type`` keys.
    """

    links: list[dict[str, str]] = []
    for match in WIKI_LINK_RE.finditer(body):
        target = match.group(1).strip()
        links.append({"target": target, "text": target, "type": "wiki"})
    for match in MD_LINK_RE.finditer(body):
        text, target = match.groups()
        if target.startswith(("http://", "https://", "mailto:", "tel:")):
            continue
        links.append({"target": target.strip(), "text": text.strip(), "type": "markdown"})
    return links


def slugify(value: str) -> str:
    """Convert text into a filesystem-friendly slug.

    Args:
        value: Text to slugify.

    Returns:
        Lowercase dash-separated slug, or ``item`` when empty.
    """

    slug = SLUG_RE.sub("-", value.lower()).strip("-")
    return slug or "item"
