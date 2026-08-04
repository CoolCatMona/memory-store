# Relationship Enrichment

Relationship enrichment reviews each durable page and records supported typed relationships. It also records when a complete review finds no supported relationship.

This workflow improves coverage without rewarding edge count. A sparse, correct graph is better than a dense, unsupported graph.

## Safety Rules

Use these rules for every review:

- Treat raw files as immutable evidence.
- Treat semantic similarity as candidate discovery only.
- Require direct evidence for each factual relationship.
- Use a specific directional predicate when evidence supports it.
- Do not create a relationship only to connect an isolated page.
- Process one subject page in each proposal.
- Stop when another pending proposal targets that page.
- Create proposals only.
- Never let the audit agent apply its proposal.

Markdown and YAML frontmatter remain canonical. The generated graph is a rebuildable semantic layer over those files.

## Backward Compatibility

Existing pages remain valid without `relationship_review`. Existing two-field relationship entries also remain valid.

New templates include optional page-level review metadata:

```yaml
relationship_review:
  status: pending
  reviewed_at: null
```

The supported statuses are:

| Status | Meaning |
|---|---|
| `pending` | The page still needs review, evidence, identity work, or conflict resolution. |
| `linked` | A complete review found or proposed at least one supported relationship. |
| `no_supported_relationship` | A complete review found no supported relationship. |

A completed status needs an ISO review date. A short `reason` is optional.

The `no_supported_relationship` status is a valid result. It prevents repeated reviews without creating an artificial edge.

## Upgrade An Existing Vault

Do not run `mem init`. Do not copy the new template over the existing vault.

First, update the Memory Store tool. Then validate the current vault before any schema proposal.

```sh
mem validate --vault <vault>
mem graph relationship-audit --vault <vault> --json
```

Older local schemas do not know the optional `relationship_review` field. Create a schema-only proposal before page backfill:

```sh
mem graph relationship-audit --vault <vault> \
  --propose-schema-upgrade --json
```

This command does not modify the schema. It creates a reviewable proposal for the optional schema property.

Review the proposal diff. Confirm that it changes only the intended local schema and proposal metadata.

```sh
mem validate-patch <patch-id> --vault <vault>
```

Apply the schema proposal only after explicit approval:

```sh
mem apply-patch <patch-id> --vault <vault>
mem validate --vault <vault>
```

This schema update does not rewrite existing pages. It only permits later proposals to add valid review metadata.

## Audit Relationship Coverage

Run the read-only audit:

```sh
mem graph relationship-audit --vault <vault> --json
```

The audit reports review coverage, relationship quality, source problems, and pending-patch conflicts. It does not edit pages or create relationships.

Select one exact page when you need a controlled review:

```sh
mem graph relationship-audit --vault <vault> \
  --page wiki/projects/example.md --json
```

The audit includes a page content hash. An agent must compare that hash before it creates a proposal.

For a structured note proposal, pass this hash as `expected_content_sha256`. Set `reject_pending_overlap` to true.

CLI agents can use these equivalent options:

```text
--expected-content-sha256 <audit-hash> --reject-pending-overlap
```

These checks stop proposal creation when the audited page changed or another pending proposal now targets it.

Run the audit again after each applied proposal. This step gives the next agent the current vault state.

## Generate A Safe Agent Prompt

Generate a prompt for the next safe work item:

```sh
mem graph relationship-audit --vault <vault> \
  --max-pages 1 --prompt
```

Save the prompt when another agent needs it:

```sh
mem graph relationship-audit --vault <vault> \
  --max-pages 1 --prompt > relationship-audit-prompt.md
```

Generate a prompt for one selected page:

```sh
mem graph relationship-audit --vault <vault> \
  --page wiki/projects/example.md --max-pages 1 --prompt
```

Give the generated prompt to an agent with Memory Store CLI or MCP access. Do not remove its safety section.

The prompt directs the agent to perform these actions:

1. Read the complete subject page.
2. Read each direct source for a durable fact.
3. Search for related durable pages.
4. List existing assertions before it proposes an update.
5. Check identifiers, predicates, targets, and validity intervals.
6. Create at most one proposal for the subject.
7. Stop without applying the proposal.

The default limit is one page. Keep that limit during the first vault-wide review.

## Review Relationship Candidates

Search can find possible related pages. A match does not prove a durable relationship.

For each candidate, confirm these items:

- Both subjects have stable identities.
- The predicate has one clear direction.
- The statement says what the relationship means.
- A vault-local raw source supports each factual statement.
- Confidence matches the reviewed evidence.
- Validity dates are present when the relationship changes over time.
- An existing assertion does not already represent the same fact.

Update a matching assertion by its stable `relationship_id`. Do not add a parallel replacement.

Use supersession when the fact changed over time. Preserve the old assertion, evidence, and validity history.

Use `RELATED_TO` only when no specific predicate is justified. Do not use it as a graph-density repair.

## Decide Whether To Split A Page

Keep a page together when its sections explain one coherent subject.

Consider a split only when a section has its own durable identity. Separate lifecycle, ownership, or reuse can support that decision.

Do not create thin pages for each sentence or relationship. Do not separate context that readers need to understand the subject.

When a split is justified:

1. Preserve source citations on each new subject.
2. Preserve the necessary explanation and validity context.
3. Use one reviewed proposal for the audited subject.
4. Keep unrelated follow-up work for later proposals.
5. Do not delete the original page automatically.

Wait for human review before you create a proposal that depends on the split.

## Complete One Review Cycle

Use this sequence for one page:

```sh
mem graph relationship-audit --vault <vault> --max-pages 1 --prompt
# Give the output to the audit agent.
mem validate-patch <patch-id> --vault <vault>
# Review changes.diff and rationale.md.
mem apply-patch <patch-id> --vault <vault>
mem validate --vault <vault>
mem graph lint --vault <vault> --json
```

Run `mem apply-patch` only after a person approves the proposal. If approval is absent, stop after validation.

Reject or supersede an obsolete proposal before the next review of the same page. Do not work around a pending-patch conflict.

## Measure The Result

Measure review coverage separately from relationship count. A completed page can have `linked` or `no_supported_relationship` status.

Use retrieval evaluation before and after a meaningful group of approved changes:

```sh
mem evaluate retrieval --vault <vault> --suite <suite.json> --json
```

Check recall, ranking, leakage, and returned context. Do not assume that more edges improve retrieval.

Use graph projections to inspect the result without raw and patch nodes:

```sh
mem graph export --vault <vault> --format graphml \
  --layer memory --projection knowledge --active-only
```

See [Graph visualization](graph-visualization.md) for Obsidian filters, projections, exports, and page-centered Canvas files.
