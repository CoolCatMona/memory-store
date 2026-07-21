# MCP Setup

MCP is optional. The `mem` CLI works without it, and the vault remains plain Markdown plus Git either way.

Use MCP when an agent supports local MCP servers and you want structured memory tools instead of shelling out to `mem search` and `mem read`.

Generated MCP configs run `mem` from PATH. Install the CLI first from the `memory-store` checkout with `uv tool install ".[all-local]"`. Setup generates the `standard` tool profile, which is also the server default, and sets `MEMORY_LOCAL_ONLY=1` so SentenceTransformers uses only an already cached model.

`memory_search` accepts the same search modes as the CLI. Its default result count, hard limit, and returned snippet budget come from `memory.yaml`. If vector search is enabled for the vault, MCP search can use `hybrid`, `semantic`, or `vector` retrieval. Hybrid mode uses reciprocal rank fusion. Graph tools appear in tool discovery only when graph indexing is enabled for the vault; a running server notices that configuration change without a restart.

The MCP server is vault-scoped, not project-scoped. In normal use, the agent starts `mem mcp serve` from its own MCP configuration and passes an explicit vault path. The current working directory should not matter.

## Multiple Agents

Several agent sessions can use one vault safely, including separate stdio MCP processes. Memory Store coordinates them with cross-process locks under `.generated/locks/`:

- proposal creation is short and independently queued;
- approved Markdown and Git writes run one at a time;
- catalog, vector, graph, and Obsidian rebuilds do not run across active readers of the same generated layer;
- new proposals record hashes for their target files, so apply rejects a proposal only when one of those targets changed after review;
- structured evidence proposals do not rewrite the shared source registry. Apply registers the approved raw source as a serialized mechanical step.

Existing vaults need no migration. Older append-only source-registry proposal sections are recognized and applied through the same mechanical step.

The default lock wait is 300 seconds. A timeout returns `vault_busy` with `retryable: true` and best-effort holder metadata. Wait briefly and retry; do not delete lock files. Lock files are coordination metadata, not durable memory.

Applying on the current branch is the default. Do not use `--branch` or MCP `create_branch: true` when several agents share one worktree. Branch switching changes the shared worktree for every process. Use branch mode only with a dedicated Git worktree.

Independent proposals can apply in either order. Two proposals for the same page remain a real content conflict: after the first applies, the second returns `stale_patch_targets` and must be regenerated from the current page. `--skip-dirty-check` does not bypass this stale-target check.

For many long-running clients, one localhost HTTP server is the simplest broker because all clients share one process and model cache. Stdio remains supported and uses the same cross-process locks. The HTTP process must be started and supervised separately; generated agent configs currently use stdio.

## Manual Server Run

Most users do not run the stdio server by hand. The agent launches it from generated config. If you do run it manually for testing, pass the vault path explicitly:

```sh
mem mcp serve --vault <vault-path> --transport stdio --tool-profile standard
```

Press Ctrl+C to stop a manual stdio server. The server logs `state="STARTED"` on launch and `state="STOPPED" reason="ctrl_c"` on a Ctrl+C shutdown.

Omit `--scope` for manual runs. The server reads the vault scope from `memory.yaml`. If you pass `--scope`, it must exactly match the vault scope.

The default transport is local `stdio`. A localhost HTTP transport is also available for clients that can connect to an MCP URL:

```sh
mem mcp serve --vault <vault-path> --transport http --host 127.0.0.1 --port 8765 --tool-profile standard
```

The HTTP endpoint is:

```text
http://127.0.0.1:8765/mcp
```

HTTP is a separate opt-in because it opens a local listener. Keep the default localhost bind unless you have a specific reason to expose it.

## Tool Profiles

| Profile | Tools | Use when |
|---|---|---|
| `minimal` | Core search/read tools plus note, single-relationship, bulk-relationship, and advanced patch proposals | Lowest context overhead. |
| `standard` | Minimal plus related/recent/source reads, patch validation, relationship extraction when enabled, and read-only graph tools when graph is enabled | Generated and default safe profile. Supports proposals and review, but not apply. |
| `full` | Standard plus approved patch apply, audit, index checks, retrieval evaluation, and graph check/rebuild/lint | Maintenance profile. |
| `proxy` | `memory` | The MCP client handles one compact tool better than many tools. |

`memory_propose_note` is the normal durable write tool in every direct profile. `memory_propose_patch` is the advanced path for callers that need to author an exact multi-file diff. `memory_apply_patch` is only in the `full` profile; it requires an approval argument exactly equal to `APPLY <patch-id>` and validates immediately before applying.

## Agent Setup

Pass `--vault <vault-path>` so generated config points at the memory vault directly. The agent can then be started from any project directory.

### User/Global Setup

Use this when you want an agent working in any project directory to access a memory vault stored elsewhere on the filesystem. This is the recommended setup.

