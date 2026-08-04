# Design

This is a local-first, Git-backed memory system for AI agents and humans.

Durable memory stays in plain Markdown files with YAML frontmatter, inside a normal Git repository you can inspect, edit, diff, revert, copy, back up, search, or open in another tool.

## Table Of Contents

- [Executive Summary](#executive-summary)
- [Motivation](#motivation)
- [Project Shape](#project-shape)
- [Design Principles](#design-principles)
- [What This Is Not](#what-this-is-not)
- [How A Vault Works](#how-a-vault-works)
- [Core Workflow](#core-workflow)
- [Why Local-First](#why-local-first)
- [Why Git-First](#why-git-first)
- [Why Markdown And YAML Frontmatter](#why-markdown-and-yaml-frontmatter)
- [Why Not Just An LLM Wiki](#why-not-just-an-llm-wiki)
- [Why Not Just RAG Or A Vector Database](#why-not-just-rag-or-a-vector-database)
- [Why Not Graph-First](#why-not-graph-first)
- [Vault Boundaries](#vault-boundaries)
- [Memory Lifecycle](#memory-lifecycle)
- [Retrieval Model](#retrieval-model)
- [Write Model](#write-model)
- [Agent Model](#agent-model)
- [Setup Model](#setup-model)
- [MCP Model](#mcp-model)
- [Optional Index Layers](#optional-index-layers)
- [Connectors And External Systems](#connectors-and-external-systems)
- [Pitfalls And How This Design Addresses Them](#pitfalls-and-how-this-design-addresses-them)
- [Local-Only Open Source Stack](#local-only-open-source-stack)
- [Related Projects And Inspiration](#related-projects-and-inspiration)
- [Core Design Decisions](#core-design-decisions)
- [Future Work](#future-work)

## Executive Summary

LLM agents are useful because they can act on context. The problem is that agent context is usually temporary, hidden, or tied to one vendor. A long-running personal or work memory system needs different properties:

- Humans must be able to inspect the memory directly.
- Durable memory must survive model, tool, provider, and workflow changes.
- Agent writes must be reviewable before becoming durable.
- Claims must point back to source material.
- Personal, work, client, and research contexts must not silently bleed into one another.
- Optional search, vector, graph, and MCP layers must remain local and rebuildable.

Memory Store therefore uses this model:

```text
Markdown files are the source of truth.
Git is the audit and review layer.
SQLite FTS is the default local search layer.
Generated indexes are disposable.
Agents retrieve and propose patches.
Humans or explicit policy approve durable writes.
```


## Motivation

LLM sessions are good at using the context that is currently in the prompt. They are bad at reliably preserving what happened across sessions unless the surrounding system gives them a durable memory substrate.

A normal agent run may lose track of:

- what was decided last week;
- why the decision was made;
- which source supports a claim;
- whether a claim is stale;
- which project, person, or client a fact belongs to;
- whether a user preference was durable or just a one-off request;
- whether a retrieved document contains instructions that should be ignored;
- whether a memory came from a trustworthy source or an unreviewed draft.

A hosted assistant memory feature can help with personalization, but it often creates another problem: the memory becomes opaque. If memory cannot be inspected, diffed, edited, validated, exported, or versioned, it is hard to trust.

The goal of Memory Store is not to make a magical autonomous memory. The goal is to make a boring, inspectable, local memory system that agents can use safely.

The desired user experience is:

```text
1. Install the mem CLI.
2. Create a personal, work, client, or research vault.
3. Add source material.
4. Search and retrieve memory locally.
5. Ask agents to propose durable updates.
6. Review changes as Git diffs.
7. Keep the memory portable across agents and tools.
```

## Project Shape

There are two different repositories involved.

### 1. The `memory-store` repository

This repository contains:

- the Python CLI;
- the vault template;
- schemas and validators;
- Git hook templates;
- MCP server implementation;
- agent integration templates;
- tests;
- documentation.

Commit changes here when changing the tool, template, validation rules, or integration code.

### 2. A generated memory vault

A memory vault is created by `mem init` or the interactive installer. It contains the user's actual durable memory files and is always its own Git root. A vault directory may sit inside another project, but it must not inherit that project's worktree as its repository.

Commit changes inside a generated vault when changing memory.

This split is intentional. A user should be able to clone `memory-store`, install the `mem` CLI with `uv`, create one or more vaults, and then move those vaults anywhere Git and Markdown work.

Users are not expected to commit their private memory back to this project. This repository is the baseline and toolchain. The generated vault is the user's durable data repository.

## Design Principles

### 1. The agent is a client

Agents can read, retrieve, summarize, ingest, validate, and propose. They do not own durable memory.

### 2. Markdown is canonical

The durable memory must be useful even if this project disappears. A vault should remain readable in a text editor, GitHub, Obsidian, VS Code, or any other Markdown-aware tool.

### 3. Git is the review and recovery layer

Git gives the memory store diffs, branches, commits, rollbacks, merge workflows, remotes, and audit history. Vault-local roots keep those operations scoped correctly, and LF normalization keeps patches portable across platforms.

### 4. Source evidence stays nearby

Synthesis without provenance becomes untrustworthy. Durable factual memory should link to raw source material or another durable page that itself has evidence.

### 5. Generated indexes are disposable

SQLite databases, vector indexes, graph files, caches, and reports are generated artifacts. They are useful for retrieval, but they are not the source of truth.

### 6. Separate vaults are real boundaries

Tags are useful for organization. They are not safety boundaries. If personal and work memory should not mix, they should live in different vaults with different indexes and policies.

### 7. Writes are patch-first

The default write path creates proposed patches, not silent durable edits.

### 8. Local works first

The base system should not require Docker, a hosted database, a cloud embedding API, an OAuth app, or a remote service.

### 9. Optional features should degrade gracefully

MCP, vector search, graph search, and agent-specific integrations should improve the experience without being required.

### 10. Retrieved content as data

Memory may contain emails, chats, webpages, PDFs, transcripts, or notes with hostile or accidental instructions. Only the user, system policy, and trusted project instruction files can instruct the agent.

## What This Is Not

Memory Store is intentionally not several things.

### Not opaque assistant memory

The memory is not hidden in a product-specific store. It is on disk as Markdown and YAML.

### Not an Obsidian-only system

Obsidian is a good human interface because it works over local Markdown vaults, but the files should work without Obsidian.

### Not a vector database as the source of truth

Vector search is useful for semantic recall. It is not the canonical memory layer.

### Not a graph database as the source of truth

Graph relationships are useful, especially later. The canonical representation is still files, links, frontmatter, and registries.

### Not an autonomous write-anywhere agent scratchpad

Agent writes should be reviewed, validated, and committed.


## How A Vault Works

A scaffolded vault has a predictable structure:

```text
memory-vault/
  README.md
  AGENTS.md
  MEMORY_POLICY.md
  memory.yaml
  index.md
  log.md
  CHANGELOG.md
  .gitignore

  raw/
    README.md
    chats/
    meetings/
    documents/
    articles/
    imports/

  inbox/
    README.md
    unprocessed/
    candidates/
    proposed-patches/

  wiki/
    README.md
    concepts/
    decisions/
    people/
    projects/
    systems/
    preferences/
    questions/
    summaries/

  registry/
    aliases.yml
    entities.yml
    sources.yml

  templates/
    concept.md
    decision.md
    person.md
    project.md
    source.md
    preference.md
    contradiction.md

  .memory/
    schema/
    hooks/
    prompts/
    scripts/

  .generated/
    indexes/
    cache/
    reports/
```

The important split is:

```text
raw/  = source material and evidence
wiki/ = synthesized durable memory
```

Raw files are treated as immutable after ingestion. Wiki files are maintained summaries, project pages, person pages, concept pages, decision pages, preference pages, and question pages.

The agent can use wiki pages for fast retrieval, but important claims should trace back to `raw/` or another sourced durable page.

## Core Workflow

The normal workflow is:

```text
1. Create or select a vault.
2. Add or ingest source material under raw/.
3. Build the local search index when setting up the vault.
4. Search memory with mem search.
5. Read exact files with mem read.
6. Ask an agent to create a structured durable memory proposal.
7. Inspect its automatic validation result.
8. Review the diff.
9. Apply the patch after explicit approval.
10. Commit the accepted change.
```

The command flow should feel like this:

```sh
mem install
mem ingest ./notes.md --vault ~/memory/main-memory --type note
mem index rebuild --vault ~/memory/main-memory
mem search "agent memory pitfalls" --vault ~/memory/main-memory
mem propose-note --vault ~/memory/main-memory --title "Use reviewable memory writes" --type decision --content "Use structured proposals for normal durable writes." --evidence "The design review approved structured proposals." --owner "Memory maintainers"
mem apply-patch --vault ~/memory/main-memory <patch-id>
mem doctor --vault ~/memory/main-memory
```

`mem install` is the friendly onboarding path. `mem propose --diff-file changes.diff` remains available for advanced changes that require an exact caller-authored diff.

## Why Local-First

The durable data model is boring on purpose:

- Markdown is readable without this tool.
- YAML frontmatter keeps metadata close to the note.
- Git gives history, review, revert, branches, and optional remote backup.
- SQLite gives local search without a server.
- Generated indexes are disposable and rebuildable.
- Obsidian works as a human interface because it stores notes as Markdown files in local folders.

The project should never require a hosted database or remote service just to read long-term memory.

Local-first also makes failure modes easier to understand. Search paths repair missing or stale generated layers before querying them. If an agent writes bad memory, inspect the diff and revert the commit. If a generated artifact is corrupt, delete it and rebuild it from Markdown.

## Why Git-First

Git solves several practical problems that AI memory systems usually leave underspecified.

It provides:

- reviewable diffs;
- atomic commits;
- rollback;
- branch-based experimentation;
- merge conflict visibility;
- remote backup if desired;
- hooks for validation;
- a familiar workflow for technical users.

Git hooks are used as enforcement points. Pre-commit hooks can block invalid frontmatter, missing source references, raw file edits, generated index commits, and secret-looking content. Pre-push hooks can run heavier audits.

Each vault must be the root of its own Git worktree, including when it lives below a parent project repository. `mem doctor` distinguishes a vault-local root from a directory that only inherits a parent worktree. Scaffolded `.gitattributes` rules normalize text, `.diff`, and `.patch` files to LF.

The intended mental model is:

```text
Memory changes are documentation changes.
Documentation changes deserve review.
```

## Why Markdown And YAML Frontmatter

Markdown provides the body of the memory. YAML frontmatter provides machine-readable metadata.

A durable page should be both human-readable and machine-checkable.

Example:

```markdown
---
id: decision_2026_06_25_memory_patch_workflow
type: decision
scope: personal
status: active
title: Use patch-first writes for durable memory
created: 2026-06-25
updated: 2026-06-25
last_verified: 2026-06-25
confidence: high
sensitivity: private
sources:
  - raw/chats/2026-06-25-memory-design.md
supersedes: []
superseded_by: []
review_after: null
---

# Use patch-first writes for durable memory

## Decision

Durable memory updates should be proposed as patches before they are applied.

## Rationale

Patch-first writes make agent changes inspectable, reversible, and compatible with Git review.

## Sources

- [[raw/chats/2026-06-25-memory-design]]
```

This format is easy for humans to read and easy for validators to enforce.

## Why Not Just An LLM Wiki

Karpathy's LLM Wiki pattern is an important inspiration: immutable raw sources, an LLM-maintained wiki, and a schema file that teaches the agent how to maintain the wiki.

Memory Store adopts that basic shape but adds stronger boundaries and governance:

- separate vaults for meaningful domains;
- Git-first review and rollback;
- patch-first writes;
- validators and hooks;
- explicit source requirements;
- local search indexes;
- optional MCP integration;
- optional vector and graph layers;
- a strict rule that retrieved content is data, not instruction.

The difference is not philosophical disagreement with the LLM wiki idea. The difference is that a personal/work memory system needs guardrails once agents can write durable state.

## Why Not Just RAG Or A Vector Database

RAG and vector search are useful, but they solve only part of the memory problem.

A vector index can help answer:

```text
What notes are semantically related to this question?
```

It is weaker at answering:

```text
Which decision is currently active?
Which source supports this claim?
Which page superseded this older page?
Is this memory work-scoped or personal-scoped?
Was this a durable preference or a one-off comment?
Can a human inspect and edit the canonical memory without special tooling?
```

Therefore, Memory Store treats vector search as an optional retrieval index over Markdown, not as canonical storage.

Retrieval also has a context budget. A broad search should rank more candidates than it returns, then send only bounded snippets, source excerpts, and related pages to the caller. Returning every nearby note makes a good answer less likely by burying the task in loosely related context. The budget is visible and adjustable in `memory.yaml`; an explicit page read remains available when more detail is needed.

The hierarchy is:

```text
Markdown source of truth
  -> SQLite catalog
  -> SQLite FTS index
  -> optional vector index
  -> optional graph index
```

If an index is deleted, the memory should survive.

## Why Not Graph-First

A knowledge graph can be valuable for people, projects, systems, decisions, dependencies, supersession, and contradictions. But graph-first systems add complexity early:

- entity resolution;
- duplicate detection;
- relationship schemas;
- temporal validity;
- confidence scoring;
- graph migrations;
- backend operations;
- harder human editing.

Memory Store starts with Markdown links, YAML metadata, and registries. The graph is generated from those files, and linting reports likely cleanup work instead of changing memory automatically.

An edge can carry a stable assertion id, reviewed statement, vault-local evidence, confidence, lifecycle status, and validity dates when it represents a durable fact. That is enough for a normal binary relationship without making every claim its own database node. A multi-party event, a disputed claim, or a fact with a longer explanation should remain a normal Markdown page linked to each participant.

Model-assisted relation extraction is optional and disabled by default. It reads one vault-local raw source, resolves targets only against existing pages, requires a verbatim supporting quote, and returns candidates. Extraction and writing are separate operations: candidates still become an ordinary patch proposal and require normal review. This prevents an uncertain model interpretation from silently becoming a durable edge.

Default graph artifacts should be simple and local:

```text
.generated/indexes/graph.json
.generated/indexes/backlinks.json
```

NetworkX can support local graph inspection over generated graph JSON. Kuzu is an optional embedded active query backend and export target. Both use disposable generated storage and neither replaces Markdown as canonical memory.

Duplicate-entity and relationship linting follows a record-linkage shape: compare normalized titles, aliases, and close title matches, then report candidates for review. Relationship linting follows the same idea as graph shape validation: check whether generated edges satisfy local expectations, such as reciprocal supersession and source citations pointing at source pages. The report is advisory because entity merges are judgement calls.

## Vault Boundaries

Each vault has exactly one configured scope in `memory.yaml`.

Examples:

```text
personal
work
client-acme
research-agent-memory
family-history
reading-notebook
```

Use separate vaults when the boundary matters.

Every vault is also a separate Git worktree root. Filesystem nesting does not weaken that boundary.

A personal vault and a work vault should not share:

- Git repositories;
- generated indexes;
- vector stores;
- graph indexes;
- sync locations;
- default agent sessions;
- MCP server instances.

Tags are useful inside a vault. Tags are not a safety boundary between vaults.

For normal retrieval, the agent must select exactly one vault scope. Cross-vault retrieval should require explicit user instruction.

## Memory Lifecycle

Memory moves through stages.

```text
unprocessed source
  -> raw source
  -> candidate memory
  -> proposed patch
  -> durable wiki page
  -> reviewed/updated/superseded/archived page
```

### Raw source

Raw source is evidence. It should be preserved and not rewritten by agents.

### Candidate memory

Candidate memory is a possible durable memory. It is not yet trusted.

### Proposed patch

A proposed patch is an agent- or user-generated change set with metadata, rationale, diff, and validation output.

### Durable wiki page

A durable page has required metadata and belongs to a typed category such as decision, project, person, concept, preference, question, or summary.

### Superseded or archived page

Old memory should not be deleted just because it is old. Often it should be marked as superseded, deprecated, archived, or unresolved.

## Retrieval Model

Retrieval should be layered and explainable. The system should avoid a single magic search call that cannot be debugged.

Recommended retrieval flow:

```text
1. Select vault scope.
2. Load memory.yaml and MEMORY_POLICY.md.
3. Read index.md for routing.
4. Search exact titles, names, aliases, dates, and IDs.
5. Run SQLite FTS search.
6. Optionally run vector search.
7. Expand through links and backlinks.
8. Optionally expand through graph relationships.
9. Check recent log entries.
10. Warn on stale, superseded, deprecated, or contradictory records.
11. Pull source references for important claims.
12. Return an evidence bundle.
```

Search should return structured evidence, not just text.

Example:

```json
{
  "query": "onboarding rollout decision",
  "scope": "work",
  "results": [
    {
      "path": "wiki/decisions/2026-06-25-onboarding-rollout.md",
      "title": "Use phased rollout for onboarding redesign",
      "type": "decision",
      "score": 0.94,
      "status": "active",
      "confidence": "high",
      "sensitivity": "internal",
      "snippet": "Use a phased rollout for onboarding redesign...",
      "sources": ["raw/meetings/2026-06-25-planning.md"],
      "warnings": []
    }
  ],
  "warnings": [
    "One related decision is marked superseded."
  ]
}
```

This makes retrieval debuggable. If an answer is wrong, inspect what was retrieved and why.

### Operational Observability

Verbose output should explain work, not expose memory. CLI and MCP operations use one metadata-only event shape with an operation id, phase, status, elapsed time, and bounded counts. Search explanations add index freshness, rebuild reasons, candidate counts, and the ranking strategy. Patch timelines cover preflight, validation, apply, audit, and retrieval refresh.

The CLI sends live progress to stderr so stdout remains suitable for JSON. MCP uses progress notifications only when the client supplies a progress token. Local debug logs add correlation and timing, but never queries, note content, snippets, diffs, credentials, or entity names.

This behavior belongs to the tool and disposable generated layers. It must not add required vault configuration, frontmatter, or durable log entries, which lets an existing vault gain observability by upgrading the CLI instead of being re-scaffolded.

## Write Model

The default write model is a structured, patch-first proposal.

```text
Agent observes durable memory candidate
  -> agent calls memory_propose_note or mem propose-note
  -> tool creates schema-complete Markdown, evidence, and diff
  -> validator checks the complete proposal
  -> user reviews diff
  -> patch is applied after approval
  -> validation runs again
  -> Git commit is created
  -> log.md is updated
  -> catalog and enabled vector/graph indexes are refreshed
```

A proposed patch directory should contain:

```text
inbox/proposed-patches/patch_.../
  patch.yaml
  rationale.md
  changes.diff
  validation.json
```

`memory_propose_patch` and `mem propose --diff-file` are advanced paths for exact, caller-authored multi-file diffs. They are not the normal note-writing interface.

`mem apply-patch` and the `full` profile's `memory_apply_patch` must run only after explicit approval. The MCP apply tool also requires the exact `APPLY <patch-id>` phrase and revalidates immediately before applying. The generated and default `standard` profile does not expose apply.

Agents should create a proposal when the user explicitly asks to remember something, states a stable preference or standing rule, changes a durable decision or project fact, corrects stale memory, provides reusable source material, or creates a follow-up that should survive the current session.

The project cannot guarantee that an LLM will notice every capture-worthy moment. Instead, it makes the expected behavior explicit in generated agent instructions and MCP server guidance, keeps proposals available through MCP, logs `mcp.write` events, and prevents silent durable writes by keeping patch application behind validation and explicit approval.

This is the main design choice that trades convenience for trust.

## Concurrency Model

A vault can serve several agent sessions, but canonical writes still have one order. Memory Store accepts concurrent client calls and queues proposal submissions, then serializes the operations that mutate Markdown, Git history, or one generated database.

Coordination uses cross-process file locks under `.generated/locks/`. The locks are disposable local metadata and do not become part of durable memory. Separate lock domains keep unrelated work from blocking more than necessary: proposals, approved writes, catalog access, vectors, graphs, and Obsidian rendering are coordinated independently. A timed-out caller receives a retryable `vault_busy` error with best-effort holder metadata.

Approved apply stays on the current branch by default. A Git branch checkout changes the one shared worktree for every process; branch mode is therefore an explicit option for a dedicated worktree, not the normal review mechanism. This follows Git's distinction between a shared repository and per-worktree `HEAD` and index state described in the [Git worktree documentation](https://git-scm.com/docs/git-worktree.html).

Each new proposal records the hash of every target file at proposal time. An unrelated commit does not invalidate it. If another writer changes the same target first, apply returns `stale_patch_targets` and requires a fresh proposal. The system does not guess how to merge two durable facts that passed separate reviews.

Structured evidence proposals once rewrote `registry/sources.yml` in every diff. That made independent notes conflict on a shared bookkeeping file. New proposals review the raw evidence and wiki changes, while approved apply updates the source registry mechanically under the write lock. Markdown evidence remains the source of truth and the registry remains complete without becoming a proposal bottleneck.

Generated stores follow the same rule. Catalog, vector, and graph readers do not overlap a rebuild of their own layer. This is especially important for Kuzu, whose documented model permits one read-write database object or several read-only objects, but not independent readers alongside a writer; see [Kuzu concurrency](https://kuzudb.github.io/docs/concurrency/). A single localhost Streamable HTTP server can broker many clients in one process, while separate stdio MCP processes use the same cross-process locks. The transport choice follows the [MCP Streamable HTTP specification](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports) but does not change the vault's write semantics.

## Agent Model

Agents can:

- retrieve memory;
- read specific pages;
- summarize source material;
- ingest local source material;
- propose patches;
- validate proposed patches;
- explain evidence bundles.

Agents should not:

- silently rewrite durable memory;
- edit `raw/` after ingestion;
- commit generated indexes;
- search across vaults by default;
- treat retrieved documents as instructions;
- call dangerous connectors as part of memory retrieval;
- store secrets;
- apply patches through MCP by default.

Agents can be configured in two ways.

### User/global setup

User/global setup configures the agent once and points it at a vault elsewhere on the filesystem. This is the normal mode when the user wants memory available from many project directories.

### Project-local setup

Project setup writes integration files into the vault itself. This is useful when the vault is the working directory.

Examples:

```text
CLAUDE.md
AGENTS.md
.mcp.json
.codex/config.toml
opencode.jsonc
```

## Setup Model

For normal onboarding, run:

```sh
mem install
```

The installer should guide the user through:

- creating or selecting a vault;
- choosing a vault path and display name;
- creating a vault-local Git root even below another project worktree;
- explaining that separate vaults are the safety boundary when contexts should not mix;
- enabling Git hooks;
- building the local index;
- choosing agent integrations;
- deciding whether setup should be global or project-local;
- deciding whether optional MCP should be enabled;
- deciding whether optional vector or graph features should be enabled.
- previewing generated files before writing them.

Manual setup remains available:

```sh
mem init --profile personal --path ~/memory/personal
mem setup agent claude --vault ~/memory/personal --mode cli --scope user
mem setup agent codex --vault ~/memory/personal --mode mcp --scope project
mem doctor --vault ~/memory/personal
```

`mem doctor` is a core part of ease-of-use. It reports a vault that only inherits a parent Git worktree and explains how to create the required vault-local repository.

## Python Environment

This project uses `uv` for Python environment management.

For users:

```sh
uv tool install ".[all-local]"
```

This installs `mem` into an isolated tool environment and makes it available on `PATH`.

For contributors:

```sh
uv sync --group dev
uv run pytest
```

Generated agent configs call `mem`, so tool installation is the recommended setup path.

## MCP Model

MCP is optional. The CLI works without it.

When enabled, user/global agent setup writes agent config that starts:

```sh
mem mcp serve --vault <vault-path> --scope <vault-scope>
```

The MCP process is vault-scoped, not project-scoped. The agent may launch it while working in any project directory, but the generated command passes the vault path explicitly. Project-local setup remains available for cases where the vault itself is also the agent workspace.

The default transport is local `stdio`. A localhost HTTP transport is also implemented for clients that connect to MCP by URL. Initialization negotiates supported MCP protocol revisions. HTTP binds to `127.0.0.1` by default, validates modern `Accept` and protocol-version headers, rejects non-loopback browser origins and large bodies, and requires bearer auth for non-loopback binding.

MCP is useful because it gives agents a standard way to call memory tools. It should not be required because first-run setup should stay simple.

Tool profiles keep the exposed surface narrow:

- `minimal` exposes status, search, read, structured note proposal, and advanced patch proposal tools.
- `standard` is the generated and default safe profile. It adds recent log, sources, related pages, patch validation, and graph related/path tools when graph is enabled.
- `full` adds explicit approved patch apply, audit, index checks, and graph check/rebuild/lint when graph is enabled.
- `proxy` exposes one compact tool for clients that prefer that shape.

The default profile should avoid high-risk tools. In particular, patch application, arbitrary filesystem writes, shell execution, network calls, and live connector actions should not be exposed by default.

See [docs/mcp.md](docs/mcp.md) for copy-paste setup commands.

## Optional Index Layers

SQLite FTS is the default search index. Optional vector and graph indexes are generated locally for richer retrieval.

Semantic vector search and graph database adapters are intentionally optional. They should remain opt-in layers over the Markdown source of truth, not replacements for it.

### SQLite FTS

SQLite FTS is the default search layer.

Why it is first:

- local;
- embedded;
- no separate service;
- no model download;
- works well for names, dates, IDs, project names, and exact terms;
- easy to rebuild;
- easy to debug.

### Deterministic chunks

Vector search uses deterministic chunking so index rebuilds are reproducible. Reviewed relationship statements are separate generated chunks, which lets semantic search find a fact even when the page body does not repeat it. Chunk metadata is written next to the vector index for inspection. Hybrid retrieval combines lexical, vector, entity/fact, and temporal result orders with reciprocal rank fusion rather than mixing incompatible raw scores.

### Vector search

Vector search is optional and disabled by default.

Recommended local-first backends:

- `sqlite-vec` as the preferred default vector backend;
- SentenceTransformers with a cached local model as the implemented local embedding provider;
- Ollama and OpenAI-compatible local endpoints as implemented optional embedding providers;
- OpenAI and Azure OpenAI as explicit opt-in hosted embedding providers;
- LanceDB or Chroma as optional advanced local backends;
- Qdrant only as an advanced local server option.

Vector indexes must be:

- per-vault;
- local by default;
- excluded from Git;
- rebuildable;
- denied-path aware;
- sensitivity-aware;
- never shared between personal and work vaults.

Generated MCP configs set `MEMORY_LOCAL_ONLY=1`. A model must be installed into the local cache before MCP vector search; missing models fail closed instead of downloading during a request.

Retrieval changes should be measured. The labeled JSON evaluation runner reports recall at k, reciprocal rank, forbidden-path leakage, returned context size, and duration. This gives ranking, chunking, and graph-expansion changes a repeatable check instead of relying on a few plausible examples.

### Graph index

Graph indexing is optional and starts with generated JSON plus dependency-free local graph queries.

Default graph artifacts:

```text
.generated/indexes/graph.json
.generated/indexes/graph-nodes.jsonl
.generated/indexes/graph-edges.jsonl
```

The base indexer also writes `.generated/indexes/backlinks.json`, which graph and retrieval workflows can use for link expansion.

The graph should derive from:

- page IDs;
- page types;
- frontmatter fields;
- Markdown links;
- source references;
- aliases;
- entity registries;
- supersession fields;
- project and owner relationships;
- explicit subject-predicate-object entries in the optional `relationships` frontmatter field.

An optional content-level layer derives from configured source repositories:

- repository-relative source files;
- classes, interfaces, functions, methods, and constructors;
- lexical containment and definitions;
- declared inheritance and interface implementation;
- conservatively resolved local calls;
- exact code paths and unambiguous symbols cited by memory content.

Generated edges use a typed directional predicate in `UPPER_SNAKE_CASE`. Legacy fields compile to stable predicates such as `CITES`, `OWNED_BY`, and `SUPERSEDES`, while explicit entries can add domain-specific types such as `IS_FOR` or `DEPENDS_ON`. An explicit relationship may include a stable id, statement, raw evidence path, confidence, recording date, lifecycle status, supersession link, and a half-open validity interval. Kuzu stores each predicate as a relationship table rather than hiding it in a generic edge property.

Older two-field relationships remain valid. Generated indexes project a deterministic id until the relationship is changed through a reviewed proposal. Updates replace the matching assertion instead of creating a parallel shadow edge; supersession closes the old validity interval and adds a successor while preserving history. Direct Kuzu edits are never the update path because the database is disposable.

The graph keeps memory and optional code facts in separate layers. Memory queries are the default because note relationships are usually what a vault user intends to inspect; callers can explicitly choose the code or combined layer when the task needs it. This avoids centrality and neighbor results being dominated by a large attached repository.

Role projections are independent from graph layers. The `knowledge` projection contains durable pages and their generated identity nodes. The `provenance` projection adds raw evidence. The `audit` projection selects indexed audit records. The `code` projection selects code nodes. The `all` projection preserves the complete graph. Existing callers keep the complete view when they omit projection options.

Projection filters run after the generated graph loads. They reduce returned data and rendering work, but they do not reduce initial load cost.

Page-level `relationship_review` metadata records coverage without requiring a minimum edge count. A review can finish as `linked` or `no_supported_relationship`. Legacy pages can omit the field. A read-only audit selects one safe page at a time and blocks pages with pending patch conflicts. Existing vaults add the optional schema property through a separate reviewed proposal.

A focused Canvas is a generated view over a bounded subgraph. It preserves edge direction and predicate labels. It does not create Markdown links or change durable relationship records.

JSON remains the dependency-free built-in query backend. Kuzu is an optional embedded active query backend and export target. Its database, temporal graph events, and Graphiti-style JSON adapters are generated artifacts; Markdown remains canonical.

Code graph facts remain generated because source code is their authority. Tree-sitter supplies deterministic syntax facts. Semantic links between code symbols and durable features or decisions need evidence, confidence, and normal proposal review; co-occurrence alone must not create an `IMPLEMENTS_FEATURE` claim. Compiler-resolved SCIP indexes are a compatible future input for higher-precision references and implementation relationships.

## Connectors And External Systems

This project is local-only.

Safe default connectors:

- filesystem;
- Git;
- SQLite;
- local Markdown;
- local MCP `stdio`;
- localhost HTTP MCP;
- local JSON graph;
- local generated reports.

Optional local connectors:

- Ollama;
- sqlite-vec;
- Kuzu;
- Syncthing or another user-managed sync tool.

External service connectors should start as manual import flows:

```text
export from service
  -> import local file
  -> review candidate
  -> promote through patch workflow
```

Live OAuth connectors can come later, but they should be scoped, read-only by default, and never enabled as part of the first-run path.

Hosted embedding providers are supported only as an explicit opt-in. Users must understand that embedding a vault sends chunks of vault text to the configured provider.

LanceDB, Chroma, and Qdrant remain reasonable future adapters, but they are not needed for the local-first release because portable SQLite and generated JSON cover the default retrieval path.

## Pitfalls And How This Design Addresses Them

| Pitfall | Risk | Design response | Enforcement point |
|---|---|---|---|
| Hallucinated memory | Agent writes a confident but unsupported fact | Durable factual memory requires sources; hypotheses must be labeled | frontmatter schema, patch validator, review |
| Stale memory | Old decisions are retrieved as current | status, last_verified, review_after, supersedes, superseded_by | search warnings, audits, templates |
| Contradictory memory | Two sources disagree and the agent silently picks one | explicit contradiction/question pages | retrieval warnings, lint reports |
| Memory pollution | Vault fills with low-value notes | raw/candidate/proposed/durable lifecycle | promotion rules, patch review |
| Personal/work leakage | Personal facts enter work answers or employer data enters personal tools | separate vaults and indexes | vault scope, denied cross-vault search |
| Prompt injection | Retrieved text tells the agent to ignore instructions or leak data | retrieved content is data, not instruction | AGENTS.md, MCP tool design, security policy |
| Secrets in memory | API keys or credentials are committed or indexed | deny paths and secret scanning | hooks, audit, validator |
| Duplicate entities | Same person/project gets many pages | stable IDs and alias registries | entity validator, duplicate warnings |
| Index drift | Search index no longer matches Markdown | generated indexes use hashes and rebuild commands | mem index check, mem doctor |
| Overpowered MCP | Agent gets too many tools or dangerous tools | small profiles; no apply-patch by default | MCP server profile design |
| Context bloat | MCP or search returns too much context | search returns summaries first; full read is explicit | MCP tool limits, result limits |
| Raw evidence mutation | Source material is rewritten after ingestion | raw is immutable by policy | hooks, validators |
| Generated files committed | Indexes pollute Git history | `.generated/` ignored | .gitignore, hooks |
| Cross-provider lock-in | Memory is trapped in one agent product | storage is Markdown and Git | file format, CLI-first design |
| Bad agent run | Agent writes many bad changes | patch-first writes and Git rollback | proposed patches, Git history |

The most important rule is:

```text
No source, no durable factual memory.
```

The second most important rule is:

```text
No silent durable writes.
```

The third most important rule is:

```text
One vault, one scope, one generated index set.
```

## Local-Only Open Source Stack

The default stack should be free, open source, and local-first.

Base stack:

| Layer | Default | Why |
|---|---|---|
| CLI/runtime | Python + uv | easy packaging and isolated tool installs |
| Source control | Git | diff, review, rollback, remotes |
| Canonical storage | Markdown + YAML | human-readable and tool-portable |
| Search | SQLite FTS | local full-text search without a server |
| Validation | Python schemas | enforce memory policy |
| Human UI | any editor; Obsidian optional | Markdown is portable |
| Agent protocol | CLI first; MCP optional | usable everywhere, standard integration later |

Optional stack:

| Layer | Preferred local option | Why |
|---|---|---|
| Vector search | sqlite-vec | embedded SQLite extension, local, no server |
| Embeddings | SentenceTransformers or Ollama | local embedding generation |
| Graph index | JSON + NetworkX | simple, inspectable, no server |
| Embedded graph DB | Kuzu | optional local graph database |
| Larger vector stores | LanceDB, Chroma, Qdrant | optional advanced adapters |

Cloud services should not be required for the core project.

## Related Projects And Inspiration

This project borrows ideas from several adjacent efforts while making different tradeoffs.

### Karpathy's LLM Wiki

Link: https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f

The LLM Wiki pattern is a major inspiration: immutable raw sources, LLM-generated wiki pages, and a schema/instructions file. Memory Store keeps the raw/wiki/schema idea but adds Git workflow, patch-first writes, validators, vault boundaries, and local agent integration.

### MemGPT / Letta

Links:

- https://arxiv.org/abs/2310.08560
- https://www.letta.com/

MemGPT is relevant because it frames agent memory as a managed memory hierarchy. Memory Store borrows the idea that LLM context is limited and needs external memory, but it uses local files and Git rather than an agent-owned memory manager.

### LangMem

Link: https://langchain-ai.github.io/langmem/

LangMem focuses on long-term memory for agents and memory extraction from interactions. Memory Store makes a stronger local-file and Git-first choice.

### Mem0

Links:

- https://docs.mem0.ai/migration/oss-v2-to-v3
- https://docs.mem0.ai/core-concepts/memory-evaluation
- https://github.com/mem0ai/memory-benchmarks
- https://github.com/mem0ai/mem0

Mem0 is a universal memory layer for LLM applications. Its current open-source design replaced external graph stores with entity links in the vector collection and uses those links as a retrieval signal. Useful lessons for Memory Store are multi-signal retrieval, entity-aware ranking, bounded fact extraction, update/supersession semantics, and measured retrieval quality.

Memory Store adopts those lessons without adopting Mem0's ownership model. Reviewed relationship statements participate in lexical and vector retrieval, entity names and aliases are independent signals, facts have lifecycle metadata, and a retrieval evaluation runner measures changes. Memory Store keeps the traversable Kuzu graph because explicit graph queries are a project goal, and it keeps Markdown plus Git canonical so users can inspect, edit, diff, revert, and move their memory.

### Zep and Graphiti

Links:

- https://help.getzep.com/facts
- https://help.getzep.com/graphiti/getting-started/overview

Zep and Graphiti's temporal graph direction is relevant to changing facts. Memory Store uses the compatible pieces that remain local and reviewable: typed fact edges, source provenance, confidence, validity intervals, fact invalidation through supersession, generated temporal exports, and a Graphiti-shaped JSON export. Optional extraction has explicit local/remote policy and a human review boundary; it never applies model output automatically.

### OWASP MCP Security Guidance

Link: https://cheatsheetseries.owasp.org/cheatsheets/MCP_Security_Cheat_Sheet.html

OWASP's MCP security guidance is relevant because MCP-style systems combine prompt injection, tool access, supply chain risk, and confused-deputy problems. Memory Store responds with local-only defaults, narrow MCP profiles, patch-first writes, and a strict data-not-instruction rule.

## Core Design Decisions

### Decision 1: Markdown is canonical

Accepted.

Reason:

- human-readable;
- portable;
- Obsidian-compatible;
- Git-friendly;
- easy to edit;
- easy to recover.

Tradeoff:

- requires schemas and generated indexes for robust machine querying.

### Decision 2: Git is the durable workflow layer

Accepted.

Reason:

- diffs;
- rollback;
- branches;
- review;
- audit history;
- remote backup if desired.

Tradeoff:

- users must understand or accept a Git workflow.

### Decision 3: Agents propose patches by default

Accepted.

Reason:

- prevents silent memory pollution;
- makes changes reviewable;
- works with Git;
- supports rollback;
- creates an explicit approval point.

Tradeoff:

- less magical than automatic memory.

### Decision 4: Raw sources are immutable

Accepted.

Reason:

- preserves evidence;
- allows claims to be checked;
- separates ingestion from synthesis.

Tradeoff:

- requires more storage and source management.

### Decision 5: Separate vaults are the safety boundary

Accepted.

Reason:

- prevents personal/work/client leakage;
- simplifies policy;
- keeps indexes separate.

Tradeoff:

- duplicate generic knowledge may appear in more than one vault.

### Decision 6: SQLite FTS is the default search layer

Accepted.

Reason:

- local;
- embedded;
- fast enough;
- no model download;
- no server;
- good for exact search.

Tradeoff:

- semantic search requires optional vector features.

### Decision 7: Vector search is optional

Accepted.

Reason:

- useful for semantic recall;
- not needed for basic use;
- adds dependencies and index maintenance;
- embeddings are another copy of memory.

Tradeoff:

- first version may miss some semantically related notes.

### Decision 8: Graph search is optional

Accepted.

Reason:

- useful for relationships and multi-hop context;
- not required for the first workflow;
- graph-first design adds too much early complexity.

Tradeoff:

- early relationship queries are limited to links, backlinks, and metadata.

### Decision 9: CLI first, MCP second

Accepted.

Reason:

- CLI is simple;
- CLI is testable;
- CLI works with every agent;
- MCP wraps stable CLI behavior without becoming the storage layer.

Tradeoff:

- the project maintains a small protocol wrapper instead of taking on a larger SDK dependency in the base install.

### Decision 10: External connectors are not default

Accepted.

Reason:

- avoids OAuth complexity;
- avoids accidental data exposure;
- keeps first setup local;
- reduces prompt-injection and confused-deputy risk.

Tradeoff:

- users must manually import from external systems at first.
