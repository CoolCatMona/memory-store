# Retrieval architecture

Memory Store uses two generated retrieval layers over one durable Markdown record.
The source layer indexes exact Markdown passages.
The optional derived layer indexes concise propositions linked to exact source quotes.

Generated propositions can support ranking. Passage matches return exact
Markdown spans. Relationship-only matches return structured relationship evidence.
Passage records include the source path, normalized body coordinates, line numbers,
and the SHA-256 hash of the complete source file.

## Requirements

The retrieval system implements these requirements:

| ID | Requirement |
| --- | --- |
| R1 | Return exact Markdown evidence for lexical and semantic passage results. |
| R2 | Use Markdown structure when passages include headings, paragraphs, lists, tables, and fenced code. |
| R3 | Record passage identity, body offsets, body-relative line numbers, and the complete source-file hash. |
| R4 | Store exact evidence text separately from embedding text. |
| R5 | Provide an optional derived proposition layer over source passages. |
| R6 | Require one exact, contiguous source quote for each accepted proposition. |
| R7 | Return the supporting quote and its source coordinates for a derived match. |
| R8 | Call the proposition provider only during an explicit derived rebuild. |
| R9 | Provide `disabled`, `shadow`, and `active` derived modes. |
| R10 | Continue source retrieval when a derived generation is missing, stale, or unavailable. |
| R11 | Apply denied paths, index exclusions, vault scope, and provider controls at the applicable retrieval stages. |
| R12 | Fuse ranked signals by rank position instead of comparing their raw scores. |
| R13 | Bound returned evidence by character count and an estimated-token count. |
| R14 | Retain the document result fields and add exact metadata to passage matches. |
| R15 | Supply bounded defaults for vaults that omit the new retrieval settings. |
| R16 | Validate staged source-vector data and publish its manifest last. Switch validated derived generations through one atomic pointer update. |
| R17 | Measure path retrieval, passage retrieval, provenance, duplicate passage identities, forbidden evidence, and evidence size. |

## Research basis

