# Usage

Start with [Quickstart](quickstart.md) for installation and initial setup. This page gives the commands for vault operation.

## Install the CLI

Run these commands from the Memory Store checkout:

```sh
uv tool install ".[all-local]"
uv tool update-shell
mem --help
```

The installation creates the `mem` command. It does not create or change a vault.

## Run from a checkout

```sh
uv sync --group dev
uv run mem --help
```

## Create a vault

```sh
mem init --path ~/memory/main-memory --name "Main Memory"
mem init --profile research --scope reading-notes --path ~/memory/reading-notes --name "Reading Notes"
```

`mem init` creates a Git repository in the vault unless `--no-git` disables that step.

`mem doctor` reports a failure when the vault is not its own Git worktree root.

```sh
mem doctor --vault ~/memory/main-memory
```

Open the vault directory in a Markdown editor for direct file inspection.

## Configure a vault

The top-level `memory.yaml` file stores the vault scope and command configuration.

This example sets retrieval bounds and selects the built-in JSON graph backend:

```yaml
retrieval:
  default_limit: 5
  max_limit: 20
  context_max_chars: 6000
  context_max_tokens: 1500
  passage_limit_per_result: 1
  graph:
    backend: json
    default_layer: memory
```

These settings control lock wait time and branch creation during patch application:

```yaml
writes:
  concurrency:
    lock_timeout_seconds: 300
    create_branch_on_apply: false
```

The lock wait must be an integer from 1 through 3600.

The lock helper uses 300 seconds when the value is outside that range.

Patch application uses the current branch when `create_branch_on_apply` is false.

Run `mem doctor` after a configuration change:

```sh
mem doctor --vault <vault>
```

