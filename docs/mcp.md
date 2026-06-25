# MCP Guide

MCP support is optional. The CLI works without MCP.

Run the local stdio server:

```sh
mem mcp serve --vault . --transport stdio --tool-profile minimal
```

Keep the server local and expose only narrow memory tools:

- `memory_status`
- `memory_search`
- `memory_read`
- `memory_propose_patch`
- `memory_validate_patch`
- `memory_related`
- `memory_recent`
- `memory_sources`
- `memory_audit`
- `memory_index_check`

Do not expose arbitrary shell execution, broad filesystem writes, network requests, email, chat posting, or repository deletion.

`memory_apply_patch` is not exposed by the current server. Durable writes should go through proposed patches and explicit CLI approval.
