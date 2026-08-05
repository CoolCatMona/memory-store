# Agent integrations

Memory Store generates configuration for Claude Code, Codex, OpenCode, and Pi.
The generator uses the selected vault and setup scope. Generated MCP commands
use stdio transport and the standard tool profile.

Preview the files before setup:

```sh
mem setup agent codex --vault <vault> --mode mcp --scope user --dry-run --verbose
```

Replace `codex` with `claude`, `opencode`, `pi`, or `all` as required.
Remove `--dry-run` only after you review the paths and configuration changes.

The setup generator and its dry-run preview define the configuration for the
installed Memory Store version. Use that preview when you review client command
arguments or file formats.

See [MCP setup](../docs/mcp.md) for transports, tool profiles, protocol
revisions, and HTTP controls.
