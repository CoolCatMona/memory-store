# Graph Visualization

Memory Store has two graph views. They show different relationship sets.

- Obsidian Graph View reads explicit Markdown links.
- Memory Store reads typed frontmatter relationships and generated code relationships.

Markdown and YAML frontmatter remain the source of truth. Every graph file and Canvas file is a disposable view.

## Choose The Correct View

Use Obsidian Graph View for quick Markdown navigation. Use a Memory Store projection for typed relationship analysis.

Obsidian does not display typed frontmatter edges as native graph edges. These fields include `sources`, `owners`, `supersedes`, and `relationships`.

Thus, the native graph can show a page as isolated when the internal graph connects it through typed edges.

The native graph can also show raw evidence and patch files. These files can make the view difficult to read.

Use this native graph filter to show durable wiki pages:

```text
path:"wiki/"
```

Alternatively, exclude operational areas:

```text
-path:"raw/" -path:"inbox/" -path:".generated/"
```

These filters only change the Obsidian display. They do not change memory or search behavior.

Use a separate result filter for normal Memory Store recall:

```sh
mem search "query" --vault <vault> --knowledge-only --json
```

This option keeps cited evidence excerpts. Omit it when raw source pages must appear as direct results.

## Understand Layers And Projections

A layer selects a graph domain. A projection selects node roles inside that domain.

Graph layers are:

| Layer | Content |
|---|---|
| `memory` | Vault pages and their relationships |
| `code` | Attached source-code nodes and relationships |
| `all` | Memory and code content |

Graph projections are:

| Projection | Content |
|---|---|
| `knowledge` | Durable knowledge pages, generated identity nodes, and their direct typed relationships |
| `provenance` | Knowledge pages, raw evidence, and citation relationships |
| `audit` | Indexed audit nodes with their direct knowledge context |
| `code` | Attached source-code nodes and relationships |
| `all` | Every available graph role |

Use the `knowledge` projection for normal concept and decision analysis. It removes raw evidence and patch nodes from that view.

Use the `provenance` projection to inspect evidence paths. Use `audit` for indexed audit context, such as `log.md`.

Memory Store does not index proposal directories. Proposal files can appear only in Obsidian's native file graph.

The `--active-only` option removes inactive relationship assertions. It does not change their durable Markdown records.

Layer and projection options change only the returned view. They do not change the index or normal search behavior.

The current command loads the generated graph before it applies these filters. The filters reduce output size and rendering work.

They do not reduce the initial graph loading time or peak memory use. Measure that cost separately when the code graph is large.

## Export A Focused Graph

Create a focused JSON export:

```sh
mem graph export --vault <vault> --format json \
  --layer memory --projection knowledge --active-only
```

Create a focused GraphML export for Gephi, Cytoscape, or another GraphML reader:

```sh
mem graph export --vault <vault> --format graphml \
  --layer memory --projection knowledge --active-only
```

The export includes only edges whose two endpoints remain in the selected view.

The old export behavior remains the default. Without selection options, export uses `all`, `all`, and includes inactive assertions.

This command therefore keeps its previous result shape:

```sh
mem graph export --vault <vault> --format graphml
```

## Create A Page-Centered Canvas

Create a small Obsidian Canvas around one durable page:

```sh
mem graph canvas wiki/projects/example.md --vault <vault> \
  --depth 2 --limit 50 --projection knowledge
```

The Canvas uses directional edges with predicate labels. File nodes open their related Markdown pages in Obsidian.

The Canvas includes active relationships by default. Add `--include-inactive` when historical assertions are necessary.

Use a vault-relative output path when you need a stable file name:

```sh
mem graph canvas wiki/projects/example.md --vault <vault> \
  --depth 2 --limit 50 --projection knowledge \
  --output canvases/example-knowledge.canvas
```

Add `--open` to open the finished Canvas. Add `--force` only when you intend to replace its current file.

Memory Store refuses an unsafe overwrite without `--force`. Keep hand-edited Canvas files under a different name.

Use a small depth first. A depth of one or two usually gives a readable local view.

Use the `provenance` projection when you must include evidence:

```sh
mem graph canvas wiki/decisions/example.md --vault <vault> \
  --depth 2 --limit 50 --projection provenance
```

## Read Direction And Detail

An arrow points from the relationship subject to its target. Its label is the typed predicate.

For example, `decision --IS_FOR--> project` means that the decision applies to the project.

Canvas labels stay short. Use a graph query to inspect statements, evidence, confidence, and validity dates:

```sh
mem graph related wiki/decisions/example.md --vault <vault> \
  --layer memory --projection knowledge --json
```

Use the provenance projection when the query must include raw evidence nodes:

```sh
mem graph related wiki/decisions/example.md --vault <vault> \
  --layer memory --projection provenance --json
```

## Diagnose An Unexpected View

Run these checks before you change durable pages:

```sh
mem validate --vault <vault>
mem graph check --vault <vault>
mem graph lint --vault <vault> --json
```

An isolated Obsidian node does not prove that the internal node is isolated. Check the typed graph before you add a relationship.

Do not add a relationship only to remove a visual orphan. Add only a relationship that the page and its evidence support.

See [Relationship enrichment](relationship-enrichment.md) for the conservative audit workflow.
