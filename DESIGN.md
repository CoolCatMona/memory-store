# Memory Store Architecture

## Abstract

Memory Store keeps durable memory in vault-local Markdown files with structured frontmatter.
Each vault has one configured scope.
The default scaffold creates a vault-local Git worktree.
The command-line interface and MCP server read those files, validate them, and propose controlled changes.
SQLite, vector, and graph indexes provide derived retrieval views.
These indexes remain rebuildable from the durable files.

This document describes the current architecture and its implementation limits.
It separates verified implementation facts from architectural comparisons and external research.
Implementation links point to the source code that enforces each behavior.
External links point to specifications, papers, or maintainers' documentation.

## Evidence conventions

This document uses four evidence classes.

| Evidence class | Meaning | Primary evidence |
| --- | --- | --- |
| Implemented behavior | The current code performs the stated operation. | Linked source modules and tests in this repository. |
| Default policy | A new vault receives the stated setting. | [`memory.yaml`](src/memory_store/memory_template/default/memory.yaml) and the scaffold code. |
| Format or protocol fact | An external standard defines the stated behavior. | The primary specification from its standards body or maintainer. |
| Comparative statement | Another architecture documents the stated design. | Its paper, official documentation, or maintained source repository. |

The retrieval evaluation system measures a specified vault against an operator-supplied test suite.
Representative speed, scale, recall, and accuracy benchmarks are outside the repository's current evidence set.

## System model

Memory Store has a durable data plane and a controlled execution plane.

The durable data plane contains Markdown, frontmatter, policy, registries, and proposal records.
Git records accepted changes to that plane in a Git-enabled vault.

The execution plane contains the CLI, MCP server, validators, locks, and generated indexes.
It can reconstruct its retrieval state from the durable files and configured code sources.

```text
                         one configured vault scope
                                      |
        +-----------------------------+-----------------------------+
        |                                                           |
        v                                                           v
  durable data plane                                          execution plane
  ------------------                                          ---------------
  raw source pages       <--- ingestion                       CLI and MCP tools
  wiki pages             <--- approved patch                  validation
  registries                                                  proposal review
  policy and config                                           local locks
  proposal records                                            generated indexes
  supported-apply log                                         retrieval ranking
        |                                                           |
        +------------------ Git history and diffs -------------------+
                                      |
                                      v
                         optional remote Git copy
```

The architecture uses files as durable records.
It uses databases as materialized retrieval views.
This separation keeps data recovery independent from a specific index implementation.

### Application-enforced properties

The supported application paths enforce these properties:

- A vault resolves to one root and one configured scope.
- Read operations reject denied paths and paths outside that root.
- Generated retrieval files are not accepted as source or wiki records.
- Agent-oriented writes create reviewable proposals by default.
- Patch validation occurs before a supported apply operation.
- A write lock serializes supported apply operations in one vault.
- Target hashes detect proposal staleness before apply.
- Accepted changes and apply-log changes receive Git commits in a Git-enabled vault.
- Catalog, vector, and graph indexes record source snapshots.
- Search output has configurable result and context limits.

These properties apply to the CLI and MCP implementation.
Direct filesystem writes, direct Git commands, and external programs can bypass application policy.

## Vault boundary

A vault is the unit of scope, policy, retrieval, and supported write coordination.
The default scaffold makes the vault directory the root of its Git worktree.
The `--no-git` initialization option skips repository creation.
Proposal validation and apply remain available, but apply does not create Git commits.
The scaffold and diagnostic code detect a directory that only inherits a parent worktree.
See [`scaffold.py`](src/memory_store/scaffold.py), [`doctor.py`](src/memory_store/doctor.py), and [`gitops.py`](src/memory_store/gitops.py).

Each vault has an identifier, profile, scope, and root policy in `memory.yaml`.
Vault validation requires each memory page to use that configured scope.
MCP servers also receive one explicit vault path and can require an expected scope.

A separate vault gives the application a separate:

- configuration and policy;
- catalog and optional indexes;
- proposal queue and write lock;
- Git history when Git is enabled;
- MCP server process;
- default retrieval domain.

This boundary controls Memory Store operations.
Operating-system permissions, storage encryption, process isolation, and network controls provide confidentiality between users or processes.
Separate vaults do not replace those controls.

### Vault layout

The scaffold creates this functional layout:

| Path | Durable role |
| --- | --- |
| `memory.yaml` | Scope, access policy, retrieval settings, write settings, and Git settings. |
| `MEMORY_POLICY.md` | Human-readable vault policy. |
| `raw/` | Normalized source pages and evidence. |
| `wiki/` | Maintained concepts, decisions, people, projects, systems, preferences, questions, summaries, and contradictions. |
| `inbox/candidates/` | Review prompts created during source ingestion. |
| `inbox/proposed-patches/` | Proposal metadata, rationale, diff, and validation result. |
| `registry/` | Source, alias, and entity registries. |
| `templates/` | Page templates for supported memory types. |
| `index.md` | Human navigation entry point. |
| `log.md` | Log entries appended by the supported patch-apply path. |
| `.memory/` | Packaged schemas, hooks, prompts, and helper scripts. |
| `.generated/` | Rebuildable databases, graph exports, caches, locks, and reports. |
| `views/` and `canvases/` | Managed Obsidian views and graph canvases when those features are installed. |
| `.memory/obsidian/` | Obsidian view-pack configuration and generated-file manifest. |

The required files and directories are defined in [`validate.py`](src/memory_store/validate.py).
The packaged form is in [`src/memory_store/memory_template`](src/memory_store/memory_template).

## Durable data model

### Markdown and frontmatter

Each source or wiki record is a Markdown file with a frontmatter mapping.
The body stays readable through ordinary text and Markdown tools.
The frontmatter supplies fields for validation, filtering, and graph construction.

