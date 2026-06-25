from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import dump_yaml, load_config, parse_yaml, to_posix_path
from .indexer import sha256_file
from .markdown import parse_markdown, slugify

SOURCE_FOLDERS = {
    "chat": "raw/chats",
    "meeting": "raw/meetings",
    "meeting_notes": "raw/meetings",
    "document": "raw/documents",
    "article": "raw/articles",
    "import": "raw/imports",
    "manual_note": "raw/imports",
    "transcript": "raw/imports",
    "other": "raw/imports",
}


def ingest_source(
    vault_path: str | Path,
    source_path: str | Path,
    source_type: str,
    title: str | None = None,
    create_candidate: bool = False,
) -> dict[str, Any]:
    root = Path(vault_path).resolve()
    config = load_config(root)
    source = Path(source_path).resolve()
    if not source.exists():
        raise FileNotFoundError(source)
    text = source.read_text(encoding="utf-8")
    _, body = parse_markdown(text)
    now = datetime.now(timezone.utc)
    date_part = now.date().isoformat()
    title_text = title or source.stem.replace("-", " ").title()
    slug = slugify(title_text)
    folder = root / SOURCE_FOLDERS.get(source_type, "raw/imports")
    folder.mkdir(parents=True, exist_ok=True)
    dest = unique_path(folder / f"{date_part}-{slug}.md")
    rel = to_posix_path(dest.relative_to(root))
    source_id = f"source_{date_part.replace('-', '_')}_{slug}"
    frontmatter = {
        "id": source_id,
        "type": "source",
        "scope": config["vault"]["scope"],
        "source_type": source_type,
        "title": title_text,
        "created": date_part,
        "imported_at": now.isoformat(),
        "sensitivity": config.get("memory", {}).get("default_sensitivity", "private"),
        "hash": f"sha256:{sha256_file(source)}",
        "origin": to_posix_path(source),
        "related_pages": [],
    }
    dest.write_text(f"---\n{dump_yaml(frontmatter)}---\n\n# {title_text}\n\n{body.strip()}\n", encoding="utf-8")
    update_sources_registry(root, source_id, rel, frontmatter)
    candidate_path = None
    if create_candidate:
        candidate_path = create_candidate_file(root, config, source_id, rel, title_text, now)
    return {"status": "ok", "source": rel, "source_id": source_id, "candidate": candidate_path}


def update_sources_registry(root: Path, source_id: str, rel: str, metadata: dict[str, Any]) -> None:
    registry_path = root / "registry" / "sources.yml"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    data = {"sources": []}
    if registry_path.exists():
        parsed = parse_yaml(registry_path.read_text(encoding="utf-8"))
        if isinstance(parsed, dict):
            data = parsed
    sources = data.setdefault("sources", [])
    sources = [item for item in sources if not isinstance(item, dict) or item.get("id") != source_id]
    sources.append(
        {
            "id": source_id,
            "path": rel,
            "hash": metadata["hash"],
            "source_type": metadata["source_type"],
            "imported_at": metadata["imported_at"],
            "sensitivity": metadata["sensitivity"],
        }
    )
    data["sources"] = sources
    registry_path.write_text(dump_yaml(data), encoding="utf-8")


def create_candidate_file(root: Path, config: dict[str, Any], source_id: str, source_rel: str, title: str, now: datetime) -> str:
    candidate_id = f"candidate_{now.strftime('%Y_%m_%d_%H%M%S')}_{slugify(title)}"
    path = root / "inbox" / "candidates" / f"{candidate_id}.md"
    frontmatter = {
        "id": candidate_id,
        "scope": config["vault"]["scope"],
        "type": "candidate",
        "created": now.date().isoformat(),
        "sources": [source_rel],
        "status": "candidate",
    }
    content = f"""---
{dump_yaml(frontmatter)}---

# Candidate memory: {title}

## Possible durable memories

- Review this source for durable decisions, project state, preferences, and open questions.

## Suggested pages to update

- Add specific wiki paths here during review.
"""
    path.write_text(content, encoding="utf-8")
    return to_posix_path(path.relative_to(root))


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    index = 2
    while True:
        candidate = parent / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1
