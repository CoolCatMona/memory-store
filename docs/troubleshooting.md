# Troubleshooting

Use the error code from `--json` output when the command provides one. The sections below use those codes where available.

## `mem` is not found

Install the CLI from the Memory Store checkout:

```sh
uv tool install ".[all-local]"
uv tool update-shell
```

Start a new terminal if the current shell does not contain the updated executable path.

Run the CLI from the checkout without tool installation:

```sh
uv run mem validate --vault .
```

## The installed command differs from the checkout

Rebuild the installed package from the current checkout:

```sh
uv tool install ".[all-local]" --force --reinstall-package memory-store
```

Start a new terminal after installation.

Restart the MCP client when it uses stdio. A running stdio process continues to use the code loaded at process start.

## Validation reports missing sources

Pages outside `draft` and `candidate` require source paths when the vault policy requires sources.

Add a vault-relative source path that exists and is not denied. Ingestion stores
normalized evidence below `raw/` in a generated vault.

Keep the page in `draft` or `candidate` state when the evidence requirements are not complete.

Run validation again:

```sh
mem validate --vault <vault>
```

## Validation reports missing frontmatter

Durable wiki pages require YAML frontmatter.

Start from the matching file below `templates/`. Keep these required fields:

- `id`
- `type`
- `scope`
- `title`
- `status`
- `created`
- `updated`
- `last_verified`
- `confidence`
- `sensitivity`
- `sources`

Run `mem validate --vault <vault>` after the change.

## `validate-patch` reports an invalid diff

`changes.diff` must contain a unified Git diff or a complete Codex `apply_patch` block.

Create a diff for a modified tracked file from the vault root:

```sh
git diff -- wiki/concepts/example.md > changes.diff
```

A unified diff contains file headers such as `diff --git`, `---`, and `+++`.

A Codex patch block starts with `*** Begin Patch`. It contains an add, update, delete, or move operation.

Check that each context line still matches the target file. Then run:

```sh
mem validate-patch <patch-id> --vault <vault>
```

Proposal creation and patch validation normalize patch text to UTF-8 with LF line endings.

## A patch identifier names a directory

Each proposal uses this directory structure:

```text
inbox/proposed-patches/<patch-id>/
```

The directory contains:

- `patch.md`: review summary.
- `changes.diff`: proposed file changes.
- `patch.yaml`: proposal metadata and lifecycle.
- `validation.json`: latest validation result.

Pass the directory name as the patch identifier:

```sh
mem validate-patch <patch-id> --vault <vault>
```

## Apply reports `dirty_working_tree`

Patch application checks tracked working-tree changes outside the proposal.

Commit, stash, or move the reported files before application.

The check ignores these paths:

- `.generated/`.
- `.obsidian/`.
- Registered Obsidian view-pack files.
- Patch proposal directories.
- Untracked files that are not patch targets.

Patch application uses the current branch unless configuration or `--branch` requests branch creation.

Use `--branch` only when the caller has a dedicated Git worktree.

After you inspect every reported path, this option skips the unrelated tracked-file check:

```sh
mem apply-patch <patch-id> --vault <vault> --skip-dirty-check
```

This option does not skip target freshness, proposal validation, or Git conflict checks.

## An operation reports `vault_busy`

The requested vault lock remained held until `writes.concurrency.lock_timeout_seconds` expired.

The error result contains the lock name, wait duration, retry flag, and available owner metadata.

Wait for the named operation to finish. Then run the command again.

Do not delete files below `.generated/locks/` while a Memory Store process is running.

The operating-system lock controls ownership. The adjacent JSON file contains owner metadata.

## Apply reports `stale_patch_targets`

At least one patch target changed after proposal creation.

Read each reported target. Regenerate the proposal from the current content, and review the new diff.

`--skip-dirty-check` does not bypass this check.

## Doctor reports a nested parent worktree

The vault path resolves inside a parent Git worktree but does not have its own Git root.

Initialize Git from the vault directory:

```sh
cd <vault>
git init -b main
mem doctor --vault .
```

Vault patch status, commits, and rollback then use the vault repository.

`--skip-dirty-check` does not replace the vault repository requirement.

## PowerShell output or patch text has encoding errors

Set Python input and output encoding before manual patch commands:

```powershell
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
```

Use `mem propose-note` for a structured note proposal:

```sh
mem propose-note --vault <vault> --title "Example" --type concept --content "Example content."
```

Use `mem propose --diff-file <path>` for a prepared UTF-8 diff.

## Search returns no results

