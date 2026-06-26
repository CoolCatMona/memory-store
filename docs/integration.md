# Integration

For a copy-paste first setup, use [Quickstart](quickstart.md).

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

Generated Markdown and TOML blocks are bracketed with `BEGIN LOCAL_MEMORY_STORE` and `END LOCAL_MEMORY_STORE` so they can be updated without replacing user content. JSON config files are merged structurally so unrelated keys are preserved.

Current limitation: project-scoped setup is implemented. User-scoped setup is rejected until global per-agent config paths are implemented. The generated MCP server scope comes from the vault's `memory.yaml` scope, such as `general`, `client-acme`, or `work`.

## Obsidian

The vault is plain Markdown and can be opened as an Obsidian vault without custom plugins.

## MCP

MCP is optional. The default transport is local stdio:

```sh
mem mcp serve --vault . --scope general --transport stdio
```

The minimal tool profile exposes `memory_status`, `memory_search`, `memory_read`, and `memory_propose_patch`.

Automatic patch application is intentionally not exposed in the minimal profile.
