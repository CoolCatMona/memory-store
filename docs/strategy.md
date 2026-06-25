# Strategy

The memory store is local-first, Git-backed, and file-native.

## Core Decisions

- Markdown with YAML frontmatter is the canonical memory format.
- Git is the audit log.
- Generated indexes are rebuildable artifacts.
- Agents read, retrieve, summarize, and propose patches.
- Humans or explicit policy validators approve durable memory changes.
- Personal and work memory belong in separate vaults, repositories, indexes, and policies.

## First Useful Version

The first useful version prioritizes:

- Scaffolded personal and work vaults.
- Local validation.
- Raw source ingestion.
- SQLite catalog and full-text search.
- Evidence bundles.
- Patch-first writes.
- Obsidian-compatible folders and templates.

The local stdio MCP server is optional; the CLI works without it. Graph output and deterministic vector-like chunk fingerprints are present as local generated artifacts, while semantic vector search remains a later opt-in layer.
