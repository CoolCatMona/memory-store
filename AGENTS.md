# Repository instructions

This repository contains the Memory Store tool and vault template. User memory
belongs in a separately generated vault repository.

## Work on this repository

- Keep each change within the requested scope.
- Use `uv` for Python commands.
- Use `pytest` for tests.
- Exclude `.generated/`, `.env`, generated vault artifacts, and user memory.
- Use plain, precise documentation.
- Explain rationale when it helps a reader make a technical choice.
- Use placeholders such as `<vault>` in public documentation.

## Preserve the storage model

- Durable vault state uses Markdown and supported YAML frontmatter.
- Generated search, vector, graph, report, and Obsidian layers are rebuildable.
- Agent-authored durable notes use the proposal and approval workflow.
- One command or server process operates on one selected vault.
- Configure operating-system permissions when process or user isolation is required.
- Patch application remains explicit and reviewable.

## Verify changes

Run the local test suite before handoff:

```sh
uv run pytest
```
