# Memory Store

Memory Store creates file-backed memory vaults on the local filesystem. Durable
notes use Markdown and a supported subset of YAML frontmatter. Git is enabled
by default for review and revision history. The command-line tool validates,
searches, indexes, and updates each vault.

SQLite, vector, vault-graph, and Obsidian outputs are derived views. Memory
Store can rebuild them from vault files. The code graph also reads registered
source repositories. Local providers are the default. Hosted embedding and
proposition or relationship-extraction providers require explicit configuration.

Passage matches return exact Markdown spans. Relationship-only matches return
structured relationship evidence. An optional derived-proposition layer adds
a semantic ranking signal with exact supporting quotes.

## Start

The default setup requires Python 3.10 or later, Git, and
[`uv`](https://docs.astral.sh/uv/getting-started/installation/).

```sh
git clone https://github.com/CoolCatMona/memory-store.git memory-store
cd memory-store
uv tool install ".[all-local]"
uv tool update-shell
mem install
```

The guided installer creates or connects a vault. It can also configure a
supported agent and selected retrieval layers. Review the complete
[quickstart](docs/quickstart.md) before you connect an existing vault.

## Workflow

1. Ingest source material or create notes in the vault.
2. Validate durable Markdown with the vault policy.
3. Search lexical, vector, or graph views as configured.
4. Review note proposals before `mem apply-patch` changes durable notes.
5. Review commits and working-tree changes in a Git-enabled vault.

Ingestion, setup, and feature-configuration commands write directly to their
documented targets. The proposal workflow applies to durable note changes.

## Documentation

- [Quickstart](docs/quickstart.md)
- [Command and workflow guide](docs/usage.md)
- [Architecture](DESIGN.md)
- [Generated indexes](docs/indexes.md)
- [Retrieval architecture](docs/retrieval-architecture.md)
- [MCP integration](docs/mcp.md)
- [Relationship review](docs/relationship-enrichment.md)
- [Graph visualization](docs/graph-visualization.md)
- [Obsidian views](docs/obsidian.md)
- [Git workflow](docs/git-workflow.md)
- [Security model](docs/security.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Contributing](CONTRIBUTING.md)

## Development

```sh
uv sync --group dev
uv run pytest
```
