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

Obsidian's native Graph View displays explicit Markdown links. It does not display Memory Store typed frontmatter edges as native edges.

Typed fields include `sources`, `related_pages`, `owners`, `supersedes`, and `relationships`. Memory Store builds these fields into its internal graph.

Open `Graph Overview.canvas` for a generated typed view. Its directional labels include predicates such as `CITES`, `IS_FOR`, and `OWNED_BY`.

Use a page-centered Canvas when the overview is too large. See [Focused typed Canvas](#focused-typed-canvas).

## Filter The Native Graph

Raw evidence and patch files can make Obsidian's native graph difficult to read. Use this Graph View filter for durable wiki pages:

```text
path:"wiki/"
```

Alternatively, exclude operational areas:

```text
-path:"raw/" -path:"inbox/" -path:".generated/"
```

The filter changes only the current Obsidian display. It does not change files, graph indexes, or search results.

An isolated native node can still have typed internal relationships. Check the Memory Store graph before you add an edge.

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

## Focused Typed Canvas

Create a local graph around one page:

```sh
mem graph canvas wiki/projects/example.md --vault <vault> \
  --depth 2 --limit 50 --projection knowledge
```

The `knowledge` projection excludes raw evidence and patch nodes. The Canvas includes active relationship assertions by default.

Add `--include-inactive` to include historical assertions. Use a vault-relative output path for a stable Canvas name:

```sh
mem graph canvas wiki/projects/example.md --vault <vault> \
  --depth 2 --limit 50 --projection knowledge \
  --output canvases/example-knowledge.canvas --open
```

The command refuses to replace an existing output file by default. Add `--force` only after you inspect that file.

Use `provenance` when the Canvas must show raw evidence nodes. Use `audit` for indexed audit context.

Proposal directories stay outside the internal graph. Use Patch Queue and Patch History to inspect them.

The Canvas keeps edge labels short. Inspect the complete fact properties with a graph query:

```sh
mem graph related wiki/projects/example.md --vault <vault> \
  --layer memory --projection knowledge --json
```

See [Graph visualization](graph-visualization.md) for all layers, projections, and GraphML export instructions.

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
