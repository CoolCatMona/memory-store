# Usage

Start with [Quickstart](quickstart.md) for first-time setup. This page is a command reference for day-to-day use.

## Install The CLI

```sh
uv tool install ".[all-local]"
uv tool update-shell
mem --help
```

Run `uv tool install` commands from the `memory-store` checkout. They update the tool, not a vault.

## Run From A Checkout

```sh
uv sync --group dev
uv run mem --help
```

## Create Vaults

```sh
mem init --path ~/memory/main-memory --name "Main Memory"
mem init --profile research --scope reading-notes --path ~/memory/reading-notes --name "Reading Notes"
```

Use separate vaults when the boundary matters. The guided installer uses the flexible default layout. Manual `--profile` presets are mainly for scripted setup, and `--scope` can name any memory domain.

Each vault must be its own Git root, even if it is stored below another project repository. `mem init` creates the local repository by default, and `mem doctor --vault <vault>` detects a vault that only inherits a parent worktree.

Open a vault folder directly in Obsidian or any Markdown editor when you want to edit notes by hand.

### Existing Vaults And CLI Upgrades

An existing vault is used directly. Follow the complete [existing-vault upgrade
checklist](quickstart.md#upgrade-an-existing-vault) to reinstall the CLI,
refresh agent integrations, and rebuild enabled generated layers. Do not
scaffold the vault again. `mem init` refuses a non-empty destination so it
cannot replace customized `memory.yaml`, indexes, registries, or notes.

When reinstalling from a checkout that still has the same package version, force `uv` to rebuild the local package instead of reusing its cached wheel:

```sh
uv tool install ".[all-local]" --force --reinstall-package memory-store
```

Open a new agent session after upgrading so stdio MCP clients launch the new server code.

The observability features described below live in the tool. They add no required configuration or frontmatter, and generated indexes remain disposable, so existing vaults need no migration.

## Configure A Vault

Each vault has one configuration file at its top level: `memory.yaml`. Keep it with the vault because it defines the vault boundary and the behavior of generated layers.

The main sections are:

- `vault`: display name and scope identifier.
- `access`: denied and excluded paths.
- `memory`: evidence, review, confidence, and sensitivity defaults.
- `retrieval`: search limits, vector settings, graph backend, and default graph layer.
- `extraction`: optional relationship extraction provider, limits, and remote policy.
- `writes`: patch and secret-safety rules.
- `git`: repository and hook settings.

For example, this keeps routine searches compact and makes graph commands focus on durable notes rather than an optional code graph:

```yaml
retrieval:
  default_limit: 5
  max_limit: 20
  context_max_chars: 6000
  graph:
    backend: json
    default_layer: memory
```

Multi-agent coordination works without changing an existing vault. These optional settings control how long a process waits and whether apply may switch the shared worktree branch:

```yaml
writes:
  concurrency:
    lock_timeout_seconds: 300
    create_branch_on_apply: false
```

Keep `create_branch_on_apply` false when more than one agent can use the vault. Raise or lower the timeout only when local vector or graph rebuild times justify it.

Run `mem doctor --vault <vault>` after editing configuration. See [Generated indexes](indexes.md#bound-retrieval) for the retrieval limits and [Generated indexes](indexes.md#typed-relationships-and-content-facts) for the graph fact format.

## Integrate An Agent

Use the guided setup:

```sh
mem install
```

Or preview generated files for one agent:

```sh
mem setup agent codex --vault ~/memory/main-memory --mode mcp --scope user --dry-run --verbose
```

Write user/global integration files:

```sh
mem setup agent codex --vault ~/memory/main-memory --mode mcp --scope user --verbose
mem doctor --vault ~/memory/main-memory --agent codex --scope user
```

Use `claude`, `opencode`, `pi`, or `all` instead of `codex` for other supported agents.

Use `--scope project` when you want config files written into the vault itself.

Generated MCP configs use the `standard` safe tool profile. They also set `MEMORY_LOCAL_ONLY=1`, which prevents SentenceTransformers from downloading a model during MCP search.

## Validate

```sh
mem validate --vault ~/memory/main-memory
```

## Ingest A Source

```sh
mem ingest ./notes.md --vault ~/memory/main-memory --type manual_note --title "Notes" --candidate
mem ingest ./metrics.csv --vault ~/memory/main-memory --type csv --title "Metrics"
mem ingest ./transcript.json --vault ~/memory/main-memory --type transcript --title "Planning transcript"
```

CSV files are normalized into Markdown tables. JSON, SRT, VTT, and plain-text transcripts are normalized into readable transcript sections.

PDF ingestion is optional because it needs a PDF text extraction dependency:

```sh
uv tool install ".[ingest]" --force
mem ingest ./paper.pdf --vault ~/memory/main-memory --type pdf --title "Paper"
```

## Rebuild Indexes

```sh
mem index rebuild --vault ~/memory/main-memory
mem index check --vault ~/memory/main-memory
```

Graph and vector artifacts are documented in [Generated indexes](indexes.md). They are opt-in generated layers over the Markdown vault.

These commands are useful checks, but queries also test freshness. `mem search`, `mem vector search`, and graph queries rebuild their own missing or stale generated layer before returning results.

## Search

```sh
mem search "project decision" --vault ~/memory/main-memory --json
mem search "project decision" --vault ~/memory/main-memory --mode hybrid --json
mem search "project decision" --vault ~/memory/main-memory --mode semantic --json
mem search "project decision" --vault ~/memory/main-memory --mode hybrid --explain --json
mem search "deployment dependency" --vault ~/memory/main-memory --as-of 2026-07-01 --json
```

Search modes are `auto`, `hybrid`, `exact`, `full-text`, `fulltext`, `fts`, `semantic`, and `vector`. Results include document snippets and best-effort `source_snippets` from cited source files when those sources are available. `memory.yaml` bounds the result count and returned snippet budget; see [Generated indexes](indexes.md#bound-retrieval) before raising those limits.

Use durable wiki pages as top-level results for normal recall:

```sh
mem search "project decision" --vault <vault> --knowledge-only --json
```

This option removes raw sources and `log.md` from top-level results. Cited `source_snippets` remain available on wiki results.

The option does not delete or deindex evidence. Omit it when you need direct raw-source results.

Existing search behavior remains the default when the option is absent. MCP callers can set `knowledge_only: true`.

When vector retrieval is enabled, `auto` and `hybrid` combine lexical and semantic rankings with reciprocal rank fusion. Raw FTS and cosine scores are not added together.

Use `-v` to print live phases and elapsed time to stderr while keeping normal or `--json` output on stdout. Use `-vv` to include the collected timeline in the result. `--explain` adds catalog/vector freshness, rebuild reasons, candidate counts, the selected ranking strategy, and a content-free timeline:

```sh
mem search "project decision" --vault <vault> -v
mem search "project decision" --vault <vault> --explain --json
mem index rebuild --vault <vault> -vv --json
mem vector rebuild --vault <vault> -v
mem graph rebuild --vault <vault> -v
```

Progress events contain operation names, phases, counts, status, and timing. They do not contain search text, note contents, snippets, diffs, credentials, or entity names.

## Optional Vector Search

```sh
uv tool install ".[vector]" --force
mem vector model install BAAI/bge-small-en-v1.5
mem vector enable --vault ~/memory/main-memory
mem vector rebuild --vault ~/memory/main-memory
mem vector search "related project context" --vault ~/memory/main-memory --json
```

For a strictly cached local CLI run, set `MEMORY_LOCAL_ONLY=1` before rebuilding or searching. Generated MCP configs set it automatically.

## Optional Graph Queries

```sh
mem graph enable --vault ~/memory/main-memory
mem graph rebuild --vault ~/memory/main-memory
mem graph related wiki/projects/example.md --vault ~/memory/main-memory --layer memory --json
mem graph lint --vault ~/memory/main-memory
mem graph export --vault ~/memory/main-memory --format graphml
```

Limit an export to active durable knowledge relationships:

```sh
mem graph export --vault <vault> --format graphml \
  --layer memory --projection knowledge --active-only
```

The old export default remains unchanged. Omitted selection options include all layers, all roles, and inactive assertions.

See [Graph visualization](graph-visualization.md) for projection definitions and external graph tools.

The built-in `json` backend needs no extra dependency. To use Kuzu as the active local query backend:

```sh
uv tool install ".[graph-db]" --force
mem graph enable --vault ~/memory/main-memory --backend kuzu
mem graph rebuild --vault ~/memory/main-memory
mem graph check --vault ~/memory/main-memory
```

Both backends are disposable generated storage over the Markdown source of truth.

### Inspect And Update Relationship Facts

List existing assertions, including projected ids for older two-field entries:

```sh
mem graph relationships --vault ~/memory/main-memory --json
mem graph relationships --vault ~/memory/main-memory --missing-details --json
mem graph relationship <relationship-id> --vault ~/memory/main-memory --json
```

Enrich or change one assertion through the normal proposal workflow:

```sh
mem graph propose-relationship --vault ~/memory/main-memory \
  --source wiki/projects/example.md \
  --operation update \
  --match-id <relationship-id> \
  --statement "The project depends on the release service." \
  --evidence-path raw/imports/release-review.md \
  --confidence high
```

To preserve history when a fact changes, use `--operation supersede`, provide `--effective-date`, and describe the successor assertion. These commands only create validated patches. They do not edit the Markdown or generated graph until the patch is approved and applied.

Audit page-level relationship coverage without changing the vault:

```sh
mem graph relationship-audit --vault <vault> --json
mem graph relationship-audit --vault <vault> \
  --page wiki/projects/example.md --max-pages 1 --prompt
```

The prompt supports one-page, one-proposal reviews. It forbids automatic apply and does not require an edge.

An existing vault can need a schema-only proposal before review metadata is added:

```sh
mem graph relationship-audit --vault <vault> \
  --propose-schema-upgrade --json
```

Review and explicitly apply that proposal before page backfill. Existing pages remain valid without review metadata.

See [Relationship enrichment](relationship-enrichment.md) for the complete safe workflow.

### Optional Relationship Extraction

Extraction is disabled by default. For a local Ollama model:

```sh
ollama pull qwen3:4b
mem graph extraction configure --vault ~/memory/main-memory --provider ollama --model qwen3:4b
mem graph extract-relationships --vault ~/memory/main-memory \
  --source raw/imports/planning-review.md \
  --subject wiki/projects/example.md \
  --json
```

The result separates resolved candidates, unresolved entities, conflicts, and duplicates. Every candidate must contain a quote found verbatim in the supplied raw evidence. To create one patch from a clean result, add `--propose`. Nothing is applied automatically.

Hosted extraction is a separate opt-in. Put credentials in `.env`, set `extraction.allow_remote: true` and an appropriate `remote_max_sensitivity` in `memory.yaml`, then set `MEMORY_STORE_ALLOW_REMOTE_EXTRACTION=true`. The default remote ceiling is `public`.

## Optional Obsidian Views

```sh
mem obsidian init --vault ~/memory/main-memory
mem obsidian doctor --vault ~/memory/main-memory
mem obsidian open --vault ~/memory/main-memory
```

Create a focused typed-relationship Canvas around one page:

```sh
mem graph canvas wiki/projects/example.md --vault <vault> \
  --depth 2 --limit 50 --projection knowledge --open
```

The Canvas includes active relationships by default. Add `--include-inactive` only when historical relationships are necessary.

See [Obsidian views](obsidian.md).

## Evaluate Retrieval

Keep labeled queries in a JSON suite and run:

```sh
mem evaluate retrieval --vault ~/memory/main-memory --suite retrieval-suite.json --json
```

Use this before and after changing embeddings, ranking, graph facts, or retrieval limits. See [Generated indexes](indexes.md#retrieval-evaluation) for the suite format and metrics.

## Durable Write Workflow

Use `mem propose-note` for a normal durable write:

```sh
mem propose-note --vault ~/memory/main-memory --title "Use phased rollout" --type decision --content "Adopt a phased rollout for the onboarding change." --evidence "The planning review approved a phased rollout." --owner "Platform team"
mem apply-patch <patch-id> --vault ~/memory/main-memory
```

Add `-v` to watch preflight, validation, Git, audit, and retrieval-refresh phases. `--explain` or `-vv` includes the same timeline in the result.

The command generates required frontmatter, creates a proposed raw evidence page when `--evidence` is supplied, builds a unified diff, and validates the whole proposal immediately. It returns a patch id; `mem apply-patch` remains separate and must run only after explicit user approval. Apply validates again before changing durable files.

Several agents may create proposals at the same time. Approved applies are serialized, and apply registers new evidence in `registry/sources.yml` after the reviewed files pass validation. This avoids making every evidence proposal compete for the same registry diff.

Existing vaults need no migration. Older proposals with an append-only `registry/sources.yml` section are recognized during validation and use the same mechanical registration path.

Each new proposal records the state of its own target files. If another approved patch changes one of those targets first, apply returns `stale_patch_targets`; read the current page and regenerate the stale proposal. Independent target files do not conflict merely because the vault received another commit.

For a content-level graph fact, add a detailed relationship object. The evidence supplied here is attached to the new relationship unless it already names another vault-local raw source:

```sh
mem propose-note --vault ~/memory/main-memory --title "Cache policy" --type decision --content "Use bounded local caching." --evidence "The planning review approved this dependency." --relationship-json '{"predicate":"DEPENDS_ON","target":"wiki/projects/agent-memory.md","statement":"The cache policy depends on the Agent Memory project budget.","confidence":"high"}'
```

Use `mem propose` or MCP `memory_propose_patch` for advanced multi-file changes where the caller must control the exact diff:

```sh
mem propose --vault ~/memory/main-memory --summary "Restructure project memory" --diff-file changes.diff
mem validate-patch <patch-id> --vault ~/memory/main-memory
mem apply-patch <patch-id> --vault ~/memory/main-memory
```

Patch IDs point to directories under `inbox/proposed-patches/`. The human-readable summary is `patch.md`, and the applied content lives in `changes.diff`.

Each proposal has two independent states. Validation says whether its diff is safe to apply. Lifecycle says whether it is still actionable: `pending`, `applied`, `superseded`, or `rejected`. Successful `mem apply-patch` calls mark the proposal `applied` before committing it. Use the lifecycle commands when reconciling older proposal history:

```sh
mem patch list --vault ~/memory/main-memory
mem patch resolve <patch-id> --vault ~/memory/main-memory --lifecycle superseded --reason "Replaced by a later consolidated proposal." --superseded-by <replacement-patch-id>
```

`resolve` only changes proposal metadata. It is for reviewed historical reconciliation, not a substitute for applying a durable diff.

For the advanced path, `changes.diff` should be a real unified Git diff, not prose or a whole Markdown file. Memory Store also accepts valid Codex `apply_patch`-style blocks that start with `*** Begin Patch`; it normalizes them before validation and apply. A new durable page should use one of the files in `templates/` as its shape and include the required frontmatter fields: `id`, `type`, `scope`, `title`, `status`, `created`, `updated`, `last_verified`, `confidence`, `sensitivity`, and `sources`.

Source paths in frontmatter should point inside the vault, usually to a file under `raw/`. With `propose-note`, pass an existing path through `--source` or pass session evidence through `--evidence` so the tool proposes and cites a raw source automatically. Advanced exact-diff proposals must add and cite that source explicitly.

`mem apply-patch` refreshes the catalog and every enabled vector and graph layer after a successful apply. If an optional refresh fails, the durable patch stays applied and the result reports a warning. A later search retries a missing or stale generated layer; explicit `check` and `rebuild` commands remain useful for diagnosis.

Patch proposals should not edit `log.md`; `mem apply-patch` appends the audit entry automatically. Update `index.md` only when the change affects human navigation, such as adding a new important project, area, or hub page. Update `CHANGELOG.md` for vault structure, schema, policy, template, or tooling changes, not for ordinary memory writes.

Scaffolded vaults enforce LF for text, diff, and patch files through `.gitattributes`. Patch files are also normalized to UTF-8 with LF endings when they are proposed or validated. Generated Obsidian view-pack changes and `.generated/` output do not block apply. If a patch is valid but other durable tracked vault files are dirty, the default apply path stops so rollback remains clear. After reviewing the situation, you can apply only the validated patch with:

```sh
mem apply-patch patch_... --vault ~/memory/main-memory --skip-dirty-check
```

Git can still reject the patch if the target files conflict.

Apply stays on the current branch by default so one agent cannot switch the worktree underneath another. Use `--branch` only when the caller owns a dedicated Git worktree.

When Memory Store makes a Git commit, it commits only the patch files it owns. Separately staged user changes remain staged.

## When Agents Should Search Memory

Agents should do an early memory check when the request may depend on stored context. That includes:

- user preferences, standing instructions, writing style, or workflow choices;
- existing projects, repositories, architecture, design, or implementation history;
- recurring bugs, known issues, or systems with prior troubleshooting notes;
- planning, prioritization, roadmap, or decision work;
- people, organizations, accounts, vendors, or named systems;
- wording like "again", "as before", "same as last time", or other references to previous work.

They can skip the early search for one-off mechanical tasks where memory cannot reasonably change the answer, such as formatting pasted text, explaining a general concept, or running an exact command the user supplied.

## When Agents Should Propose Memory

Agents should check for memory capture before finishing a task. They should propose memory when:

- the user says to remember, save, store, capture, or update memory;
- the user states a stable preference, workflow, constraint, or standing rule;
- a durable decision, project fact, architecture note, owner, deadline, or rationale changes;
- the user corrects existing memory or marks something stale, wrong, or superseded;
- source material should be preserved so future answers can cite it;
- a recurring issue, open question, or follow-up should survive the current session.

They should not propose memory for one-off commands, transient debugging output, speculation without evidence, secrets, credentials, or information that belongs in another vault.

Memory Store cannot make an LLM perfectly remember to write. It enforces the safe side of the workflow: agents can propose patches, generated MCP configs log `mcp.write` events, validators reject unsafe durable changes, and `mem apply-patch` remains an explicit review step.
