# Usage

For the exact first-time install and agent setup flow, start with [Quickstart](quickstart.md).

## Install Locally

```sh
python -m pip install -e ".[test]"
```

## Create Vaults

```sh
mem init --path ~/memory/main-memory --name "Main Memory"
mem init --profile research --scope reading-notes --path ~/memory/reading-notes --name "Reading Notes"
```

Use separate vaults when the boundary matters. Personal, work, client, and research are presets; `--scope` can name any memory domain.

## Integrate An Agent

Preview generated files:

```sh
cd ~/memory/main-memory
mem setup agent codex --mode mcp --scope project --dry-run
```

Write project-scoped integration files:

```sh
mem setup agent codex --mode mcp --scope project
mem doctor --agent codex
```

Use `claude`, `opencode`, `pi`, or `all` instead of `codex` for other supported agents.

## Validate

```sh
mem validate --vault ~/memory/main-memory
```

## Ingest A Source

```sh
mem ingest ./notes.md --vault ~/memory/main-memory --type manual_note --title "Notes" --candidate
```

## Rebuild Indexes

```sh
mem index rebuild --vault ~/memory/main-memory
mem index check --vault ~/memory/main-memory
```

## Search

```sh
mem search "project decision" --vault ~/memory/main-memory --json
```

## Patch Workflow

`mem propose` records a patch proposal. To change durable files, pass a non-empty unified diff with `--diff-file`; `mem apply-patch` applies that diff only after validation succeeds.

```sh
mem propose --vault ~/memory/main-memory --summary "Add project decision" --diff-file changes.diff
mem validate-patch patch_... --vault ~/memory/main-memory
mem apply-patch patch_... --vault ~/memory/main-memory
```
