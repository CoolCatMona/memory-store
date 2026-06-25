# Usage

For the exact first-time install and agent setup flow, start with [Quickstart](quickstart.md).

## Install Locally

```sh
python -m pip install -e ".[test]"
```

## Create Separate Vaults

```sh
mem init --profile personal --path ~/memory/personal-memory --name "Personal Memory"
mem init --profile work --path ~/memory/work-memory --name "Work Memory"
```

Do not store personal and work memory in the same vault.

## Integrate An Agent

Preview generated files:

```sh
cd ~/memory/personal-memory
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
mem validate --vault ~/memory/personal-memory
```

## Ingest A Source

```sh
mem ingest ./notes.md --vault ~/memory/personal-memory --type manual_note --title "Notes" --candidate
```

## Rebuild Indexes

```sh
mem index rebuild --vault ~/memory/personal-memory
mem index check --vault ~/memory/personal-memory
```

## Search

```sh
mem search "project decision" --vault ~/memory/personal-memory --json
```

## Patch Workflow

`mem propose` records a patch proposal. To change durable files, pass a non-empty unified diff with `--diff-file`; `mem apply-patch` applies that diff only after validation succeeds.

```sh
mem propose --vault ~/memory/personal-memory --summary "Add project decision" --diff-file changes.diff
mem validate-patch patch_... --vault ~/memory/personal-memory
mem apply-patch patch_... --vault ~/memory/personal-memory
```
