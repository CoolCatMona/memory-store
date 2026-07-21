# Git Workflow

Each vault must be its own Git worktree root. This remains true when the vault directory is inside another project repository: the vault needs its own `.git/` directory so its history, status, patches, and commits stay vault-relative.

`mem init` creates the local repository by default. Check an existing vault with:

```sh
mem doctor --vault <vault>
```

If doctor reports that the vault is nested in a parent worktree, initialize Git from the vault directory:

```sh
cd <vault>
git init -b main
mem doctor --vault .
```

## Hooks

The scaffolder installs:

- `pre-commit`: runs `mem validate --vault . --changed-only`
- `pre-push`: runs `mem audit --vault .`

## Commit Format

Memory commits should use:

```text
memory(<scope>): <summary>
```

Examples:

```text
memory(personal): add preference for concise answers
memory(work): add onboarding rollout decision
```

## Generated Files

Generated indexes under `.generated/` should stay out of Git unless a specific report is intentionally committed.

## Several Agents

One vault may serve several agent sessions, but it still has one canonical Git worktree. Memory Store lets agents queue proposals independently and serializes approved applies. Each commit includes only the approved targets, proposal metadata, source-registry update when needed, and audit log.

Apply stays on the current branch by default. Switching branches in a shared worktree changes what every agent sees, so `mem apply-patch --branch` is only for a dedicated Git worktree. Separate Git worktrees are also required when humans want genuinely parallel branch-based editing.

A proposal records hashes for its target files. A later unrelated vault commit does not invalidate it. A change to the same target does, and the stale proposal must be regenerated from current memory rather than force-applied.

## Line Endings

Scaffolded vaults include this `.gitattributes` policy:

```gitattributes
* text=auto eol=lf
*.diff text eol=lf
*.patch text eol=lf
```

Text, patch, and diff files are therefore committed with LF endings on every platform. Proposal creation and validation also normalize `changes.diff` to UTF-8 with LF endings.