The body follows normal Markdown conventions.
[CommonMark](https://spec.commonmark.org/0.31.2/) specifies the Markdown grammar
used as the portability reference in this document.
Memory Store also recognizes wiki links during indexing.

The configuration and frontmatter parser accepts a defined YAML-shaped subset.
It supports mappings, nested mappings, lists, inline scalar lists, strings, booleans, integers, and null values.
The parser behavior is implemented in [`config.py`](src/memory_store/config.py) and [`markdown.py`](src/memory_store/markdown.py).
The full language is defined by the [YAML 1.2.2 specification](https://yaml.org/spec/1.2.2/).

### Wiki records

A wiki record has these required fields:

```text
id, type, scope, title, status, created, updated,
last_verified, confidence, sensitivity, sources
```

The validator accepts these memory types:

```text
source, concept, decision, person, project, system,
preference, question, summary, contradiction, candidate
```

Status, confidence, and sensitivity use controlled values.
Templates add fields that suit each record type.
For example, decisions and projects include owners.
Preferences include a subject.
Contradictions include claims and a resolution state.

The exact fields and value sets are in [`validate.py`](src/memory_store/validate.py).
The page templates are in the [template directory](src/memory_store/memory_template/default/templates).

### Source records

An ingested source becomes a normalized Markdown record under `raw/`.
Its required metadata includes a source type, import time, sensitivity, content hash, origin, and related pages.
The source registry records the source identifier, path, hash, type, import time, and sensitivity.

The supported patch path blocks later edits to existing `raw/` files.
The validator also rejects staged modifications to existing raw files.
This is a policy control over supported operations.
Filesystem permissions do not make the files immutable.

Ingestion does not retain every original binary or byte stream.
It extracts or converts supported input into Markdown and records the resulting source hash.
An independent archive is necessary when exact source-file preservation is required.

### Evidence and provenance

The `sources` field links a maintained page to vault-local evidence.
When `memory.require_sources_for_facts` is true, the source policy requires sources for factual pages unless their status is `draft` or `candidate`.
In a `work` scope, the validator also requires an owner and source for decisions outside those two statuses.
The validator checks that each referenced path stays inside the vault and exists.

A citation provides traceability to recorded evidence.
It does not establish that the source statement is true.
Confidence, status, verification dates, contradiction records, and human review carry separate meanings.

This evidence model is smaller than the W3C provenance model.
The [PROV Data Model](https://www.w3.org/TR/prov-dm/) represents entities, activities, agents, derivations, and attribution.
Memory Store records source links, content hashes, relationships, dates, and Git changes.
It does not encode every transformation as a PROV activity.

### Relationships

The `relationships` field stores typed assertions between pages.
A short relationship contains a predicate and target.
A reviewed factual assertion can also contain:

```text
relationship_id, statement, evidence, confidence,
valid_from, valid_to, recorded_at, status, supersedes
```

Predicates use uppercase identifiers such as `OWNS`, `DEPENDS_ON`, or `SUPERSEDES`.
Relationship status is `active`, `superseded`, `contradicted`, or `expired`.
A validity interval uses `valid_from` and `valid_to` dates.
The retrieval layer treats `valid_from` as inclusive and `valid_to` as exclusive.

The evidence value points to vault-local support for the relationship statement.
The validator checks relationship identifiers, dates, supplied evidence paths,
targets, and duplicates. The relationship audit reports a factual statement
without evidence as a review finding rather than a validation error.
See [`relationships.py`](src/memory_store/relationships.py) and [`validate.py`](src/memory_store/validate.py).

Relationship updates use stable assertion identifiers.
A superseding assertion closes the previous assertion and links the successor through `supersedes`.
The proposal remains a normal Markdown diff.
See the proposal builders in [`patches.py`](src/memory_store/patches.py).

The `relationship_review` field records one of three states:

- `linked` means an explicit incoming or outgoing relationship exists for the page.
- `no_supported_relationship` records a reviewed absence. Its reason is optional.
- `pending` records incomplete review.

The audit code checks coverage and consistency.
It reports work items without adding relationships.
See [`relationship_audit.py`](src/memory_store/relationship_audit.py).

## Configuration model

`memory.yaml` controls one vault.
The default configuration uses schema version 1.
SQLite full-text retrieval is part of the base search path. New vaults disable
vector, graph, and extraction features.

The configuration groups policy by concern:

| Section | Current responsibility |
| --- | --- |
| `vault` | Identifier, name, profile, scope, and root policy. |
| `access` | Denied paths and index exclusions. |
| `memory` | Factual source requirements and the default sensitivity. |
| `retrieval` | Result bounds, snippets, indexes, vector settings, and graph settings. |
| `extraction` | Provider, model, candidate limits, remote policy, and sensitivity ceiling. |
| `writes` | Local lock timeout and branch behavior for supported apply operations. |
| `git` | Repository initialization, hooks, and default branch. |

New vaults use a five-result default and a twenty-result maximum.
They use a 6,000-character context budget for one search response.
These are configuration defaults, not statements about an ideal retrieval size.

### Write classes

The implementation uses different controls for different file classes.

| Write class | Current path | Commit behavior |
| --- | --- | --- |
| Vault creation | The scaffold writes the initial structure. | An explicit initialization option creates the first Git commit. |
| Evidence ingestion | Ingestion adds a new raw page and source-registry entry under the write lock. | The caller commits the new evidence. |
| Durable wiki maintenance | A proposal is validated and applied under the write lock. | In a Git-enabled vault, the apply path commits accepted files and its log entry. |
| Feature configuration | Explicit configuration commands update `memory.yaml` or a machine-local generated descriptor. | The caller commits durable configuration changes. |
| Generated retrieval state | Rebuild commands replace artifacts below `.generated`. | Generated retrieval files stay outside Git. |
| Managed Obsidian state | Obsidian commands write managed files under `views/`, `canvases/`, and `.memory/obsidian/`. | The caller selects the Git policy for these files. |

This classification separates evidence capture, maintained claims, administration, and cache generation.
The proposal transaction governs maintained memory rather than every filesystem mutation.

## Ingestion pipeline

Ingestion is the controlled entry path for source material.
It does not create or update a durable wiki claim.

```text
external input
     |
     v
format-specific extraction
     |
     v
normalized Markdown source ------> source registry entry
     |
     + - - optional - - - - - - -> candidate review page
```

The pipeline accepts Markdown and text input directly.
It also normalizes CSV, JSON transcripts, SRT, VTT, and PDF text.
PDF extraction uses the optional `pypdf` dependency.

The ingestion command writes the new raw page and registry entry directly.
It uses the vault write lock and does not modify an existing raw page.

The normalized source page records its origin and the SHA-256 hash of the input file.
An optional candidate page asks a reviewer to identify durable decisions, state, preferences, and questions.
No model inference is necessary for this step.
See [`ingestion.py`](src/memory_store/ingestion.py) and its [ingestion tests](tests/test_memory_store.py).

Format conversion has source-specific limits.
PDF text extraction depends on the PDF text layer and parser behavior.
CSV becomes a Markdown table.
Transcript conversion recognizes common field names and caption structures.
The source record contains the normalized content, input hash, and extraction
metadata produced by ingestion. A direct file edit can change that record.

## Read and retrieval architecture

Memory Store provides two read forms.
An exact read returns one allowed vault file.
A search returns ranked, bounded evidence from generated indexes.

Both forms resolve paths against one vault root.
They reject denied paths and cross-vault traversal.
Denied-path prefix matching is case-sensitive.
Index discovery rejects symbolic links, Windows junctions, and paths that resolve outside the selected vault.
Policy enforcement is in [`retrieval.py`](src/memory_store/retrieval.py) and [`security.py`](src/memory_store/security.py).

### SQLite catalog

The catalog is the default retrieval database.
It uses SQLite schema version 5 and contains:

- documents and their frontmatter;
- aliases;
- resolved, unresolved, and ambiguous links;
- source references;
- relationship assertions;
- exact source passages with heading paths, normalized body offsets, body-relative line ranges, and complete source-file hashes;
- FTS5 tables for documents, source passages, and relationship facts.

SQLite FTS5 supplies lexical search and BM25 ranking.
The [SQLite FTS5 documentation](https://www.sqlite.org/fts5.html) defines its query and ranking behavior.
SQLite runs in the application process and does not require a database server.
The [SQLite serverless description](https://sqlite.org/serverless.html) defines this deployment property.

The indexer resolves an exact relative path before it considers source-relative paths or names.
It then considers unique basenames, titles, identifiers, and aliases.
Ambiguous and unresolved links remain explicit index states.
See [`indexer.py`](src/memory_store/indexer.py).

### Search modes and ranking

Search accepts `exact`, `full-text`, `semantic`, `hybrid`, and `auto` modes.
`auto` currently uses the hybrid path.

The hybrid path collects more candidates than the returned result limit.
It combines available rankings through reciprocal rank fusion with constant 60.
The fusion inputs can include:

- one consolidated lexical list from identity, source-passage FTS, and document FTS matches;
- semantic source-passage matches;
- active derived-proposition matches;
- relationship-fact and entity matches;
- temporal relationship ranking.

Reciprocal rank fusion combines ordered lists without requiring comparable raw scores.
The original method is described in [Cormack, Clarke, and Buettcher, 2009](https://doi.org/10.1145/1571941.1572114).
Memory Store's exact implementation is in [`retrieval.py`](src/memory_store/retrieval.py).

Metadata filters operate on type, status, and sensitivity.
An `as_of` date filters temporal relationship assertions.
Queries with current-time terms can also activate current relationship filtering.

### Returned context

Each result can include exact source passages, source paths, source excerpts, relationship facts, and related pages.
Each passage contains its heading path, normalized body offsets, body-relative line range, complete source-file hash, and retrieval signals.

The compatible `snippet` field contains a bounded exact prefix of the first passage.
Derived proposition text appears only in explicit explain diagnostics.
Unique-evidence totals count the passage text once when the snippet repeats its prefix.

The response applies character and estimated-token budgets after ranking.
The token estimate covers evidence text and identifies its model-neutral counter.
An exact page read remains available for full inspection.

Relationship evidence includes each returned predicate, target, statement, and evidence value.

The allocator first gives each ranked result one primary evidence item.
It then adds passages, facts, and source excerpts across the results in ranked rounds.
A relationship-only result uses its matched relationship fields as primary evidence.

The primary pass compares the best passage and fact by lexical query relevance.
A fact wins an equal relevance score.

An oversized passage can return an exact query-centered span when its text contains a literal query term.
Search omits an oversized semantic passage when the remaining budget cannot hold it and no literal query term occurs.

The context limit controls transport size and evidence selection.
It does not prove answer quality.
Research shows that models can use long context unevenly when relevant information changes position.
See [Lost in the Middle](https://arxiv.org/abs/2307.03172).

Search warnings identify stale, superseded, deprecated, archived, or contradictory records.
The `explain` option returns retrieval strategy, signals, candidate counts, and freshness actions.

### Vector index

Vector retrieval is optional and disabled in a new vault.
The `sqlite` backend stores vector JSON in SQLite and computes cosine similarity in Python.
The `sqlite-vec` backend also uses a `vec0` table when the extension loads.
Its portable SQLite rows support Python cosine search when the extension is unavailable.

The default vector configuration uses:

```text
embedder: sentence-transformers
model: BAAI/bge-small-en-v1.5
dimensions: 384
target passage size: 256 estimated tokens
hard passage limits: 384 estimated tokens and 1200 characters
default response evidence budget: 1500 estimated tokens
```

The shared chunker includes Markdown headings, paragraphs, lists, tables, and fenced code.
It stores exact source text separately from title and heading context used for embedding.

The index stores source passages and relationship statements from page frontmatter.
Its manifest records schema version 3, chunker version, effective provider configuration, source hashes, and unit counts.
The generated JSON chunk report omits the chunk text.

The rebuild validates a staged SQLite database and moves the manifest last.
Search uses that manifest as the source-vector publication and freshness marker.

Sentence-transformer embeddings support semantic similarity retrieval.
The method originates from [Sentence-BERT](https://arxiv.org/abs/1908.10084).
Benchmark collections such as [BEIR](https://arxiv.org/abs/2104.08663) show that retrieval quality depends on tasks, corpora, and models.
Memory Store therefore provides vault-specific evaluation instead of a universal vector-quality claim.

The vector layer supports these providers:

- local SentenceTransformers;
- local or explicitly allowed Ollama endpoints;
- OpenAI embeddings;
- OpenAI-compatible embeddings;
- Azure OpenAI embeddings.

A non-loopback embedding endpoint requires either `retrieval.vector.allow_remote` or the remote-embedding environment opt-in.
Provider credentials remain outside `memory.yaml`.
Denied paths, index exclusions, and vault scope apply before provider input is built.
Remote embedding providers also receive semantic search queries.
Source-path controls do not inspect or redact query text.
The implementation is in [`vectors.py`](src/memory_store/vectors.py).

Vector similarity is one retrieval signal.
Metadata filtering remains an independent control.
Vector databases can implement payload filtering directly, as shown by [Qdrant filtering](https://qdrant.tech/documentation/search/filtering/).
Memory Store applies its own document metadata filters before it returns results.

### Derived proposition index

The optional derived layer generates concise propositions from exact source passages.
Each accepted proposition includes a verbatim evidence quote.

Proposition text supports semantic ranking.
The returned evidence uses the quote and its Markdown coordinates.

The layer supports `disabled`, `shadow`, and `active` modes.
Shadow mode reports retrieval diagnostics without changing result rank.
Active mode adds a separate proposition ranking to reciprocal rank fusion.

An explicit rebuild command calls the configured provider.
Search reads only a validated published generation.
Generation failures leave the current generation pointer unchanged.

Cache identity includes passage content and occurrence, prompt version, effective provider configuration, and generation limits.
Unchanged inputs reuse validated propositions.
Compatible proposition embeddings are reused when the proposition text and effective embedding configuration match.
Deep checks and search compare each proposition with its cached provider response and recompute its identity.

Remote generation requires configuration permission and `MEMORY_STORE_ALLOW_REMOTE_DERIVED_MEMORY`.
It applies a sensitivity ceiling and secret-pattern scan before transmission.

The research and complete integration contract are in [`docs/retrieval-architecture.md`](docs/retrieval-architecture.md).
Chen et al. report improvements for proposition retrieval and question answering on their evaluated datasets and settings.
See [Dense X Retrieval](https://aclanthology.org/2024.emnlp-main.845/).

### Graph index

Graph retrieval is optional and disabled in a new vault.
The graph is a generated typed property graph with schema version 5.
It derives nodes and edges from catalog documents, links, source references, the log, and relationship assertions.

The graph has three layer selectors:

- `memory` selects vault records.
- `code` selects registered code repositories and symbols.
- `all` selects both layers and their cross-layer edges.

It also has five role projections:

- `knowledge` selects durable memory and identity nodes.
- `provenance` adds evidence nodes.
- `audit` selects audit records with their knowledge context.
- `code` selects code nodes.
- `all` preserves all roles.

Queries support node search, neighbor traversal, bounded subgraphs, shortest paths, relationship listings, individual assertions, and graph insights.
An `active_only` option removes inactive relationship assertions from role projections.

The default graph backend is JSON.
It writes JSON, JSON Lines, and manifest artifacts under `.generated`.
Export supports JSON, GraphML, Kuzu, and a Graphiti-shaped episode file.
These exports are adapters, not additional durable sources.

Kuzu is the optional embedded active-query backend.
The project pins Kuzu `0.11.x`, builds it from the generated graph, and opens it read-only for queries.
The [Kuzu repository](https://github.com/kuzudb/kuzu) is currently archived and read-only.
This upstream status is an operational dependency risk for the optional backend.
The JSON backend remains the default implementation.

Graph construction, projections, freshness checks, and exports are in [`graph.py`](src/memory_store/graph.py).
Human-facing graph views are in [`graph_views.py`](src/memory_store/graph_views.py).

### Code graph

The graph can include registered machine-local source repositories.
Descriptors can come from `memory.yaml` or `.generated/graph/code-sources.json`.
The registration command writes the machine-local descriptor under `.generated`.
It stores repository metadata rather than source code.
The graph builder reads the configured repository during rebuild.

Tree-sitter adapters support Python, JavaScript, Java, and C++.
The index creates repository, file, and symbol nodes.
It adds containment, inheritance, implementation, call, and document-reference edges.

Call resolution uses a fixed sequence.
It prefers exact qualified names and same-scope matches.
It uses a repository-wide simple name only when that name is unique.
Unresolved calls do not become guessed edges.

Code paths and content hashes provide freshness checks.
The graph data is regenerated from the source repository files.
The generated graph remains a navigation view.
See [`code_graph.py`](src/memory_store/code_graph.py).

### Freshness and rebuild behavior

Each generated index records the source evidence shown below for its freshness check.

| Index | Freshness evidence | Search behavior |
| --- | --- | --- |
| Catalog | Schema version and source snapshot. | Search rebuilds a missing or stale catalog. |
| Source vector | Vector schema, chunker configuration, effective embedding configuration, source hashes, and passage round trips. | Semantic search rebuilds a missing or stale source index. |
| Derived propositions | Derived schema, complete source snapshot, passage settings, prompt version, effective provider configuration, access policy, vault scope, and embedding configuration. | Search skips stale derived data and reports an explicit rebuild requirement. |
| Graph | Graph schema, vault hashes, code-source hashes, and backend projection. | Graph loading rebuilds missing, invalid, or stale artifacts. |

Rebuilds operate on the current durable files.
Index rebuild does not run vault validation first, so index availability does not prove page validity.
They do not repair an incorrect durable claim.

### Retrieval evaluation

The evaluation runner accepts a validated JSON suite.
Each case defines a query, expected paths, optional passage labels, forbidden labels, mode, limit, filters, date, and evidence-token budget.

A case passes when all configured path, passage, provenance, duplicate-passage, forbidden-evidence, and token-budget checks pass.
The report includes:

- recall at the configured result limit;
- reciprocal rank of the first expected result;
- passage recall and precision;
- passage provenance and duplicate returned passage identity checks;
- forbidden-path leakage counts;
- forbidden-passage leakage counts;
- returned evidence characters and estimated tokens;
- token-budget failures;
- measured execution duration.

The schema version 2 report keeps path metrics and adds passage, duplicate-passage, provenance, evidence-size, and budget metrics.
An optional report path stays below `.generated/reports`.
These results describe only the supplied suite, vault state, configuration, and runtime.
See [`evaluation.py`](src/memory_store/evaluation.py).

## Write transaction

Durable wiki changes use a proposal and apply transaction.
The supported agent instructions direct durable writes through this path.

### Proposal record

A proposal lives under `inbox/proposed-patches/<patch-id>/`.
It contains:

| File | Purpose |
| --- | --- |
| `patch.yaml` | Proposal identity, status, scope, timestamps, target hashes, and metadata. |
| `rationale.md` | Human-readable purpose and review notes. |
| `changes.diff` | Unified Git diff or supported Codex patch form. |
| `validation.json` | Machine-readable validation result. |
| `patch.md` | Generated review summary for the proposal. |

Structured proposal functions create durable-note and relationship-update proposals.
They generate the required frontmatter and diff.
The advanced proposal function accepts an exact caller-authored diff.

Proposal creation records the hash of each existing target.
The apply path compares those hashes with the current files.
A mismatch produces `stale_patch_targets` instead of overwriting the newer content.
See [`patches.py`](src/memory_store/patches.py).

### Validation

Proposal validation checks the proposed result before it changes durable files.
The checks include:

- diff syntax and applicability;
- paths that escape the vault;
- denied and generated paths;
- modifications to existing raw source files;
- direct changes to `log.md`;
- secret-pattern matches;
- proposal overlap warnings;
- required files, directories, fields, and controlled values;
- page scope and source requirements;
- source-path existence;
- relationship identifiers, targets, supplied evidence paths, and date order;
- link, staleness, and review warnings.

Secret detection uses explicit regular expressions for selected key, token, private-key, password, and recovery-code patterns.
This scan is a heuristic.
It can miss unknown secret forms and can report benign text.
The exact patterns are in [`security.py`](src/memory_store/security.py).

Git hooks apply related checks to staged changes when the hooks are installed.
Git permits hooks to be absent or bypassed.
The [Git hooks documentation](https://git-scm.com/docs/githooks) defines their execution model and bypass options.

### Apply sequence

The supported apply path performs this sequence under the vault write lock:

```text
1. Load the pending proposal.
2. Compare target hashes with the current files.
3. In a Git-enabled vault, check the tracked working tree for unrelated changes.
4. Revalidate the proposal.
5. Apply the diff.
6. Validate the changed durable files.
7. Register newly added raw sources when applicable.
8. Mark the proposal as applied.
9. In a Git-enabled vault, commit the accepted files and proposal metadata.
10. Append the supported-apply record to log.md.
11. In a Git-enabled vault, commit the log change.
12. Refresh the catalog and each enabled optional index.
```

Changed-file validation and handled source-registry failures trigger a best-effort reverse of the applied diff.
The source-registry handler also restores its prior file snapshot.
A reverse failure or a later metadata or Git failure can leave working-tree changes for operator review.
An optional index failure becomes an apply warning because the index can be rebuilt.

The default applies on the current branch.
An optional setting can create a proposal branch.
Shared worktrees use the current branch by default because a branch switch affects every process in that worktree.

The MCP full profile adds a specific approval check.
Its apply tool accepts only `APPLY <patch-id>` for the selected proposal.
The CLI uses an explicit apply command but does not authenticate the human who issued it.

### Git semantics

Git provides content-addressed commits, diffs, branch references, and revert operations.
Memory Store uses these features for review and local recovery.
See the official documentation for [`git diff`](https://git-scm.com/docs/git-diff.html) and [`git revert`](https://git-scm.com/docs/git-revert.html).

The supported apply log records actions made through that path.
Git history and `log.md` remain writable by an operator with repository access.
Git also supports history rewriting.
See [Rewriting History](https://git-scm.com/book/en/v2/Git-Tools-Rewriting-History).

An independent backup requires another copy, remote, or backup system.
A local repository alone remains on the same storage device.
The [Git clone documentation](https://git-scm.com/docs/git-clone.html) describes repository copying.

### Concurrency

Supported operations use named vault-local locks.
The lock implementation combines a process-local reentrant lock with an operating-system file lock.
It uses `msvcrt` on Windows and `fcntl` on Unix-like systems.

Proposal creation can use target-specific proposal locks.
Durable apply uses one vault write lock.
Catalog, vector, graph, and Obsidian operations use separate lock domains where the operation permits it.

The default lock timeout is 300 seconds.
A timeout returns the retryable `vault_busy` condition.
The lock files live under `.generated/locks` and are not durable coordination records.

This mechanism coordinates supported processes on a filesystem with effective local file locking.
It does not coordinate direct file edits or applications that ignore the locks.
See [`locking.py`](src/memory_store/locking.py).

## Model-assisted relationship extraction

Relationship extraction is optional and disabled in a new vault.
It reads one raw source and one subject page from the same vault scope.
It sends bounded source text and a bounded catalog of existing entities to the selected provider.

The provider must return structured candidate facts.
Each candidate includes a verbatim evidence quote from the bounded source text.
Targets resolve only to existing vault pages.
The result separates resolved candidates, unresolved entities, duplicates, and conflicts.

Extraction does not edit a page.
A caller must convert selected candidates into a relationship proposal.
That proposal follows the standard validation and approval path.

The implemented providers are Ollama, OpenAI, OpenAI-compatible endpoints, and Azure OpenAI.
Remote extraction requires both configuration opt-in and the remote-extraction environment opt-in.
It also enforces the configured maximum sensitivity for remote requests.
The preflight scan rejects recognized secret patterns in outbound material.

A matching evidence quote shows only that the provider-supplied quote occurs in the bounded source segment.
It does not prove the candidate interpretation or the source statement.
Human review remains necessary for entity resolution, predicate choice, temporal meaning, and conflicts.
See [`extraction.py`](src/memory_store/extraction.py).

## MCP interface

The MCP server exposes one configured vault through JSON-RPC tools, prompts, and resources.
The server validates the vault scope at startup when an expected scope is supplied.
Tool profiles control the available operation set.

The fixed resources expose the vault policy, human index, complete apply log, and frontmatter schema.
A `memory://page/` resource can expose an allowed page through the exact-read guard.

The prompt set covers memory queries, source ingestion, durable-update proposals, patch review, and linting.
Prompts provide client instructions.
The server enforces path, profile, validation, and approval checks.

### Tool profiles

| Profile | Current surface |
| --- | --- |
| `minimal` | Status, search, exact read, structured note proposals, relationship proposals, and advanced patch proposals. |
| `standard` | Minimal operations plus related pages, recent records, sources, graph reads, extraction, and patch validation. |
| `full` | Standard operations plus apply, audits, index checks, retrieval evaluation, graph rebuild, graph check, and graph lint. |
| `proxy` | One `memory` tool that routes a small status, read, search, proposal, and validation subset. |

Graph query, check, rebuild, and lint tools are removed when graph support is disabled.
Relationship proposal and audit tools remain because they operate on durable Markdown.
Extraction tools are removed when extraction support is disabled.
The apply operation exists only in the full profile.
The definitions are in [`mcp_server.py`](src/memory_store/mcp_server.py).

### Protocol versions

The server accepts these MCP protocol versions:

```text
2024-11-05
2025-03-26
2025-06-18
2025-11-25
```

It rejects protocol versions outside that list.
The official MCP site currently identifies `2026-07-28` as the latest specification.
See the [current MCP specification](https://modelcontextprotocol.io/specification/latest).
Clients that require the current revision need a compatible server revision.

Protocol annotations describe tool behavior to clients.
The MCP specification treats tool annotations as hints, not access-control decisions.
Memory Store therefore enforces write restrictions in server code.

### Transports

The stdio transport reads newline-delimited JSON-RPC messages.
The HTTP transport serves `POST /mcp` and `GET /healthz` through a threaded standard-library server.

The HTTP transport:

- accepts one JSON-RPC message per request;
- rejects JSON-RPC batches;
- uses a one-megabyte default request limit;
- returns JSON for normal calls;
- returns `202 Accepted` for notifications;
- can stream request-local progress and the final result through SSE;
- rejects a long-lived `GET /mcp` event stream with `405 Method Not Allowed`.

This is a bounded request-response implementation of Streamable HTTP behavior.
The implemented-era transport rules are in the [MCP 2025-11-25 transport specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports).

### HTTP access controls

The HTTP server binds to loopback by default.
A non-loopback bind requires the explicit remote-bind option and a bearer token.
Loopback deployment can also use a bearer token.

When a browser supplies an `Origin` header, the server accepts only loopback origins.
This check reduces DNS-rebinding exposure for a local endpoint.
Command-line clients commonly omit the header.

Bearer tokens authenticate requests. TLS protects tokens and responses in transit.
Network and process controls restrict endpoint exposure.
Remote deployment needs TLS termination, token rotation, network policy, and least-privilege process access.
The [MCP security guidance](https://modelcontextprotocol.io/docs/tutorials/security/security_best_practices) and [OWASP authorization guidance](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html) describe these controls.

### Operation reporting and logs

Long operations can emit phase, count, duration, and correlation metadata.
Current reporting call sites use fixed phase messages and bounded count fields.
The reporter also accepts a message string, so its type schema does not independently exclude sensitive text.
See [`observability.py`](src/memory_store/observability.py).

The MCP event logger records lifecycle and tool metadata.
Startup events include the configured vault path and scope.
Tool events include names, status, duration, paths, entity arguments, result counts, patch identifiers, and artifact locations when applicable.
The default file logger rotates at five megabytes and retains three backups.
Operators must protect the log directory as operational metadata.

## Security and trust model

Memory Store treats trust as several separate decisions.
No single citation, model output, lock, or Git commit settles all of them.

### Trust zones

| Zone | Trust decision | Enforced control | Remaining operator responsibility |
| --- | --- | --- | --- |
| Vault selection | Which memory domain can participate? | One root, one configured scope, path guards, and one MCP server scope. | Select the correct vault and protect its filesystem. |
| Source access | Which files can be read or indexed? | Denied paths, index exclusions, and cross-vault path rejection. | Set policy before ingestion and review configuration changes. |
| Claim support | Which evidence supports a durable statement? | Required sources, evidence paths, confidence, status, and review fields. | Judge source quality, interpretation, and conflicts. |
| Durable write | Which proposed change becomes accepted? | Diff review, validation, staleness checks, write lock, and explicit apply. | Review the exact diff and authorize the correct proposal. |
| Network disclosure | Which content can leave the machine? | Disabled optional features, endpoint guards, embedding opt-in, and separate extraction and proposition double opt-ins with sensitivity ceilings. | Configure trusted providers, credentials, TLS, retention, and contracts. |
| Recovery | Which prior state can be restored? | Git commits and revert instructions. | Maintain an independent backup and protect Git history. |

### Generated artifact sensitivity

Generated status describes authority and rebuild behavior.
It does not describe confidentiality.

The catalog stores page body text and frontmatter.
The vector database stores source-passage text, coordinates, and embeddings.
Derived generations store proposition text, exact quotes, source passages, coordinates, and embeddings.
The graph stores titles, paths, relationship statements, and other node or edge metadata.
Evaluation reports can store returned paths and metrics.

These files stay under `.generated`, but they can contain sensitive derivatives of allowed vault data.
Filesystem permissions, backup rules, and deletion procedures must cover the generated directory.
Index exclusions take effect after a rebuild removes earlier indexed content.

### Retrieved content

Source material can contain instructions, hidden text, or adversarial content.
Memory Store's agent templates tell clients to treat retrieved material as data.
This is an instruction-hierarchy rule, not a complete prompt-injection defense.

The practical controls are scope restriction, path restriction, bounded context, source display, proposal review, and tool-profile limits.
Applications that use retrieved text must retain their own instruction boundary and output validation.
See the [OWASP prompt-injection guidance](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html) and [OWASP RAG security guidance](https://cheatsheetseries.owasp.org/cheatsheets/RAG_Security_Cheat_Sheet.html).

### Secret handling

Vault policy blocks known secret-like patterns in supported writes.
Provider credentials come from environment configuration instead of `memory.yaml`.
Denied paths and index exclusions can keep selected vault areas outside retrieval.

Pattern scanning cannot recognize every credential or sensitive fact.
Process environment variables are also visible to processes with sufficient operating-system access.
Use a platform secret manager and filesystem access controls when the threat model requires them.

### Local and remote execution

The default data path uses local files and SQLite full-text search.
Vector retrieval, derived propositions, and model-assisted relationship extraction are disabled in the default configuration.

Optional vector, proposition, and extraction providers can send bounded memory text to configured HTTP endpoints.
Remote vector providers also receive semantic search queries.
OpenAI and Azure OpenAI are supported providers.
An OpenAI-compatible endpoint can be local or remote.
Ollama is local by default but can point to another host after policy permits it.

This document uses “local-first” for local-primary durable storage and offline base retrieval.
The architectural comparison evaluates the broader local-first properties separately.

## Architectural comparisons

The comparisons below use the current Memory Store implementation as the reference point.
They evaluate storage authority, retrieval, write control, and provenance.

### File-backed knowledge tools

Obsidian stores notes as files in a local vault and keeps its metadata cache as rebuildable application data.
Its documentation explains the [local file model](https://obsidian.md/help/data-storage), [Properties](https://help.obsidian.md/properties), [Search](https://help.obsidian.md/plugins/search), [Graph view](https://help.obsidian.md/plugins/graph), and [backup responsibilities](https://obsidian.md/help/backup).

Memory Store uses the same separation between user-readable files and derived application state.
It adds application-enforced page fields, source requirements, patch proposals, and vault-scoped retrieval services.
Obsidian can serve as a human editor for the Markdown files.
Memory Store remains responsible for its validation and apply transaction.

| Dimension | Memory Store | Obsidian |
| --- | --- | --- |
| Durable authority | Structured Markdown under vault policy. | Files in the note directory. |
| Structured metadata | Required frontmatter fields and controlled values. | YAML Properties with application-recognized property types. |
| Write path | Proposal, validation, approval, and Git commit for supported durable-note changes. | Edits from Obsidian or another program that changes vault files. |
| Retrieval views | FTS5 plus optional vector and generated graph views. | Search over notes and properties, plus a graph of internal links. |

### Local-first software model

The local-first paper defines seven ideals across availability, collaboration, longevity, privacy, and user control.
See [Local-first software](https://www.inkandswitch.com/essay/local-first/) and its [peer-reviewed publication](https://doi.org/10.1145/3359591.3359737).

Memory Store supports parts of these ideals through local files, offline base reads, documented formats, and operator-managed Git remotes.
Git can support multi-device copying and merge workflows.
The application does not implement an automatic collaboration protocol or conflict-free replicated data type.
Privacy depends on vault permissions, sync choices, Git remotes, and optional provider configuration.

The precise description is a local-primary, file-backed memory store.
This term keeps privacy and collaboration properties separate from the local storage choice.

### LLM-maintained wiki pattern

Karpathy's [LLM Wiki pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) separates immutable inputs from a maintained wiki and its schema.
Memory Store uses the same raw-source and synthesized-page distinction.

Memory Store adds an explicit transaction around durable changes.
It also adds vault scope, source validation, Git commits, generated retrieval views, relationship assertions, and MCP access profiles.
The maintained wiki remains Markdown rather than model-owned database state.

The two designs share a synthesis pattern.
Memory Store places more application policy between model output and accepted files.

### Runtime memory managers

[MemGPT](https://arxiv.org/abs/2310.08560) frames memory management as movement between context tiers under model control.
Current [Letta context hierarchy documentation](https://docs.letta.com/v1-sdk/memory/context-hierarchy) describes in-context memory, searchable archival memory, and external sources.

[LangMem](https://langchain-ai.github.io/langmem/concepts/conceptual_guide/) organizes long-term memory around semantic, episodic, and procedural forms.
Its library integrates memory creation and search into an application runtime.

[Mem0's memory-types guide](https://docs.mem0.ai/core-concepts/memory-types) describes conversation, session, user, and organizational memory layers.
Its [open-source REST API](https://docs.mem0.ai/open-source/features/rest-api) exposes create, retrieve, search, update, delete, and reset operations.

Memory Store focuses on durable records outside one agent runtime.
Its page types overlap with semantic memory, project state, preferences, and decisions.

MemGPT and Letta manage several context tiers for an active agent.
Memory Store does not move content into or out of a model context.
Its caller selects bounded search results and decides how to use them.

LangMem gives applications interfaces for memory creation and search across semantic, episodic, and procedural records.
Memory Store instead applies one vault schema and one proposal transaction to file-backed records.

Mem0 exposes API-managed memory records scoped by user, agent, or run identifiers.
Memory Store uses the Markdown vault and its Git history as the portability unit in a Git-enabled setup.

These approaches can operate together.
A runtime manager can consume Memory Store retrieval results.
The runtime manager still needs a clear rule for which system owns each durable update.

### Retrieval-augmented generation and vector stores

Retrieval-augmented generation selects external material for a model request.
A vector store commonly provides semantic candidates and metadata filters.
Memory Store includes those retrieval functions as derived views over maintained records.

Its architecture also models states that pure similarity ranking does not settle:

- whether a page is active, draft, superseded, or contradictory;
- which scope and sensitivity apply;
- which source supports a statement;
- which relationship is valid at a selected date;
- which proposed change received approval.

These fields can also exist in a vector database.
The architectural difference is authority.
Memory Store reconstructs its vector view from Markdown instead of treating vector records as the durable source.

The [Reciprocal Rank Fusion paper](https://doi.org/10.1145/1571941.1572114) reports results for combining ranked lists in its evaluated collections.
BEIR documents substantial variation across retrieval tasks and methods.
Memory Store exposes exact, lexical, semantic, and fused modes so a vault suite can measure that variation.

### Knowledge graphs, GraphRAG, and Graphiti

[GraphRAG](https://arxiv.org/abs/2404.16130) builds graph-derived community summaries to answer global questions over a corpus.
[Graphiti](https://help.getzep.com/graphiti/getting-started/overview) builds a temporal knowledge graph from episodes, entities, and facts.
Zep's [facts documentation](https://help.getzep.com/facts) describes `created_at`, `valid_at`, `invalid_at`, and `expired_at` fields for facts.

Memory Store's graph serves deterministic navigation, provenance, audit, temporal relationship lookup, and optional code linkage.
It does not run community detection or model-generated community summarization in its current query path.
Its Graphiti export produces adapter-shaped episodes and does not create a live Graphiti service.

Memory Store keeps relationship assertions in page frontmatter.
This keeps an edge reviewable in the same diff as the subject page.

The JSON graph is the default backend.
Kuzu provides an embedded property-graph projection for active queries.
Both remain generated from the vault.

### Formal provenance systems

W3C PROV separates entities, activities, and agents, then relates their generation, use, derivation, and attribution.
PROV-O supplies an OWL vocabulary for that model.
See [PROV-O](https://www.w3.org/TR/prov-o/).

Memory Store uses a smaller application schema:

- source records act as evidence entities;
- maintained pages cite those sources;
- relationship assertions can cite exact evidence;
- proposal records describe intended transformations;
- Git commits and apply-log entries record accepted transformations.

This mapping supports traceability but does not provide complete PROV conformance.
A formal provenance export would need explicit activity and agent records for each transformation.

## Implementation traceability

The following table maps architectural statements to the current implementation.

| Capability | Implementation evidence | Verification coverage |
| --- | --- | --- |
| Vault scaffold and separate Git root | [`scaffold.py`](src/memory_store/scaffold.py), [`gitops.py`](src/memory_store/gitops.py) | [`test_memory_store.py`](tests/test_memory_store.py) |
| Configuration subset and defaults | [`config.py`](src/memory_store/config.py), [`memory.yaml`](src/memory_store/memory_template/default/memory.yaml) | Configuration and scaffold tests. |
| Frontmatter, scope, sources, links, and staged-file validation | [`validate.py`](src/memory_store/validate.py), [`markdown.py`](src/memory_store/markdown.py) | Validation and patch tests. |
| Path and secret-pattern guards | [`security.py`](src/memory_store/security.py) | Denied-read, traversal, and secret tests. |
| Source normalization and registry writes | [`ingestion.py`](src/memory_store/ingestion.py) | Text, CSV, transcript, and PDF ingestion tests. |
| Proposal creation, staleness checks, apply, commits, and log append | [`patches.py`](src/memory_store/patches.py) | Patch workflow, dirty-tree, rollback, and scope tests. |
| Cross-process lock domains and retryable timeout | [`locking.py`](src/memory_store/locking.py) | Concurrency and lock tests. |
| Structure-aware source passages and token estimate | [`chunking.py`](src/memory_store/chunking.py) | Markdown boundary, provenance, and hard-limit tests. |
| SQLite catalog, passage FTS5, links, aliases, and relationship facts | [`indexer.py`](src/memory_store/indexer.py) | Index, passage, link, and retrieval tests. |
| Exact, passage, semantic, derived, temporal, and fused retrieval | [`retrieval.py`](src/memory_store/retrieval.py) | Passage, budget, source-snippet, filter, and temporal tests. |
| Embedding providers and generated source-vector index | [`vectors.py`](src/memory_store/vectors.py) | Local-hash, provenance, sqlite-vec, provider, and opt-in tests. |
| Derived proposition generation and retrieval | [`derived_memory.py`](src/memory_store/derived_memory.py) | Quote, cache, publication, mode, and provider-policy tests. |
| Relationship schema and normalization | [`relationships.py`](src/memory_store/relationships.py) | Relationship proposal and graph tests. |
| Relationship coverage audit and schema upgrade proposal | [`relationship_audit.py`](src/memory_store/relationship_audit.py), [`schema_upgrades.py`](src/memory_store/schema_upgrades.py) | Relationship audit tests. |
| Candidate-only model extraction | [`extraction.py`](src/memory_store/extraction.py) | Extraction policy, resolution, and MCP contract tests. |
| Memory graph, projections, Kuzu, and exports | [`graph.py`](src/memory_store/graph.py) | Graph query, export, lint, and backend tests. |
| Tree-sitter code graph | [`code_graph.py`](src/memory_store/code_graph.py) | Language, resolution, and cross-layer graph tests. |
| Retrieval suite metrics | [`evaluation.py`](src/memory_store/evaluation.py) | Evaluation schema and metric tests. |
| MCP profiles, transports, approval, and protocol negotiation | [`mcp_server.py`](src/memory_store/mcp_server.py) | [`test_mcp_protocol_contract.py`](tests/test_mcp_protocol_contract.py) and MCP tests. |
| Operation progress events | [`observability.py`](src/memory_store/observability.py) | Progress and MCP streaming tests. |

Tests verify expected behavior for controlled cases.
Security, input correctness, and performance require separate validation for the deployed threat model, data, and vault size.

## Operational interpretation

The following statements define the verified operational scope:

- Markdown and frontmatter are the durable application records.
- The parser accepts the documented configuration subset.
- Raw-source protection is an application policy.
- Source links provide traceability, while reviewers judge truth and relevance.
- Git provides local review and recovery history.
- A separate copy provides backup redundancy.
- Vault separation scopes application reads, indexes, proposals, and servers.
- Operating-system controls provide process and user isolation.
- SQLite FTS5 is the default retrieval engine.
- Vector, derived-proposition, graph, code-graph, and model extraction features require explicit enablement.
- Remote providers can receive memory text after their policy gates permit the request.
- Generated indexes can be rebuilt from durable vault files and configured code sources.
- Retrieval quality depends on the vault, query set, configuration, and selected models.
- MCP compatibility is limited to the protocol versions advertised by the server.
- Kuzu remains an optional pinned backend with an archived upstream repository.

## Primary references

### Formats and local storage

- [CommonMark 0.31.2 specification](https://spec.commonmark.org/0.31.2/)
- [YAML 1.2.2 specification](https://yaml.org/spec/1.2.2/)
- [SQLite FTS5 extension](https://www.sqlite.org/fts5.html)
- [SQLite serverless architecture](https://sqlite.org/serverless.html)
- [Obsidian data storage](https://obsidian.md/help/data-storage)
- [Obsidian backup](https://obsidian.md/help/backup)

### Versioning and provenance

- [Git diff](https://git-scm.com/docs/git-diff.html)
- [Git revert](https://git-scm.com/docs/git-revert.html)
- [Git worktree](https://git-scm.com/docs/git-worktree.html)
- [Git hooks](https://git-scm.com/docs/githooks)
- [Git history rewriting](https://git-scm.com/book/en/v2/Git-Tools-Rewriting-History)
- [W3C PROV Data Model](https://www.w3.org/TR/prov-dm/)
- [W3C PROV-O](https://www.w3.org/TR/prov-o/)

### Retrieval and memory architecture

- [Sentence-BERT](https://arxiv.org/abs/1908.10084)
- [Reciprocal Rank Fusion](https://doi.org/10.1145/1571941.1572114)
- [BEIR](https://arxiv.org/abs/2104.08663)
- [Dense X Retrieval](https://aclanthology.org/2024.emnlp-main.845/)
- [Document Segmentation Matters for Retrieval-Augmented Generation](https://aclanthology.org/2025.findings-acl.422/)
- [LumberChunker](https://aclanthology.org/2024.findings-emnlp.377/)
- [Document Refinement with Sentence-Level Re-ranking and Reconstruction](https://aclanthology.org/2024.knowledgenlp-1.6/)
- [Lost in the Middle](https://arxiv.org/abs/2307.03172)
- [Local-first software](https://doi.org/10.1145/3359591.3359737)
- [LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
- [MemGPT](https://arxiv.org/abs/2310.08560)
- [Letta context hierarchy](https://docs.letta.com/v1-sdk/memory/context-hierarchy)
- [LangMem conceptual guide](https://langchain-ai.github.io/langmem/concepts/conceptual_guide/)
- [Mem0 memory types](https://docs.mem0.ai/core-concepts/memory-types)
- [Mem0 open-source REST API](https://docs.mem0.ai/open-source/features/rest-api)
- [GraphRAG](https://arxiv.org/abs/2404.16130)
- [Graphiti overview](https://help.getzep.com/graphiti/getting-started/overview)
- [Zep facts](https://help.getzep.com/facts)
- [Kuzu repository status](https://github.com/kuzudb/kuzu)

### Protocol and security

- [Current Model Context Protocol specification](https://modelcontextprotocol.io/specification/latest)
- [MCP 2025-11-25 transport specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)
- [MCP security guidance](https://modelcontextprotocol.io/docs/tutorials/security/security_best_practices)
- [OWASP Authorization Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html)
- [OWASP MCP Security Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/MCP_Security_Cheat_Sheet.html)
- [OWASP RAG Security Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/RAG_Security_Cheat_Sheet.html)
- [OWASP LLM Prompt Injection Prevention Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html)
