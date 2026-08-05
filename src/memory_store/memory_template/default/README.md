# Memory Vault

This vault stores durable notes and normalized source pages. Memory Store reads
the supported YAML frontmatter and Markdown body from each page. It builds
retrieval and review views from those files.

Passage matches return exact Markdown spans from the source layer.
Relationship-only matches return structured relationship evidence. An optional
derived layer uses concise propositions for semantic ranking and returns exact
supporting quotes.

Default initialization creates a Git repository. The `--no-git` option creates
the files without Git.

## Vault layout

- `memory.yaml` selects the vault scope, active features, result limits, and
  path controls.
- `MEMORY_POLICY.md` defines the durable-note and data-handling policy.
- `AGENTS.md` defines the agent retrieval and proposal workflow.
- `index.md` is the human navigation page.
- `log.md` records successful proposal applications.
- `CHANGELOG.md` records vault schema, policy, template, and tooling changes.
- `raw/` contains normalized source pages and evidence.
- `wiki/` contains durable synthesized notes.
- `inbox/` contains candidate notes and pending proposals.
- `templates/` contains page examples for direct authoring.
- `registry/` contains source and entity records.
- `.memory/` contains schemas, prompts, hooks, and managed metadata.
- `.generated/` contains rebuildable indexes, reports, and MCP logs.
- `views/`, `canvases/`, and `.memory/obsidian/` contain managed Obsidian
  files when the view pack is installed.

The supported apply command appends `log.md`. The file remains a normal tracked
file. Git records its revisions but does not make it immutable.

## Application scope

One Memory Store command or MCP server uses one selected vault root. Denied path
prefixes restrict Memory Store operations. Operating-system permissions,
encryption, and agent sandboxing control direct access by other processes.

Use separate vaults for retrieval and policy scopes that must not mix. Do not
nest one accessible vault inside another unless the parent denies the nested
path.

## Durable and generated state

Markdown pages, `memory.yaml`, policies, and registries are durable state.
SQLite catalogs, vector indexes, graph databases, reports, and MCP logs are
generated state. Search refreshes stale catalog and enabled source-vector data.

Derived proposition generation is an explicit provider operation. When derived
mode is `shadow` or `active`, run `mem vector derived rebuild --vault .` after
approved source, passage, provider, embedding, scope, or access-policy changes.

Obsidian views and canvases are generated outside `.generated/`. Review their
manifest and overwrite rules before rebuilding them.

## Review workflow

Use `mem propose-note` for a durable-note proposal. The command generates
supported frontmatter and a reviewable diff.

```sh
mem propose-note --vault . --title "Example decision" --type decision \
  --content "Record the approved decision." \
  --evidence "The review approved the example decision."
mem validate-patch <patch-id> --vault .
mem apply-patch <patch-id> --vault .
mem validate --vault .
```

Review the proposal under `inbox/proposed-patches/<patch-id>/` before apply.
Validation can normalize proposal metadata. The supported apply command changes
durable files. In a Git-enabled vault, it creates a content commit and a
separate apply-log commit.

Ingestion writes normalized evidence pages directly under `raw/`. Setup and
feature commands can also write configuration or managed files. See each
command output before approval.

Supported proposal, apply, and index operations use local locks. Direct file
edits bypass those locks. Regenerate a proposal when apply reports
`stale_patch_targets`.

## Sources and relationships

Factual pages with a status other than `draft` or `candidate` require source
references when `memory.require_sources_for_facts` is true. Source links let a
reviewer inspect supporting material. Reviewers assess the material and the
derived claim.

Pages can declare directional relationships:

```yaml
relationships:
  - predicate: DEPENDS_ON
    target: wiki/projects/example.md
    statement: The rollout depends on the approved project budget.
    evidence: raw/meetings/planning-review.md
    confidence: high
    valid_from: 2026-07-21
```

Use a specific `UPPER_SNAKE_CASE` predicate. A target can use a page identifier
or vault-relative Markdown path. Vault review policy requires evidence under
`raw/` for durable relationship facts. The relationship audit reports missing
evidence as a review finding. Use a Markdown page when a claim needs several
participants, several sources, or a longer explanation.

## Checks

```sh
mem doctor --vault .
mem validate --vault .
mem index check --vault .
mem search "query" --vault . --json
```

Run `mem vector derived check --vault .` when the vault uses the derived layer.
Run vector, graph, or Obsidian checks when the vault uses those features.
