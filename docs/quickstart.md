# Quickstart

Memory Store has two separate parts:

- This `memory-store` checkout is the tool and vault template.
- A vault is the separate folder that holds your Markdown notes and its own Git history.

Install the tool once. Then create or connect a vault and configure the agent to use that vault from any project folder.

## 1. Install Prerequisites

Install Git from [git-scm.com](https://git-scm.com/downloads), then confirm it is available:

```sh
git --version
```

Install `uv` with the official installer.

macOS or Linux:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Windows PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Open a new terminal if the installer asks you to, then confirm:

```sh
uv --version
```

## 2. Install Memory Store

Clone this repository, enter the checkout, and install the CLI with the local optional features included:

```sh
git clone <memory-store-repo-url> memory-store
cd memory-store
uv tool install ".[all-local]"
uv tool update-shell
```

`all-local` includes PDF import, local vector search, Kuzu, and code-graph parsers. It does not start a service or send vault content anywhere.

Open a new terminal if `mem` is not available yet. Return to the `memory-store` checkout and check the installation:

```sh
mem --help
```

For a smaller install, use `uv tool install .` instead. Keep the terminal in this checkout when running the guided installer so it can offer any missing optional dependencies.

## 3. Create And Connect A Vault

Run the installer:

```sh
mem install
```

The installer shows one step at a time. Use the arrow keys to move, Space to select multiple items, and Enter to continue. It asks you to:

1. Create a new vault or connect an existing vault.
2. Choose the vault path and display name.
3. Choose optional local layers: semantic search, graph queries, relationship extraction, and Obsidian views.
4. Choose the agent to configure.
5. Choose `User/global` setup so the agent can use the vault from any project folder.
6. Review the generated integration files before they are written.

Choose semantic search if related wording should match even when the exact words differ. Choose graph queries if you want to follow sources, decisions, owners, aliases, and explicit fact relationships. Choose relationship extraction if an installed local Ollama model should suggest evidence-backed edge facts for review. Extraction never applies its own output. Vector and graph data are generated local indexes over Markdown and can be rebuilt at any time.

For an installation preview that changes nothing:

```sh
mem install --dry-run
```

## 4. Verify The Setup

Replace `~/Memory/main-memory` with your vault path:

```sh
mem doctor --vault ~/Memory/main-memory --offline
mem validate --vault ~/Memory/main-memory
mem index check --vault ~/Memory/main-memory
mem graph check --vault ~/Memory/main-memory
mem doctor --vault ~/Memory/main-memory --agent codex --scope user
```

Replace `codex` with `claude`, `opencode`, or `pi` when needed. Start a new agent session after setup so it reads the generated MCP configuration.

## 5. Use The Vault

Search and read memory from any working directory by passing the vault path:

```sh
mem search "project decision" --vault ~/Memory/main-memory --json
mem read wiki/projects/example.md --vault ~/Memory/main-memory --json
```

Create a reviewable note proposal when you want to add a durable note:

```sh
mem propose-note --vault ~/Memory/main-memory --title "Use phased rollout" --type decision --content "Adopt a phased rollout for the onboarding change." --evidence "The planning review approved a phased rollout."
mem validate-patch <patch-id> --vault ~/Memory/main-memory
```

Apply a proposal only after it has been reviewed and explicitly approved:

```sh
mem apply-patch <patch-id> --vault ~/Memory/main-memory
```

The vault is the repository you commit. This checkout is only committed when changing Memory Store itself. Do not commit `.generated/` artifacts or local `.env` files.

## 6. Tune A Vault

`memory.yaml` at the top of the vault controls its name, boundary, access rules, and retrieval limits. A new vault includes safe defaults. The most useful retrieval controls are:

```yaml
retrieval:
  default_limit: 5
  max_limit: 20
  context_max_chars: 6000
  source_path_limit: 4
  related_limit: 8
  graph:
    default_layer: memory
```

`context_max_chars` limits snippets and source excerpts returned by one search. It does not limit the number of notes in the vault. `default_layer: memory` keeps graph results focused on notes when a code graph is also attached.

Relationship extraction is optional and disabled by default. The installer can configure a local Ollama model. For manual setup:

```sh
ollama pull qwen3:4b
mem graph extraction configure --vault ~/Memory/main-memory --provider ollama --model qwen3:4b
```

Use `mem graph extract-relationships --help` after a raw source has been ingested. Model output is returned as candidates; `--propose` creates a reviewable patch and still does not apply it.

See [Generated indexes](indexes.md) for vector, graph, and relationship settings. Existing vaults can follow [Upgrade an existing vault](indexes.md#upgrade-an-existing-vault) without running `mem init` again. See [MCP setup](mcp.md) for manual agent configuration.

## Manual Alternative

Use this only when you do not want the guided installer:

```sh
mem init --path ~/Memory/main-memory --name "Main Memory" --initial-commit
mem setup agent codex --vault ~/Memory/main-memory --mode mcp --scope user --verbose
mem doctor --vault ~/Memory/main-memory --agent codex --scope user
```

Do not run `mem init` on an existing vault. Tool upgrades and index rebuilds do not require creating the vault again.
