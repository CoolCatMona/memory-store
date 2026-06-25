# Integration

## Filesystem

Agents can read the vault as a normal folder after reading `AGENTS.md` and `MEMORY_POLICY.md`.

## CLI

The CLI is the stable local interface. It enforces policy for validation, indexing, search, reads, ingestion, and patch workflows.

## Obsidian

The vault is plain Markdown and can be opened as an Obsidian vault without custom plugins.

## MCP

`memory_store.mcp_server` exposes policy-aware functions that can be wrapped by a local MCP server. Automatic patch application is intentionally not exposed as a silent write.