`mem search` checks the catalog before retrieval. It rebuilds the catalog when freshness checks fail.

Inspect the catalog and repeat the query:

```sh
mem index check --vault <vault>
mem index rebuild --vault <vault>
mem search "expected phrase" --vault <vault> --json
```

If full-text search still returns no result, check the query, denied paths, excluded paths, and metadata filters.

Check an enabled vector layer with:

```sh
mem vector doctor --vault <vault>
```

See [Generated indexes](indexes.md) for freshness and retrieval configuration.

## Local-only vector search cannot find the model

`MEMORY_LOCAL_ONLY=1` passes `local_files_only=True` to SentenceTransformers.

Install the configured model into the local cache:

```sh
mem vector model install BAAI/bge-small-en-v1.5
mem vector doctor --vault <vault>
```

Generated MCP configurations set `MEMORY_LOCAL_ONLY=1`.

If the configured model name differs, pass that model name to `mem vector model install`.

## Search reports a stale derived proposition index

Source edits, passage settings, provider settings, embedding settings, vault scope, and access-policy changes invalidate the derived generation.

The derived rebuild uses an enabled vector layer and its configured embedding provider. Check that layer first:

```sh
mem vector doctor --vault <vault>
```

Enable vector retrieval when `retrieval.enable_vector` is false:

```sh
mem vector enable --vault <vault>
```

Inspect and rebuild it explicitly:

```sh
mem vector derived check --vault <vault>
mem vector derived rebuild --vault <vault>
mem vector derived stats --vault <vault>
```

Search continues with source passages while the derived generation is stale.

A provider failure keeps the prior published pointer. Correct the provider configuration, and then repeat the rebuild.

Remote generation requires both `retrieval.vector.derived_memory.allow_remote: true` and `MEMORY_STORE_ALLOW_REMOTE_DERIVED_MEMORY=true`.

## A Git hook cannot find `mem`

The generated pre-commit hook calls `mem validate --vault . --changed-only`.

Install the CLI into the command path:

```sh
uv tool install ".[all-local]"
uv tool update-shell
```

Run the hook command from the vault root to confirm its environment:

```sh
mem validate --vault . --changed-only
```

## MCP reports that `memory.yaml` is missing

The configured MCP vault path does not contain a top-level `memory.yaml` file.

Check the configured integration path:

```sh
mem doctor --vault <vault> --agent codex --scope user
```

Regenerate the integration with the vault path:

```sh
mem setup agent codex --mode mcp --scope user --vault <vault>
```

Use the generated memory vault path. Do not use the Memory Store source checkout as the vault path.

## MCP does not appear online

Generated MCP configurations write lifecycle and tool events to:

```text
<vault>/.generated/mcp.log
```

Check the log for these event names:

- `mcp.start`
- `mcp.tool.start`
- `mcp.tool.done`
- `mcp.write`
- `mcp.error`

Run integration checks:

```sh
mem doctor --vault <vault> --agent codex --scope user
```

Regenerate the integration when doctor reports a configuration error:

```sh
mem setup agent codex --mode mcp --scope user --vault <vault>
```

Restart the MCP client after a configuration change.

See [MCP](mcp.md#verify-the-integration) for direct server checks and protocol diagnostics.

## HTTP MCP returns 401

The server returns 401 when bearer authentication is configured and the authorization header does not match.

Send this header with the exact value from the configured token environment variable:

```text
Authorization: Bearer <token>
```

The default token variable is `MEMORY_STORE_MCP_TOKEN`.

## HTTP MCP returns 403

The server returns 403 when a supplied `Origin` header is not an HTTP or HTTPS loopback origin.

Omit `Origin` for a non-browser client. For a local browser client, use a loopback host such as `127.0.0.1`.

The server checks `Origin` before bearer authentication.

See [MCP](mcp.md#http-transport) for HTTP headers, body limits, and bind controls.

## Relationship prompt generation reports a schema error

The relationship audit prompt requires the optional `relationship_review` schema property.

Follow [Enable review metadata in the vault schema](relationship-enrichment.md#enable-review-metadata-in-the-vault-schema).

## An Obsidian view command refuses an overwrite

`modified_generated_view` identifies a registered view-pack file with changed content.

`modified_graph_canvas` identifies a Canvas target with different content.

Inspect the reported file before you use `--force`.

See [Generated-file overwrite control](obsidian.md#generated-file-overwrite-control) for view packs.

See [Create a page-centered Canvas](graph-visualization.md#create-a-page-centered-canvas) for graph Canvas files.
