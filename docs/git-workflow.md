# Git workflow

A Git-enabled vault path must resolve to its own Git worktree root. A vault
inside another repository still needs its own Git metadata. This keeps status,
diffs, and commits relative to the selected vault.

`mem init` creates the repository unless `--no-git` is selected. Check an
existing vault with:

```sh
mem doctor --vault <vault>
```

If the vault only inherits a parent worktree, initialize Git from the vault
root:

```sh
cd <vault>
git init -b main
mem doctor --vault .
```

## Revision and recovery

Git records diffs and commits for tracked files. It supports inspection,
reversion, branches, and additional worktrees. See the Git documentation for
[`git diff`](https://git-scm.com/docs/git-diff),
[`git revert`](https://git-scm.com/docs/git-revert), and
[`git worktree`](https://git-scm.com/docs/git-worktree).

A local repository is one copy of the data. Use a separate clone or backup
location for device loss. Git history can also be rewritten. Treat it as
revision and review history, not as an immutable audit record. See Git's
[history-rewriting guidance](https://git-scm.com/book/en/v2/Git-Tools-Rewriting-History).

## Hooks

The vault template installs these hooks:

- `pre-commit` runs `mem validate --vault . --changed-only`.
- `pre-push` runs `mem audit --vault .`.

Hooks run in the local repository. Git permits a caller to bypass them with
`--no-verify`. The [Git hooks documentation](https://git-scm.com/docs/githooks)
describes this behavior.

## Proposal application

A proposal stores a hash for each target that exists when the proposal is
created. Apply rejects the proposal when one of those targets changes. A
change to an unrelated file does not make the proposal stale.

`mem apply-patch` performs these Git operations:

1. It applies the approved durable-file changes.
2. It creates a content commit.
3. It appends an entry to `log.md`.
4. It creates a separate log commit.
5. It refreshes the catalog and each enabled source-vector or graph index.

The source change makes a published derived proposition generation stale. Run
`mem vector derived rebuild --vault <vault>` to publish a current generation.

The content and log commits are separate Git transactions. The implementation
attempts to reverse the diff after changed-file validation or source-registry
update failures. A reverse failure can leave changes in the working tree. A
later metadata or Git failure can also leave changes or an incomplete commit
sequence. Inspect `git status` and the latest commits after a reported failure.

The apply sequence and rollback paths are implemented in
[`patches.py`](../src/memory_store/patches.py).

The default commit subject uses this form:

```text
memory(<scope>): <summary>
```

The apply implementation selects the `memory` prefix directly.

## Concurrent operations

Memory Store coordinates supported applies and generated-index rebuilds with
local operating-system locks. Several processes can create proposals. Apply
serializes the durable changes and checks target hashes after it gets the lock.

Direct file edits and Git commands bypass this coordination. All processes
that use one vault path also see that worktree's active branch and uncommitted
changes.

Use `mem apply-patch --branch` only in a dedicated worktree. The command uses
`git checkout -B` for the selected branch name. This resets an existing branch
with that name to the current start point before application. Do not use it in
a shared worktree. See the official
[`git checkout`](https://git-scm.com/docs/git-checkout) behavior.

Use separate Git worktrees when users require parallel branch-based editing.
Git documents the shared-repository behavior in
[`git worktree`](https://git-scm.com/docs/git-worktree).

The lock domains and timeout behavior are implemented in
[`locking.py`](../src/memory_store/locking.py).

## Generated files

Keep `.generated/` out of Git. Obsidian managed views and canvases use separate
paths. Their manifest and overwrite rules are documented in
[Obsidian views](obsidian.md).

## Line endings

Scaffolded vaults include:

```gitattributes
* text=auto eol=lf
*.diff text eol=lf
*.patch text eol=lf
```

Git normalizes matching text to LF in the index. Worktree line endings can
depend on attributes and Git configuration. Proposal creation and validation
also normalize diff files to UTF-8 with LF endings. See
[`gitattributes`](https://git-scm.com/docs/gitattributes) for index and
worktree conversion rules.
