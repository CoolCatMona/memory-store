# Generated retrieval indexes

Memory Store derives search indexes from vault Markdown and YAML frontmatter. Markdown remains the durable record for pages, sources, relationships, and review state.

Generated retrieval files live below `.generated/`. Remove or rebuild them without changing the durable record.

Search and graph query paths compare stored source hashes with the current files. They rebuild a missing, invalid, or stale index before the query.

Index rebuilds do not run `mem validate` first. Run validation before a rebuild when schema correctness is part of the check.

```sh
mem validate --vault <vault>
mem index rebuild --vault <vault>
mem index check --vault <vault>
```

A passing index check confirms artifact structure and source coverage. Vault validation confirms the Markdown schema and policy rules.

## Retrieval architecture

Memory Store separates durable records from three derived retrieval layers:

| Layer | Representation | Main query signal | Source authority |
|---|---|---|---|
| Catalog | SQLite tables and FTS5 tables | substring, token, metadata, relationship fact, and date | Markdown and frontmatter |
| Vector | SQLite embeddings with optional `sqlite-vec` table | cosine similarity | Markdown and frontmatter |
| Graph | JSON property graph with optional Kuzu database | adjacency, path, type, and relationship properties | Markdown, frontmatter, and configured code files |

This design gives each query method a specific role. Lexical search finds shared terms, vector search finds similar wording, and graph search follows explicit connections.

The combined search path ranks each signal separately. It then fuses ranked lists instead of comparing unrelated raw scores.

