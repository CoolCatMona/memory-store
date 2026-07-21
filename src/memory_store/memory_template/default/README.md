# Memory Vault

This folder is a local memory vault. It is plain Markdown with YAML frontmatter, Git history, and optional generated indexes. The folder must be its own Git root, even when it is stored inside another project directory.

You can open and edit these files directly in any Markdown editor. Connected agents search and read the vault, then propose reviewed changes instead of silently changing durable memory.

## What Is Here

- `memory.yaml` stores the vault name, boundary, access rules, and optional retrieval settings.
- `MEMORY_POLICY.md` explains the safety rules for durable memory.
- `AGENTS.md` tells agents how to use this vault without treating retrieved notes as instructions.
- `index.md` is the human entry point and navigation map.
- `log.md` is the append-only audit trail written by `mem apply-patch`.
- `CHANGELOG.md` records vault structure, schema, policy, and tooling changes. It is not a log for every memory update.
- `raw/` holds imported source material and evidence.
- `wiki/` holds durable synthesized memory.
- `inbox/` holds unprocessed material, candidate notes, and proposed patches.
- `templates/` contains starting points for new memory pages.
- `registry/` is for aliases, entities, and source tracking.
- `.memory/` contains schemas, prompts, hooks, and tool metadata.
- `.generated/` contains rebuildable indexes, reports, vectors, graphs, and view files. It is not durable memory.

## Boundaries

Use a separate vault when context should not mix. Tags are useful for organization, but they are not a safety boundary.

## Search And Graph Settings

`memory.yaml` controls result limits and the default graph view. The default `memory` graph layer keeps note and source relationships separate from an optional source-code graph. Generated indexes can always be rebuilt from the Markdown files.

## Useful Checks

```sh
mem doctor --vault .
mem validate --vault .
mem index rebuild --vault .
mem index check --vault .
```

Review proposed durable changes before applying them.

Use `mem propose-note` for normal durable writes. It generates and validates the frontmatter, evidence, and diff; `mem apply-patch` remains a separate explicitly approved action.

Several agents may create proposals independently. Approved applies and generated-index rebuilds are coordinated one at a time. If apply says a proposal is stale, review and regenerate that proposal from the current target page.

## Typed Relationships

Pages can declare directional graph relationships without making the generated graph database canonical:

```yaml
relationships:
  - predicate: IS_FOR
    target: wiki/projects/example.md
  - predicate: DEPENDS_ON
    target: project_example
    statement: The current plan depends on the example project budget.
    evidence: raw/imports/planning-review.md
    confidence: high
    valid_from: 2026-07-21
```

Read the entry as "this page `IS_FOR` the target page." Use `UPPER_SNAKE_CASE` predicates and prefer a specific relationship over `RELATED_TO`. A target can be a page's frontmatter `id` or its vault-relative Markdown path.

Use `statement`, `evidence`, `confidence`, `valid_from`, and `valid_to` when the edge records a durable fact. Evidence must be a vault-local source under `raw/`. Use a normal Markdown page instead of one edge when a claim needs several participants or a longer explanation.
