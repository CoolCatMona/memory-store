"""Raw source ingestion and candidate memory creation."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from typing import Any

from .config import dump_yaml, load_config, parse_yaml, to_posix_path
from .indexer import sha256_file
from .locking import vault_operation_lock
from .markdown import parse_markdown, slugify

SOURCE_FOLDERS = {
    "chat": "raw/chats",
    "meeting": "raw/meetings",
    "meeting_notes": "raw/meetings",
    "document": "raw/documents",
    "article": "raw/articles",
    "csv": "raw/imports",
    "pdf": "raw/documents",
    "import": "raw/imports",
    "manual_note": "raw/imports",
    "transcript": "raw/imports",
    "other": "raw/imports",
}


@dataclass(frozen=True)
class NormalizedSource:
    """A source file normalized into Markdown body text."""

    body: str
    source_format: str
    extractor: str


@vault_operation_lock("write", "source.ingest")
def ingest_source(
    vault_path: str | Path,
    source_path: str | Path,
    source_type: str,
    title: str | None = None,
    create_candidate: bool = False,
) -> dict[str, Any]:
    """Import a local text/Markdown source into a vault.

    Args:
        vault_path: Path to a memory vault.
        source_path: Source file to import.
        source_type: Source type used to choose the raw destination folder.
        title: Optional display title.
        create_candidate: Create a review candidate in ``inbox/candidates``.

    Returns:
        Status dictionary with source path, source id, and optional candidate path.

    Raises:
        FileNotFoundError: If ``source_path`` does not exist.
    """

    root = Path(vault_path).resolve()
    config = load_config(root)
    source = Path(source_path).resolve()
    if not source.exists():
        raise FileNotFoundError(source)
    normalized = normalize_source(source, source_type)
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
        "ingested_at": now.isoformat(),
        "sensitivity": config.get("memory", {}).get("default_sensitivity", "private"),
        "hash": f"sha256:{sha256_file(source)}",
        "origin": f"file:{source.name}",
        "source_format": normalized.source_format,
        "extractor": normalized.extractor,
        "related_pages": [],
    }
    dest.write_text(f"---\n{dump_yaml(frontmatter)}---\n\n# {title_text}\n\n{normalized.body.strip()}\n", encoding="utf-8")
    update_sources_registry(root, source_id, rel, frontmatter)
    candidate_path = None
    if create_candidate:
        candidate_path = create_candidate_file(root, config, source_id, rel, title_text, now)
    return {"status": "ok", "source": rel, "source_id": source_id, "candidate": candidate_path}


def normalize_source(source: Path, source_type: str) -> NormalizedSource:
    """Normalize a supported source file into Markdown text.

    Args:
        source: Source file path.
        source_type: Source type requested by the caller.

    Returns:
        Normalized source content.
    """

    suffix = source.suffix.lower()
    if suffix == ".pdf" or source_type == "pdf":
        return normalize_pdf(source)
    if suffix == ".csv" or source_type == "csv":
        return normalize_csv(source)
    if source_type == "transcript" or suffix in {".srt", ".vtt", ".json"}:
        return normalize_transcript(source)
    text = read_text(source)
    _, body = parse_markdown(text)
    return NormalizedSource(body=body, source_format=suffix.lstrip(".") or "text", extractor="text")


def normalize_pdf(source: Path) -> NormalizedSource:
    """Extract PDF text into Markdown page sections.

    Args:
        source: PDF file path.

    Returns:
        Normalized source content.

    Raises:
        RuntimeError: If the optional PDF dependency is unavailable.
    """

    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError('PDF ingestion requires the optional ingest extra. Install it with `uv tool install ".[ingest]" --force`.') from exc
    reader = PdfReader(str(source))
    sections = []
    for index, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            sections.append(f"## Page {index}\n\n{text}")
    body = "\n\n".join(sections).strip()
    if not body:
        body = "_No extractable text was found in this PDF._"
    return NormalizedSource(body=body, source_format="pdf", extractor="pypdf")


def normalize_csv(source: Path) -> NormalizedSource:
    """Convert CSV data into a Markdown table.

    Args:
        source: CSV file path.

    Returns:
        Normalized source content.
    """

    text = read_text(source)
    sample = text[:2048]
    try:
        dialect = csv.Sniffer().sniff(sample)
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(StringIO(text), dialect))
    if not rows:
        return NormalizedSource(body="_CSV file was empty._", source_format="csv", extractor="python-csv")
    width = max(len(row) for row in rows)
    normalized_rows = [row + [""] * (width - len(row)) for row in rows]
    header = normalized_rows[0]
    data_rows = normalized_rows[1:]
    if not any(cell.strip() for cell in header):
        header = [f"Column {index}" for index in range(1, width + 1)]
    table = [markdown_table_row(header), markdown_table_row(["---"] * width)]
    table.extend(markdown_table_row(row) for row in data_rows)
    body = "## CSV rows\n\n" + "\n".join(table)
    return NormalizedSource(body=body, source_format="csv", extractor="python-csv")


def normalize_transcript(source: Path) -> NormalizedSource:
    """Normalize JSON, SRT, VTT, or plain-text transcripts.

    Args:
        source: Transcript file path.

    Returns:
        Normalized source content.
    """

    suffix = source.suffix.lower()
    text = read_text(source)
    if suffix == ".json":
        return NormalizedSource(body=json_transcript_to_markdown(text), source_format="json-transcript", extractor="json-transcript")
    if suffix in {".srt", ".vtt"}:
        return NormalizedSource(body=caption_transcript_to_markdown(text), source_format=suffix.lstrip("."), extractor="caption-transcript")
    return NormalizedSource(body=plain_transcript_to_markdown(text), source_format="transcript", extractor="plain-transcript")


def json_transcript_to_markdown(text: str) -> str:
    """Convert common JSON transcript shapes into Markdown.

    Args:
        text: JSON transcript text.

    Returns:
        Markdown transcript body.
    """

    data = json.loads(text)
    entries = transcript_entries(data)
    if not entries:
        return "## Transcript data\n\n```json\n" + json.dumps(data, indent=2, sort_keys=True) + "\n```"
    lines = ["## Transcript"]
    for entry in entries:
        speaker = str(first_value(entry, ["speaker", "role", "author", "name"]) or "Unknown")
        content = str(first_value(entry, ["text", "content", "message", "utterance"]) or "").strip()
        timestamp = first_value(entry, ["timestamp", "time", "start", "start_time"])
        if not content:
            continue
        prefix = f"**{speaker}**"
        if timestamp is not None:
            prefix += f" [{timestamp}]"
        lines.append(f"- {prefix}: {content}")
    return "\n".join(lines)


def transcript_entries(data: Any) -> list[dict[str, Any]]:
    """Return transcript entry dictionaries from common JSON shapes.

    Args:
        data: Parsed JSON value.

    Returns:
        Transcript entry dictionaries.
    """

    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if not isinstance(data, dict):
        return []
    for key in ["messages", "segments", "utterances", "turns", "transcript"]:
        value = data.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def caption_transcript_to_markdown(text: str) -> str:
    """Convert SRT or WebVTT captions into Markdown transcript bullets.

    Args:
        text: Caption file text.

    Returns:
        Markdown transcript body.
    """

    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\ufeff", "")
    blocks = [block.strip() for block in re.split(r"\n\s*\n", normalized) if block.strip()]
    lines = ["## Transcript"]
    for block in blocks:
        block_lines = [line.strip() for line in block.splitlines() if line.strip()]
        if block_lines and block_lines[0].upper() == "WEBVTT":
            continue
        if block_lines and block_lines[0].isdigit():
            block_lines = block_lines[1:]
        timestamp = ""
        if block_lines and "-->" in block_lines[0]:
            timestamp = block_lines[0]
            block_lines = block_lines[1:]
        if not block_lines:
            continue
        prefix = f"[{timestamp}] " if timestamp else ""
        lines.append(f"- {prefix}{' '.join(block_lines)}")
    return "\n".join(lines)


def plain_transcript_to_markdown(text: str) -> str:
    """Normalize a plain-text transcript.

    Args:
        text: Transcript text.

    Returns:
        Markdown transcript body.
    """

    return "## Transcript\n\n" + text.strip()


def read_text(path: Path) -> str:
    """Read a text file using resilient UTF-8 decoding.

    Args:
        path: File path.

    Returns:
        Decoded text.
    """

    return path.read_text(encoding="utf-8-sig", errors="replace")


def markdown_table_row(cells: list[str]) -> str:
    """Format a Markdown table row.

    Args:
        cells: Cell values.

    Returns:
        Markdown table row.
    """

    return "| " + " | ".join(escape_table_cell(cell) for cell in cells) + " |"


def escape_table_cell(value: str) -> str:
    """Escape text for use in a Markdown table cell.

    Args:
        value: Raw cell value.

    Returns:
        Escaped table cell value.
    """

    return str(value).replace("\n", "<br>").replace("|", "\\|").strip()


def first_value(data: dict[str, Any], keys: list[str]) -> Any:
    """Return the first present value from a dictionary.

    Args:
        data: Source dictionary.
        keys: Keys to check in order.

    Returns:
        The first present value, or ``None``.
    """

    for key in keys:
        if key in data:
            return data[key]
    return None


def update_sources_registry(root: Path, source_id: str, rel: str, metadata: dict[str, Any]) -> None:
    """Add or replace a source entry in ``registry/sources.yml``.

    Args:
        root: Vault root.
        source_id: Stable source identifier.
        rel: Vault-relative source path.
        metadata: Source frontmatter metadata.
    """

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
    """Create a candidate memory review file for an ingested source.

    Args:
        root: Vault root.
        config: Loaded vault configuration.
        source_id: Source identifier.
        source_rel: Vault-relative source path.
        title: Source title.
        now: Timestamp for candidate id and metadata.

    Returns:
        Vault-relative candidate path.
    """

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
    """Find an unused path by adding a numeric suffix when needed.

    Args:
        path: Preferred path.

    Returns:
        The preferred path or a suffixed variant that does not exist.
    """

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
