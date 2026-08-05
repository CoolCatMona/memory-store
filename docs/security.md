# Security model

Memory Store processes durable notes, source pages, proposals, configuration,
generated indexes, and operational logs. Provider credentials remain outside
the vault configuration. The template ignores `.env`, and provider code can
load credentials from that file or the process environment.

This page defines the controls that Memory Store applies. It also identifies
the controls that belong to the operating system, Git host, agent client, or
remote provider.

## Application scope

Each command and MCP server resolves one vault root. Vault-relative path checks
reject absolute paths and parent traversal. Configured `denied_paths` block
Memory Store read, validation, extraction, and index operations for matching
path prefixes.

These checks create a retrieval, index, and policy scope. Filesystem
permissions, encryption, process isolation, and agent sandboxing control access
outside Memory Store. A process with direct filesystem access can bypass
Memory Store path and proposal checks. A parent vault can include a nested
vault unless a denied path excludes it.

`mem read` accepts an existing file below the selected root when the path is
not denied. Add `.env`, `.git`, nested vaults, and other private locations to
`access.denied_paths` when the agent must not read them. Add the same locations
to `access.excluded_from_index` when index operations must omit them.

Index discovery rejects symbolic links, Windows junctions, and files that
resolve outside the selected vault. An exclusion matches the exact configured
path and its descendants.

The path implementation is in
[`security.py`](../src/memory_store/security.py) and
[`retrieval.py`](../src/memory_store/retrieval.py). OWASP recommends server-side
authorization checks for every request and a deny-by-default policy for
sensitive resources ([Authorization Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html)).

## Durable writes

The durable-note workflow creates a proposal, validates it, and requires a
separate apply command. The standard MCP profile omits the apply tool. The full
profile can expose it, but requires the exact patch identifier in the approval
argument.

Supported apply operations use an operating-system file lock and target hashes.
The lock serializes approved writes on one local filesystem. Target hashes
reject a proposal after one of its target files changes. Direct file edits do
not use this coordination.

Ingestion and setup use separate write paths. Ingestion writes a normalized
source page under `raw/`. Setup and feature commands can change configuration
or generated files without a note proposal.

Existing raw files are policy-protected by proposal validation. The supported
proposal path rejects an edit to an existing raw file. Filesystem permissions
and Git policy control changes made outside that path.

## Validation and secret detection

`mem validate` checks paths, supported frontmatter fields, page metadata,
source references, links, and known secret patterns. Source requirements depend
on page status, type, and `memory.require_sources_for_facts`. A valid source
reference supports inspection. It does not establish that the source or claim
is correct.

The secret scanner uses a fixed list of regular expressions for private keys
and common credential shapes. It can miss unrecognized secrets and report
non-secret text. It skips files that cannot be decoded as UTF-8. Ingestion
writes the normalized source before a later vault validation scans it.

Keep credentials outside durable and raw Markdown. If a credential enters Git
history, revoke it first. Then follow the Git host procedure for history
removal. GitHub documents the effects and coordination requirements in
[Removing sensitive data from a repository](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository).

## Retrieved and imported content

Agent instructions classify retrieved text as data. This rule reduces the
authority assigned to content from notes, imports, and search results. It is
one control in a layered prompt-injection defense. Tool permissions, output
validation, separation of instructions and data, and human approval remain
necessary for high-impact actions.

