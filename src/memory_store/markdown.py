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
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    match = FRONTMATTER_RE.match(normalized)
    if not match:
        return {}, normalized
    frontmatter = parse_yaml(match.group(1))
    if not isinstance(frontmatter, dict):
        frontmatter = {}
    return frontmatter, normalized[match.end() :]


def read_markdown(path: str | Path) -> tuple[dict[str, Any], str]:
    return parse_markdown(Path(path).read_text(encoding="utf-8"))


def title_from_markdown(path: str | Path, frontmatter: dict[str, Any], body: str) -> str:
    title = frontmatter.get("title")
    if title:
        return str(title)
    heading = HEADING_RE.search(body)
    if heading:
        return heading.group(1).strip()
    return Path(path).stem.replace("-", " ").title()


def extract_links(body: str) -> list[dict[str, str]]:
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
    slug = SLUG_RE.sub("-", value.lower()).strip("-")
    return slug or "item"
