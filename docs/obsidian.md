# Obsidian View Pack

Obsidian is optional. Memory Store works with any editor because the vault is plain Markdown.

The Obsidian view pack adds generated navigation files that make a vault easier to browse:

- `views/Memory Home.md`
- `views/*.base`
- `canvases/*.canvas`
- `.memory/obsidian/view-pack.yaml`
- `.memory/obsidian/generated-manifest.json`

It does not write `.obsidian/` by default.

`Patch Queue.base` shows only proposals whose lifecycle is still `pending`. Resolved proposals remain available in `Patch History.base`, so audit history stays visible without making old retries look actionable.

Obsidian's built-in graph displays explicit Markdown links. Memory Store also derives typed relationships from frontmatter such as `sources`, `related_pages`, and `relationships`; open `Graph Overview.canvas` for a clickable generated view with directional predicate labels such as `CITES`, `IS_FOR`, and `OWNED_BY`. The canvas keeps labels short. Use `mem graph related <node> --layer memory --json` or the generated graph JSON when you need a fact edge's statement, evidence, confidence, or validity dates.

## Create Views

```sh
mem obsidian init --vault <vault>
```

Rebuild later:

```sh
mem obsidian rebuild-views --vault <vault>
```

Check health:

```sh
mem obsidian doctor --vault <vault>
```

Open the vault with Obsidian:

```sh
mem obsidian open --vault <vault>
```

Use `--launch` to ask the OS to open the generated Obsidian URI.

## Overwrite Rules

The view pack records generated file hashes in:

```text
.memory/obsidian/generated-manifest.json
```

If a generated file was edited by hand, rebuild stops instead of overwriting it:

```sh
mem obsidian rebuild-views --vault <vault>
```

Use `--force` when you intentionally want to regenerate those files:

```sh
mem obsidian rebuild-views --vault <vault> --force
```

## Safety Model

- The view pack is a reader layer.
- It never makes Obsidian canonical.
- It uses relative vault paths.
- It does not expose denied paths.
- It does not apply patches or edit durable wiki pages.

Review and apply memory changes with the normal patch workflow.