See [Generated indexes](indexes.md#bound-retrieval) for retrieval settings. See [Troubleshooting](troubleshooting.md#an-operation-reports-vault_busy) for lock failures.

## Configure an agent integration

Run the guided installer:

```sh
mem install
```

Preview the files for one integration:

```sh
mem setup agent codex --vault ~/memory/main-memory --mode mcp --scope user --dry-run --verbose
```

Write the user-level files and check the result:

```sh
mem setup agent codex --vault ~/memory/main-memory --mode mcp --scope user --verbose
mem doctor --vault ~/memory/main-memory --agent codex --scope user
```

The agent selector accepts `codex`, `claude`, `opencode`, `pi`, or `all`.

Use `--scope project` to write integration files inside the vault.

Generated MCP configurations select the `standard` tool profile. This profile exposes read, graph, proposal, and patch-validation tools.

The `standard` profile does not expose `memory_apply_patch`. See [MCP](mcp.md#tool-profiles) for the complete tool lists.

Generated MCP configurations also set `MEMORY_LOCAL_ONLY=1`. SentenceTransformers then requires the configured model in the local cache.

## Validate and inspect a vault

```sh
mem validate --vault ~/memory/main-memory
mem doctor --vault ~/memory/main-memory
```

`mem validate` checks vault files and policy constraints.

`mem doctor` checks the repository and each enabled generated layer. Agent options add integration checks.

## Ingest source material

```sh
mem ingest ./notes.md --vault ~/memory/main-memory --type manual_note --title "Notes" --candidate
mem ingest ./metrics.csv --vault ~/memory/main-memory --type csv --title "Metrics"
mem ingest ./transcript.json --vault ~/memory/main-memory --type transcript --title "Planning transcript"
```

CSV input becomes a Markdown table. JSON, SRT, VTT, and text transcripts become Markdown transcript sections.

PDF ingestion requires the `ingest` dependency:

```sh
uv tool install ".[ingest]" --force
mem ingest ./paper.pdf --vault ~/memory/main-memory --type pdf --title "Paper"
```

Ingestion writes normalized Markdown evidence below `raw/`. It records the input
hash and extraction metadata but does not preserve the original input file. The
`--candidate` option creates a review file below `inbox/candidates/`.

## Rebuild the catalog

```sh
mem index rebuild --vault ~/memory/main-memory
mem index check --vault ~/memory/main-memory
```

`mem search` checks catalog freshness. It rebuilds a missing or stale catalog before it returns results.

Vector and graph query commands perform the equivalent check for their enabled layers.

See [Generated indexes](indexes.md) for artifact paths, freshness checks, and backend configuration.

## Search

```sh
mem search "project decision" --vault ~/memory/main-memory --json
mem search "project decision" --vault ~/memory/main-memory --mode hybrid --json
mem search "project decision" --vault ~/memory/main-memory --mode semantic --json
mem search "project decision" --vault ~/memory/main-memory --mode hybrid --explain --json
mem search "project decision" --vault ~/memory/main-memory --max-evidence-tokens 500 --json
mem search "deployment dependency" --vault ~/memory/main-memory --as-of 2026-07-01 --json
```

The search modes are:

- `exact`: use case-insensitive substring matches over title, path, identifier,
  and alias fields.
- `full-text`: combine one lexical list from identity, source-passage FTS, and
  document FTS with relationship and date ranking.
- `auto`: use full-text signals and add source-vector and active derived results.
- `hybrid`: use the same signals as `auto`.
- `semantic`: use source-vector and active derived retrieval.

`fulltext`, `fts`, and `lexical` select `full-text`. `vector` selects `semantic`.

The result count cannot exceed `retrieval.max_limit`. Character and estimated-token budgets bound passages, source excerpts, and fact statements.

Passage results contain exact source evidence in `snippet` and `passages`. The snippet is a bounded prefix of the first selected passage.

Passage data includes normalized body offsets, body-relative line ranges, heading paths, complete source-file hashes, and retrieval signals.

Relationship-only results contain their primary fact evidence in `matched_facts`.

Use `--knowledge-only` to filter top-level results to the supported knowledge
page types:

```sh
mem search "project decision" --vault <vault> --knowledge-only --json
```

The filter uses record types, not file paths. Selected knowledge records can
still contain excerpts from their cited raw sources.

Use `-v` to send operation progress to standard error. Repeat it to include the operation timeline in the result.

`--explain` adds retrieval stages, candidate counts, ranking strategy, generated-layer freshness, and derived shadow results.

```sh
mem search "project decision" --vault <vault> -v
mem search "project decision" --vault <vault> --explain --json
mem index rebuild --vault <vault> -vv --json
mem vector rebuild --vault <vault> -v
mem graph rebuild --vault <vault> -v
```

See [Security](security.md#operational-logs) for information that operation logs can contain.

## Enable vector search

Install the vector dependencies and the configured embedding model:

```sh
uv tool install ".[vector]" --force
mem vector model install BAAI/bge-small-en-v1.5
mem vector enable --vault ~/memory/main-memory
mem vector rebuild --vault ~/memory/main-memory
mem vector search "related project context" --vault ~/memory/main-memory --json
```

Set `MEMORY_LOCAL_ONLY=1` to prevent SentenceTransformers from downloading a missing model.

With that setting, vector operations return an error when the configured model is absent from the local cache.

See [Generated indexes](indexes.md#embedding-providers) for local and remote embedding configuration.

## Enable derived proposition retrieval

Enable vector search first. Its configured embedder creates proposition embeddings:

```sh
mem vector enable --vault <vault>
mem vector rebuild --vault <vault>
```

Run the labeled source-only evaluation before you configure the derived layer:

```sh
mem vector derived disable --vault <vault>
mem evaluate retrieval --vault <vault> --suite <suite.json> \
  --output .generated/reports/retrieval-source.json --json
```

Configure shadow mode next. This mode reports proposition matches without changing result rank:

```sh
mem vector derived configure --vault <vault> \
  --mode shadow \
  --provider ollama \
  --model <proposition-model>
mem vector derived rebuild --vault <vault>
mem search "project decision" --vault <vault> --explain --json
```

Inspect the generation before active use:

```sh
mem vector derived check --vault <vault>
mem vector derived stats --vault <vault>
```

Use active mode for the measured dual-layer comparison:

```sh
mem vector derived mode active --vault <vault>
mem evaluate retrieval --vault <vault> --suite <suite.json> \
  --output .generated/reports/retrieval-dual.json --json
```

Compare both reports under the same suite and evidence budget. Keep active mode only when the measured result meets the vault requirements.

Disable derived retrieval when the comparison does not meet those requirements:

```sh
mem vector derived disable --vault <vault>
```

The mode command preserves provider settings and generation freshness. The configuration command writes provider policy. Only an explicit derived rebuild calls the proposition provider. Semantic search still calls the configured embedding provider.

Each accepted proposition has an exact source quote. Active search uses proposition text for ranking and returns the quote as evidence.

See [Derived proposition index](indexes.md#derived-proposition-index) for modes, cache behavior, generated files, and remote controls.

## Enable graph queries

Enable the built-in JSON backend:

```sh
mem graph enable --vault ~/memory/main-memory
mem graph rebuild --vault ~/memory/main-memory
mem graph related wiki/projects/example.md --vault ~/memory/main-memory --layer memory --json
mem graph lint --vault ~/memory/main-memory --json
```

Install the Kuzu dependency before you select the Kuzu backend:

```sh
uv tool install ".[graph-db]" --force
mem graph enable --vault ~/memory/main-memory --backend kuzu
mem graph rebuild --vault ~/memory/main-memory
mem graph check --vault ~/memory/main-memory
```

Both backends store generated graph data. Markdown and YAML frontmatter remain the durable records.

Export active relationships between knowledge nodes:

```sh
mem graph export --vault <vault> --format graphml \
  --layer memory --projection knowledge --active-only
```

See [Graph visualization](graph-visualization.md) for layers, projections, exports, and Canvas output.

## Inspect and propose relationship changes

List relationship assertions and read one assertion:

```sh
mem graph relationships --vault ~/memory/main-memory --json
mem graph relationships --vault ~/memory/main-memory --missing-details --json
mem graph relationship <relationship-id> --vault ~/memory/main-memory --json
```

Create an update proposal for one assertion:

```sh
mem graph propose-relationship --vault ~/memory/main-memory \
  --source wiki/projects/example.md \
  --operation update \
  --match-id <relationship-id> \
  --statement "The project depends on the release service." \
  --evidence-path raw/imports/release-review.md \
  --confidence high
```

The command creates and validates a patch proposal. It does not apply the proposal.

Use `--operation supersede` with `--effective-date` when a new assertion replaces an existing assertion from a specified date.

Audit review coverage without changing durable files:

```sh
mem graph relationship-audit --vault <vault> --json
mem graph relationship-audit --vault <vault> \
  --page wiki/projects/example.md --max-pages 1 --prompt
```

See [Relationship enrichment](relationship-enrichment.md) for review states, proposal controls, and conflict handling.

## Extract relationship candidates

Extraction is disabled until configuration enables a provider.

Configure a local Ollama provider:

```sh
ollama pull qwen3:4b
mem graph extraction configure --vault ~/memory/main-memory --provider ollama --model qwen3:4b
mem graph extract-relationships --vault ~/memory/main-memory \
  --source raw/imports/planning-review.md \
  --subject wiki/projects/example.md \
  --json
```

The result separates resolved candidates, unresolved entities, conflicts, and duplicates.

Each candidate must include a quote that occurs in the supplied raw source. Add `--propose` to create one validated patch from resolved candidates.

Remote extraction requires these two permissions:

- `extraction.allow_remote: true` in `memory.yaml`.
- `MEMORY_STORE_ALLOW_REMOTE_EXTRACTION=true` in the process environment.

`extraction.remote_max_sensitivity` limits the material that the provider can receive. Its generated default is `public`.

See [Security](security.md#relationship-extraction-providers) for remote data transfer controls.

## Create Obsidian views

```sh
mem obsidian init --vault ~/memory/main-memory
mem obsidian doctor --vault ~/memory/main-memory
mem obsidian open --vault ~/memory/main-memory
```

Create a page-centered Canvas:

```sh
mem graph canvas wiki/projects/example.md --vault <vault> \
  --depth 2 --limit 50 --projection knowledge --open
```

See [Obsidian view pack](obsidian.md) for generated files and overwrite controls.

## Evaluate retrieval

Run a labeled evaluation suite:

```sh
mem evaluate retrieval --vault ~/memory/main-memory --suite retrieval-suite.json --json
```

The result includes document, passage, provenance, leakage, duplicate-passage, token-budget, and timing metrics. See [Generated indexes](indexes.md#retrieval-evaluation) for the suite schema.

## Propose a durable note

Use `mem propose-note` to create a schema-complete note proposal:

```sh
mem propose-note --vault ~/memory/main-memory \
  --title "Use phased rollout" \
  --type decision \
  --content "Adopt a phased rollout for the onboarding change." \
  --evidence "The planning review approved a phased rollout." \
  --owner "Platform team"
```

The command performs these operations:

1. It creates the required frontmatter.
2. It proposes a raw evidence page when `--evidence` supplies source text.
3. It creates `changes.diff` and proposal metadata.
4. It validates the proposal.

The command returns a patch identifier. It does not change durable pages.

Add a content-level relationship to the proposed page with `--relationship-json`:

```sh
mem propose-note --vault ~/memory/main-memory \
  --title "Cache policy" \
  --type decision \
  --content "Use bounded local caching." \
  --evidence "The planning review approved this dependency." \
  --relationship-json '{"predicate":"DEPENDS_ON","target":"wiki/projects/agent-memory.md","statement":"The cache policy depends on the Agent Memory project budget.","confidence":"high"}'
```

The supplied evidence becomes a proposed raw source. The relationship cites that source unless its JSON names another vault-local raw source.

Inspect and validate the proposal before application:

```sh
mem validate-patch <patch-id> --vault ~/memory/main-memory
mem apply-patch <patch-id> --vault ~/memory/main-memory
```

`mem apply-patch` accepts only a pending proposal. It checks target freshness, working-tree state, and proposal validation before file changes.

After validation, it marks the proposal as applied.

In a Git vault, it commits the patch files before it appends the apply-log entry. It then commits `log.md` separately.

Finally, it refreshes the catalog and each enabled graph or source-vector layer.

The applied source change marks the derived proposition generation stale. Run `mem vector derived rebuild` when that layer is enabled.

If an optional layer refresh fails, the durable commit remains. The command reports the refresh failure in its result.

## Propose an exact diff

Use `mem propose` when the proposal requires an exact multi-file diff:

```sh
mem propose --vault ~/memory/main-memory --summary "Restructure project memory" --diff-file changes.diff
mem validate-patch <patch-id> --vault ~/memory/main-memory
mem apply-patch <patch-id> --vault ~/memory/main-memory
```

`changes.diff` can contain a unified Git diff or a complete Codex `apply_patch` block.

Each patch directory contains these review files:

- `patch.md`: proposal summary.
- `changes.diff`: proposed file changes.
- `patch.yaml`: proposal metadata and lifecycle.
- `validation.json`: latest validation result.

Patch directories are below `inbox/proposed-patches/`.

Use these commands to inspect and resolve proposal lifecycle:

```sh
mem patch list --vault ~/memory/main-memory
mem patch resolve <patch-id> --vault ~/memory/main-memory \
  --lifecycle superseded \
  --reason "Replaced by a consolidated proposal." \
  --superseded-by <replacement-patch-id>
```

`mem patch resolve` changes proposal metadata. It does not apply `changes.diff`.

## Apply controls and failures

Patch application uses the current branch unless configuration or `--branch` requests a review branch.

Use `--branch` only in a dedicated Git worktree. A branch switch affects every process that uses the same worktree.

Patch application returns `stale_patch_targets` when a target changed after proposal creation. Regenerate the proposal from the current target files.

Unrelated tracked changes stop application with `dirty_working_tree`. Review those changes before you use this option:

```sh
mem apply-patch <patch-id> --vault <vault> --skip-dirty-check
```

This option skips only the unrelated tracked-file check. It does not skip target freshness, proposal validation, or Git conflict checks.

Memory Store commits only the files that belong to the applied patch. It leaves separately staged files staged.

See [Troubleshooting](troubleshooting.md) for each failure code and its recovery steps.

## File responsibilities

- Keep source evidence below `raw/`.
- Keep durable pages below `wiki/`.
- Do not include `log.md` in a proposal. Patch application updates it.
- Update `index.md` only for human navigation changes.
- Update `CHANGELOG.md` for vault structure, schema, policy, template, or tool changes.
- Do not include `.generated/` files in a proposal.

The scaffolded `.gitattributes` file normalizes designated text files in Git. Proposal creation and validation also normalize patch files to UTF-8 with LF line endings.
