# Integration

## Filesystem

Agents can read the vault as a normal folder after reading `AGENTS.md` and `MEMORY_POLICY.md`.

## CLI

The CLI is the stable local interface. It enforces policy for validation, indexing, search, reads, ingestion, and patch workflows.

Run readiness checks:

```sh
mem doctor --vault .
mem doctor --vault . --offline
mem doctor --vault . --agent codex
```

Generate agent integration files:

```sh
mem setup agent codex --mode cli --scope project
mem setup agent claude --mode mcp --scope project
mem setup agent opencode --mode mcp --scope project
mem setup agent pi --mode cli --scope project
```

Generated blocks are bracketed with `BEGIN LOCAL_MEMORY_STORE` and `END LOCAL_MEMORY_STORE` so they can be updated without replacing user content.

## Obsidian

The vault is plain Markdown and can be opened as an Obsidian vault without custom plugins.

## MCP

MCP is optional. The default transport is local stdio:

```sh
mem mcp serve --vault . --scope personal --transport stdio
```

The minimal tool profile exposes `memory_status`, `memory_search`, `memory_read`, and `memory_propose_patch`.

Automatic patch application is intentionally not exposed in the minimal profile.
