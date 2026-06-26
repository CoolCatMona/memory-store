# Architecture Decision Records

## ADR-001: Markdown Is Canonical

Accepted. Markdown with YAML frontmatter is readable, diffable, portable, and Obsidian-friendly.

## ADR-002: Separate Vaults For Sensitive Boundaries

Accepted. Memory domains with meaningful trust boundaries should be separate vaults by default. Tags inside one vault are not enough for sensitive boundaries.

## ADR-003: Raw Sources Are Immutable By Default

Accepted. Raw files preserve provenance. Curated wiki pages can evolve.

## ADR-004: Patch-First Writes

Accepted. Agent-authored durable changes should be proposed, validated, reviewed, and then applied.

## ADR-005: Exact And Full-Text Search First

Accepted. Names, dates, IDs, projects, and decisions need reliable exact retrieval before optional semantic search.