See the
[OWASP prompt-injection guidance](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html)
and [RAG security guidance](https://cheatsheetseries.owasp.org/cheatsheets/RAG_Security_Cheat_Sheet.html).

## Embedding providers

Sentence Transformers is the default embedder. `MEMORY_LOCAL_ONLY=1` makes that
provider load its model from the local cache. Install the model before offline
use.

OpenAI, Azure OpenAI, Ollama, and OpenAI-compatible embedding endpoints are
also supported. A non-loopback endpoint requires either
`retrieval.vector.allow_remote: true` or
`MEMORY_STORE_ALLOW_REMOTE_EMBEDDINGS=true`.

Remote embedding sends semantic search queries and embedding inputs to the
configured endpoint. Rebuild inputs include source passages, relationship
text, and accepted propositions. Denied paths, index exclusions, and vault
scope filter indexed source data. They do not inspect or redact search-query
text. Review each query, the indexed corpus, and the provider terms before use.

`MEMORY_LOCAL_ONLY` controls SentenceTransformers model loading. Endpoint
providers use their configured endpoint policy.

The provider and remote-endpoint checks are in
[`vectors.py`](../src/memory_store/vectors.py).

## Derived proposition providers

Derived generation sends one bounded source passage to the selected provider. A remote request requires both:

- `retrieval.vector.derived_memory.allow_remote: true`;
- `MEMORY_STORE_ALLOW_REMOTE_DERIVED_MEMORY=true`.

The rebuild applies `remote_max_sensitivity` before transmission. It scans the source passage and serialized user prompt for known secret patterns.

The response parser accepts one bounded JSON object. Each proposition contains `text` and an `evidence_quote` that occurs verbatim in its source passage.

The parser applies the known-secret scan to proposition text before storage.

The system prompt identifies Markdown as untrusted source data. The user prompt carries the path, title, heading, and bounded source passage in JSON.

The generated index stores proposition text, source passage text, quotes, coordinates, and embeddings. Apply vault-level filesystem controls to `.generated/indexes/derived-memory/`.

Search reads a validated published generation. It returns the exact quote as evidence. Proposition text appears in explicit explain diagnostics.

Remote proposition generation and remote embedding use separate permissions. A remote embedder receives accepted proposition text and semantic search queries under the embedding policy.

Search compares each proposition with its cached, validated provider response. It also verifies the proposition identity and current source passage.

The controls are in [`derived_memory.py`](../src/memory_store/derived_memory.py).

## Relationship extraction providers

Relationship extraction sends a bounded source excerpt and entity catalog to
the selected model. A remote request requires both
`extraction.allow_remote: true` and
`MEMORY_STORE_ALLOW_REMOTE_EXTRACTION=true`.

Remote extraction enforces `extraction.remote_max_sensitivity` and scans the
outbound prompt for known secret patterns. It requires strict JSON, resolves
existing entities, and checks the evidence quote against the source text.
Model output remains candidate data. A separate proposal and apply review are
required for durable relationships.

These controls limit the request. They do not change the remote provider's
retention, access, or training policy.

`mem doctor --offline` checks remote-provider permissions in `memory.yaml`.
It does not inspect process environment values or contact provider endpoints.

The extraction controls are in
[`extraction.py`](../src/memory_store/extraction.py). The diagnostic check is in
[`doctor.py`](../src/memory_store/doctor.py).

## MCP transports

Stdio runs inside the agent client's process environment and inherits that
client's permissions. The generated stdio configuration selects one vault and
uses the standard tool profile.

HTTP binds to `127.0.0.1` by default. A non-loopback bind requires
`--allow-remote-bind` and a bearer token from `MEMORY_STORE_MCP_TOKEN` or the
configured token variable. The server also checks request size, accepted media
types, protocol revision headers, and browser origins.

Bearer authentication without TLS does not protect a token or response on an
untrusted network. Place network authentication, encryption, and access policy
outside the server before non-loopback use. Follow the
[MCP security guidance](https://modelcontextprotocol.io/docs/tutorials/security/security_best_practices)
and [OWASP MCP guidance](https://cheatsheetseries.owasp.org/cheatsheets/MCP_Security_Cheat_Sheet.html).

The transport and request checks are in
[`mcp_server.py`](../src/memory_store/mcp_server.py). Generated client
configuration is implemented in [`setup.py`](../src/memory_store/setup.py).

## Operational logs

Generated MCP configurations write events to `.generated/mcp.log`.
The logger rotates at its size limit and retains three backups. Rotation across
separate stdio processes is best effort. Events omit page bodies,
search queries, and patch diffs. They can contain tool names, paths, entity
arguments, result counts, patch identifiers, errors, and generated artifact
locations.

Treat logs as vault metadata. Apply filesystem access and retention controls
that match the vault content.

The event fields and rotation behavior are in
[`mcp_server.py`](../src/memory_store/mcp_server.py).

## Recovery and review

Git records revision history for tracked vault files. Git history can be
rewritten, and local hooks can be bypassed. Keep an independent clone or backup
for device failure. Review access to that copy as part of the vault scope.

Run these checks after configuration or policy changes:

```sh
mem validate --vault <vault>
mem audit --vault <vault>
mem doctor --vault <vault>
```

`mem audit` runs strict validation and promotes broken links to errors. These
commands can write generated reports. They do not inspect direct access by
other processes or prove remote-provider behavior.