| Agent | Command | Generated MCP config | Server id |
|---|---|---|---|
| Codex | `mem setup agent codex --mode mcp --scope user --vault <vault>` | `~/.codex/config.toml` plus `~/.codex/AGENTS.md` | `local_memory_<vault-scope>` |
| Claude Code | `mem setup agent claude --mode mcp --scope user --vault <vault>` | `~/.claude.json` plus `~/.claude/CLAUDE.md` | `local-memory-<vault-scope>` |
| OpenCode | `mem setup agent opencode --mode mcp --scope user --vault <vault>` | `~/.config/opencode/opencode.json` | `local-memory-<vault-scope>` |
| Pi adapter | `mem setup agent pi --mode mcp-adapter --scope user --vault <vault>` | `~/.config/mcp/mcp.json` plus `~/.pi/README.md` | `local-memory-<vault-scope>` |

Use `--verbose` to see each file as it is checked, created, updated, or skipped.

### Project Setup

Use this only when you want the integration files to live in the vault itself, or when the vault is also the project where the agent starts. It is not the recommended setup for a memory vault stored elsewhere on the filesystem.

| Agent | Command | Generated MCP config | Server id |
|---|---|---|---|
| Codex | `mem setup agent codex --mode mcp --scope project` | `.codex/config.toml` | `local_memory` |
| Claude Code | `mem setup agent claude --mode mcp --scope project` | `.mcp.json` plus `CLAUDE.md` | `local-memory` |
| OpenCode | `mem setup agent opencode --mode mcp --scope project` | `opencode.jsonc` | `local-memory` |
| Pi adapter | `mem setup agent pi --mode mcp-adapter --scope project` | `.pi/mcp.json` | `local-memory` |

Generated configs use the vault path and the vault scope from `memory.yaml`, select the `standard` profile, and enable cache-only model loading with `MEMORY_LOCAL_ONLY=1`. User/global setup writes absolute vault paths. Setup appends managed Markdown/TOML blocks and merges JSON config so existing unrelated content is preserved.

Generated MCP configs also append metadata-only logs to:

```text
<vault>/.generated/mcp.log
```

The log records server start/stop, tool calls, errors, and write-like operations such as patch proposals and graph rebuilds. It does not record raw search text, page contents, or patch diffs.

Set `--log-level debug` for metadata-only phase events. Tool events include an operation id, sanitized request correlation, outcome, and elapsed time. Increasing verbosity does not enable memory-content logging.

For stdio MCP, stdout is reserved for JSON-RPC messages. Human-readable lifecycle logs go to stderr and, when configured, the log file.

When a client supplies `_meta.progressToken`, the server sends standard `notifications/progress` messages. Stdio clients receive JSON-RPC notifications before the final response. Streamable HTTP clients receive request-local SSE events on the `POST` response. Clients that do not request progress keep the existing response behavior.

`memory_search` accepts `"explain": true` for freshness, candidate counts, ranking strategy, and a content-free timeline. The full-profile `memory_apply_patch` and `memory_graph_rebuild` tools accept the same flag for their operation timelines.

## Verify MCP Setup

Run:

```sh
mem doctor --agent codex
mem doctor --agent claude
mem doctor --agent opencode
mem doctor --agent pi
```

For user/global setup, include `--scope user` and the vault path:

```sh
mem doctor --vault <vault> --agent codex --scope user
```

For user/global setup, start the agent from any project folder and confirm the expected MCP server appears in that agent's tool list.

For project-local setup, start the agent from the vault folder.

If the agent reports a scope mismatch, remove the manual `--scope` value or update it to match `memory.yaml`.

## Graph Tools

Graph tools are read-only except `memory_graph_rebuild`, which only regenerates disposable `.generated/` artifacts.

Enable graph queries before using these tools:

```sh
mem graph enable --vault <vault>
mem graph rebuild --vault <vault>
```

Available MCP tools:

- `memory_graph_search` finds memory pages, repositories, source files, and qualified code symbols.
- `memory_graph_related` returns nearby nodes for a page path, document id, code entity, owner, or alias node.
- `memory_graph_path` returns a shortest path between two graph nodes.
- `memory_graph_relationships` lists explicit assertions and projected ids for legacy entries.
- `memory_graph_relationship` reads one assertion by stable id.
- `memory_graph_propose_relationship` proposes an add, update, or supersession without applying it.
- `memory_graph_propose_relationships` creates one patch for several reviewed assertions.
- `memory_graph_check` checks generated graph artifacts in the `full` profile.
- `memory_graph_rebuild` rebuilds generated graph artifacts in the `full` profile.
- `memory_graph_lint` reports likely duplicate entities and relationship warnings in the `full` profile.

`memory_graph_search`, `memory_graph_related`, and `memory_graph_path` accept an optional `layer` of `memory`, `code`, or `all`. When omitted, they use `retrieval.graph.default_layer` from `memory.yaml`, which defaults to `memory` for a readable vault-focused view.

Graph tools stay within the configured vault and use the same generated graph data as the CLI.

The built-in JSON backend needs no optional dependency. To select the optional embedded Kuzu query backend, install the extra and enable it before rebuilding:

```sh
uv tool install ".[graph-db]" --force
mem graph enable --vault <vault> --backend kuzu
mem graph rebuild --vault <vault>
mem graph check --vault <vault>
```

Both backends are disposable local indexes over Markdown.

