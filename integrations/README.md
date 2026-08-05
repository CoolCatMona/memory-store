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

Run the same setup command after a Memory Store upgrade. Setup replaces the
matching marker-delimited instruction block and keeps text outside that block.
It appends a managed block when the target has no matching markers.

Project-scoped Claude setup refreshes managed blocks in `AGENTS.md` and
`CLAUDE.md`. User-scoped setup refreshes the selected agent's global
instruction file. Start a new agent session after the update.

See [MCP setup](../docs/mcp.md) for transports, tool profiles, protocol
revisions, and HTTP controls.
