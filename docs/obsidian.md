# Obsidian view pack

The Obsidian view pack creates navigation files from a Memory Store vault. The vault remains Markdown with YAML frontmatter.

Obsidian is an optional viewer for these files.

## Generated files

`mem obsidian init` writes these file groups:

| Path | Content |
|---|---|
| `views/Memory Home.md` | Links to the generated views and overview canvases. |
| `views/*.base` | Tables for memory types, review dates, sources, candidates, and patch lifecycle. |
| `canvases/*.canvas` | Vault, patch, source, and typed-graph diagrams. |
| `.memory/obsidian/view-pack.yaml` | View-pack name, vault scope, and generator identifier. |
| `.memory/obsidian/generated-manifest.json` | SHA-256 hashes for generated files. |

The `.base` files use [Obsidian Bases](https://obsidian.md/help/bases). The `.canvas` files use [Obsidian Canvas](https://obsidian.md/help/plugins/canvas).

Memory Store writes view-pack files below `views/`, `canvases/`, and `.memory/obsidian/`.

## Create and check the view pack

Create the files:

```sh
mem obsidian init --vault <vault>
```

Rebuild the files from current vault data:

```sh
mem obsidian rebuild-views --vault <vault>
```

Check the manifest, generated hashes, and vault validation result:

```sh
mem obsidian doctor --vault <vault>
```

The doctor result uses these status values:

- `pass`: the manifest exists, registered files match, `.obsidian/` is absent, and vault validation passes.
- `warn`: the manifest is absent, a registered file differs, or `.obsidian/` exists.
- `fail`: vault validation fails.

The doctor command runs vault validation. Validation writes `.generated/reports/lint-report.json`.

## Open the vault

Print the Obsidian URI for the vault:

```sh
mem obsidian open --vault <vault>
```

Ask the operating system to open that URI:

```sh
mem obsidian open --vault <vault> --launch
```

The command returns the URI in its result.

## Use the generated views

The generated Bases select files through frontmatter and path filters.

Examples include:

- `All Memory.base`: files below `wiki/`.
- `Active Decisions.base`: pages with type `decision` and status `active`.
- `Candidates.base`: pages with status `candidate`.
- `Patch Queue.base`: proposals with lifecycle `pending`.
- `Patch History.base`: proposals with lifecycle `applied`, `superseded`, or `rejected`.
- `Stale Or Review.base`: pages with a non-null `review_after` value.

The generated overview canvases show these subjects:

- Vault areas and navigation.
- Patch proposal, approval, and commit stages.
- Source, candidate, and wiki stages.
- Typed relationships around one graph node.

`Graph Overview.canvas` uses the generated Memory Store graph. Its edge labels contain relationship predicates.

Obsidian Graph View uses Obsidian internal links. It does not represent plain Memory Store relationship identifiers as native edges.

See [Graph visualization](graph-visualization.md#obsidian-graph-view-and-memory-store-graphs) for native Graph View filters and projection behavior.

## Create a page-centered Canvas

Create a Canvas around one page:

```sh
mem graph canvas wiki/projects/example.md --vault <vault> \
  --depth 2 --limit 50 --projection knowledge
```

Add `--include-inactive` to include non-active assertions.

Set the output path below `canvases/` when the workflow requires a specified filename:

```sh
mem graph canvas wiki/projects/example.md --vault <vault> \
  --depth 2 --limit 50 --projection knowledge \
  --output canvases/example-knowledge.canvas --open
```

The command returns `modified_graph_canvas` when the target has different content. Add `--force` to replace that target.

See [Graph visualization](graph-visualization.md#create-a-page-centered-canvas) for output-path, layer, projection, and overwrite behavior.

## Generated-file overwrite control

The manifest stores the generated content hash for each registered view and Canvas file.

During rebuild, Memory Store compares each current file with its registered hash.

If a registered file changed, rebuild returns `modified_generated_view` and leaves that file unchanged.

This comparison requires a hash entry in the current manifest.

If the manifest has no entry for a generated path, rebuild can replace different content at that path.

Use `--force` to replace changed registered files with generated content:

```sh
mem obsidian rebuild-views --vault <vault> --force
```

If a registered file is missing, rebuild creates it. If generated content is unchanged, rebuild reports that file as unchanged.

Keep manually maintained Canvas files under names that the view pack does not generate.

## Durable changes

Use view-pack commands for generated navigation files and their manifest.

Use the patch workflow for durable wiki page and relationship changes:

```sh
mem validate-patch <patch-id> --vault <vault>
mem apply-patch <patch-id> --vault <vault>
```

See [Usage](usage.md#propose-a-durable-note) for proposal and application behavior.
