# Propose Memory Update

Create a reviewed structured note proposal for a normal durable memory change.

Propose memory when the user explicitly asks to remember something, states a
stable preference or standing rule, changes a durable project fact or decision,
corrects stale memory, provides source material worth citing later, or creates
a follow-up that should survive the current session.

Use `memory_propose_note` or `mem propose-note`. Provide:

- the reason for the change;
- source paths that support it;
- the page type, title, and durable content;
- any uncertainty or review risk.

When the update records a durable fact between two pages, include a specific
typed relationship with a short statement. Point its evidence at a vault-local
raw source and include confidence or validity dates when they are known. Do not
turn an inference from nearby text into a durable relationship without evidence.

The structured tool creates schema-valid frontmatter, proposes session evidence
when supplied, builds the exact diff, and validates the result. Use
`memory_propose_patch` or `mem propose` only when an advanced multi-file change
requires a caller-authored diff.

Do not directly mutate durable wiki pages during proposal work. The user should
review and explicitly approve a patch before it is applied.
