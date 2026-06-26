# Quickstart

This project gives AI agents a local, inspectable memory store.

The durable memory is a Git repository full of Markdown files with YAML frontmatter. Generated indexes live under `.generated/` and can be rebuilt. Agents are clients: they can search, read, summarize, ingest sources, and propose patches, but durable memory changes should stay reviewable through Git.

Use separate vaults for personal and work memory. Do not replace that boundary with tags inside one mixed vault.

## What You Need

- Python 3.10 or newer.
- Git.
- A terminal.
- Optional: Obsidian or any Markdown editor.
- Optional: an agent that can run shell commands or connect to a local stdio MCP server.

## Install The `mem` CLI

Start from a fresh clone of the `memory-store` repository.

PowerShell:

```powershell
git clone <memory-store-repo-url> memory-store
cd memory-store
```

macOS or Linux:

```sh
git clone <memory-store-repo-url> memory-store
cd memory-store
```

### Recommended User Install

This installs the CLI in an isolated environment and makes `mem` available on your PATH.

PowerShell:

```powershell
py -m pip install --user pipx
py -m pipx ensurepath
# Close and reopen the terminal if this is the first pipx install.
pipx install .
mem --help
```

macOS or Linux:

```sh
python3 -m pip install --user pipx
python3 -m pipx ensurepath
# Close and reopen the terminal if this is the first pipx install.
pipx install .
mem --help
```

### Developer Install

Use this when you are changing this project locally.

PowerShell:

```powershell
python -m pip install -e ".[test]"
python scripts/run_tests.py
mem --help
```

macOS or Linux:

```sh
python3 -m pip install -e '.[test]'
python3 scripts/run_tests.py
mem --help
```

## Create Personal And Work Vaults

Pick local folders that you control. These examples use a `Memory` folder under your home directory.

PowerShell:

```powershell
$MemoryRoot = "$HOME\Memory"
mem init --profile personal --path "$MemoryRoot\personal-memory" --name "Personal Memory" --initial-commit
mem init --profile work --path "$MemoryRoot\work-memory" --name "Work Memory" --initial-commit
```

macOS or Linux:

```sh
MEMORY_ROOT="$HOME/Memory"
mem init --profile personal --path "$MEMORY_ROOT/personal-memory" --name "Personal Memory" --initial-commit
mem init --profile work --path "$MEMORY_ROOT/work-memory" --name "Work Memory" --initial-commit
```

Each vault is its own Git repository. Keep personal material in `personal-memory/` and employer or client material in `work-memory/`.

## Verify Each Vault

PowerShell:

```powershell
mem doctor --vault "$MemoryRoot\personal-memory" --offline
mem validate --vault "$MemoryRoot\personal-memory"
mem index rebuild --vault "$MemoryRoot\personal-memory"
mem index check --vault "$MemoryRoot\personal-memory"

mem doctor --vault "$MemoryRoot\work-memory" --offline
mem validate --vault "$MemoryRoot\work-memory"
mem index rebuild --vault "$MemoryRoot\work-memory"
mem index check --vault "$MemoryRoot\work-memory"
```

macOS or Linux:

```sh
mem doctor --vault "$MEMORY_ROOT/personal-memory" --offline
mem validate --vault "$MEMORY_ROOT/personal-memory"
mem index rebuild --vault "$MEMORY_ROOT/personal-memory"
mem index check --vault "$MEMORY_ROOT/personal-memory"

mem doctor --vault "$MEMORY_ROOT/work-memory" --offline
mem validate --vault "$MEMORY_ROOT/work-memory"
mem index rebuild --vault "$MEMORY_ROOT/work-memory"
mem index check --vault "$MEMORY_ROOT/work-memory"
```

`mem doctor --offline` should report local readiness. A missing Git hook is a warning, not a blocker, but normal scaffolded vaults install hooks by default.

## Integrate An Agent

Run setup inside each vault you want the agent to use. This keeps personal and work memory scoped separately.

Always preview first:

```sh
mem setup agent codex --mode mcp --scope project --dry-run
```

Then run the real setup command for your agent.

### Codex

Recommended MCP setup:

```sh
cd /path/to/personal-memory
mem setup agent codex --mode mcp --scope project
mem doctor --agent codex
```

This writes:

- `AGENTS.md`
- `.codex/config.toml`

CLI-only setup:

```sh
mem setup agent codex --mode cli --scope project
mem doctor --agent codex
```

Start Codex from the vault folder so it reads the project instructions and config.

### Claude Code

Recommended MCP setup:

```sh
cd /path/to/personal-memory
mem setup agent claude --mode mcp --scope project
mem doctor --agent claude
```

This writes:

- `AGENTS.md`
- `CLAUDE.md`
- `.mcp.json`

