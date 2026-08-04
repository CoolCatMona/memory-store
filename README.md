# Memory Store

Memory Store creates local Git-backed memory vaults. Notes stay in plain Markdown with YAML frontmatter, so they remain easy to inspect, edit, diff, back up, and move to another tool.

Use a vault for research, project history, a second brain, client context, or any other long-lived body of notes. Create separate vaults when those domains should not mix.

## Start

Install `uv` and Git first, then clone this repository and install the local tool set:

```sh
git clone <memory-store-repo-url> memory-store
cd memory-store
uv tool install ".[all-local]"
uv tool update-shell
mem install
```

If `mem` is not found after `uv tool update-shell`, open a new terminal and run `mem install` from the `memory-store` checkout. The installer creates or connects a vault, offers local search and graph features, and configures the selected agent. See [docs/quickstart.md](docs/quickstart.md) for the complete first-run steps.

## Why This Shape

- Markdown and YAML keep memory portable.
- Git gives history, review, revert, and backup.
- Separate vaults keep meaningful domains from mixing.
- Generated indexes and agent connections are optional layers over local files.
- Durable changes are proposed and reviewed before they are applied.

Read [DESIGN.md](DESIGN.md) for the design rationale and safety model.

## Repository Model

This repository is the tool and template. A generated vault is the user's memory repository and must be its own Git root, even when its directory sits inside another project. `mem init` creates that repository; `mem doctor` reports a vault that only inherits a parent worktree.

Commit here only when changing Memory Store itself. Commit inside a generated vault when saving memory changes.

## Core Commands

- `mem install` runs the guided installer.
- `mem init` scaffolds a vault manually.
- `mem validate` checks structure, frontmatter, sources, policy, and safety rules.
- `mem ingest` imports raw Markdown, text, CSV, transcript, and optional PDF sources.
- `mem index rebuild` creates local SQLite and backlink indexes.
- `mem search` returns an evidence bundle. Use `--knowledge-only` for normal durable-page recall.
- `mem vector ...` enables optional local semantic search.
- `mem graph ...` provides relationship audits, focused views, reviewed edge updates, extraction, and graph exports.
- `mem evaluate retrieval ...` measures recall, ranking, leakage, and returned context against a labeled suite.
- `mem obsidian ...` creates optional Obsidian browsing views.
- `mem propose-note` is the normal structured write path; `mem propose` accepts advanced hand-authored patches.
- `mem validate-patch` checks proposals, and `mem apply-patch` applies only explicitly approved changes.
- `mem doctor` reports local readiness.
- `mem setup agent` generates agent integration files.
- `mem mcp serve` runs the optional local stdio or localhost HTTP MCP server.

Approved writes refresh the catalog and every enabled vector or graph index. Search commands also repair missing or stale generated layers before querying them.

Several agents can use one vault. They may create proposals independently; Memory Store serializes approved Git writes and generated-index rebuilds, rejects only proposals whose own targets became stale, and keeps shared worktrees on their current branch by default. See [Multi-agent access](docs/mcp.md#multiple-agents) for the operating model.

## More Docs

- [Quickstart](docs/quickstart.md)
- [Upgrade an existing vault](docs/quickstart.md#upgrade-an-existing-vault)
- [Design](DESIGN.md)
- [MCP setup](docs/mcp.md)
- [Usage](docs/usage.md)
- [Git workflow](docs/git-workflow.md)
- [Generated indexes](docs/indexes.md)
- [Graph visualization](docs/graph-visualization.md)
- [Relationship enrichment](docs/relationship-enrichment.md)
- [Vault configuration](docs/usage.md#configure-a-vault)
- [Obsidian views](docs/obsidian.md)
- [Security](docs/security.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Contributing](CONTRIBUTING.md)

## Development

```sh
uv sync --group dev
uv run pytest
```
