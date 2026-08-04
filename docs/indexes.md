# Generated Indexes

Generated indexes make retrieval faster and richer, but they are not durable memory. Markdown files and YAML frontmatter remain the source of truth.

All generated artifacts live under `.generated/` and should stay out of Git. Query paths check source fingerprints and rebuild a missing or stale catalog, vector index, or graph index before searching it. The explicit `check`, `doctor`, and `rebuild` commands remain available for diagnosis and maintenance.

## Upgrade An Existing Vault

First follow the [existing-vault upgrade checklist](quickstart.md#upgrade-an-existing-vault)
to update the tool and agent integrations. An existing vault does not need to
be scaffolded again. Validate its durable Markdown and rebuild only the enabled
generated layers:

```sh
mem validate --vault <vault>
mem index rebuild --vault <vault>
mem vector rebuild --vault <vault>
mem graph rebuild --vault <vault>
mem doctor --vault <vault> --offline
```

Skip the vector or graph rebuild when that layer is disabled. Older two-field relationships remain valid and receive deterministic IDs at index time.

Existing pages also remain valid without `relationship_review`. No page rewrite is required for tool compatibility.

Before review metadata backfill, create and review the optional schema-only proposal:

```sh
mem graph relationship-audit --vault <vault> \
  --propose-schema-upgrade --json
```

Apply that proposal only after explicit approval. Then use the [relationship enrichment workflow](relationship-enrichment.md) for one-page reviews.

Use `mem graph relationships --vault <vault> --missing-details --json` to find possible assertion enrichment. Do not invent qualifiers from existing link names.

New configuration sections are optional. For example, extraction remains disabled in an older `memory.yaml` until the user runs `mem graph extraction configure`. Rebuilding `.generated/` does not change durable notes, pending proposals, or Git history.

## Base Search

Every vault can use the base SQLite index:

```sh
mem index rebuild --vault <vault>
mem index check --vault <vault>
mem search "project decision" --vault <vault> --json
```

This creates:

```text
.generated/indexes/catalog.sqlite
.generated/indexes/backlinks.json
```

SQLite full-text search is the default because it is local, embedded, fast, and does not require a model download.

## Search Modes

`mem search` supports:

| Mode | What it does |
|---|---|
| `auto` | Exact, full-text, relationship/entity, temporal, and enabled vector signals. |
| `hybrid` | Lexical, relationship/entity, temporal, and vector rankings combined with reciprocal rank fusion. |
| `exact` | Title, path, and ID matching. |
| `full-text`, `fulltext`, `fts`, `lexical` | SQLite FTS matching. |
| `semantic`, `vector` | Vector-only retrieval. |

Search results include paths, titles, snippets, frontmatter metadata, warnings, source paths, best-effort `source_snippets`, and bounded `matched_facts` when a relationship assertion contributed to the match. Each matched assertion is labeled `kind: structural` or `kind: fact` so a link without a reviewed statement is not mistaken for an evidence-backed claim.

Use `--knowledge-only` for normal durable-page recall. This filter keeps cited raw excerpts and removes raw pages from top-level results.

The filter is optional. Existing callers keep the complete indexed corpus when they omit it.

Hybrid search uses reciprocal rank fusion rather than adding incompatible FTS and cosine scores. Results include lexical, semantic, fact/entity, and temporal rank metadata so the fused order remains inspectable. Relationship facts that are active today are preferred for an ordinary query. Use `--as-of YYYY-MM-DD` for an explicit historical relationship lookup.

### Bound Retrieval

`memory.yaml` controls how much evidence one search returns. The defaults keep normal lookups small enough to read and leave room for the task at hand:

```yaml
retrieval:
  default_limit: 5
  max_limit: 20
  candidate_multiplier: 3
  context_max_chars: 6000
  snippet_chars: 240
  source_path_limit: 4
  source_snippet_limit: 1
  source_snippet_chars: 360
  fact_limit_per_result: 2
  fact_statement_chars: 240
  related_per_result: 2
  related_limit: 8
```

`default_limit` is the usual result count and `max_limit` is the hard ceiling accepted by `mem search` and `memory_search`. `candidate_multiplier` controls how many internal candidates are ranked before the final result list is selected. `context_max_chars` limits result snippets, source excerpts, and matched fact statements together; it does not cap the vault or an explicit `mem read` call. The remaining values bound individual snippets, facts, cited source paths, and graph-related pages.

Use `--explain` when tuning a search. Its `retrieval` section reports the configured budget and the number of snippet characters returned.

## Semantic Vector Search

Vector search is useful when the wording in the query does not match the wording in the note. It can help find conceptually related memory, but it should not be treated as truth by itself.

Run the `uv tool install` commands in this document from the `memory-store` checkout. They update the installed `mem` tool; they do not modify a vault.

The default local stack is:

- `sqlite-vec` as the preferred vector backend.
- SentenceTransformers with a cached local model as the local embedding provider.
- `BAAI/bge-small-en-v1.5` as the default embedding model.

Install vector extras:

```sh
uv tool install ".[vector]" --force
```

For development from a checkout:

```sh
uv sync --extra vector --group dev
```

Enable vector search for one vault:

```sh
mem vector model install BAAI/bge-small-en-v1.5
mem vector enable --vault <vault>
```

Build and search:

```sh
mem vector rebuild --vault <vault>
mem vector search "memory boundary between work and personal context" --vault <vault> --json
mem search "memory boundary between work and personal context" --vault <vault> --mode hybrid --json
```

Check and inspect:

```sh
mem vector doctor --vault <vault>
mem vector stats --vault <vault>
mem vector wipe --vault <vault>
```

To require cache-only model loading in a shell:

```sh
MEMORY_LOCAL_ONLY=1 mem vector rebuild --vault <vault>
```

PowerShell:

```powershell
$env:MEMORY_LOCAL_ONLY = "1"
mem vector rebuild --vault <vault>
```

Generated MCP configs set `MEMORY_LOCAL_ONLY=1`. Install the model once before starting MCP vector search; if it is missing from the cache, local-only search fails with the install command instead of downloading during a request.

The vector command creates:

```text
.generated/indexes/vector.sqlite
.generated/indexes/vector_chunks.json
.generated/indexes/vector-manifest.json
```

If `sqlite-vec` is unavailable, the index still stores embeddings in portable SQLite and falls back to local Python cosine search. That fallback is slower but keeps the feature local and inspectable.

Reviewed relationship statements are indexed as `relationship` chunks beside ordinary `document` chunks. Each carries its `relationship_id`, page scope, type, status, and sensitivity. Older vector artifacts are disposable: a schema mismatch is detected and rebuilt automatically.

## Retrieval Evaluation

Use a labeled JSON suite before changing ranking, chunking, filters, or context limits:

```json
{
  "cases": [
    {
      "query": "current deployment dependency",
      "expected_paths": ["wiki/projects/deployment.md"],
      "forbidden_paths": ["wiki/projects/unrelated.md"],
      "mode": "hybrid",
      "limit": 5,
      "as_of": "2026-07-21"
    }
  ]
}
```

Run it with:

```sh
mem evaluate retrieval --vault <vault> --suite retrieval-suite.json --json
```

Reports include recall at k, reciprocal rank, forbidden-path leakage, returned context size, and duration. `--output nightly/report.json` writes only below `.generated/reports/`.

### Offline Smoke Tests

For tests, demos, or environments where you do not want to download an embedding model, use the deterministic local hash embedder:

```sh
mem vector enable --vault <vault> --backend sqlite --embedder local-hash --dimensions 384
mem vector rebuild --vault <vault>
```

`local-hash` is not real semantic search. It exists so the vector pipeline can be tested without network access or model downloads.

## Embedding Providers

The default provider is local SentenceTransformers. Endpoint providers are available when a user explicitly selects them.

| Embedder | Endpoint | Remote policy |
|---|---|---|
| `sentence-transformers` | local model process | Always local. |
| `ollama` | `OLLAMA_BASE_URL`, default `http://127.0.0.1:11434` | Localhost allowed by default. |
| `openai-compatible` | `OPENAI_COMPATIBLE_BASE_URL` | Remote requires opt-in. |
| `openai` | `OPENAI_BASE_URL`, default `https://api.openai.com/v1` | Remote requires opt-in. |
| `azure-openai` | `AZURE_OPENAI_ENDPOINT` | Remote requires opt-in. |

Copy the example environment file before using endpoint providers:

```sh
cp .env.example .env
```

On Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

Enable a local Ollama embedding endpoint:

```sh
mem vector enable --vault <vault> --embedder ollama --model embeddinggemma
mem vector rebuild --vault <vault>
```

Enable a generic local OpenAI-compatible endpoint:

```sh
mem vector enable --vault <vault> --embedder openai-compatible --model <model-name>
mem vector rebuild --vault <vault>
```

Hosted providers require explicit opt-in because embedding a vault sends source text to that provider:

```sh
MEMORY_STORE_ALLOW_REMOTE_EMBEDDINGS=true mem vector rebuild --vault <vault>
```

Or set this in `memory.yaml`:

```yaml
retrieval:
  vector:
    allow_remote: true
```

Do not commit `.env`. The repository includes `.env.example` only.

## Graph Queries

Graph queries are useful when you care about relationships: which pages cite a source, which decision supersedes another decision, which facts connect two pages, which file defines a function, which symbol calls another symbol, and what is near an entity in the local graph.

Enable and build:

```sh
mem graph enable --vault <vault>
mem graph rebuild --vault <vault>
mem graph check --vault <vault>
```

Query relationships:

```sh
mem graph related wiki/concepts/example.md --vault <vault> --depth 1 --layer memory --json
mem graph find "Service.run" --vault <vault> --type method --layer code --json
mem graph path wiki/decisions/old.md wiki/decisions/new.md --vault <vault> --layer memory --json
mem graph insights --vault <vault> --layer memory --json
mem graph temporal --vault <vault> --json
mem graph lint --vault <vault> --json
```

`memory.yaml` selects the graph layer used when `--layer` is omitted:

```yaml
retrieval:
  graph:
    default_layer: memory
```

Use `memory` for vault pages, sources, owners, aliases, and content facts. Use `code` for an attached source-code graph. Use `all` only when you intentionally want both layers in one result. The default `memory` layer prevents a large code graph from dominating ordinary vault queries.

Export:

```sh
mem graph export --vault <vault> --format json
mem graph export --vault <vault> --format graphml
mem graph export --vault <vault> --format graphiti
```

Select a graph layer and role projection when a complete export is too noisy:

```sh
mem graph export --vault <vault> --format graphml \
  --layer memory --projection knowledge --active-only
```

Layers select `memory`, `code`, or `all`. Projections select these node roles:

| Projection | Included roles |
|---|---|
| `knowledge` | Durable knowledge pages and generated identity nodes |
| `provenance` | Knowledge pages and raw evidence |
| `audit` | Indexed audit nodes and their direct knowledge context |
| `code` | Attached code nodes |
| `all` | All graph roles |

The `--active-only` option removes inactive assertion edges from the export. It does not change durable records.

Export keeps its prior default when these options are absent. The default uses all layers, all roles, and includes inactive assertions.

Create a bounded, page-centered Obsidian Canvas when a global export is unnecessary:

```sh
mem graph canvas wiki/projects/example.md --vault <vault> \
  --depth 2 --limit 50 --projection knowledge
```

See [Graph visualization](graph-visualization.md) for projection choices, native Obsidian filters, and overwrite rules.

The graph command creates:

```text
.generated/indexes/graph.json
.generated/indexes/graph-nodes.jsonl
.generated/indexes/graph-edges.jsonl
```

### Typed Relationships And Content Facts

The generated graph is a directed property graph. A Markdown page is the subject, `predicate` is the relationship type, and `target` identifies another page by frontmatter `id` or vault-relative path:

```yaml
relationships:
  - predicate: HAS_DECISION
    target: wiki/decisions/cache-policy.md
  - relationship_id: rel_cache_policy_budget
    predicate: DEPENDS_ON
    target: project_agent_memory
    statement: The cache policy depends on the Agent Memory project budget.
    evidence: raw/imports/planning-review.md
    confidence: high
    valid_from: 2026-07-21
    recorded_at: 2026-07-21
    status: active
```

The first relationship is a structural link. The second is a content-level fact. It records what the edge means, where the evidence lives, how certain it is, when it was recorded, and when it became valid. `valid_to`, `status`, and `supersedes` preserve changes without deleting history. Validity intervals are half-open: `valid_from` is included and `valid_to` is excluded.

Existing two-field relationships do not need migration. The index projects a deterministic `relationship_id` until an approved update persists one in Markdown.

Page-level `relationship_review` records review coverage. It does not require a minimum relationship count:

```yaml
relationship_review:
  status: linked
  reviewed_at: 2026-08-04
  reason: Reviewed the page and its direct sources.
```

Use `linked` after a complete review finds supported relationships. Use `no_supported_relationship` when that review finds none.

Use `pending` with `reviewed_at: null` when work remains. Legacy pages can omit the complete block.

The structured proposal command accepts a simple relationship without hand-writing YAML:

```sh
mem propose-note --vault <vault> --title "Cache policy" --type decision \
  --content "Use bounded local caching." \
  --relationship IS_FOR=wiki/projects/agent-memory.md
```

For a content-level fact, use the detailed JSON form. When `--evidence` is supplied, the writer creates a raw evidence page and attaches it to a new detailed relationship that does not already name an evidence path:

```sh
mem propose-note --vault <vault> --title "Cache policy" --type decision \
  --content "Use bounded local caching." \
  --evidence "The planning review approved this dependency." \
  --relationship-json '{"predicate":"DEPENDS_ON","target":"wiki/projects/agent-memory.md","statement":"The cache policy depends on the Agent Memory project budget.","confidence":"high","valid_from":"2026-07-21"}'
```

`memory_propose_note` exposes the same `relationships` objects over MCP. A relationship object accepts `predicate`, `target`, `statement`, `evidence`, `confidence`, `valid_from`, and `valid_to`.

Predicates use `UPPER_SNAKE_CASE`. Prefer a specific directional verb phrase such as `DEPENDS_ON`, `IMPLEMENTS`, or `IS_FOR`; use `RELATED_TO` only when the more precise relationship is genuinely unknown. The graph linter warns when a documented fact uses `RELATED_TO` or lacks a vault-local raw evidence path.

Use a direct relationship for one fact between two things. When a claim needs several participants, competing sources, or its own review history, create a normal Markdown page for the claim, decision, or event and link that page to each participant. This keeps the graph readable and keeps the fuller explanation in Markdown.

The graph does not infer or apply durable facts from arbitrary prose automatically. Optional extraction returns candidates from one raw evidence page, requires a verbatim supporting quote, and resolves targets only to existing pages. A separate proposal step creates the reviewable diff.

Inspect and update assertions by stable id:

```sh
mem graph relationships --vault <vault> --missing-details --json
mem graph relationship <relationship-id> --vault <vault> --json
mem graph propose-relationship --vault <vault> \
  --source wiki/projects/example.md \
  --operation update \
  --match-id <relationship-id> \
  --statement "The project depends on the release service." \
  --evidence-path raw/imports/release-review.md \
  --confidence high
```

The last command creates a patch proposal; it does not edit Markdown or Kuzu. After approval, `mem apply-patch` updates Markdown and rebuilds enabled indexes. Never edit `.generated/` or Kuzu directly.

Optional local extraction can prepare candidates or one bulk proposal:

```sh
mem graph extraction configure --vault <vault> --provider ollama --model qwen3:4b
mem graph extract-relationships --vault <vault> \
  --source raw/imports/planning-review.md \
  --subject wiki/projects/example.md \
  --json
mem graph extract-relationships --vault <vault> \
  --source raw/imports/planning-review.md \
  --subject wiki/projects/example.md \
  --propose --json
```

Review unresolved entities and conflicts before using `--propose`. By default, the command refuses a partial proposal. `--allow-partial` is an explicit override for proposing only resolved candidates.

Existing frontmatter remains valid and compiles to typed predicates:

| Durable field | Generated predicate |
|---|---|
| `sources` | `CITES` |
| `related_pages` on a source | `EVIDENCE_FOR` |
| `related_pages` on other pages | `RELATED_TO` |
| `owners` | `OWNED_BY` |
| `aliases` | `HAS_ALIAS` |
| `supersedes` | `SUPERSEDES` |
| `superseded_by` | `SUPERSEDED_BY` |
| Markdown and wiki links | `LINKS_TO` |

When a source's `related_pages` entry is the reverse of a page's `sources` citation, the graph keeps the `CITES` edge and omits the redundant inverse edge. The Markdown remains unchanged.

Each generated edge includes `edge_id`, `source`, `predicate`, and `target`. Explicit assertions also expose `relationship_id`. Content-level edges preserve `statement`, `evidence`, `confidence`, `valid_from`, `valid_to`, `recorded_at`, `status`, and `supersedes` in JSON, GraphML, and Kuzu. The lowercase `type` field remains extraction metadata for compatibility, and `source_field` records which Markdown field produced the edge.

`mem graph insights` reports central nodes, orphan nodes, and highly cited sources. `mem graph temporal` writes dated events from frontmatter fields such as `created`, `updated`, `last_verified`, and `review_after`.

`mem graph lint` reports review candidates for likely duplicate entities and graph relationship issues. It looks for repeated titles and aliases, very similar page titles, one-way `related_pages`, missing supersession reciprocals, source citations that point at non-source pages, fact edges without evidence or confidence, duplicate assertion ids, overlapping validity intervals, and generic fact predicates. Its `relationship_inventory` separates structural links from evidence-backed facts, and `enrichment_candidates` lists bare explicit edges without treating all of them as errors. It writes a generated report to:

```text
.generated/reports/graph-lint-report.json
```

The lint report is advisory. It does not merge entities or rewrite memory.

`mem graph relationship-audit` measures page review coverage and relationship quality. It also reports source problems and pending-patch conflicts.

The audit is read-only unless `--propose-schema-upgrade` is supplied. That option creates a schema proposal and never applies it.

Generate a bounded agent prompt for one page:

```sh
mem graph relationship-audit --vault <vault> --max-pages 1 --prompt
```

Semantic similarity can help the agent find candidates. It does not supply evidence and cannot justify a durable fact.

The `graphiti` export writes a generated JSON adapter under `.generated/graph/`. It is meant for experimentation with temporal graph memory ideas, not as canonical storage.

### Content-level code graph

The optional code graph indexes entities inside source files rather than treating a repository or Markdown page as one opaque node. Install its parsers, then attach a machine-local repository:

```sh
uv tool install ".[code-graph]" --force

mem graph code-index <repository> --vault <vault> --id example \
  --include src \
  --language python \
  --language java \
  --language javascript \
  --language cpp
```

`--include` is repeatable. Use it to avoid generated data, vendored dependencies, build output, and unrelated subtrees. The indexer also ignores common generated directories and files above the configured size limit. Repository paths are stored only in the disposable local descriptor under `.generated/graph/code-sources.json`; graph nodes use the repository id and repository-relative paths.

The generated ontology is deliberately small:

| Subject | Predicate | Object | Evidence |
|---|---|---|---|
| repository | `HAS_FILE` | file | configured source boundary |
| file or containing symbol | `DEFINES` | class, function, or method | syntax tree |
| callable symbol | `CALLS` | callable symbol | conservative local resolution |
| class or interface | `EXTENDS` / `IMPLEMENTS` | indexed type | declared inheritance |
| memory page | `REFERENCES_CODE` | file or symbol | exact backticked path or unambiguous symbol |

Every code node records its repository, relative path, language, kind, qualified name, signature, and source range where applicable. Generated edges record their extraction source, resolution method, confidence, and evidence location.

Tree-sitter proves syntax, not compiler semantics. `DEFINES`, `EXTENDS`, and `IMPLEMENTS` come directly from parsed declarations. `CALLS` is emitted only for an exact scope/file match or a unique repository-local symbol; unresolved or overloaded calls are counted but omitted. A future SCIP importer can supply compiler-resolved cross-file and cross-repository references without changing the graph ontology.

Exact code references in durable Markdown create `REFERENCES_CODE`; they do not automatically become `IMPLEMENTS_FEATURE`. Semantic claims such as `IMPLEMENTS_FEATURE`, `DECISION_GOVERNS_SYMBOL`, or `TESTS_FEATURE` should retain evidence and pass through the normal proposal/review workflow instead of being inferred from co-occurrence alone.

Useful queries:

```sh
mem graph code-list --vault <vault> --json
mem graph find "GameServer" --vault <vault> --repository example --layer code --json
mem graph related "code:file:example:src/service.py" --vault <vault> --layer code --json
mem graph code-remove example --vault <vault> --json
```

Kuzu exposes the same predicates as relationship tables:

```cypher
MATCH (file:Node)-[:DEFINES]->(symbol:Node)
WHERE file.path = 'src/service.py'
RETURN symbol.kind, symbol.qualified_name, symbol.start_line;

MATCH (caller:Node)-[:CALLS]->(callee:Node)
RETURN caller.qualified_name, callee.qualified_name;
```

Python users who want NetworkX can install the graph extra and load the generated graph:

```python
from memory_store.graph import to_networkx

graph = to_networkx("<vault>")
```

## Graph Backends

The built-in `json` backend is dependency-free and remains the default:

```sh
mem graph enable --vault <vault> --backend json
mem graph rebuild --vault <vault>
mem graph check --vault <vault>
```

Kuzu is an optional embedded local query backend. It is active when selected in `memory.yaml`; graph rebuilds refresh its database and graph query commands use the selected backend. It does not require a separate graph server.

Each predicate becomes a Kuzu relationship table, so Cypher can match the semantic type directly:

```cypher
MATCH (decision:Node)-[:IS_FOR]->(project:Node)
RETURN decision.title, project.title;
```

Content-level relationship properties are available on the edge itself:

```cypher
MATCH (decision:Node)-[edge:DEPENDS_ON]->(project:Node)
RETURN decision.title, project.title, edge.statement, edge.evidence,
       edge.confidence, edge.valid_from, edge.valid_to;
```

Page kinds remain available as the node `type` property, such as `decision`, `project`, and `source`.

Install graph database extras:

```sh
uv tool install ".[graph-db]" --force
```

Enable and check Kuzu:

```sh
mem graph enable --vault <vault> --backend kuzu
mem graph rebuild --vault <vault>
mem graph check --vault <vault>
mem graph related wiki/projects/example.md --vault <vault> --json
```

The generated Kuzu database path is:

```text
.generated/graph/kuzu/
```

The JSON graph remains an inspectable built-in artifact. Kuzu storage is also disposable and can be recreated from Markdown; neither backend is canonical memory. `mem graph export --vault <vault> --format kuzu` remains available when an explicit generated Kuzu export is needed.

## Installer Support

The guided installer can enable vector and graph features:

```sh
mem install
```

Both features are opt-in. A user can start with plain Markdown, Git, and SQLite FTS, then enable vector or graph retrieval later.

## Optional Extras

| Extra | Install command | Use when |
|---|---|---|
| `vector` | `uv tool install ".[vector]" --force` | You want SentenceTransformers embeddings and `sqlite-vec` acceleration. |
| `graph` | `uv tool install ".[graph]" --force` | You want Python graph-analysis dependencies for external scripts over exported graph JSON. |
| `graph-db` | `uv tool install ".[graph-db]" --force` | You want Kuzu as the active embedded graph query backend or as an export target. |
| `all-local` | `uv tool install ".[all-local]" --force` | You want all optional local retrieval dependencies. |