CLI-only setup:

```sh
mem setup agent claude --mode cli --scope project
mem doctor --agent claude
```

CLI-only setup writes `CLAUDE.md` and `.claude/settings.json` with a narrow command allowlist.

### OpenCode

Recommended MCP setup:

```sh
cd /path/to/personal-memory
mem setup agent opencode --mode mcp --scope project
mem doctor --agent opencode
```

This writes:

- `AGENTS.md`
- `opencode.jsonc`

CLI-only setup:

```sh
mem setup agent opencode --mode cli --scope project
mem doctor --agent opencode
```

### Pi

Recommended CLI setup:

```sh
cd /path/to/personal-memory
mem setup agent pi --mode cli --scope project
mem doctor --agent pi
```

This writes:

- `AGENTS.md`
- `.pi/README.md`

MCP adapter setup:

```sh
mem setup agent pi --mode mcp-adapter --scope project
mem doctor --agent pi
```

This also writes `.pi/mcp.json`.

### Several Agents In One Vault

Start with CLI instructions for every supported agent:

```sh
cd /path/to/personal-memory
mem setup agent all --mode cli --scope project
mem doctor --agent codex
mem doctor --agent claude
mem doctor --agent opencode
mem doctor --agent pi
```

Then add MCP mode for the agents that support it:

```sh
mem setup agent codex --mode mcp --scope project
mem setup agent claude --mode mcp --scope project
mem setup agent opencode --mode mcp --scope project
```

Current limitation: `--scope user` is intentionally rejected until global per-agent config paths are implemented. Use `--scope project`.

## Confirm The Agent Is Fully Integrated

Integration is complete when all of these are true:

1. The agent is started from the vault folder.
2. `AGENTS.md` exists in that folder.
3. Any agent-specific config file listed above exists.
4. `mem doctor --agent <agent>` reports an `agent_config` pass.
5. `mem search "test" --json` runs from that folder.
6. For MCP mode, the agent can see the `local-memory` MCP server and its memory tools.

If an agent starts from a different project folder, it may not read this vault's project-scoped config. In that case, start the agent inside the vault or pass `--vault /path/to/vault` in your own command workflow.

## MCP Mode

MCP is optional. The CLI works without it.

Agent config files generated by `mem setup agent ... --mode mcp` start the local stdio server on demand:

```sh
mem mcp serve --vault . --scope personal --transport stdio --tool-profile minimal
```

The minimal tool profile exposes:

- `memory_status`
- `memory_search`
- `memory_read`
- `memory_propose_patch`

The server does not expose automatic patch application in the default profile.

## Use The Vault

### Search

```sh
mem search "project decision" --vault /path/to/personal-memory --json
```

### Read A Page

```sh
mem read wiki/projects/example.md --vault /path/to/personal-memory --json
```

### Ingest A Source

Use ingestion for source material that durable memory can cite later.

```sh
mem ingest ./notes.md --vault /path/to/personal-memory --type manual_note --title "Planning notes" --candidate
mem index rebuild --vault /path/to/personal-memory
```

The raw source goes under `raw/`. If `--candidate` is used, a draft review note is created under `inbox/candidates/`.

### Propose Durable Memory Changes

Durable writes should go through patches.

`mem propose` stores the supplied unified diff as a reviewable patch. `mem apply-patch` changes durable files only when the patch contains a valid non-empty diff.

```sh
mem propose --vault /path/to/personal-memory --summary "Add project decision" --diff-file changes.diff
mem validate-patch patch_... --vault /path/to/personal-memory
mem apply-patch patch_... --vault /path/to/personal-memory
```

Agents should propose patches. A human should review and approve before applying them.

## Use Obsidian

Open either vault folder directly in Obsidian. No Obsidian plugin is required. Obsidian edits Markdown files; `mem validate`, `mem index rebuild`, and Git history keep the agent-facing side consistent.

## Daily Workflow

1. Start the agent from the vault you want it to use.
2. Ask the agent to search memory before answering questions about prior decisions, people, projects, preferences, or research.
3. Keep raw evidence under `raw/`.
4. Put durable synthesized pages under `wiki/`.
5. Ask the agent to create a patch proposal for long-term updates.
6. Run `mem validate` and `mem index rebuild` after accepted changes.
7. Commit reviewed changes with Git.

## Troubleshooting

If `mem` is not found, reinstall with `pipx install .` from the `memory-store` checkout or use the developer install command.

If `mem doctor --offline` reports missing Git, install Git and rerun the command.

If search returns no results, run:

```sh
mem index rebuild --vault /path/to/vault
```

If an agent cannot see MCP tools, confirm that the generated config file is in the vault where the agent starts and that the config points to the same vault path.
