# Relationship enrichment

Relationship enrichment records typed relationships on durable wiki pages. The review audit also records pages that have no supported relationship.

Markdown frontmatter stores each relationship assertion. Generated graph files contain rebuildable projections of those assertions.

## Relationship records

A structural relationship contains a predicate and target:

```yaml
relationships:
  - predicate: IS_FOR
    target: wiki/projects/example.md
```

A factual relationship adds a statement and review details:

```yaml
relationships:
  - relationship_id: rel_example_dependency
    predicate: DEPENDS_ON
    target: wiki/systems/release-service.md
    statement: The project depends on the release service.
    evidence: raw/imports/release-review.md
    confidence: high
    status: active
```

Use a specific directional predicate when the evidence supports it. Use `RELATED_TO` only when no specific predicate is supported.

List assertions before you add, update, or supersede one:

```sh
mem graph relationships --vault <vault> --source wiki/projects/example.md --json
mem graph relationship <relationship-id> --vault <vault> --json
```

Update a matching assertion through its `relationship_id`. Do not add a second assertion for the same fact.

Use supersession when a fact changes from a specified date. The supersession keeps the replaced assertion in durable frontmatter.

## Page review state

A page can store its relationship review state:

```yaml
relationship_review:
  status: pending
  reviewed_at: null
```

The audit recognizes these statuses:

| Status | Required condition |
|---|---|
| `pending` | Evidence, identity, a conflict, or review work remains. |
| `linked` | The page has at least one incoming or outgoing explicit relationship. |
| `no_supported_relationship` | The page has no incoming or outgoing explicit relationship after review. |

`linked` and `no_supported_relationship` require an ISO review date. The optional `reason` field records a short explanation.

The audit reports a consistency issue when the stored status conflicts with the current incoming and outgoing relationships.

## Review controls

Apply these controls to each relationship review:

- Read the complete subject page.
- Read each raw source that supports a factual statement.
- Treat search and semantic similarity as candidate discovery.
- Require a vault-local raw source for each factual statement.
- Compare existing assertions before you create a proposal.
- Process one subject page in each proposal.
- Stop when another pending proposal targets the subject page.
- Do not edit or delete raw evidence.
- Create a proposal without applying it.

These controls limit proposal scope. Validation and application remain separate operations.

## Audit relationship coverage

Run the audit without changing durable pages:

```sh
mem graph relationship-audit --vault <vault> --json
```

The result contains these sections:

- `summary`: review, relationship, evidence, conflict, and work-item counts.
- `predicate_inventory`: counts by predicate and relationship type.
- `source_inventory`: referenced and missing source paths.
- `pending_patch_conflicts`: pending proposals grouped by page path.
- `pages`: the audit record for each durable wiki page.
- `work_items`: pages with an actionable issue.

Select one exact page:

```sh
mem graph relationship-audit --vault <vault> \
  --page wiki/projects/example.md --json
```

The page result includes `content_sha256`, pending patch identifiers, existing relationships, incoming relationships, and issue codes.

`safe_to_propose` has a narrow meaning in this report. It is true when no
pending proposal or page-parsing blocker stops proposal creation. It does not
confirm evidence completeness, relationship accuracy, or approval. The summary
field `safe_work_items` counts only this condition.

Use `content_sha256` when the proposal replaces the complete page body:

```text
--expected-content-sha256 <audit-hash> --reject-pending-overlap
```

Proposal creation stops when the page hash changed. It also stops when `--reject-pending-overlap` finds another pending proposal for that page.

Run the audit again after an applied proposal. The next result then uses the current page content and proposal state.

## Enable review metadata in the vault schema

Prompt generation requires the vault schema to recognize `relationship_review`.

If prompt generation returns `relationship_review_schema_required`, inspect `schema.status` in the result.

Create a schema proposal when that status is `upgrade_available`:

```sh
mem graph relationship-audit --vault <vault> \
  --propose-schema-upgrade --json
```

This option creates and validates one proposal for `.memory/schema/frontmatter.schema.json`. It does not apply that proposal.

The option cannot be combined with `--prompt` or `--page`.

For `missing_schema`, `invalid_schema`, or `custom_definition`, inspect the schema before you run a proposal command.

Inspect and apply the proposal through the standard patch workflow:

```sh
mem validate-patch <patch-id> --vault <vault>
mem apply-patch <patch-id> --vault <vault>
mem validate --vault <vault>
```

The schema property is optional. The schema proposal does not change wiki pages.

## Generate an audit prompt

Generate one proposal-only work item:

```sh
mem graph relationship-audit --vault <vault> \
  --max-pages 1 --prompt
```

Select one page explicitly when the review target is known:

```sh
mem graph relationship-audit --vault <vault> \
  --page wiki/projects/example.md --max-pages 1 --prompt
```

`--max-pages` accepts values from 1 through 50. Its default value is 1.

The generated prompt includes page hashes, current relationship records, incoming relationships, issue codes, and pending proposal conflicts.

The generated procedure ends after proposal creation. It does not include patch application.

## Review a candidate

Search can identify pages with similar text or related entities. A search result does not establish a relationship assertion.

Check each candidate against these requirements:

- Both endpoints have stable page identifiers or vault-relative paths.
- The predicate direction matches the statement.
- The statement identifies one factual relationship.
- The evidence path names a vault-local raw file.
- The evidence supports the complete statement.
- Confidence records the result of evidence review.
- Validity dates identify time-bounded facts.
- No current assertion represents the same fact.

Do not create an assertion to change graph appearance or relationship count.

## Propose a relationship change

Create an update proposal:

```sh
mem graph propose-relationship --vault <vault> \
  --source wiki/projects/example.md \
  --operation update \
  --match-id <relationship-id> \
  --statement "The project depends on the release service." \
  --evidence-path raw/imports/release-review.md \
  --confidence high
```

Use `--operation add` for a new assertion. Supply `--predicate` and `--target` with the assertion details.

Use `--operation supersede` with `--match-id` and `--effective-date` when a new assertion replaces a current assertion.

The command creates a validated patch proposal. It does not edit the subject page or generated graph.

Use `mem propose-note` for a complete one-page replacement that also records `relationship_review`.

Use `mem propose` when an exact multi-file diff is required. One proposal can contain all durable page changes for a reviewed split.

Memory Store does not split pages during audit or relationship proposal commands.

## Complete one review cycle

Generate the work item for one subject page:

```sh
mem graph relationship-audit --vault <vault> \
  --page wiki/projects/example.md --max-pages 1 --prompt
```

The prompt command prints a procedure and work-item data. It does not create a proposal.

After the review creates a proposal, use this command sequence:

```sh
mem validate-patch <patch-id> --vault <vault>
mem apply-patch <patch-id> --vault <vault>
mem validate --vault <vault>
mem graph lint --vault <vault> --json
```

Run `mem apply-patch` only after proposal review and approval.

Resolve a pending proposal before another review targets the same page. Do not bypass the pending-proposal overlap check.

## Evaluate the result

Review coverage and relationship count are separate measurements. The audit reports both values.

Run a labeled retrieval suite before and after an approved group of relationship changes:

```sh
mem evaluate retrieval --vault <vault> --suite <suite.json> --json
```

The evaluation reports recall, ranking metrics, leakage findings, and returned-context measurements.

Export the current active knowledge projection for graph inspection:

```sh
mem graph export --vault <vault> --format graphml \
  --layer memory --projection knowledge --active-only
```

See [Graph visualization](graph-visualization.md) for projection and export behavior.

See [Usage](usage.md#extract-relationship-candidates) for local and remote relationship extraction commands.
