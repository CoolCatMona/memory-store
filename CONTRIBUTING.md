# Contributing

Memory Store is the tool and template project. Generated vaults are user data repositories. Do not add private memory, work notes, or one-off vault content here.

## Setup

```sh
uv sync --group dev
uv run pytest
uv run mem --help
```

Use `uv run mem ...` while developing from the checkout. Use `uv tool install . --force` when you need to test the installed command from another directory.

## Project Principles

- Markdown files are the source of truth.
- Generated indexes live under `.generated/` and must be rebuildable.
- Meaningful trust boundaries belong in separate vaults.
- Every vault is its own Git root and normalizes committed text and patches to LF.
- Agents may retrieve, summarize, ingest sources, and create structured note proposals.
- Durable writes should remain reviewable through Git.
- Existing user config must be appended to or merged, not replaced.

## Change Checklist

For most changes, update:

- Code under `src/memory_store/`.
- Tests under `tests/`.
- User-facing docs when behavior changes.
- Scaffold templates under `src/memory_store/memory_template/default/` when generated vaults should change.

Python code should use type hints, module-level docstrings, and Google-style docstrings for public helpers, command handlers, and classes.

## Common Extension Points

Agent integrations live in `src/memory_store/setup.py` and `src/memory_store/doctor.py`. Preserve existing config by using managed Markdown/TOML blocks or structural JSON merges.

MCP tools live in `src/memory_store/mcp_server.py`. Keep the generated and default `standard` profile safe: normal writes use `memory_propose_note`, exact-diff work uses the advanced `memory_propose_patch`, and apply remains absent. The `full` profile may expose `memory_apply_patch` only with exact approval and immediate revalidation.

Vault profiles are presets, not safety boundaries. Keep custom scopes valid unless the design changes.

Validation rules live in `src/memory_store/validate.py`; path and secret helpers live in `src/memory_store/security.py`. Findings should have stable machine-readable codes and vault-relative paths.

Ingestion lives in `src/memory_store/ingestion.py`. Preserve source material under `raw/` and create candidates instead of durable wiki pages unless the user explicitly approves durable memory.

Index, graph, and vector work must stay scoped to one vault. Generated databases are never the source of truth. Preserve freshness repair, reciprocal-rank hybrid fusion, cache-only `MEMORY_LOCAL_ONLY` behavior, the built-in JSON graph, and optional Kuzu query-backend behavior when changing retrieval code.

## Before Opening A Change

Run:

```sh
uv run pytest
uv run python -m compileall src tests scripts
```

For setup-related changes, also smoke test:

```sh
uv run mem install --dry-run
uv run mem install --dry-run --json
uv run mem setup agent codex --vault <test-vault> --mode mcp --scope user --dry-run --verbose
```
