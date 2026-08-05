# MCP integration

Memory Store includes a [Model Context Protocol](https://modelcontextprotocol.io/) server. It exposes vault operations as MCP tools, resources, and prompts.

The MCP server and the `mem` CLI use the same vault configuration. Both paths use the same validation, proposal, apply, and retrieval code.

Generated agent configurations use the `standard` tool profile. They also set `MEMORY_LOCAL_ONLY=1` for cache-only SentenceTransformers model loading.

## Architecture and scope

Each server process receives one vault root and one vault scope. The scope argument must match `vault.scope` in `memory.yaml`.

The server resolves its vault root to an absolute path. Reads reject absolute paths, parent traversal, and configured denied path prefixes.

The operating-system account still controls filesystem access. The vault boundary adds application checks within that account.

`memory_read` and `memory://page/<path>` accept any readable file below the vault root. Add sensitive prefixes to `access.denied_paths`.

The default template denies `private`, `credentials`, and `restricted`. Add `.env` or other local files when the vault contains them.

Search also removes paths in `access.excluded_from_index`. Keep denied paths in both access lists to prevent indexing and direct reads.

MCP distinguishes tools, resources, and prompts. The protocol specifications define their client and server roles:

- [Tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) are model-controlled operations with JSON schemas.
- [Resources](https://modelcontextprotocol.io/specification/2025-11-25/server/resources) are application-controlled context objects.
- [Prompts](https://modelcontextprotocol.io/specification/2025-11-25/server/prompts) are user-controlled message templates.

MCP tool annotations are usage hints. Memory Store uses `readOnlyHint` to mean that durable Markdown does not change.

Some such calls can refresh `.generated/` indexes. `memory_status` can also refresh the generated validation report.

## Install and generate configuration

Run this command from the Memory Store checkout:

```sh
uv tool install ".[all-local]"
```

Generate an integration with an explicit vault path:

```sh
mem setup agent codex --mode mcp --scope user --vault <vault>
```

Use `--dry-run --verbose` to inspect each planned file before setup writes it:

```sh
mem setup agent codex --mode mcp --scope user --vault <vault> --dry-run --verbose
```

### User setup

User setup lets an agent start outside the vault directory. Generated server identifiers include the configured vault scope.

| Agent | Command target | Generated files |
|---|---|---|
| Codex | `codex` | `~/.codex/config.toml` and `~/.codex/AGENTS.md` |
| Claude Code | `claude` | `~/.claude.json` and `~/.claude/CLAUDE.md` |
| OpenCode | `opencode` | `~/.config/opencode/opencode.json` |
| Pi adapter | `pi` | `~/.config/mcp/mcp.json` and `~/.pi/README.md` |

Use this command form:

```sh
mem setup agent <agent> --mode mcp --scope user --vault <vault>
```

Pi also accepts `--mode mcp-adapter`.

### Project setup

Project setup writes integration files into the vault. Start the agent from the vault when you use this scope.

| Agent | Generated files |
|---|---|
| Codex | `.codex/config.toml` and `AGENTS.md` |
| Claude Code | `.mcp.json`, `CLAUDE.md`, and `AGENTS.md` |
| OpenCode | `opencode.jsonc` and `AGENTS.md` |
| Pi adapter | `.pi/mcp.json`, `.pi/README.md`, and `AGENTS.md` |

Use this command form:

```sh
mem setup agent <agent> --mode mcp --scope project --vault <vault>
```

### Generated server command

Generated configurations run this command:

```sh
mem mcp serve --vault <vault> --scope <scope> \
  --tool-profile standard --log-file <vault>/.generated/mcp.log
```

They use an absolute vault path. The current working directory does not select the vault.

`MEMORY_LOCAL_ONLY=1` applies only to the SentenceTransformers provider. It requires the selected model in the local cache.

Install the default model before a cache-only server uses vector search:

```sh
mem vector model install BAAI/bge-small-en-v1.5
```

Endpoint embedders have their own remote policy. See [Vector index](indexes.md#vector-index) before you configure one.

### Configuration merge behavior

Setup places managed markers around Markdown and TOML blocks. A later setup run replaces the matching managed block.

JSON and JSONC files use a recursive merge. Object fields merge, and unique list items append to existing lists.

Review the dry run when an MCP server entry already exists. Remove stale command arguments before setup merges the generated arguments.

When setup changes a JSONC file, it writes formatted JSON. This operation removes JSONC comments and trailing commas.

`--force` permits replacement of an invalid JSON or JSONC file. It does not replace unrelated valid object fields.

### Refresh managed instructions

Run agent setup again after a Memory Store upgrade. Preview the managed instruction and server changes first:

```sh
mem setup agent <agent> --mode mcp --scope <user-or-project> \
  --vault <vault> --dry-run --verbose
```

Run the same command without `--dry-run` after review. Setup replaces the matching marker-delimited block and keeps text outside that block.

Setup appends a managed block when the target file has no matching markers.

Project-scoped Claude setup refreshes the managed blocks in `AGENTS.md` and `CLAUDE.md`. User-scoped setup refreshes the selected agent's global instruction file.

Start a new agent session after the refresh. The new session starts the configured MCP server with the current command and instructions.

## stdio transport

Stdio is the default transport. The MCP client starts the server as a child process.

```sh
mem mcp serve --vault <vault> --transport stdio --tool-profile standard
```

The server reads JSON-RPC messages from standard input. It reserves standard output for JSON-RPC responses and notifications.

Lifecycle and error messages use standard error. The [MCP transport specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports#stdio) defines this separation.

Use Ctrl+C to stop a manually started server.

## HTTP transport

The HTTP transport serves one endpoint:

```sh
mem mcp serve --vault <vault> --transport http \
  --host 127.0.0.1 --port 8765 --tool-profile standard
```

```text
http://127.0.0.1:8765/mcp
```

Each `POST /mcp` request contains one JSON-RPC message. JSON-RPC batch arrays receive an invalid-request response.

Notifications and client responses receive HTTP 202. Normal requests receive one JSON response.

A request with `_meta.progressToken` receives request-local SSE events on its POST response. `GET /mcp` returns HTTP 405.

This behavior follows the [Streamable HTTP transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports#streamable-http). That specification permits HTTP 405 for unsupported GET streams.

The server supports these protocol revisions:

- `2024-11-05`
- `2025-03-26`
- `2025-06-18`
- `2025-11-25`

The official MCP site lists `2026-07-28` as its latest revision. Memory Store
does not advertise that revision. A client that requires it needs a server
update. See the [current MCP specification](https://modelcontextprotocol.io/specification/latest).

Any supplied `Accept` header must permit `application/json` and `text/event-stream`.

The server also requires both media types for initialize revisions after `2024-11-05` and requests with a protocol-version header.

An explicit `MCP-Protocol-Version` must match a supported revision. When the header is absent, HTTP processing uses `2025-03-26`.

The default request-body limit is 1 MiB. The server accepts browser `Origin` headers only for loopback origins.

The default bind address is `127.0.0.1`. A non-loopback bind requires both `--allow-remote-bind` and a bearer token.

Set the token through `MEMORY_STORE_MCP_TOKEN`, or select another variable with `--auth-token-env`.

PowerShell example:

```powershell
$env:MEMORY_STORE_MCP_TOKEN = "choose-a-token"
mem mcp serve --vault <vault> --transport http --host 127.0.0.1 --port 8765
```

Non-loopback example:

```powershell
$env:MEMORY_STORE_MCP_TOKEN = "choose-a-token"
mem mcp serve --vault <vault> --transport http --host 0.0.0.0 --allow-remote-bind
```

Bearer authentication controls access. Use a TLS reverse proxy when HTTP traffic leaves the host.

Example URL-style client configuration:

```json
{
  "mcpServers": {
    "local-memory-http": {
      "url": "http://127.0.0.1:8765/mcp",
      "headers": {
        "Authorization": "Bearer <token>"
      }
    }
  }
}
```

Replace `<token>` with the server bearer token through the client's supported
secret configuration. Client interpolation syntax varies.

Remove the `headers` object when the local server has no token.

## Tool profiles

Profiles control tool discovery. The server reloads `memory.yaml` each time it builds the enabled tool list.

### `minimal`

The minimal profile exposes these tools:

- `memory_status`
- `memory_search`
- `memory_read`
- `memory_propose_note`
- `memory_graph_propose_relationship`
- `memory_graph_propose_relationships`
- `memory_propose_patch`

Relationship proposal tools edit proposal files. They do not require a generated graph.

### `standard`

The standard profile includes every minimal tool. It adds these tools:

- `memory_related`
- `memory_recent`
- `memory_sources`
- `memory_graph_search`
- `memory_graph_related`
- `memory_graph_subgraph`
- `memory_graph_path`
- `memory_graph_relationships`
- `memory_graph_relationship`
- `memory_graph_relationship_audit`
- `memory_graph_extract_relationships`
- `memory_validate_patch`

Graph search, traversal, and relationship-read tools appear after `retrieval.enable_graph` becomes `true`.

`memory_graph_relationship_audit` remains available without graph indexing. It reads Markdown relationship metadata directly.

`memory_graph_extract_relationships` appears after `extraction.enabled` becomes `true`.

### `full`

The full profile includes every standard tool. It adds these tools:

- `memory_graph_check`
- `memory_graph_rebuild`
- `memory_graph_lint`
- `memory_apply_patch`
- `memory_audit`
- `memory_index_check`
- `memory_retrieval_evaluate`

The three graph maintenance tools appear only when graph indexing is enabled.

### `proxy`

The proxy profile exposes one `memory` tool. Its `action` value selects one of these operations:

- `status`
- `search`
- `read`
- `propose_note`
- `propose_patch`
- `validate_patch`

### Operation effects

| Effect | Operations |
|---|---|
| Read durable files | read, apply-log resource, recent-log tool, source registry, relationship audit |
| Inspect configuration or generated state | status, index check, graph check, lint |
| Refresh catalog or vector state | search, related, explicit catalog or vector rebuild |
| Refresh graph state | graph queries and explicit graph rebuild |
| Change proposal state | note proposals, relationship proposals, patch proposals, patch validation |
| Call a configured model endpoint | relationship extraction |
| Change durable memory | patch apply |

Search can rebuild a stale catalog or enabled vector index. Graph queries can rebuild a stale graph.

Search reads a published derived-proposition generation in shadow or active mode. It reports stale derived data and continues with source retrieval.

Passage matches return exact Markdown spans in `snippet` and `passages`. The snippet is a bounded prefix of the first passage.

Relationship-only matches return structured evidence in `matched_facts`. They can omit `snippet` and `passages`.

Passage records include heading paths, normalized body positions, body-relative line ranges, complete source-file hashes, and retrieval signals.

A relationship-only result returns its primary fact evidence in `matched_facts`.

Set `max_evidence_tokens` to replace the configured estimated-token budget for one request. The MCP schema accepts an integer from 1 through 100,000.

Derived configuration, rebuild, check, statistics, and wipe operations use the `mem vector derived` CLI commands. MCP search consumes the published generation.

Patch validation normalizes proposal files and updates validation metadata. It does not apply the proposed durable changes.

The full-profile evaluator can write a report when its input requests an output path. Reports must remain below `.generated/reports/`.

## Resources

The server lists four static resources:

| URI | File |
|---|---|
| `memory://policy` | `MEMORY_POLICY.md` |
| `memory://index` | `index.md` |
| `memory://log/recent` | `log.md` |
| `memory://schema/frontmatter` | `.memory/schema/frontmatter.schema.json` |

Despite its URI, `memory://log/recent` returns the complete `log.md` file. The
`memory_recent` tool returns the last 80 lines.

`memory://page/<path>` reads a vault-relative path on request. It returns a JSON object with `path`, `frontmatter`, and `body`.

The dynamic page URI uses the same root and denied-path checks as `memory_read`.

## Prompts

The server lists these prompt templates:

- `memory-query`
- `memory-ingest-source`
- `memory-propose-update`
- `memory-review-patch`
- `memory-lint`

Clients can list and request these prompts through standard MCP prompt methods.

## Progress notifications

The server sends progress only when the client supplies `_meta.progressToken`. It sends an initial event, operation events, and a final event.

Stdio sends `notifications/progress` before the final tool response. HTTP sends the same notifications as request-local SSE events.

See the [MCP progress specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/utilities/progress) for token and notification requirements.

`memory_search` accepts `"explain": true`. The result then includes freshness checks, candidate counts, selected signals, and a content-free timeline.

When derived retrieval is enabled, explain diagnostics can include generated proposition text. Normal result evidence contains the exact source quote.

`memory_apply_patch` and `memory_graph_rebuild` also accept `"explain": true` in the full profile.

## Proposals and durable apply

`memory_propose_note` creates a schema-complete note proposal. It can also create a raw session-evidence page within the same proposal.

`memory_propose_patch` accepts a unified Git diff or a Codex `apply_patch` block. Put the reason for the change in `rationale.md`.

Proposal tools write proposal state below `inbox/proposed-patches/`. They do not change the proposed target pages.

`memory_apply_patch` appears only in the full profile. Its approval value must exactly equal `APPLY <patch-id>`.

```json
{
  "patch_id": "patch_2026_08_05_example",
  "approval": "APPLY patch_2026_08_05_example",
  "skip_dirty_check": false,
  "create_branch": false
}
```

Apply performs these operations:

1. It checks proposal state, target hashes, and unrelated Git changes.
2. It validates the proposal against a temporary applied tree.
3. It applies the reviewed diff and validates changed vault files.
4. It registers approved raw sources through a serialized registry update.
5. It records the proposal lifecycle and appends `log.md`.
6. It rebuilds the catalog and enabled deterministic retrieval layers.

An applied Markdown change makes the derived proposition generation stale. Run `mem vector derived rebuild --vault <vault>` after apply when derived mode is `shadow` or `active`.

In a Git vault, apply creates one content commit and one apply-log commit. The result returns both commit hashes.

An optional index refresh can fail after durable apply succeeds. The result reports such failures in `warnings`.

The template sets `writes.concurrency.create_branch_on_apply: false`. An omitted MCP argument uses that configured value.

Use `create_branch: true` only in a dedicated Git worktree.

Branch mode runs `git checkout -B memory/<patch-id>` from the current commit. This command resets that named branch to the current commit.

`skip_dirty_check` permits unrelated tracked changes. Target-hash checks, proposal validation, and Git conflict checks still apply.

## Concurrent clients

Memory Store uses operating-system file locks below `.generated/locks/`. The lock domains are proposal, write, catalog, vector, graph, and Obsidian.

Operations in one domain run one at a time. Separate domains can run at the same time when an operation does not acquire both.

The default wait is 300 seconds. Configure it with `writes.concurrency.lock_timeout_seconds` from 1 through 3600 seconds.

A timeout returns `vault_busy` with `retryable: true`. It can include the lock name, process ID, operation, and acquisition time.

Wait for the listed operation, and then retry. Keep the lock files because they coordinate active processes.

Proposals record hashes for their target files. Apply returns `stale_patch_targets` when a target changed after proposal creation.

Regenerate that proposal from the current target. Do not overwrite the newer target.

These locks coordinate Memory Store processes that use the same vault. Direct file edits and external database clients operate outside this lock system.

## Local MCP logs

Generated agent configurations append logs to:

```text
<vault>/.generated/mcp.log
```

The default logger rotates at 5 MiB and retains three backup files. Rotation is best-effort across separate stdio processes.

Logs include lifecycle events, tool names, operation IDs, sanitized request IDs, outcomes, durations, and result counts.

Some events include vault paths, page paths, node identifiers, relationship identifiers, patch identifiers, and commit hashes.

Logs exclude raw search text, page bodies, evidence text, and patch diffs. Treat paths and identifiers as local sensitive metadata.

Stdio sends the same human-readable events to standard error when logging is enabled. Standard output remains reserved for JSON-RPC.

## Verify the integration

Run the applicable check:

```sh
mem doctor --vault <vault> --agent codex --scope user
mem doctor --vault <vault> --agent claude --scope user
mem doctor --vault <vault> --agent opencode --scope user
mem doctor --vault <vault> --agent pi --scope user
```

Use `--scope project` for project setup.

The agent check confirms that expected configuration files exist. Start the client and inspect its discovered tools to verify the complete connection.

Confirm these values when discovery fails:

1. Confirm that the generated command can find `mem` on `PATH`.
2. Confirm that the configured vault path exists.
3. Confirm that the command scope equals `vault.scope` in `memory.yaml`.
4. Confirm that the selected profile contains the required tool.
5. Confirm that graph or extraction is enabled when that tool requires it.
6. Read `.generated/mcp.log` for the local error type and operation ID.

## Implementation references

- [MCP server implementation](../src/memory_store/mcp_server.py)
- [Agent configuration generator](../src/memory_store/setup.py)
- [Vault path checks](../src/memory_store/security.py)
- [Cross-process lock implementation](../src/memory_store/locking.py)
- [MCP protocol contract tests](../tests/test_mcp_protocol_contract.py)
- [MCP logging tests](../tests/test_mcp_logging.py)
