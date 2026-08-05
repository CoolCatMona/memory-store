# Quickstart

This guide installs the command-line tool, creates or connects a vault, and
checks the result. It uses the default Git-enabled workflow. The tool checkout
and vault use separate Git repositories.

## Prerequisites

Memory Store requires Python 3.10 or later, Git, and `uv`.

- Install Git from the [official download page](https://git-scm.com/downloads).
- Install `uv` with the [official installer](https://docs.astral.sh/uv/getting-started/installation/).

Confirm both commands:

```sh
git --version
uv --version
```

## Install the command-line tool

Clone this repository. Then install the optional local feature set:

```sh
git clone https://github.com/CoolCatMona/memory-store.git memory-store
cd memory-store
uv tool install ".[all-local]"
uv tool update-shell
mem --help
```

Open a new terminal if your shell cannot find `mem` after the path update.

The `all-local` extra installs PDF text extraction, local vector dependencies,
graph dependencies, Kuzu 0.11, and Tree-sitter language parsers. Package and
model downloads use the network. Local models perform inference on the local
machine after their files are available.

Use `uv tool install .` when you do not need the optional features. See
[Generated indexes](indexes.md) before you select vector or graph components.

## Create or connect a vault

Run the guided installer from the tool checkout:

```sh
mem install
```

The installer asks for the vault path, retrieval features, agent, and
configuration scope. It can create or connect the vault and configure selected
features. Before agent setup, it previews the agent-integration files.

Preview the plan without writing files:

```sh
mem install --dry-run
```

Select an existing vault when its root already contains `memory.yaml`. Do not
run `mem init` in an existing vault.

## Check the vault

Replace `<vault>` with the vault path:

```sh
mem doctor --vault <vault>
mem validate --vault <vault>
mem index check --vault <vault>
```

Run checks only for features that the vault uses:

```sh
mem vector doctor --vault <vault>
mem vector derived check --vault <vault>
mem graph check --vault <vault>
mem obsidian doctor --vault <vault>
```

`mem doctor --agent` checks expected integration files. It does not test an
active MCP connection. Start a new agent session after configuration changes.

```sh
mem doctor --vault <vault> --agent codex --scope user
```

Replace `codex` with `claude`, `opencode`, or `pi` as required.

## Search and read

Filter top-level results to the supported knowledge page types:

```sh
mem search "project decision" --vault <vault> --knowledge-only --json
```

Remove `--knowledge-only` to allow all indexed record types in top-level
results.

Read one vault-relative path with `mem read`:

```sh
mem read wiki/projects/example.md --vault <vault> --json
```

Search can refresh missing or stale catalog and source-vector data. Run
validation to check all durable pages.

## Propose a durable note

Create a structured proposal:

```sh
mem propose-note \
  --vault <vault> \
  --title "Use phased rollout" \
  --type decision \
  --content "Adopt a phased rollout for the onboarding change." \
  --source raw/meetings/planning-review.md
```

Inspect the proposal files under `inbox/proposed-patches/<patch-id>/`. Then run:

```sh
mem validate-patch <patch-id> --vault <vault>
mem apply-patch <patch-id> --vault <vault>
mem validate --vault <vault>
```

`mem validate-patch` can normalize the stored diff and update proposal
metadata. `mem apply-patch` changes durable files. In the default Git-enabled
workflow, it also creates Git commits. Use this command only after explicit
approval.

Ingestion uses a different write path. It writes a normalized evidence page
under `raw/` and records extraction metadata. It does not preserve the original
input file in the vault.

## Configure an agent without the installer

Create a vault and preview the agent configuration:

```sh
mem init --path <vault> --name "Main Memory" --initial-commit
mem setup agent codex --vault <vault> --mode mcp --scope user --dry-run --verbose
```

Remove `--dry-run` after you review the paths and command arguments. The setup
command preserves unrelated parsed configuration values. It can reformat JSON
or JSONC files. Review existing command arrays because list values are merged.

## Update an existing vault

Update the tool in its checkout. Then reinstall the command:

```sh
git pull --ff-only
uv tool install ".[all-local]" --force --reinstall-package memory-store
```

Preview each selected agent integration with the same scope that the vault uses:

```sh
mem setup agent codex --mode mcp --scope user --vault <vault> --dry-run --verbose
```

Replace `codex` and `user` with the configured agent and scope. Run the reviewed command without `--dry-run`:

```sh
mem setup agent codex --mode mcp --scope user --vault <vault> --verbose
```

Setup replaces the matching marker-delimited instruction block. It appends a managed block when the markers are absent. It preserves text outside that block.

User-scoped setup refreshes the selected global instruction file. Project-scoped Claude setup refreshes managed blocks in the vault's `AGENTS.md` and `CLAUDE.md`.

The scaffold documents and prompt are durable vault files. Review their template changes and merge the applicable content into the existing vault:

- [`AGENTS.md`](../memory_template/default/AGENTS.md)
- [`MEMORY_POLICY.md`](../memory_template/default/MEMORY_POLICY.md)
- [`README.md`](../memory_template/default/README.md)
- [query prompt](../memory_template/default/.memory/prompts/query-memory.md)
- [configuration schema](../memory_template/default/.memory/schema/memory-config.schema.json)
- [`memory.yaml`](../memory_template/default/memory.yaml)

Treat policy, configuration, and instruction changes as reviewed durable changes. Then validate and rebuild the generated layers that the vault uses:

```sh
mem validate --vault <vault>
mem index rebuild --vault <vault>
```

Run `mem vector rebuild`, `mem graph rebuild`, or `mem obsidian rebuild-views` when those layers are configured.

When derived mode is `shadow` or `active`, run `mem vector derived rebuild --vault <vault>` after source, passage, provider, embedding, scope, or access-policy changes. Derived generation remains an explicit provider operation.

Start a new agent session after the integration refresh. Obsidian views live under `views/`, `canvases/`, and `.memory/obsidian/`. Other generated retrieval data lives under `.generated/`.