### Optional Relationship Extraction

When `extraction.enabled: true`, the standard and full profiles also expose `memory_graph_extract_relationships`. It reads one vault-local raw source and returns resolved, unresolved, conflicting, and duplicate candidates. It may call the configured model endpoint, so its MCP annotation has `openWorldHint: true`; local Ollama remains the default.

Extraction does not create a patch. After review, pass resolved candidate objects to `memory_graph_propose_relationships`. This separation prevents a model call from silently writing memory. Remote extraction requires the vault and environment opt-ins documented in [Security](security.md#relationship-extraction).

## Durable Write Proposals

Use `memory_propose_note` for a normal write. It accepts a title, page type, Markdown content, optional existing vault-local sources, and optional session evidence. The tool creates schema-complete frontmatter, proposes a raw evidence page when needed, builds the unified diff, and validates the proposal before returning its patch id.

Example arguments:

```json
{
  "title": "Use phased rollout",
  "memory_type": "decision",
  "content": "Adopt a phased rollout for the onboarding change.",
  "evidence": "The planning review approved a phased rollout.",
  "owners": ["Platform team"],
  "relationships": [
    {
      "predicate": "DEPENDS_ON",
      "target": "wiki/projects/onboarding.md",
      "statement": "The rollout depends on the onboarding project plan.",
      "confidence": "high",
      "valid_from": "2026-07-21"
    }
  ]
}
```

When a detailed relationship has a statement but no `evidence` path, the session evidence above is stored under `raw/imports/` and attached to that new relationship. Use an explicit `evidence` value only when a different vault-local raw source supports the fact.

Each relationship target must be an existing vault page or its frontmatter id.

Use `memory_propose_patch` only for advanced changes that require a caller-authored unified diff or Codex `apply_patch` block. Neither proposal tool changes durable files.

## Patch Application

`memory_apply_patch` is available only in the `full` profile. It is intentionally gated:

- the tool call must include an approval phrase such as `APPLY <patch-id>`;
- the server validates the patch immediately before applying it;
- the user must explicitly approve the action in the agent client.

Example tool arguments:

```json
{
  "patch_id": "patch_2026_06_28_example",
  "approval": "APPLY patch_2026_06_28_example",
  "skip_dirty_check": false
}
```

The CLI path remains available:

```sh
mem propose-note --vault <vault> --title "Use phased rollout" --type decision --content "Adopt a phased rollout." --evidence "The planning review approved the rollout." --owner "Platform team"
mem validate-patch <patch-id> --vault <vault>
mem apply-patch <patch-id> --vault <vault>
```

Both MCP and CLI apply paths require explicit approval. A successful apply refreshes the catalog and every enabled vector and graph layer.

Current-branch apply is the safe default for a shared vault. `no_branch` remains accepted by MCP for older clients. To opt into a review branch in a dedicated worktree, pass `--branch` to the CLI or `"create_branch": true` to MCP.

Use `skip_dirty_check` only after reviewing unrelated dirty tracked files in the vault. The server still validates the patch and Git can still reject target-file conflicts.

## HTTP Transport

The HTTP transport implements the current MCP JSON-RPC Streamable HTTP contract. `initialize` negotiates a supported client protocol revision and falls back to the latest supported revision when necessary. Modern requests send `Accept: application/json, text/event-stream`; requests after initialization also send the negotiated `MCP-Protocol-Version` header. Successful request messages normally return JSON. A request with a progress token receives request-local SSE progress events and then its final JSON-RPC result. Notifications return HTTP 202. `GET /mcp` returns 405 because the server does not provide a long-lived SSE stream.

Run it with:

```sh
mem mcp serve --vault <vault-path> --transport http --host 127.0.0.1 --port 8765 --log-file <vault-path>/.generated/mcp.log
```

The HTTP boundary remains local and authenticated when configured. By default:

- the server binds to `127.0.0.1`;
- non-loopback binding is rejected;
- request bodies are capped at 1 MiB;
- browser `Origin` headers must be loopback;
- bearer auth is enforced when `MEMORY_STORE_MCP_TOKEN` is set.

For a token-protected local server:

```sh
MEMORY_STORE_MCP_TOKEN="choose-a-local-token" mem mcp serve --vault <vault-path> --transport http --port 8765
```

For a non-loopback bind, you must opt in and provide bearer auth:

```sh
MEMORY_STORE_MCP_TOKEN="choose-a-local-token" mem mcp serve --vault <vault-path> --transport http --host 0.0.0.0 --allow-remote-bind
```

Only do that on a trusted network. Most users should keep HTTP on localhost or use stdio.

Example URL-style MCP config:

```json
{
  "mcpServers": {
    "local-memory-http": {
      "url": "http://127.0.0.1:8765/mcp",
      "headers": {
        "Authorization": "Bearer ${MEMORY_STORE_MCP_TOKEN}"
      }
    }
  }
}
```

If you are not using a token, omit the `headers` block.

## Current Limits

- The server emits request-scoped progress notifications when the client supplies a progress token. It does not provide a long-lived `GET` SSE stream.
- Patch application is limited to the `full` profile and requires an exact approval phrase.
