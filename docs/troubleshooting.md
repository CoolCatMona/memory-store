# Troubleshooting

## `mem` Is Not Found

Install the tool from the repository with `uv`:

```sh
uv tool install ".[all-local]"
uv tool update-shell
```

You can also run the CLI directly from the repository without installing it:

```sh
uv run mem validate --vault .
```

If `mem` exists but still shows an older command shape after a local update, rebuild the installed package from the checkout:

```sh
uv tool install ".[all-local]" --force --reinstall-package memory-store
```

Then start a new terminal or agent session. Existing stdio MCP processes keep running the code they started with.

## Validation Fails For Missing Sources

Durable active pages need source paths when the vault policy requires sources. Add a valid raw source path or keep the page in `draft` or `candidate` status.

Sources must point inside the vault. Prefer importing or creating a note under `raw/` and citing that path from `sources`.

## Validation Fails For Missing Frontmatter

Durable wiki pages need YAML frontmatter. Start from the closest file in `templates/` and keep the required fields: `id`, `type`, `scope`, `title`, `status`, `created`, `updated`, `last_verified`, `confidence`, `sensitivity`, and `sources`.

## `validate-patch` Says The Diff Is Invalid

`changes.diff` should be a unified Git diff, not a Markdown note, summary, or pasted final file. Generate a diff from the vault root when possible:

```sh
git diff -- wiki/concepts/example.md > changes.diff
```

For a new file, the diff should include headers like `diff --git a/path b/path` and `+++ b/path`.

Codex `apply_patch`-style blocks are also valid when they start with `*** Begin Patch` and contain file add, update, delete, or move operations. If validation still fails, check that the operation context matches the current file contents.

`mem propose-note`, `mem propose`, and `mem validate-patch` normalize patch files to LF line endings. If an older proposal was written by another tool with CRLF endings, run `mem validate-patch` again before applying it.

## A Patch ID Looks Like A Directory

That is expected. Patch proposals live under `inbox/proposed-patches/<patch-id>/`.

- `patch.md` is the review summary.
- `changes.diff` is the diff that validation and apply use.
- `patch.yaml` is metadata.
- `validation.json` is the latest validation result.

## `apply-patch` Reports A Dirty Working Tree

Unrelated untracked files should not block patch application. Tracked edits inside the vault but outside the patch still block because applying over them would make rollback unclear. Commit, stash, or move those tracked vault edits before applying the patch.

Current-branch apply is the default. `--no-branch` is retained for compatibility, and `--branch` is an opt-in intended for a dedicated worktree. Neither option bypasses dirty-working-tree checks.

If you have reviewed the dirty files and they are unrelated, use the explicit escape hatch:

```sh
mem apply-patch <patch-id> --vault <vault> --skip-dirty-check
```

This still validates the patch and lets Git reject real conflicts. It only skips the pre-apply dirty-tree guard.

Generated `.generated/`, Obsidian view-pack, and unrelated untracked files do not count as durable dirt.

## An Operation Reports `vault_busy`

Another agent is applying a patch or rebuilding the same generated layer. Memory Store waits before returning this retryable error, so a timeout usually means a long vector or graph rebuild is still active. Check `.generated/mcp.log` for operation progress, wait, and retry.

Do not delete `.generated/locks/` while MCP or CLI processes are running. If every agent and `mem` process has stopped, stale owner JSON is harmless; the operating-system lock, not the JSON file, controls ownership.

## Apply Reports `stale_patch_targets`

One of the proposal's own files changed after the proposal was created. Read the current target, regenerate the proposal, and review the new diff. This check is independent of the dirty-tree guard and cannot be bypassed with `--skip-dirty-check`.

## Doctor Reports A Nested Parent Worktree

A vault may be stored inside another project directory, but it must still be its own Git root. Inheriting only the parent project's worktree is invalid because vault status, patches, commits, and rollback would no longer have an independent boundary.

Initialize Git from the vault directory, then rerun doctor:

```sh
cd <vault>
git init -b main
mem doctor --vault .
```

`mem init` creates a vault-local repository even when a parent worktree exists. Do not use `--skip-dirty-check` to work around a missing vault repository; that flag is only for reviewed, unrelated tracked edits inside a valid vault worktree.

## Windows PowerShell Encoding Or Patch Issues

Memory Store writes proposal files as UTF-8 with LF line endings. On older Windows PowerShell sessions, set UTF-8 mode before running manual patch commands if output looks garbled or non-ASCII paths fail:

```powershell
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
```

Windows PowerShell 5.1 does not support every PowerShell 7 encoding name, including `utf8NoBOM`. Prefer `mem propose-note` for normal writes, or `mem propose --diff-file ...` for an advanced prebuilt diff.

If Git is discovering a parent repository, initialize the vault as its own Git root. Setting `GIT_DIR=NUL` is a diagnostic for manual commands, not a normal Memory Store setup step.

## Search Finds Nothing

`mem search` checks the catalog and repairs it when it is missing or stale. If results are still unexpected, inspect and rebuild explicitly:

```sh
mem index check --vault <vault>
mem index rebuild --vault <vault>
mem search "expected phrase" --vault <vault> --json
```

Vector and graph query commands do the same freshness repair for their enabled layers. Use `mem vector doctor --vault <vault>` or `mem graph check --vault <vault>` when an optional dependency or configuration may be the problem.

## Local-Only Vector Search Cannot Find The Model

`MEMORY_LOCAL_ONLY=1` prevents SentenceTransformers from downloading models. Install the configured model into the local cache once, then check the vector layer:

```sh
mem vector model install BAAI/bge-small-en-v1.5
mem vector doctor --vault <vault>
```

Generated MCP configs set local-only mode so a background MCP search cannot start an unexpected model download.

## Git Hook Cannot Find `mem`

Install the CLI with `uv tool install ".[all-local]"` from the `memory-store` checkout so `mem` is available on PATH, or edit the hook to call `uv run mem ...` from this repository.

## MCP Says `memory.yaml` Is Missing

The MCP server is pointing at a folder that is not a memory vault. The `memory-store` tool repository does not have `memory.yaml`; only generated vaults do.

Check the configured vault path:

```sh
mem doctor --vault <vault> --agent codex --scope user
```

If the path is wrong, rerun setup with the real vault path:

```sh
mem setup agent codex --mode mcp --scope user --vault <vault>
```

Remove stale MCP entries that point at parent folders, drive roots, or old vault locations.

## MCP Is Not Showing As Online

Generated MCP configs write a local log at:

```text
<vault>/.generated/mcp.log
```

Check that file for `mcp.start`, `mcp.tool.start`, `mcp.tool.done`, `mcp.write`, and `mcp.error` events. If the file is missing, the agent probably did not start the MCP server or is using an older generated config. Rerun setup with the real vault path:

```sh
mem setup agent codex --mode mcp --scope user --vault <vault>
```

## HTTP MCP Returns 401 Or 403

401 means the server has bearer auth enabled. Send `Authorization: Bearer <token>` with the value from `MEMORY_STORE_MCP_TOKEN`.

403 usually means a browser request used a non-loopback `Origin`. Keep local HTTP clients on `127.0.0.1` or use stdio MCP instead.
