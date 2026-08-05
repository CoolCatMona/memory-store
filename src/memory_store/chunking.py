"""Deterministic, structure-aware Markdown evidence passages."""

from __future__ import annotations

import bisect
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from .config import MemoryConfigError


CHUNKER_NAME = "markdown-structure"
CHUNKER_VERSION = 4

DEFAULT_TARGET_CHARS = 900
DEFAULT_MAX_CHARS = 1200
DEFAULT_TARGET_TOKENS = 256
DEFAULT_MAX_TOKENS = 384

ATX_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?)[ \t]*|[ \t]*)$")
SETEXT_HEADING_RE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
LIST_ITEM_RE = re.compile(r"^ {0,3}(?:[-+*]|\d{1,9}[.)])[ \t]+")
TOKEN_PART_RE = re.compile(r"\w+|[^\w\s]", re.UNICODE)
SENTENCE_BREAK_RE = re.compile(r"(?<=[.!?])(?:[ \t]+|\n+)")


@dataclass(frozen=True)
class EvidenceChunk:
    """One exact source passage and its retrieval representation.

    Character offsets use an end-exclusive body range. Line numbers are
    one-based and inclusive.
    """

    chunk_id: str
    path: str
    text: str
    embedding_text: str
    heading_path: tuple[str, ...]
    start_char: int
    end_char: int
    start_line: int
    end_line: int
    source_hash: str
    estimated_tokens: int
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable passage record."""

        return {
            "chunk_id": self.chunk_id,
            "path": self.path,
            "text": self.text,
            "embedding_text": self.embedding_text,
            "heading_path": list(self.heading_path),
            "start_char": self.start_char,
            "end_char": self.end_char,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "source_hash": self.source_hash,
            "estimated_tokens": self.estimated_tokens,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class _Block:
    start: int
    end: int
    heading_path: tuple[str, ...]
    kind: str


@dataclass(frozen=True)
class _Line:
    start: int
    end: int
    content: str


def passage_config(config: Mapping[str, Any] | None) -> dict[str, int]:
    """Return validated passage limits from a vault configuration.

    The current ``retrieval.chunking`` mapping has precedence. The function
    also accepts ``retrieval.vector.chunking`` and the legacy
    ``retrieval.vector.chunk_chars`` value.
    """

    root: Mapping[str, Any] = config or {}
    retrieval = _mapping(root.get("retrieval"), "retrieval")
    vector = _mapping(retrieval.get("vector"), "retrieval.vector")
    vector_chunking = _mapping(vector.get("chunking"), "retrieval.vector.chunking")
    chunking = _mapping(retrieval.get("chunking"), "retrieval.chunking")
    selected = vector_chunking | chunking

    legacy_chars = vector.get("chunk_chars")
    max_chars_value = selected.get("max_chars", legacy_chars)
    max_chars = _bounded_int(
        max_chars_value,
        "retrieval.chunking.max_chars",
        DEFAULT_MAX_CHARS,
        minimum=1,
        maximum=100_000,
    )
    target_chars = _bounded_int(
        selected.get("target_chars"),
        "retrieval.chunking.target_chars",
        min(DEFAULT_TARGET_CHARS, max_chars),
        minimum=1,
        maximum=100_000,
    )
    if target_chars > max_chars:
        raise MemoryConfigError("retrieval.chunking.target_chars must not exceed max_chars.")

    max_tokens = _bounded_int(
        selected.get("max_tokens", vector.get("chunk_max_tokens")),
        "retrieval.chunking.max_tokens",
        DEFAULT_MAX_TOKENS,
        minimum=16,
        maximum=8_192,
    )
    target_tokens = _bounded_int(
        selected.get("target_tokens", vector.get("chunk_target_tokens")),
        "retrieval.chunking.target_tokens",
        min(DEFAULT_TARGET_TOKENS, max_tokens),
        minimum=16,
        maximum=8_192,
    )
    if target_tokens > max_tokens:
        raise MemoryConfigError("retrieval.chunking.target_tokens must not exceed max_tokens.")

    return {
        "target_chars": target_chars,
        "max_chars": max_chars,
        "target_tokens": target_tokens,
        "max_tokens": max_tokens,
    }


def estimate_tokens(text: str) -> int:
    """Return a deterministic, model-neutral token estimate.

    The estimate counts punctuation separately. It divides word-like runs into
    groups of four Unicode characters. This method also gives each non-ASCII
    character one unit because many tokenizers encode those characters more
    densely than English text.
    """

    if not text:
        return 0
    total = 0
    for part in TOKEN_PART_RE.findall(text):
        if len(part) == 1 and not part.isalnum() and part != "_":
            total += 1
            continue
        ascii_chars = sum(1 for char in part if ord(char) < 128)
        non_ascii_chars = len(part) - ascii_chars
        total += math.ceil(ascii_chars / 4) + non_ascii_chars
    return max(1, total)


def chunk_markdown(
    body: str,
    *,
    path: str,
    title: str,
    source_hash: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    config: Mapping[str, Any] | None = None,
) -> list[EvidenceChunk]:
    """Create ordered evidence passages from a Markdown body.

    Args:
        body: Parsed Markdown body with normalized newlines.
        path: Vault-relative source path.
        title: Document title used only as embedding context.
        source_hash: Source file hash. The body hash is used when omitted.
        metadata: Document metadata copied to each passage.
        config: Full vault configuration or a passage-limit mapping.

    Returns:
        Exact source passages in body order.
    """

    if not isinstance(body, str):
        raise TypeError("body must be a string.")
    normalized_path = path.replace("\\", "/")
    digest = source_hash or hashlib.sha256(body.encode("utf-8")).hexdigest()
    settings = _direct_or_vault_config(config)
    blocks = _markdown_blocks(body)
    spans = _bounded_spans(body, blocks, title, settings)
    line_starts = _line_starts(body)
    base_metadata = dict(metadata or {})
    chunks: list[EvidenceChunk] = []
    for index, (start, end, heading_path, block_kinds) in enumerate(spans):
        text = body[start:end]
        embedding_text = _embedding_text(title, heading_path, text, settings)
        text_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        identity = json.dumps(
            [CHUNKER_NAME, CHUNKER_VERSION, normalized_path, start, end, digest, text_hash],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        chunk_metadata = dict(base_metadata)
        chunk_metadata.update(
            {
                "chunk_index": index,
                "block_kinds": list(block_kinds),
                "chunker": CHUNKER_NAME,
                "chunker_version": CHUNKER_VERSION,
            }
        )
        chunks.append(
            EvidenceChunk(
                chunk_id=hashlib.sha256(identity.encode("utf-8")).hexdigest(),
                path=normalized_path,
                text=text,
                embedding_text=embedding_text,
                heading_path=heading_path,
                start_char=start,
                end_char=end,
                start_line=_line_number(line_starts, start),
                end_line=_line_number(line_starts, max(start, end - 1)),
                source_hash=digest,
                estimated_tokens=estimate_tokens(text),
                metadata=chunk_metadata,
            )
        )
    return chunks


def _direct_or_vault_config(config: Mapping[str, Any] | None) -> dict[str, int]:
    if config and any(key in config for key in ("target_chars", "max_chars", "target_tokens", "max_tokens")):
        selected = {"retrieval": {"chunking": dict(config)}}
        return passage_config(selected)
    return passage_config(config)


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise MemoryConfigError(f"{name} in memory.yaml must be a mapping.")
    return value


def _bounded_int(value: Any, name: str, default: int, *, minimum: int, maximum: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise MemoryConfigError(f"{name} must be an integer.")
    if value < minimum or value > maximum:
        raise MemoryConfigError(f"{name} must be between {minimum} and {maximum}.")
    return value


def _markdown_blocks(body: str) -> list[_Block]:
    lines = _source_lines(body)
    blocks: list[_Block] = []
    headings: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.content.strip():
            index += 1
            continue

        heading = _atx_heading(line.content)
        if heading is not None:
            level, label = heading
            headings = headings[: level - 1]
            headings.extend([""] * max(0, level - len(headings) - 1))
            headings.append(label)
            blocks.append(_Block(line.start, line.end, _clean_headings(headings), "heading"))
            index += 1
            continue

        if index + 1 < len(lines) and SETEXT_HEADING_RE.match(lines[index + 1].content):
            marker = SETEXT_HEADING_RE.match(lines[index + 1].content)
            assert marker is not None
            level = 1 if marker.group(1).startswith("=") else 2
            headings = headings[: level - 1]
            headings.extend([""] * max(0, level - len(headings) - 1))
            headings.append(line.content.strip())
            blocks.append(
                _Block(
                    line.start,
                    lines[index + 1].end,
                    _clean_headings(headings),
                    "heading",
                )
            )
            index += 2
            continue

        fence = FENCE_OPEN_RE.match(line.content)
        if fence:
            marker = fence.group(1)
            end_index = index + 1
            while end_index < len(lines):
                if _is_fence_close(lines[end_index].content, marker):
                    end_index += 1
                    break
                end_index += 1
            blocks.append(_Block(line.start, lines[end_index - 1].end, _clean_headings(headings), "code"))
            index = end_index
            continue

        kind = _block_kind(lines, index)
        end_index = index + 1
        while end_index < len(lines):
            next_line = lines[end_index]
            if _atx_heading(next_line.content) is not None or FENCE_OPEN_RE.match(next_line.content):
                break
            if next_line.content.strip():
                end_index += 1
                continue
            if kind in {"list", "code"} and _continues_loose_block(lines, end_index, kind):
                end_index += 1
                continue
            break
        blocks.append(_Block(line.start, lines[end_index - 1].end, _clean_headings(headings), kind))
        index = end_index
    return blocks


def _source_lines(body: str) -> list[_Line]:
    result: list[_Line] = []
    offset = 0
    for raw in body.splitlines(keepends=True):
        end = offset + len(raw)
        result.append(_Line(offset, end, raw.rstrip("\r\n")))
        offset = end
    if offset < len(body):
        result.append(_Line(offset, len(body), body[offset:]))
    return result


def _atx_heading(line: str) -> tuple[int, str] | None:
    match = ATX_HEADING_RE.match(line)
    if not match:
        return None
    label = (match.group(2) or "").strip()
    label = re.sub(r"[ \t]+#+[ \t]*$", "", label).strip()
    return len(match.group(1)), label


def _clean_headings(headings: list[str]) -> tuple[str, ...]:
    return tuple(heading for heading in headings if heading)


def _is_fence_close(line: str, marker: str) -> bool:
    char = re.escape(marker[0])
    return re.match(rf"^ {{0,3}}{char}{{{len(marker)},}}[ \t]*$", line) is not None


def _block_kind(lines: list[_Line], index: int) -> str:
    content = lines[index].content
    if LIST_ITEM_RE.match(content):
        return "list"
    if content.startswith(("    ", "\t")):
        return "code"
    if index + 1 < len(lines) and "|" in content and _is_table_delimiter(lines[index + 1].content):
        return "table"
    return "paragraph"


def _is_table_delimiter(line: str) -> bool:
    stripped = line.strip().strip("|")
    cells = [cell.strip() for cell in stripped.split("|")]
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells)


def _continues_loose_block(lines: list[_Line], blank_index: int, kind: str) -> bool:
    next_index = blank_index + 1
    if next_index >= len(lines) or not lines[next_index].content.strip():
        return False
    content = lines[next_index].content
    if kind == "list":
        return LIST_ITEM_RE.match(content) is not None or content.startswith(("    ", "\t"))
    return content.startswith(("    ", "\t"))


def _bounded_spans(
    body: str,
    blocks: list[_Block],
    title: str,
    settings: Mapping[str, int],
) -> list[tuple[int, int, tuple[str, ...], tuple[str, ...]]]:
    expanded: list[_Block] = []
    for block in blocks:
        if _fits(body[block.start : block.end], title, block.heading_path, settings, hard=True):
            expanded.append(block)
            continue
        for start, end in _split_span(body, block.start, block.end, title, block.heading_path, settings):
            expanded.append(_Block(start, end, block.heading_path, block.kind))

    result: list[tuple[int, int, tuple[str, ...], tuple[str, ...]]] = []
    current: _Block | None = None
    kinds: list[str] = []
    for block in expanded:
        if current is None:
            current = block
            kinds = [block.kind]
            continue
        candidate = body[current.start : block.end]
        same_section = current.heading_path == block.heading_path
        heading_needs_evidence = kinds == ["heading"] and _fits(
            candidate,
            title,
            current.heading_path,
            settings,
            hard=True,
        )
        if same_section and (
            _fits(candidate, title, current.heading_path, settings, hard=False)
            or heading_needs_evidence
        ):
            current = _Block(current.start, block.end, current.heading_path, current.kind)
            if block.kind not in kinds:
                kinds.append(block.kind)
            continue
        result.append((current.start, current.end, current.heading_path, tuple(kinds)))
        current = block
        kinds = [block.kind]
    if current is not None:
        result.append((current.start, current.end, current.heading_path, tuple(kinds)))
    return result


def _split_span(
    body: str,
    start: int,
    end: int,
    title: str,
    heading_path: tuple[str, ...],
    settings: Mapping[str, int],
) -> list[tuple[int, int]]:
    boundary_values = {end}
    fragment = body[start:end]
    for match in re.finditer(r"\n", fragment):
        boundary_values.add(start + match.end())
    for match in SENTENCE_BREAK_RE.finditer(fragment):
        boundary_values.add(start + match.end())
    for match in re.finditer(r"\s+", fragment):
        boundary_values.add(start + match.end())
    boundaries = sorted(boundary_values)

    spans: list[tuple[int, int]] = []
    cursor = start
    while cursor < end:
        char_cap = min(end, cursor + settings["max_chars"])
        first_candidate = bisect.bisect_right(boundaries, cursor)
        last_candidate = bisect.bisect_right(boundaries, char_cap)
        selected = next(
            (
                value
                for value in reversed(boundaries[first_candidate:last_candidate])
                if _fits(body[cursor:value], title, heading_path, settings, hard=True)
            ),
            None,
        )
        if selected is None:
            low = cursor + 1
            high = char_cap
            while low <= high:
                middle = (low + high) // 2
                if _fits(body[cursor:middle], title, heading_path, settings, hard=True):
                    selected = middle
                    low = middle + 1
                else:
                    high = middle - 1
        if selected is None or selected <= cursor:
            raise MemoryConfigError("Passage limits leave no space for source text.")
        spans.append((cursor, selected))
        cursor = selected
    return spans


def _fits(
    text: str,
    title: str,
    heading_path: tuple[str, ...],
    settings: Mapping[str, int],
    *,
    hard: bool,
) -> bool:
    embedding = _embedding_text(title, heading_path, text, settings)
    char_limit = settings["max_chars"] if hard else settings["target_chars"]
    token_limit = settings["max_tokens"] if hard else settings["target_tokens"]
    return len(embedding) <= char_limit and estimate_tokens(embedding) <= token_limit


def _embedding_text(
    title: str,
    heading_path: tuple[str, ...],
    text: str,
    settings: Mapping[str, int],
) -> str:
    prefix = _embedding_prefix(title, heading_path, settings)
    return f"{prefix}{text}"


def _embedding_prefix(
    title: str,
    heading_path: tuple[str, ...],
    settings: Mapping[str, int],
) -> str:
    fields = []
    normalized_title = " ".join(title.split())
    if normalized_title:
        fields.append(f"Document: {normalized_title}")
    normalized_headings = [" ".join(item.split()) for item in heading_path if item.strip()]
    if normalized_headings:
        fields.append(f"Section: {' > '.join(normalized_headings)}")
    if not fields:
        return ""
    raw = "\n".join(fields)
    char_limit = min(240, settings["max_chars"] // 4)
    token_limit = min(64, settings["max_tokens"] // 4)
    if char_limit < 12 or token_limit < 4:
        return ""
    clipped = _clip_text(raw, char_limit - 2, token_limit)
    return f"{clipped.rstrip()}\n\n" if clipped.strip() else ""


def _clip_text(text: str, max_chars: int, max_tokens: int) -> str:
    if len(text) <= max_chars and estimate_tokens(text) <= max_tokens:
        return text
    low = 0
    high = min(len(text), max_chars)
    selected = 0
    while low <= high:
        middle = (low + high) // 2
        if estimate_tokens(text[:middle]) <= max_tokens:
            selected = middle
            low = middle + 1
        else:
            high = middle - 1
    return text[:selected]


def _line_starts(body: str) -> list[int]:
    return [0, *(index + 1 for index, char in enumerate(body) if char == "\n")]


def _line_number(line_starts: list[int], offset: int) -> int:
    return max(1, bisect.bisect_right(line_starts, offset))