Retrieval-unit choice affects measured retrieval and answer quality.
Chen et al. compare passage, sentence, and proposition retrieval units.
Their experiments report proposition-level gains for retrieval and downstream
question answering under a fixed computation budget. Memory Store applies
their separation between proposition ranking and source evidence. See
[Dense X Retrieval](https://aclanthology.org/2024.emnlp-main.845/).

Document boundaries also affect retrieval results. PIC reports retrieval and
answer gains across its evaluated open-domain question-answering benchmarks.
LumberChunker reports retrieval gains on its long-form narrative benchmark.
Memory Store uses deterministic Markdown structure as its source boundary
signal and measures quality with a vault-specific suite. Its model-generated
proposition layer remains optional. See [Document Segmentation Matters for Retrieval-Augmented Generation](https://aclanthology.org/2025.findings-acl.422/)
and [LumberChunker](https://aclanthology.org/2024.findings-emnlp.377/).

Large passages can include unrelated text. Small passages can remove necessary
context. Sentence-level reranking and reconstruction improved results on the
tasks evaluated by DSLR. Memory Store instead uses bounded structural passages
and a post-ranking evidence budget. See [Document Refinement with Sentence-Level Re-ranking and Reconstruction](https://aclanthology.org/2024.knowledgenlp-1.6/).

Long-context studies show that evidence position and irrelevant context can
affect model output. Memory Store limits exact evidence and removes duplicate
or overlapping source spans before allocation. See [Lost in the Middle](https://aclanthology.org/2024.tacl-1.9/)
and [The Distracting Effect](https://aclanthology.org/2025.acl-long.892/).

Memory Store uses reciprocal rank fusion to combine ranked signals.
The method operates on rank positions and supports inputs with different score
scales. See [Reciprocal Rank Fusion](https://research.google/pubs/reciprocal-rank-fusion-outperforms-condorcet-and-individual-rank-learning-methods/).

The default BGE model card specifies a 512-token sequence length.
Memory Store sets its model-neutral hard estimate to 384 tokens, including the
title and heading breadcrumb. Production embedding models use provider-specific
tokenization and input limits. See the [BGE small English model card](https://huggingface.co/BAAI/bge-small-en-v1.5).

Passage provenance uses text positions, quotes, and source hashes.
This structure corresponds to the text-position and text-quote concepts in the
[W3C Selectors and States Working Group Note](https://www.w3.org/TR/selectors-states/).

These sources inform design choices. Vault-specific retrieval suites measure
the result for a particular corpus, query set, provider, and evidence budget.

## Comparison with other retrieval architectures

Retrieval architectures make different choices about the unit used for
ranking, the evidence returned to the caller, and the work performed during
indexing. These choices affect accuracy, provenance, cost, and update behavior.

| Architecture | Ranked unit | Returned evidence | Main engineering tradeoff |
| --- | --- | --- | --- |
| Memory Store source layer | Deterministic Markdown passage | Exact normalized Markdown span | Reproducible evidence with boundaries that follow authored structure |
| Memory Store derived layer | Generated proposition | Exact supporting quote | Compact semantic ranking with explicit generation and validation work |
| Mem0 OSS inference path | Generated memory statement | Stored generated statement | Generated conversational memory statements with a lossy extraction boundary |
| Contextual Retrieval | Source chunk with generated context prefix | Contextualized chunk | Added document context with generation cost at indexing time |
| PIC | Sentences grouped with summary-guided similarity | Grouped source sentences | Adaptive boundaries with summary and similarity computation |
| LumberChunker | LLM-selected variable segment | Selected source segment | Narrative topic boundaries with model cost and model-dependent output |
| RAPTOR | Source chunks and generated hierarchical summaries | Retrieved tree nodes | Multi-level document context with clustering and summarization cost |

### Deterministic source passages

The Memory Store source layer has one deterministic rebuild path. It uses
Markdown boundaries first and hard size limits second. This gives a reviewer
the same passage for the same source snapshot and configuration. Exact text,
coordinates, and source hashes remain available after lexical or vector
ranking.

This approach depends on useful authored structure. A passage boundary can
separate facts that a broad question needs together. Memory Store addresses
that risk with multiple ranked results, a configurable passage count, cited
source excerpts, and an explicit full-page read.

### Generated propositions and Mem0

Proposition retrieval changes the ranking unit from a source passage to a
compact claim. Dense X reports retrieval and question-answering gains for this
unit on its evaluated datasets. The same paper also reports generation errors
and substantially more indexed units. Memory Store therefore keeps
propositions in an optional generated layer and returns their source quotes.

Mem0 OSS uses a related idea for conversational memory. Its inference path
sends messages through model-based extraction and stores the resulting memory
statements as vector records. Its raw path stores a supplied message as one
record. Search returns stored memories and supports filters and optional
reranking. See the pinned [Mem0 OSS add implementation](https://github.com/mem0ai/mem0/blob/1112be3e5eb5b0eed4f3e337c11bdaf8dcae7a9f/mem0/memory/main.py#L755-L1052)
and [search implementation](https://github.com/mem0ai/mem0/blob/1112be3e5eb5b0eed4f3e337c11bdaf8dcae7a9f/mem0/memory/main.py#L1369-L1512).

These systems optimize for different records. Mem0 supplies concise stored
memories for conversational recall. Memory Store supplies source-preserving
technical knowledge with exact passage provenance. The Memory Store derived
layer adds compact proposition ranking while the Markdown record remains the
authority.

### Contextual and semantic segmentation

Contextual Retrieval prepends generated, chunk-specific document context
before embedding and lexical indexing. Its published engineering evaluation
reports lower retrieval failure rates across its tested corpora. The method
adds model-generated text to each chunk. Its described generation path supplies
the contextualized chunk to the model. See [Contextual Retrieval](https://www.anthropic.com/engineering/contextual-retrieval).

PIC uses a document summary as a pseudo-instruction. It groups sentences by
their similarity to that summary. Its evaluated open-domain question-answering
benchmarks report retrieval and answer gains. LumberChunker asks a model to
find topic shifts in sequential passages. Its reported gain applies to the
GutenQA narrative benchmark. Both methods make boundary selection adaptive,
and both add corpus-dependent processing beyond deterministic Markdown parsing.

Memory Store uses authored headings as deterministic embedding context. Its
evaluation format supports a direct comparison with semantic or model-selected
boundaries under the same corpus, query set, embedder, and evidence budget.

### Hierarchical retrieval

RAPTOR clusters source chunks and recursively creates summaries. Queries can
retrieve information at different abstraction levels. Its reported results
include gains on multi-step and broad document questions. This architecture
adds generated summary nodes and a more costly update path. See
[RAPTOR](https://proceedings.iclr.cc/paper_files/paper/2024/hash/8a2acd174940dbca361a6398a4f9df91-Abstract-Conference.html).

Memory Store represents explicit relationships in its graph layer and concise
claims in its derived layer. Source passage retrieval remains the evidence
path. The vault-specific evaluation contract can measure a hierarchical
variant against these layers under the same evidence budget.

## Source passage layer

The catalog and source-vector index use the same structure-aware Markdown
chunker. It creates ordered `EvidenceChunk` records from the normalized
Markdown body.

Each source passage contains:

- a deterministic `chunk_id` for the indexed source snapshot;
- the vault-relative path;
- an exact, contiguous Markdown span;
- separate embedding text;
- the active heading breadcrumb;
- end-exclusive body character offsets;
- one-based, body-relative line numbers;
- the SHA-256 hash of the complete source file;
- a model-neutral estimated-token count;
- document scope, type, status, and sensitivity metadata.

The chunker includes heading blocks, paragraphs, list blocks, tables, and
fenced code in source order. It combines nearby blocks within one section.
When hard limits permit, a heading stays with the first evidence block in its
section. The chunker splits oversized blocks at deterministic line, sentence,
whitespace, or character boundaries.

The target sizes guide block combination. The character and estimated-token
maximums are hard limits for embedding text. Exact text retains source
whitespace. Embedding text adds the document title and heading breadcrumb to
supply document context during similarity search.

The chunk identifier hashes the chunker version, source path, body offsets,
source-file hash, and passage-text hash. A source-file edit changes every
passage identifier for that file. Equal text at different positions has
different identifiers.

The catalog stores passages in `document_chunks` and
`document_chunks_fts`. The source-vector database stores the same document
passages with embeddings. It also stores frontmatter relationship statements
as separate semantic units.

## Derived proposition layer

The derived layer creates short retrieval propositions from exact source
passages. The configured provider receives one bounded passage and returns
strict JSON:

```json
{
  "memories": [
    {
      "text": "A concise proposition.",
      "evidence_quote": "Exact words copied from the source passage."
    }
  ]
}
```

The prompt asks the provider to create self-contained propositions supported
by the source data. The validator enforces the JSON shape, output limits,
nonempty text, and one verbatim quote from the passage. It records the quote
offsets and line numbers. Reviewers can use the quote and surrounding page to
assess the proposition meaning.

Proposition text supplies the semantic ranking input. Search returns the quote
as evidence. Generated proposition text appears only in explicit explain
diagnostics.

The layer has three modes:

- `disabled` omits proposition build and query work.
- `shadow` searches a published generation and reports diagnostics without changing rank.
- `active` adds derived path rankings to reciprocal rank fusion.

`mem vector derived mode` changes between `shadow` and `active` without replacing provider settings. Mode alone does not invalidate the published generation.

`mem vector derived rebuild` is the proposition-provider execution boundary.
Normal search reads the published generation. Semantic search still calls the
configured embedding provider for its query.

The generation cache identifies passage content and occurrence together with
the effective generator and prompt settings. A rebuild can reuse validated
provider output for unchanged inputs. Compatible embeddings can be reused when
the proposition text and effective embedding configuration match.

Each generation manifest records the complete source snapshot, prompt version,
mode, and non-secret provider and embedding summaries. Its configuration
fingerprint covers passage settings, effective provider values, access policy,
vault scope, and embedding configuration. A change to those inputs makes the
published generation stale.

## Publication and freshness

The source-vector rebuild writes a staged SQLite database and validates its
integrity and row count. It then moves the database and public chunk report
into place. It moves `vector-manifest.json` last. Readers use the manifest as
the publication and freshness marker.

The derived layer uses versioned generation directories:

```text
.generated/indexes/derived-memory/
  current.json
  generations/
    <generation-id>/
      index.sqlite
      manifest.json
```

The derived rebuild validates the staged database, proposition records,
quotes, coordinates, source snapshot, and configuration fingerprint. Deep
validation and search also compare each proposition with its cached provider
response and recompute its identity. The rebuild then replaces `current.json`
in one filesystem operation. Readers open the generation named by that pointer.

Search rebuilds stale catalog and source-vector artifacts when their configured
modes require them. Search reports a stale derived generation and continues
with source retrieval. An operator publishes a current derived generation with
an explicit rebuild.

## Retrieval flow

Combined search can use these ranked signals:

1. A consolidated lexical list from identity, passage FTS, and document FTS matches.
2. Dense source-passage similarity.
3. Dense derived-proposition similarity in active mode.
4. Relationship fact and entity matches.
5. Temporal relationship matches.

Some signals use the same durable page or relationship data. Reciprocal rank
fusion combines their ranked path lists without a claim of statistical
independence.

Passage searches request more candidates than the final result limit and apply
a per-path cap to each returned candidate pool. The pool expands when one path
prevents the requested result count. Search then groups passage matches by
document path. Metadata, scope, denied-path, and index-exclusion filters apply
before final results.

For each ranked path, lexical and semantic passage candidates receive lane
ranks. A direct lexical passage wins an equal-rank tie. A derived quote wins an
equal semantic-rank tie over a source-vector passage. Search removes duplicate
and overlapping spans before evidence allocation.

A source-passage hit supplies its exact Markdown span. A derived hit supplies
its exact supporting quote and quote coordinates. A relationship-only result
uses its matched predicate, target, statement, and evidence fields.

The compatible `snippet` field contains the first selected passage.
It is bounded by `snippet_chars` and contains an exact prefix.
The `passages` array carries the selected evidence, source coordinates, and
retrieval signals. Unique-evidence totals count the matching passage once.

## Evidence allocation

Memory Store applies the evidence budget after rank fusion and passage
selection. The response has one character budget and one estimated-token
budget. The estimate uses a deterministic, model-neutral counter. JSON fields,
caller instructions, and complete-page reads are outside the estimate.

Allocation first gives each ranked result one primary evidence item while the
budgets permit it. It compares the best passage and relationship record by
lexical query relevance. A relationship wins an equal score. Relationship-only
results use their returned predicate, target, statement, and evidence values.
Each non-empty value consumes both budgets.

The allocator then adds passages, facts, and source excerpts in separate rounds
across the ranked results.

When a full passage exceeds the remaining budget, the allocator can return an
exact query-centered subspan around a literal query term. It adjusts the
character and line coordinates and marks the passage as truncated. If an
oversized semantic passage has no literal query anchor, the allocator omits
that passage from the remaining budget.

This policy favors evidence coverage across ranked results. It also keeps each
returned passage or subspan traceable to exact normalized Markdown text.

## Provider and access controls

Derived generation treats Markdown as untrusted source data. The system prompt
separates task instructions from the source payload. The parser accepts one
bounded JSON object.

A non-loopback proposition provider requires both permissions:

- `retrieval.vector.derived_memory.allow_remote: true` in `memory.yaml`;
- `MEMORY_STORE_ALLOW_REMOTE_DERIVED_MEMORY=true` in the process environment.

The configured sensitivity ceiling applies before proposition transmission.
The rebuild scans the outbound source passage and serialized user prompt for
known secret patterns. Provider credentials stay in the configured environment.

Embedding has a separate remote-provider permission. Denied paths, excluded
paths, and vault scope apply before source and derived index creation. Search
applies those controls again before it returns results. A remote embedding
provider receives semantic search queries. Source-path controls do not inspect
or redact those queries.

## Existing vault behavior

Vaults that omit the passage settings use the bounded runtime defaults.
The derived mode defaults to `disabled`. When present, `chunk_chars` and
`context_max_chars` remain accepted configuration inputs.

Search retains its document-level result fields and adds passage records and
evidence measurements. A generated schema or source-configuration change
causes catalog or source-vector refresh. Derived freshness remains an explicit
operator action.

Agent integration setup refreshes marker-delimited instruction blocks.
Existing vault policy and template documents remain durable files that owners
review and update through their normal vault workflow. See
[Quickstart](quickstart.md#update-an-existing-vault) for the update sequence.

## Evaluation contract

A retrieval suite can define expected and forbidden paths, exact passage
substrings, and an evidence-token limit. The evaluator verifies returned
passages against the current normalized Markdown body and complete source-file
hash.

Reports include:

- document-path recall and reciprocal rank;
- passage recall and passage precision;
- passage provenance validity;
- duplicate returned passage identities;
- returned evidence characters and estimated tokens;
- forbidden path and forbidden evidence counts;
- evidence-budget failures;
- query duration.

Source-only and dual-layer comparisons use the same evidence budget. This
keeps context volume constant while the retrieval signals change.

## Implementation traceability

| Concern | Implementation | Verification |
| --- | --- | --- |
| Passage creation and token estimate | [`chunking.py`](../src/memory_store/chunking.py) | [`test_chunking.py`](../tests/test_chunking.py) |
| Catalog passage storage and FTS | [`indexer.py`](../src/memory_store/indexer.py) | [`test_index_freshness_and_retrieval.py`](../tests/test_index_freshness_and_retrieval.py) |
| Source-vector storage and freshness | [`vectors.py`](../src/memory_store/vectors.py) | [`test_vector_integrity.py`](../tests/test_vector_integrity.py) |
| Derived generation and retrieval | [`derived_memory.py`](../src/memory_store/derived_memory.py) | [`test_derived_memory.py`](../tests/test_derived_memory.py) |
| Rank fusion and evidence allocation | [`retrieval.py`](../src/memory_store/retrieval.py) | [`test_dual_layer_retrieval.py`](../tests/test_dual_layer_retrieval.py) |
| Retrieval evaluation | [`evaluation.py`](../src/memory_store/evaluation.py) | [`test_retrieval_evaluation.py`](../tests/test_retrieval_evaluation.py) |