The catalog uses [SQLite FTS5](https://www.sqlite.org/fts5.html). FTS5 supplies token matching and the BM25 rank used by the implementation.

Multi-signal search uses Reciprocal Rank Fusion with a rank constant of 60. The method comes from the [original RRF paper](https://cormack.uwaterloo.ca/cormacksigir09-rrf.pdf).

## Catalog index

The base catalog requires Python and a SQLite build with FTS5:

```sh
mem index rebuild --vault <vault>
mem index check --vault <vault>
mem search "project decision" --vault <vault> --json
```

The rebuild creates:

```text
.generated/indexes/catalog.sqlite
.generated/indexes/backlinks.json
```

### Indexed files

The catalog reads these Markdown locations:

- `index.md`
- `log.md`
- `wiki/**/*.md`
- `raw/**/*.md`

It skips files named `README.md`. It also skips each configured denied or excluded path prefix.

`access.denied_paths` blocks direct Memory Store reads. `access.excluded_from_index` removes paths from catalog, vector, graph, and search results.

The default template puts the same prefixes in both lists. Keep this alignment when you add a sensitive area.

The indexer reads available frontmatter and body text. Missing values use these index fallbacks:

- `id` uses the vault-relative path.
- `type` uses `note`.
- `scope` uses the configured vault scope.
- `title` uses the Markdown title resolver.

These fallbacks make retrieval possible. They do not make an invalid page pass `mem validate`.

### Catalog data

`catalog.sqlite` stores these record groups:

- document metadata and body text;
- aliases;
- resolved, unresolved, and ambiguous links;
- source-page metadata in the catalog `sources` table;
- explicit relationship assertions;
- FTS5 tables for documents and relationship assertions.

Link resolution gives an exact vault path priority. Relative Markdown links resolve from the source page directory.

Bare wiki links resolve by basename and title only when the combined match is unique. Ambiguous and unresolved links remain diagnostic records.

`backlinks.json` contains generated reverse-link data. It can be rebuilt from the indexed Markdown.

## Search modes

`mem search` and `memory_search` accept these modes:

| Mode | Signals used |
|---|---|
| `exact` | Case-insensitive substring search over title, path, ID, and alias |
| `full-text`, `fulltext`, `fts`, `lexical` | Exact candidates, document FTS, relationship FTS, and date ranking |
| `auto` | Full-text signals plus vector results when vector search is enabled |
| `hybrid` | The same signals as `auto` |
| `semantic`, `vector` | Vector results only |

The `exact` name refers to the selected fields. Its SQL match uses `%query%`, so it also returns substring matches.

FTS converts alphanumeric query terms into an `OR` expression. SQLite BM25 orders the matching documents and assertions.

`auto` and `hybrid` currently select the same signals. When vector search is enabled, their result metadata uses the `hybrid` label.

When more than one ranked list has results, search uses RRF. One available list keeps its native ordering.

Vector-only modes return a warning and no results when vector search is disabled.

### Relationship and date signals

Relationship assertions with matching predicates, targets, titles, aliases, or statements can return their source page.

Each returned assertion has `kind: structural` or `kind: fact`. A fact has a non-empty `statement`.

An ordinary query prefers assertions active on the current UTC date. Current status excludes `superseded`, `expired`, and `contradicted` assertions.

Use an explicit date for a dated query:

```sh
mem search "deployment dependency" --vault <vault> --as-of 2026-08-05 --json
```

Validity intervals are half-open. `valid_from` includes its date, and `valid_to` excludes its date.

### Result filtering

Search always filters by the configured vault scope. It also removes denied and excluded paths before it returns results.

Metadata filters support `type`, `status`, and `sensitivity`.

`--knowledge-only` selects these page types:

- `concept`
- `contradiction`
- `decision`
- `person`
- `preference`
- `project`
- `question`
- `summary`
- `system`

This filter affects top-level results. A selected page can still return bounded excerpts from its cited raw sources.

### Result structure

Each result can include:

- path, ID, title, type, status, confidence, and sensitivity;
- a body snippet;
- cited source paths and source snippets;
- matched relationship facts;
- lexical, semantic, fact, and date ranks;
- page-specific warnings.

The response also includes bounded related pages and combined warnings.

Use `--explain` to inspect freshness, candidate counts, selected signals, and context use:

```sh
mem search "project decision" --vault <vault> --explain --json
```

## Bound retrieval

`memory.yaml` controls the size of one search response:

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

`default_limit` sets the result count when the caller omits a limit. `max_limit` is the accepted result ceiling.

`candidate_multiplier` increases the internal candidate count before final ranking. It does not increase the returned result count.

`context_max_chars` counts result snippets, source excerpts, and fact statements. It excludes metadata and an explicit `mem read` response.

The other values limit each evidence type. `--explain` reports the configured budget and the returned context count.

## Index freshness

The catalog records a SHA-256 hash for each indexed file. `mem index check` compares those records with the current indexable files.

Search rebuilds the catalog when the check reports missing files, removed files, changed hashes, schema differences, or database errors.

Vector and graph manifests store their own source hashes and configuration. Their query paths follow the same rebuild pattern.

Each retrieval layer uses a separate cross-process lock. A query and rebuild in the same layer run one at a time.

## Retrieval evaluation

A retrieval suite records expected and forbidden result paths for named queries:

```json
{
  "cases": [
    {
      "query": "current deployment dependency",
      "expected_paths": ["wiki/projects/deployment.md"],
      "forbidden_paths": ["wiki/projects/unrelated.md"],
      "mode": "hybrid",
      "limit": 5,
      "as_of": "2026-08-05"
    }
  ]
}
```

Run the suite:

```sh
mem evaluate retrieval --vault <vault> --suite retrieval-suite.json --json
```

The report includes recall at k, reciprocal rank, forbidden-path leakage, returned context size, and duration.

An output file must stay below `.generated/reports/`:

```sh
mem evaluate retrieval --vault <vault> --suite retrieval-suite.json \
  --output .generated/reports/retrieval.json --json
```

Use a suite that represents real vault questions. The metrics describe only the labeled cases in that suite.

## Vector index

Vector retrieval embeds indexed document chunks and relationship statements. It compares the query vector with stored vectors by cosine similarity.

Install the vector dependencies from the Memory Store checkout:

```sh
uv tool install ".[vector]" --force
```

For checkout development:

```sh
uv sync --extra vector --group dev
```

The default vector configuration uses:

- backend `sqlite-vec`;
- embedder `sentence-transformers`;
- model `BAAI/bge-small-en-v1.5`;
- 384 dimensions;
- a 1,200-character soft chunk target.

Install the model, enable the layer, and build it:

```sh
mem vector model install BAAI/bge-small-en-v1.5
mem vector enable --vault <vault>
mem vector rebuild --vault <vault>
mem vector doctor --vault <vault>
```

Search the vector layer directly or through combined retrieval:

```sh
mem vector search "boundary between work and personal context" --vault <vault> --json
mem search "boundary between work and personal context" --vault <vault> --mode hybrid --json
```

### Vector configuration

`mem vector enable` writes a new `retrieval.vector` mapping. It preserves only the prior `chunk_chars` value.

Set additional values, such as `allow_remote`, after this command:

```yaml
retrieval:
  enable_vector: true
  vector:
    backend: sqlite-vec
    embedder: sentence-transformers
    model: BAAI/bge-small-en-v1.5
    dimensions: 384
    chunk_chars: 1200
    allow_remote: false
```

Supported storage backends are `sqlite` and `sqlite-vec`.

The `sqlite` backend stores vectors as JSON in SQLite. Search loads them and computes cosine similarity in Python.

The `sqlite-vec` backend also creates a `vec0` virtual table when the extension loads. Search uses that table for nearest-neighbor queries.

If the extension cannot load, the portable SQLite rows remain available. The manifest records `sqlite_vec: false`, and search uses Python cosine similarity.

See the [sqlite-vec project](https://github.com/asg017/sqlite-vec) for extension behavior and platform support.

### Vector chunks and artifacts

Vector rebuild creates:

```text
.generated/indexes/vector.sqlite
.generated/indexes/vector_chunks.json
.generated/indexes/vector-manifest.json
```

Body text splits at blank lines. The chunk size is a soft target because one long paragraph remains one chunk.

Each explicit relationship with a statement becomes a separate relationship chunk. The text includes source title, predicate, target, and statement.

`vector_chunks.json` stores chunk metadata and hashes without chunk text. `vector.sqlite` stores the text, metadata, embedding JSON, and optional `vec0` rows.

The manifest records schema version, provider, model, dimensions, backend, chunk count, configuration, and source hashes.

`mem vector doctor` checks provider configuration and dependencies. `mem vector stats` reports stored chunk and document counts.

`mem vector wipe` removes the three generated vector files. It leaves `memory.yaml` unchanged.

### Embedding providers

| Embedder | Default endpoint or process | Remote permission |
|---|---|---|
| `sentence-transformers` | local Python model | Endpoint permission does not apply |
| `local-hash` | local deterministic test function | Endpoint permission does not apply |
| `ollama` | `http://127.0.0.1:11434` | Loopback works without remote permission |
| `openai-compatible` | `http://127.0.0.1:8000/v1` | A non-loopback URL needs permission |
| `openai` | `https://api.openai.com/v1` | Needs remote permission |
| `azure-openai` | `AZURE_OPENAI_ENDPOINT` | Needs remote permission |

Provider API references describe their input and response forms:

- [Ollama embed API](https://docs.ollama.com/api/embed)
- [OpenAI embeddings API](https://developers.openai.com/api/reference/resources/embeddings/methods/create)
- [Azure OpenAI embeddings reference](https://learn.microsoft.com/en-us/rest/api/aifoundry/azureopenai/embeddings)
- [SentenceTransformers model API](https://www.sbert.net/docs/package_reference/sentence_transformer/model.html)

Select a local Ollama provider:

```sh
mem vector enable --vault <vault> --embedder ollama --model embeddinggemma
mem vector rebuild --vault <vault>
```

Select a local OpenAI-compatible provider:

```sh
mem vector enable --vault <vault> --embedder openai-compatible \
  --model <model-name> --dimensions <dimensions>
mem vector rebuild --vault <vault>
```

The environment loader reads the file named by `MEMORY_STORE_ENV_FILE`. Without that variable, it reads `.env` in the process working directory.

Process environment values override matching file values. Keep provider credentials out of `memory.yaml` and Git.

### Remote embedding data flow

A non-loopback embedding endpoint needs one explicit permission. Set either value:

```yaml
retrieval:
  vector:
    allow_remote: true
```

```powershell
$env:MEMORY_STORE_ALLOW_REMOTE_EMBEDDINGS = "true"
```

The vector rebuild prepares chunks after denied and excluded path filters. It sends every prepared chunk to the configured embedding provider.

Frontmatter scope limits returned search results. It does not remove a file from the embedding input.

The implementation submits the complete chunk list in one provider call. Provider input limits can reject a large rebuild.

The [OpenAI embeddings API](https://developers.openai.com/api/reference/resources/embeddings/methods/create) documents per-input and combined request limits for that service.

Page sensitivity does not filter vector embedding input. The vector path also has no pre-request secret-pattern scan.

Review the indexed corpus before remote use. Put excluded material under denied and excluded path prefixes before the rebuild.

`MEMORY_LOCAL_ONLY=1` sets `local_files_only` for SentenceTransformers model loading. It does not block Ollama or HTTP endpoint providers.

### Local hash test provider

Use `local-hash` for deterministic pipeline tests:

```sh
mem vector enable --vault <vault> --backend sqlite \
  --embedder local-hash --dimensions 384
mem vector rebuild --vault <vault>
```

This provider hashes words into a fixed vector. Use its results to test storage and retrieval flow.

## Graph index

The graph index converts catalog records into a directed property graph. It can also add syntax records from configured source repositories.

Enable and build the default JSON backend:

```sh
mem graph enable --vault <vault> --backend json
mem graph rebuild --vault <vault>
mem graph check --vault <vault>
```

The rebuild creates:

```text
.generated/indexes/graph.json
.generated/indexes/graph-nodes.jsonl
.generated/indexes/graph-edges.jsonl
.generated/indexes/graph-manifest.json
```

The JSON graph stores all nodes and edges. The JSONL files provide one record per line.

The manifest records Markdown and code-file hashes. Query functions rebuild the graph when these hashes change.

### Graph queries

Use these commands for node, neighborhood, path, health, and date queries:

```sh
mem graph find "Service.run" --vault <vault> --type method --layer code --json
mem graph related wiki/projects/example.md --vault <vault> --depth 1 --layer memory --json
mem graph path wiki/decisions/a.md wiki/decisions/b.md --vault <vault> --layer memory --json
mem graph insights --vault <vault> --layer memory --json
mem graph temporal --vault <vault> --json
mem graph lint --vault <vault> --json
```

Graph traversal omits edges whose link resolution is `ambiguous` or `unresolved`. The diagnostic edges remain in the generated JSON.

`mem graph insights` reports central nodes, orphan nodes, and highly cited sources.

`mem graph temporal` returns dated events from fields such as `created`, `updated`, `last_verified`, and `review_after`.

`mem graph lint` writes `.generated/reports/graph-lint-report.json`. It reports duplicate candidates, link issues, and relationship-quality findings.

Lint findings are advisory records. Durable changes still require a proposal, review, and apply.

### Layers and projections

Layers select the source domain:

| Layer | Records |
|---|---|
| `memory` | pages, evidence, identities, links, and relationship assertions |
| `code` | repositories, files, symbols, calls, inheritance, and code references |
| `all` | both layers |

`retrieval.graph.default_layer` sets the query layer when a caller omits it. The template value is `memory`.

Projections select graph roles after the full graph loads:

| Projection | Included roles |
|---|---|
| `knowledge` | knowledge pages and generated identity nodes |
| `provenance` | knowledge pages and evidence nodes |
| `audit` | audit nodes and directly connected knowledge nodes |
| `code` | code nodes |
| `all` | every role |

`--active-only` removes edges whose relationship status is not `active`. The projection controls which node roles appear.

Layer and projection filters reduce returned data. They do not reduce the initial graph load.

### Graph exports

Export formats are JSON, GraphML, Kuzu, and Graphiti-style JSON:

```sh
mem graph export --vault <vault> --format json
mem graph export --vault <vault> --format graphml
mem graph export --vault <vault> --format kuzu
mem graph export --vault <vault> --format graphiti
```

An unfiltered export selects all layers, all roles, and all relationship statuses.

Use selectors for a smaller export:

```sh
mem graph export --vault <vault> --format graphml \
  --layer memory --projection knowledge --active-only
```

Without `--output`, filtered exports use distinct names below `.generated/graph/`. This keeps the primary generated graph files unchanged.

The Graphiti format writes episode-shaped JSON. It remains a generated adapter file, and Markdown remains its source.

Create a bounded Obsidian Canvas around one node:

```sh
mem graph canvas wiki/projects/example.md --vault <vault> \
  --depth 2 --limit 50 --projection knowledge
```

See [Graph visualization](graph-visualization.md) for Canvas and Obsidian view behavior.

## Typed relationships

A page relationship uses a directional predicate and an existing target page:

```yaml
relationships:
  - predicate: HAS_DECISION
    target: wiki/decisions/cache-policy.md
```

This two-field form is a structural relationship. The index creates a deterministic relationship ID when Markdown omits one.

A fact relationship records its meaning and evidence:

```yaml
relationships:
  - relationship_id: rel_cache_policy_budget
    predicate: DEPENDS_ON
    target: project_agent_memory
    statement: The cache policy depends on the project budget.
    evidence: raw/imports/planning-review.md
    confidence: high
    valid_from: 2026-08-05
    recorded_at: 2026-08-05
    status: active
```

Detailed qualifiers require a statement. The validator accepts `valid_to` and `supersedes` when the relationship needs them.

The target can use a page frontmatter ID or a vault-relative page path. Validation requires the target to exist.

Use a specific `UPPER_SNAKE_CASE` predicate. Use `RELATED_TO` only when no more specific predicate is supported.

The generated edge keeps these fields:

- `edge_id`, `source`, `predicate`, and `target`;
- `relationship_id` for explicit assertions;
- statement, evidence, confidence, dates, status, and supersession data;
- `source_field` and resolution metadata.

Generated predicates also come from standard frontmatter and Markdown:

| Durable field | Generated predicate |
|---|---|
| `sources` | `CITES` |
| `related_pages` on a source | `EVIDENCE_FOR` |
| `related_pages` on another page | `RELATED_TO` |
| `owners` | `OWNED_BY` |
| `aliases` | `HAS_ALIAS` |
| `supersedes` | `SUPERSEDES` |
| `superseded_by` | `SUPERSEDED_BY` |
| Markdown and wiki links | `LINKS_TO` |

When a source reverse-link duplicates a page citation, the graph keeps the `CITES` edge. It omits the redundant inverse edge.

### Relationship review

`relationship_review` records the review state for one page:

```yaml
relationship_review:
  status: linked
  reviewed_at: 2026-08-05
  reason: The review confirmed the page relationships against its cited sources.
```

Allowed statuses are `pending`, `linked`, and `no_supported_relationship`.

Use `linked` when an explicit incoming or outgoing relationship exists. Use
`no_supported_relationship` after a review finds none.

Use `pending` with `reviewed_at: null` while review work remains. The whole `relationship_review` mapping is optional.

Audit coverage and prepare bounded review work:

```sh
mem graph relationship-audit --vault <vault> --json
mem graph relationship-audit --vault <vault> --max-pages 1 --prompt
```

### Relationship proposals

Create a structural relationship through the note proposal command:

```sh
mem propose-note --vault <vault> --title "Cache policy" --type decision \
  --content "Use bounded local caching." \
  --relationship IS_FOR=wiki/projects/example.md
```

Use detailed JSON for a fact relationship:

```sh
mem propose-note --vault <vault> --title "Cache policy" --type decision \
  --content "Use bounded local caching." \
  --evidence "The planning review approved this dependency." \
  --relationship-json '{"predicate":"DEPENDS_ON","target":"wiki/projects/example.md","statement":"The cache policy depends on the project budget.","confidence":"high","valid_from":"2026-08-05"}'
```

The session evidence creates a proposed raw source. The detailed relationship cites that source when it has no explicit evidence path.

Update one assertion by stable ID:

```sh
mem graph propose-relationship --vault <vault> \
  --source wiki/projects/example.md \
  --operation update \
  --match-id <relationship-id> \
  --statement "The project depends on the release service." \
  --evidence-path raw/imports/release-review.md \
  --confidence high
```

This command writes a reviewable patch below `inbox/proposed-patches/`. Apply it only after validation and explicit approval.

## Relationship extraction

Relationship extraction sends one bounded raw source and one bounded entity catalog to a configured model. It returns candidate relationships.

Supported providers are Ollama, OpenAI, Azure OpenAI, and OpenAI-compatible endpoints.

Configure a local Ollama model:

```sh
mem graph extraction configure --vault <vault> \
  --provider ollama --model qwen3:4b
```

Extract candidates from one raw source for one wiki subject:

```sh
mem graph extract-relationships --vault <vault> \
  --source raw/imports/planning-review.md \
  --subject wiki/projects/example.md --json
```

The extraction path applies these checks:

- The source must be below `raw/`.
- The subject must be below `wiki/`.
- Both pages must match the configured scope.
- The entity catalog contains existing page IDs, paths, titles, and aliases.
- A target resolves only through an exact normalized catalog match.
- Each evidence quote must occur verbatim in the bounded source text.
- Output must match the expected JSON object and allowed fields.

Remote extraction requires two permissions. Set `extraction.allow_remote: true` and `MEMORY_STORE_ALLOW_REMOTE_EXTRACTION=true`.

Remote extraction also enforces `extraction.remote_max_sensitivity`. It scans the source and complete outbound prompt for configured secret patterns.

The result separates resolved, unresolved, conflicting, and duplicate candidates. Review each group before proposal creation.

Add `--propose` to create one patch from resolved candidates. The default stops proposal creation when unresolved or conflicting candidates remain.

`--allow-partial` permits a proposal that contains only resolved candidates. Neither command applies the patch.

See [Security](security.md#relationship-extraction-providers) for endpoint variables and data controls.

## Code graph

The optional code graph parses selected source files into repository, file, symbol, and relationship records.

Install its parsers:

```sh
uv tool install ".[code-graph]" --force
```

Supported languages are C and C++ extensions, Java, JavaScript, and Python. Configuration uses `cpp`, `java`, `javascript`, and `python`.

Register a machine-local repository:

```sh
mem graph code-index <repository> --vault <vault> --id example \
  --include src --language python --language javascript
```

This command writes the descriptor to:

```text
.generated/graph/code-sources.json
```

You can also define durable descriptors in `retrieval.graph.code_sources`:

```yaml
retrieval:
  graph:
    code_sources:
      - id: example
        path: <repository>
        include: [src]
        exclude: [src/generated]
        languages: [python, javascript]
        max_file_bytes: 1000000
```

Machine-local descriptors override durable descriptors with the same ID. Use the generated descriptor when repository paths differ between machines.

Each include path must remain inside the repository root. Includes and excludes use repository-relative paths.

The scanner skips symbolic links and files larger than `max_file_bytes`. The default file limit is 1,000,000 bytes.

It also skips common dependency, cache, editor, version-control, build, and vendor directories.

The implementation uses [Tree-sitter](https://tree-sitter.github.io/) to build concrete syntax trees. Parse errors become graph warnings.

The graph records these code relationships:

| Subject | Predicate | Object | Resolution source |
|---|---|---|---|
| repository | `HAS_FILE` | file | configured source boundary |
| file or containing symbol | `DEFINES` | symbol | syntax-tree declaration |
| callable symbol | `CALLS` | callable symbol | exact or unique repository-local match |
| class or interface | `EXTENDS` or `IMPLEMENTS` | indexed type | parsed declaration and local resolution |
| memory page | `REFERENCES_CODE` | file or symbol | exact backticked path or unique symbol |

Tree-sitter provides syntax structure and source locations. The code graph uses local name resolution without compiler or language-server data.

Unresolved and overloaded call targets increase diagnostic counters. They do not create a `CALLS` edge.

Each code node includes repository ID, relative path, language, kind, qualified name, signature, and source range when available.

Query and remove registered sources:

```sh
mem graph code-list --vault <vault> --json
mem graph find "GameServer" --vault <vault> --repository example --layer code --json
mem graph related "code:file:example:src/service.py" --vault <vault> --layer code --json
mem graph code-remove example --vault <vault> --json
```

`code-remove` changes the generated local descriptor and immediately rebuilds the graph.

A durable descriptor with the same ID becomes active after removal of its machine-local override.

## Graph implementations and adapters

### JSON

`json` is the default query backend. It uses the generated JSON graph and needs no graph database dependency.

```sh
mem graph enable --vault <vault> --backend json
mem graph rebuild --vault <vault>
```

The query code loads the JSON graph into memory. Layer and projection filters apply after that load.

### Kuzu

Kuzu is an embedded graph database backend. Install and select it:

```sh
uv tool install ".[graph-db]" --force
mem graph enable --vault <vault> --backend kuzu
mem graph rebuild --vault <vault>
mem graph check --vault <vault>
```

The generated database lives at:

```text
.generated/graph/kuzu/
```

Memory Store pins Kuzu versions `>=0.11,<0.12`. The
[official Kuzu repository](https://github.com/kuzudb/kuzu) became archived and
read-only on October 10, 2025. Review that maintenance status before you select
this optional backend. JSON remains the default backend.

Each predicate becomes a Kuzu relationship table. Edge properties include relationship evidence, confidence, status, and dates when present.

```cypher
MATCH (decision:Node)-[edge:DEPENDS_ON]->(project:Node)
RETURN decision.title, project.title, edge.statement, edge.evidence,
       edge.confidence, edge.valid_from, edge.valid_to;
```

Memory Store locks its graph operations during reads and rebuilds. External Kuzu clients do not use these vault locks.

Kuzu permits one read-write database object or multiple read-only objects across processes. Review its [concurrency documentation](https://kuzudb.github.io/docs/concurrency/) before external access.

Keep external clients closed during a Memory Store rebuild. Rebuild can replace the generated Kuzu database directory.

### NetworkX

NetworkX provides an analysis adapter for Python callers. The configured query backends are JSON and Kuzu.

```python
from memory_store.graph import to_networkx

graph = to_networkx("<vault>")
```

Install the `graph` extra before using this adapter.

## Installer support

The guided installer can configure vector search, graph search, relationship extraction, and Obsidian views:

```sh
mem install
```

Each layer has a separate selection. The installer records the chosen values in
`memory.yaml`. It can offer to install a missing local dependency.

## Optional extras

| Extra | Install command | Capability |
|---|---|---|
| `vector` | `uv tool install ".[vector]" --force` | SentenceTransformers and `sqlite-vec` |
| `graph` | `uv tool install ".[graph]" --force` | NetworkX adapter |
| `graph-db` | `uv tool install ".[graph-db]" --force` | Kuzu query backend and export |
| `code-graph` | `uv tool install ".[code-graph]" --force` | Tree-sitter code parsers |
| `all-local` | `uv tool install ".[all-local]" --force` | All local optional dependencies |

## Implementation references

- [Catalog builder](../src/memory_store/indexer.py)
- [Search and ranking](../src/memory_store/retrieval.py)
- [Vector providers and storage](../src/memory_store/vectors.py)
- [Graph builder and query backends](../src/memory_store/graph.py)
- [Code graph parser](../src/memory_store/code_graph.py)
- [Relationship extraction](../src/memory_store/extraction.py)
- [Index freshness tests](../tests/test_index_freshness_and_retrieval.py)
- [Vector integrity tests](../tests/test_vector_integrity.py)
- [Graph projection tests](../tests/test_graph_projections.py)
- [Code graph tests](../tests/test_code_graph.py)
