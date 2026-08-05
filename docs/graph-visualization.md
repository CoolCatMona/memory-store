# Graph visualization

Memory Store provides generated graph projections and Obsidian Canvas files. Obsidian also provides its own Graph View for note links.

Markdown and YAML frontmatter remain the durable records. Graph exports and Canvas files are generated outputs.

## Obsidian Graph View and Memory Store graphs

Obsidian Graph View shows internal links between notes. See the [Obsidian Graph View documentation](https://obsidian.md/help/plugins/graph).

Memory Store also indexes typed frontmatter fields. These fields include `sources`, `owners`, `supersedes`, and `relationships`.

Memory Store fields use identifiers and vault-relative paths. They do not become Obsidian internal links unless a page also contains those links.

Use this Obsidian search filter to show files below `wiki/`:

```text
path:"wiki/"
```

Use this filter to exclude source, proposal, and generated directories:

```text
-path:"raw/" -path:"inbox/" -path:".generated/"
```

These filters change the Obsidian display. They do not change vault files, generated indexes, or search results.

Use this command to restrict Memory Store top-level search results to durable knowledge types:

```sh
mem search "query" --vault <vault> --knowledge-only --json
```

The result can still include source excerpts cited by a returned wiki page. See [Usage](usage.md#search) for search mode behavior.

## Graph layers

A layer selects a graph data domain.

| Layer | Selected nodes |
|---|---|
| `memory` | Nodes created from vault content and memory relationships. |
| `code` | Nodes created from configured source-code repositories. |
| `all` | Memory and code nodes. |

`find`, `related`, `path`, and `insights` use `retrieval.graph.default_layer` when `--layer` is omitted.

`mem graph export` defaults to `--layer all`. `mem graph canvas` defaults to `--layer memory`.

## Graph projections

A projection selects node roles within the selected layer.

| Projection | Selected nodes |
|---|---|
| `knowledge` | Knowledge-role pages and generated identity nodes. |
| `provenance` | Knowledge nodes and raw evidence nodes. |
| `audit` | Audit nodes and knowledge nodes directly connected to them. |
| `code` | Source-code nodes. |
| `all` | All node roles in the selected layer. |

An edge remains in a projection only when both endpoint nodes remain.

`--active-only` keeps edges whose relationship status is `active`. A missing status is treated as `active`.

Layer, projection, and active-status selection do not change the generated graph. The command applies them after it loads that graph.

## Query a projection

Read active knowledge relationships for one page:

```sh
mem graph related wiki/decisions/example.md --vault <vault> \
  --layer memory --projection knowledge --active-only --json
```

Include raw evidence nodes with the provenance projection:

```sh
mem graph related wiki/decisions/example.md --vault <vault> \
  --layer memory --projection provenance --active-only --json
```

The command returns an error when the selected center node is outside the requested layer or projection.

## Export a graph

Create a JSON export:

```sh
mem graph export --vault <vault> --format json \
  --layer memory --projection knowledge --active-only
```

Create a GraphML export:

```sh
mem graph export --vault <vault> --format graphml \
  --layer memory --projection knowledge --active-only
```

Use the GraphML output with a GraphML consumer.

When selection options are absent, export uses layer `all` and projection `all`. It also includes non-active assertions.

```sh
mem graph export --vault <vault> --format graphml
```

## Create a page-centered Canvas

Create an Obsidian Canvas around one graph node:

```sh
mem graph canvas wiki/projects/example.md --vault <vault> \
  --depth 2 --limit 50 --projection knowledge
```

The command uses these defaults:

- Layer: `memory`.
- Projection: `knowledge`.
- Depth: `2`.
- Node limit: `50`, including the center node.
- Relationship status: active only.

Add `--include-inactive` to include superseded, contradicted, and expired assertions.

The generated Canvas uses file nodes for Markdown pages. Other graph nodes use text nodes.

Edges point from relationship subject to target. Each edge label contains the predicate names for that direction.

For example, `decision --IS_FOR--> project` states that the decision applies to the project.

When `--output` is absent, the command creates a name below `canvases/` from the center node identifier.

Specify a vault-relative output path when the filename is part of a workflow:

```sh
mem graph canvas wiki/projects/example.md --vault <vault> \
  --depth 2 --limit 50 --projection knowledge \
  --output canvases/example-knowledge.canvas
```

The output must meet these conditions:

- It must stay inside the vault.
- It must be below `canvases/`.
- It must use the `.canvas` extension.

If the target file has identical content, the command reports `unchanged`.

If the target contains different content, the command returns `modified_graph_canvas`. Add `--force` to replace that file.

Add `--open` to launch the generated file through an Obsidian URI:

```sh
mem graph canvas wiki/projects/example.md --vault <vault> \
  --projection knowledge --open
```

See [Obsidian view pack](obsidian.md) for the other generated Obsidian files.

## Inspect relationship details

Canvas edge labels contain predicate names. They do not contain the complete factual assertion.

Use a graph query to read statement, evidence, confidence, validity, status, and supersession fields:

```sh
mem graph related wiki/decisions/example.md --vault <vault> \
  --layer memory --projection provenance --json
```

Use the relationship command when you know the assertion identifier:

```sh
mem graph relationship <relationship-id> --vault <vault> --json
```

## Diagnose a graph view

Run these checks before you change a relationship assertion:

```sh
mem validate --vault <vault>
mem graph check --vault <vault>
mem graph lint --vault <vault> --json
```

An isolated node in Obsidian Graph View can still have Memory Store relationships. Check the generated graph before you create another assertion.

Create a relationship only when the source page and cited evidence support it.

See [Relationship enrichment](relationship-enrichment.md) for audit and proposal controls.
