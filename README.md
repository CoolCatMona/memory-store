# Local Agent Memory Template

This project implements a local-first, Git-backed memory vault template for AI agents.

The canonical memory lives in Markdown files with YAML frontmatter. Generated indexes are rebuildable, and agent writes flow through proposed patches before durable memory changes are applied.

## Quickstart

Follow [docs/quickstart.md](docs/quickstart.md) for the full install, vault scaffold, verification, and agent integration flow.

Minimal local developer setup:

```sh
python -m pip install -e ".[test]"
python scripts/run_tests.py
mem --help
```

Personal and work memory should be separate vaults. Do not use tags inside one mixed vault as a substitute for that boundary.

## Core Commands

- `mem init` scaffolds a vault from a profile.
- `mem validate` checks structure, frontmatter, sources, policy, and safety rules.
- `mem ingest` imports a raw Markdown or text source.
- `mem index rebuild` creates local SQLite and backlink indexes.
- `mem search` returns an evidence bundle.
- `mem propose`, `mem validate-patch`, and `mem apply-patch` support patch-first writes.
- `mem doctor` reports local readiness.
- `mem setup agent` generates agent integration files.
- `mem mcp serve` runs the optional local stdio MCP server.

## Development

Run the local test command:

```powershell
python -m pip install -e ".[test]"
python scripts/run_tests.py
```
