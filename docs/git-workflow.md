# Git Workflow

Each scaffolded vault is a Git repository by default.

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
