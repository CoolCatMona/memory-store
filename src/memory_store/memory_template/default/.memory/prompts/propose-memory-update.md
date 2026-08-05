# Propose a memory update

Use `memory_propose_note` or `mem propose-note` for one durable page.

Supply:

- the page type and title;
- the complete durable body;
- supporting vault-local sources;
- uncertainty that affects status or confidence;
- relationship assertions supported by raw evidence.

An update to an existing path replaces that page body. Review the generated diff
for lost sections. The command sets supported frontmatter and creates a pending
proposal. It does not apply the proposal.

Use `memory_propose_patch` or `mem propose --diff-file <file>` for an advanced
multi-file change. Include the rationale separately.

Review extracted relationship candidates, exact evidence, unresolved entities,
duplicates, and conflicts. Update or supersede a matching stable relationship
identifier.

Apply only the patch that the user explicitly approves.
