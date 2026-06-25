# Technical Spec Summary

This project implements a dependency-light Python CLI named `mem`.

## Required Components

- Vault scaffolder.
- Configuration loader.
- Markdown/frontmatter parser.
- Validator and auditor.
- Git hook installer.
- Raw source ingester.
- SQLite indexer with FTS.
- Evidence-bundle retrieval.
- Patch proposal, validation, and apply workflow.
- Optional graph/vector/MCP surfaces that do not bypass policy.

## Vault Boundary

Each vault has one scope. The search and index code operate on one vault path at a time. Denied and excluded paths are read from `memory.yaml`.

## Generated Artifacts

Generated artifacts live under `.generated/` and are ignored by default:

- `.generated/indexes/catalog.sqlite`
- `.generated/indexes/backlinks.json`
- `.generated/indexes/graph.json`
- `.generated/indexes/vector_chunks.json`
- `.generated/reports/lint-report.json`
