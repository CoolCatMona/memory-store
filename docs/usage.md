# Usage

## Install Locally

```sh
python -m pip install -e .
```

## Create Separate Vaults

```sh
mem init --profile personal --path ~/memory/personal-memory --name "Personal Memory"
mem init --profile work --path ~/memory/work-memory --name "Work Memory"
```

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

```sh
mem propose --vault ~/memory/personal-memory --summary "Add project decision" --diff-file changes.diff
mem validate-patch patch_... --vault ~/memory/personal-memory
mem apply-patch patch_... --vault ~/memory/personal-memory
```
