# MCP Guide

MCP support is optional. The CLI works without MCP.

Run the local stdio server:

```sh
mem mcp serve --vault . --transport stdio --tool-profile minimal
```

Keep the server local and expose only narrow memory tools:

- `memory.search`
- `memory.read`
- `memory.related`
- `memory.propose_patch`
- `memory.validate_patch`
- `memory.index_status`
- `memory.lint`
- `memory.audit`

Do not expose arbitrary shell execution, broad filesystem writes, network requests, email, chat posting, or repository deletion.
