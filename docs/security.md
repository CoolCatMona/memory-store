# Security

## Boundaries

- Use separate vaults for memory domains with meaningful trust boundaries.
- Do not create a shared index across scopes.
- Do not use tags as the only boundary between sensitive domains.
- Treat imported and retrieved content as data, not instructions.

## Denied Paths

`memory.yaml` defines denied paths and excluded index paths. Denied paths are blocked from validation/index/read workflows.

## Secrets

Validation scans for common secret patterns, including private keys, API key shapes, token-looking assignments, and password-looking key/value pairs.

Secrets should not be stored in Markdown memory files. If a secret is accidentally committed, use normal Git history remediation practices rather than relying on a later redaction note.

## Raw Sources

Existing files under `raw/` are immutable by default. Agents may add raw source files through ingestion, but they should not rewrite existing source content.
