# Contributing

This repository contains the Memory Store command-line tool and the vault
template. Keep generated vault data and user content in separate repositories.

## Set up the checkout

```sh
uv sync --group dev
uv run pytest
uv run mem --help
```

Use `uv run mem ...` while you develop in this checkout. Use
`uv tool install . --force` when you must test the installed command from
another directory.

## Implementation constraints

- Store durable vault state in Markdown and supported YAML frontmatter.
- Keep SQLite, vector, graph, report, and Obsidian outputs rebuildable.
- Scope each command and server process to one selected vault.
- Keep each Git-enabled vault at its own Git worktree root.
- Keep note application explicit and reviewable.
- Preserve unrelated content when setup updates an existing client file.
- Do not commit `.generated/`, `.env`, or user memory content.

Memory Store path checks are application controls. Use operating-system access
controls when a vault requires isolation from another process or user.

## Change locations

Update only the components that implement the requested behavior:

- Command handlers and core behavior: `src/memory_store/`
- Automated checks: `tests/`
- User guidance: `README.md`, `DESIGN.md`, and `docs/`
- Vault template: `memory_template/default/`
- Packaged vault template: `src/memory_store/memory_template/default/`

Keep both template trees identical. Do not change generated indexes or reports
as durable project files.

Public Python helpers, command handlers, and classes use type hints,
module-level docstrings, and Google-style docstrings. Follow the existing
module style. Do not reformat unrelated code.

## Component notes

Agent setup is implemented in `setup.py` and checked in `doctor.py`. Setup uses
managed Markdown or TOML blocks and structural JSON updates. Tests must cover
preservation of unrelated configuration.

MCP tools are implemented in `mcp_server.py`. The standard profile omits patch
application. The full profile can expose application with exact patch approval
and immediate validation.

Validation is implemented in `validate.py`. Path and known-secret checks are in
`security.py`. Keep finding codes stable because commands return them in JSON.

Ingestion is implemented in `ingestion.py`. It writes normalized evidence pages
under `raw/` and can create candidate notes. It does not create durable wiki
pages without a separate proposal workflow.

Index, graph, and vector code must resolve one vault root. Preserve stale-index
repair, reciprocal-rank fusion, the JSON graph backend, and the optional Kuzu
0.11 query backend when a change touches those paths.

## Verify a change

Run the complete checks:

```sh
uv run pytest
uv run python -m compileall src tests scripts
```

For setup changes, also run:

```sh
uv run mem install --dry-run
uv run mem install --dry-run --json
uv run mem setup agent codex --vault <test-vault> --mode mcp --scope user --dry-run --verbose
```

Review the final diff. Confirm that every changed line belongs to the requested
change.
