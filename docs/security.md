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

Provider credentials belong in `.env`, not `memory.yaml`. `.env` is excluded from Git by the template.

## Relationship Extraction

Relationship extraction is disabled by default and uses local Ollama when selected in the installer. It treats source text as untrusted data, sends a bounded source excerpt and bounded entity catalog, requires strict JSON, resolves only exact existing entities, and verifies a short evidence quote verbatim before returning a candidate.

A remote extraction request requires both `extraction.allow_remote: true` in `memory.yaml` and `MEMORY_STORE_ALLOW_REMOTE_EXTRACTION=true` in the environment. The source, subject, and entity catalog must remain within the vault scope and at or below `extraction.remote_max_sensitivity`; the default ceiling is `public`. Secret-pattern detection runs before the request. These checks reduce risk but cannot make a third-party endpoint local or private.

Extraction never writes durable memory. A separate proposal operation creates a normal patch, and application still requires explicit approval.

## Raw Sources

Existing files under `raw/` are immutable by default. Agents may add raw source files through ingestion, but they should not rewrite existing source content.

## MCP HTTP

`mem mcp serve --vault <vault-path> --transport http` binds to `127.0.0.1` by default. Keep that default unless you have a clear reason to expose the server beyond your machine.

When `MEMORY_STORE_MCP_TOKEN` is set, HTTP requests must include a matching bearer token. Non-loopback binding requires both `--allow-remote-bind` and bearer auth.

The HTTP server negotiates supported MCP protocol revisions and validates modern `Accept` and `MCP-Protocol-Version` headers. It also rejects non-loopback browser origins and oversized request bodies. These checks are guardrails, not a reason to expose a memory vault on an untrusted network.

## MCP Logs

Generated MCP configs append operational logs to `.generated/mcp.log` inside the vault. Logs record lifecycle events, tool names, result counts, patch ids, and generated artifact paths. They should not contain raw page contents, search text, or patch diffs.
