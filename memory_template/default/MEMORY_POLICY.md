# Memory Policy

## Durable state

Markdown pages, `memory.yaml`, this policy, and registries are durable vault
state. Generated retrieval, report, MCP log, and view artifacts remain rebuildable.

## Factual pages

When `memory.require_sources_for_facts` is true, factual pages with a status
other than `draft` or `candidate` must cite an existing vault-local source.

A source link supports inspection and provenance. Reviewers assess source
quality and page correctness. Record uncertainty with status, confidence,
review dates, or a contradiction page.

Relationship assertions that record durable facts must cite evidence under
`raw/`. Use one stable relationship identifier when an assertion needs an
update, contradiction, or supersession.

This is a review policy. Relationship audit reports a factual statement without
evidence as a finding. Vault validation checks an evidence path when the
relationship supplies one.

## Write review

Agent-authored durable notes use proposals. Review the exact diff, evidence,
target hashes, and rationale before apply. The standard MCP profile omits the
apply tool.

Ingestion writes normalized source pages directly under `raw/`. Existing raw
files are protected from proposal edits. Direct filesystem operations remain
outside this control.

## Data handling

Keep credentials and recovery material outside the vault. The known-secret
scanner has false positives and false negatives. Apply operating-system access
controls to the vault and its backups.

Denied paths restrict Memory Store operations. They do not restrict a process
that already has direct filesystem access.

Local providers are the default. A configured remote embedding provider
receives indexed source passages, relationship text, and accepted proposition
text. It also receives semantic search queries. Denied paths, index exclusions,
and vault scope define the source-vector corpus. They do not filter query text.

A remote proposition provider requires its configuration permission and the
environment permission. It receives passages within the configured sensitivity
ceiling after a known-secret scan. Accepted propositions include exact source
quotes.

A configured remote extraction provider receives a bounded source excerpt and
entity catalog. Review all provider settings before remote use.
