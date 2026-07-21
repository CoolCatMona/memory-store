# AGENTS.md

This repository is the Memory Store tool and vault template. It is not a user
memory vault.

## Working on this repo

- Keep changes scoped to the requested feature or documentation fix.
- Use `uv` for Python commands.
- Use `pytest` for tests.
- Do not commit generated vault artifacts, `.generated/`, local `.env`, or user
  memory content.
- Keep documentation plain and practical. Explain the why when it helps a new
  user make a safe choice, but do not write like a product pitch.
- Do not include local machine paths in public-facing docs. Use placeholders
  such as `<vault>` or `~/Memory/main-memory`.

## Memory Store rules

- Markdown plus YAML frontmatter is the durable source of truth.
- Generated indexes, graph exports, vector stores, and Obsidian views are
  rebuildable layers.
- Agents should retrieve and propose; they should not silently own durable
  memory.
- Separate vaults are the safety boundary when domains should not mix.
- Patch application should remain explicit and reviewable.

## Verification

Run the local test suite before handing off code changes:

```sh
uv run pytest
```
