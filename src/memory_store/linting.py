"""Duplicate-entity and graph relationship linting for memory vaults."""

from __future__ import annotations

import difflib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from .config import to_posix_path
from .graph import load_graph, rebuild_graph
from .indexer import rebuild_index

ENTITY_TYPES = {"concept", "person", "preference", "project", "system"}


def lint_memory(vault_path: str | Path, write_report: bool = True) -> dict[str, Any]:
    """Report likely duplicate entities and graph relationship issues.

    The linter is intentionally conservative. It reports candidates for human
    review and never merges, rewrites, or deletes memory pages.

    Args:
        vault_path: Path to a memory vault.
        write_report: Whether to write a generated JSON report.

    Returns:
        Lint result dictionary.
    """

    root = Path(vault_path).resolve()
    catalog = root / ".generated" / "indexes" / "catalog.sqlite"
    if not catalog.exists():
        rebuild_index(root)
    rows = catalog_rows(catalog)
    duplicate_entities = duplicate_entity_findings(rows)
    graph = load_graph(root)
    relationship_warnings = graph_relationship_findings(root, rows, graph=graph)
    relationship_inventory = relationship_inventory_report(graph)
    enrichment_candidates = relationship_enrichment_candidates(graph)
    status = "warn" if duplicate_entities or relationship_warnings else "pass"
    result: dict[str, Any] = {
        "status": status,
        "duplicate_entities": duplicate_entities,
        "relationship_warnings": relationship_warnings,
        "relationship_inventory": relationship_inventory,
        "enrichment_candidates": enrichment_candidates,
        "summary": {
            "duplicate_entities": len(duplicate_entities),
            "relationship_warnings": len(relationship_warnings),
            "explicit_relationships": relationship_inventory["explicit"],
            "relationship_facts": relationship_inventory["facts"],
            "enrichment_candidates": len(enrichment_candidates),
        },
    }
    if write_report:
        reports_dir = root / ".generated" / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        output = reports_dir / "graph-lint-report.json"
        output.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
        result["path"] = to_posix_path(output)
    return result


def catalog_rows(catalog_path: Path) -> list[dict[str, Any]]:
    """Load document metadata from the generated catalog.

    Args:
        catalog_path: Path to ``catalog.sqlite``.

    Returns:
        Document rows with parsed frontmatter.
    """

    conn = sqlite3.connect(catalog_path)
    conn.row_factory = sqlite3.Row
    rows = []
    for row in conn.execute("SELECT id, path, title, type, status, frontmatter_json FROM documents ORDER BY path"):
        frontmatter = json.loads(row["frontmatter_json"] or "{}")
        rows.append(
            {
                "id": row["id"],
                "path": row["path"],
                "title": row["title"],
                "type": row["type"],
                "status": row["status"],
                "frontmatter": frontmatter,
                "aliases": string_list(frontmatter.get("aliases")),
            }
        )
    conn.close()
    return rows


def duplicate_entity_findings(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Find likely duplicate entity pages.

    Args:
        rows: Catalog rows.

    Returns:
        Duplicate candidate findings.
    """

    entity_rows = [row for row in rows if row.get("type") in ENTITY_TYPES]
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, tuple[str, ...]]] = set()

    title_groups: dict[str, list[dict[str, Any]]] = {}
    compact_groups: dict[str, list[dict[str, Any]]] = {}
    alias_groups: dict[str, list[dict[str, Any]]] = {}
    for row in entity_rows:
        title_key = f"{row['type']}:{normalize_entity_text(row.get('title', ''))}"
        title_groups.setdefault(title_key, []).append(row)
        compact_key = f"{row['type']}:{compact_entity_text(row.get('title', ''))}"
        compact_groups.setdefault(compact_key, []).append(row)
        for alias in row.get("aliases", []):
            alias_groups.setdefault(normalize_entity_text(alias), []).append(row)

    for key, group in title_groups.items():
        add_group_finding(findings, seen, "duplicate_title", key, group, "Pages have the same normalized title.", "high")
    for key, group in compact_groups.items():
        add_group_finding(findings, seen, "duplicate_compact_title", key, group, "Page titles collapse to the same letters and numbers.", "medium")
    for key, group in alias_groups.items():
        add_group_finding(findings, seen, "duplicate_alias", key, group, "The same alias appears on more than one entity page.", "high")

    title_by_normalized: dict[str, list[dict[str, Any]]] = {}
    for row in entity_rows:
        title_by_normalized.setdefault(normalize_entity_text(row.get("title", "")), []).append(row)
    for alias_key, alias_rows in alias_groups.items():
        title_rows = [row for row in title_by_normalized.get(alias_key, []) if row["path"] not in {item["path"] for item in alias_rows}]
        add_group_finding(
            findings,
            seen,
            "alias_title_collision",
            alias_key,
            alias_rows + title_rows,
            "An alias on one page matches the title of another page.",
            "medium",
        )

    for index, left in enumerate(entity_rows):
        for right in entity_rows[index + 1 :]:
            if left.get("type") != right.get("type"):
                continue
            left_title = normalize_entity_text(left.get("title", ""))
            right_title = normalize_entity_text(right.get("title", ""))
            if not left_title or not right_title or left_title == right_title:
                continue
            ratio = difflib.SequenceMatcher(a=left_title, b=right_title).ratio()
            if ratio >= 0.92:
                add_group_finding(
                    findings,
                    seen,
                    "similar_title",
                    f"{left['type']}:{left_title}:{right_title}",
                    [left, right],
                    "Titles are very similar. Review whether these pages describe the same entity.",
                    "low",
                    score=round(ratio, 3),
                )
    return findings


def add_group_finding(
    findings: list[dict[str, Any]],
    seen: set[tuple[str, str, tuple[str, ...]]],
    code: str,
    key: str,
    group: list[dict[str, Any]],
    message: str,
    confidence: str,
    score: float | None = None,
) -> None:
    """Append a deduplicated group finding.

    Args:
        findings: Mutable findings list.
        seen: Set of emitted finding keys.
        code: Finding code.
        key: Entity key.
        group: Candidate rows.
        message: Human-readable message.
        confidence: Confidence label.
        score: Optional similarity score.
    """

    paths = tuple(sorted({row["path"] for row in group}))
    if len(paths) < 2:
        return
    identity = (code, key, paths)
    if identity in seen:
        return
    seen.add(identity)
    finding = {
        "code": code,
        "key": key,
        "confidence": confidence,
        "paths": list(paths),
        "message": message,
    }
    if score is not None:
        finding["score"] = score
    findings.append(finding)


def graph_relationship_findings(
    root: Path,
    rows: list[dict[str, Any]],
    *,
    graph: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Find relationship hygiene issues in generated graph data.

    Args:
        root: Vault root.
        rows: Catalog rows.
        graph: Optional already-loaded generated graph.

    Returns:
        Relationship warning findings.
    """

    if not (root / ".generated" / "indexes" / "graph.json").exists():
        rebuild_graph(root)
    graph = graph or load_graph(root)
    nodes = {node["id"]: node for node in graph.get("nodes", [])}
    sources_by_path = {
        str(row["path"]): set(string_list(row.get("frontmatter", {}).get("sources")))
        for row in rows
    }
    edge_set = {(edge.get("source"), edge.get("target"), edge.get("type")) for edge in graph.get("edges", [])}
    warnings: list[dict[str, Any]] = []
    relationship_ids: dict[str, list[dict[str, Any]]] = {}
    relationship_anchors: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for edge in graph.get("edges", []):
        source = str(edge.get("source", ""))
        target = str(edge.get("target", ""))
        edge_type = str(edge.get("type", ""))
        if source not in nodes:
            warnings.append({"code": "missing_source_node", "path": source, "message": "A graph edge points from a missing source node."})
        if target not in nodes and not target.startswith(("external:", "owner:", "alias:")) and not ignorable_missing_target(target):
            warnings.append({"code": "missing_target_node", "path": target, "source": source, "relationship": edge_type, "message": "A graph edge points to a missing target node."})
        if edge_type == "cites" and target in nodes and nodes[target].get("type") != "source":
            warnings.append({"code": "source_target_not_raw", "path": source, "target": target, "message": "A source citation points at a non-source page."})
        if (
            edge_type == "related"
            and target in nodes
            and (target, source, "related") not in edge_set
            and (target, source, "cites") not in edge_set
        ):
            warnings.append({"code": "one_way_related_page", "path": source, "target": target, "message": "`related_pages` is one-way. Add the reverse link if the relationship should be mutual."})
        if edge_type == "supersedes" and target in nodes and (target, source, "superseded_by") not in edge_set:
            warnings.append({"code": "missing_superseded_by", "path": source, "target": target, "message": "`supersedes` should usually be paired with `superseded_by` on the older page."})
        if edge_type == "superseded_by" and target in nodes and (target, source, "supersedes") not in edge_set:
            warnings.append({"code": "missing_supersedes", "path": source, "target": target, "message": "`superseded_by` should usually be paired with `supersedes` on the newer page."})
        if edge_type == "relationship":
            relationship_ids.setdefault(str(edge.get("relationship_id") or ""), []).append(edge)
        if edge_type == "relationship" and edge.get("statement"):
            anchor = (source, str(edge.get("predicate") or ""), target)
            relationship_anchors.setdefault(anchor, []).append(edge)
            if not edge.get("evidence"):
                warnings.append(
                    {
                        "code": "relationship_fact_without_evidence",
                        "path": source,
                        "target": target,
                        "predicate": edge.get("predicate"),
                        "message": "This content-level relationship has a statement but no vault-local raw evidence path.",
                    }
                )
            if not edge.get("confidence"):
                warnings.append(
                    {
                        "code": "relationship_fact_without_confidence",
                        "path": source,
                        "target": target,
                        "predicate": edge.get("predicate"),
                        "relationship_id": edge.get("relationship_id"),
                        "message": "This content-level relationship has no explicit confidence.",
                    }
                )
            if edge.get("evidence") and str(edge["evidence"]) not in sources_by_path.get(source, set()):
                warnings.append(
                    {
                        "code": "relationship_evidence_not_in_page_sources",
                        "path": source,
                        "target": target,
                        "predicate": edge.get("predicate"),
                        "relationship_id": edge.get("relationship_id"),
                        "evidence": edge.get("evidence"),
                        "message": "Relationship evidence should also appear in the source page's `sources` list.",
                    }
                )
            if edge.get("predicate") == "RELATED_TO":
                warnings.append(
                    {
                        "code": "generic_relationship_fact",
                        "path": source,
                        "target": target,
                        "predicate": edge.get("predicate"),
                        "message": "Use a more specific predicate than RELATED_TO for a documented content-level relationship.",
                    }
                )

    for relationship_id, edges in relationship_ids.items():
        sources = sorted({str(edge.get("source")) for edge in edges})
        if relationship_id and len(sources) > 1:
            warnings.append(
                {
                    "code": "duplicate_relationship_id",
                    "relationship_id": relationship_id,
                    "paths": sources,
                    "message": "The same relationship id is used on more than one page; use source plus id until corrected.",
                }
            )
    for (source, predicate, target), edges in relationship_anchors.items():
        if len(edges) < 2:
            continue
        for index, left in enumerate(edges):
            for right in edges[index + 1 :]:
                if relationship_intervals_overlap(left, right):
                    warnings.append(
                        {
                            "code": "overlapping_relationship_assertions",
                            "path": source,
                            "target": target,
                            "predicate": predicate,
                            "relationship_ids": [left.get("relationship_id"), right.get("relationship_id")],
                            "message": "Multiple fact assertions share this subject, predicate, and target over an overlapping validity interval.",
                        }
                    )

    for row in rows:
        if row.get("type") not in ENTITY_TYPES and row.get("type") != "decision":
            continue
        frontmatter = row.get("frontmatter", {})
        status = row.get("status")
        superseded_by = string_list(frontmatter.get("superseded_by"))
        if status == "superseded" and not superseded_by:
            warnings.append({"code": "superseded_without_successor", "path": row["path"], "message": "This page is marked superseded but has no `superseded_by` target."})
        if status == "active" and superseded_by:
            warnings.append({"code": "active_with_successor", "path": row["path"], "message": "This page is active but also has `superseded_by` targets."})
    return sorted(warnings, key=lambda item: (item.get("code", ""), item.get("path", ""), item.get("target", "")))


def relationship_inventory_report(graph: dict[str, Any]) -> dict[str, int]:
    """Summarize explicit structural and factual relationship coverage.

    Args:
        graph: Generated graph dictionary.

    Returns:
        Relationship coverage counts.
    """

    explicit = [edge for edge in graph.get("edges", []) if edge.get("source_field") == "relationships"]
    facts = [edge for edge in explicit if edge.get("statement")]
    return {
        "explicit": len(explicit),
        "structural": len(explicit) - len(facts),
        "facts": len(facts),
        "with_evidence": sum(bool(edge.get("evidence")) for edge in facts),
        "with_confidence": sum(bool(edge.get("confidence")) for edge in facts),
        "with_validity": sum(bool(edge.get("valid_from") or edge.get("valid_to")) for edge in facts),
    }


def relationship_enrichment_candidates(graph: dict[str, Any]) -> list[dict[str, Any]]:
    """Return structural assertions that may merit reviewed enrichment.

    The list is an inventory, not an error list. Navigation relationships are
    often intentionally structural and should not be bulk-converted into facts.

    Args:
        graph: Generated graph dictionary.

    Returns:
        Bare explicit relationships with stable identifiers.
    """

    candidates = [
        {
            "relationship_id": edge.get("relationship_id"),
            "source": edge.get("source"),
            "predicate": edge.get("predicate"),
            "target": edge.get("target"),
            "generic_predicate": edge.get("predicate") in {"RELATED_TO", "RELATES_TO"},
        }
        for edge in graph.get("edges", [])
        if edge.get("source_field") == "relationships" and not edge.get("statement")
    ]
    return sorted(
        candidates,
        key=lambda item: (
            not bool(item["generic_predicate"]),
            str(item["source"]),
            str(item["predicate"]),
            str(item["target"]),
        ),
    )


def relationship_intervals_overlap(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Return whether two half-open relationship validity intervals overlap.

    Args:
        left: First relationship assertion.
        right: Second relationship assertion.

    Returns:
        Whether the intervals overlap.
    """

    left_start = str(left.get("valid_from") or "0000-01-01")
    right_start = str(right.get("valid_from") or "0000-01-01")
    left_end = str(left.get("valid_to") or "9999-12-31")
    right_end = str(right.get("valid_to") or "9999-12-31")
    return max(left_start, right_start) < min(left_end, right_end)


def normalize_entity_text(value: str) -> str:
    """Normalize a title or alias for duplicate comparison.

    Args:
        value: Raw title or alias.

    Returns:
        Lowercase alphanumeric words separated by spaces.
    """

    lowered = value.lower()
    cleaned = re.sub(r"[^a-z0-9]+", " ", lowered)
    return " ".join(cleaned.split())


def compact_entity_text(value: str) -> str:
    """Normalize text by removing all non-alphanumeric separators.

    Args:
        value: Raw title or alias.

    Returns:
        Compact lowercase comparison key.
    """

    return re.sub(r"[^a-z0-9]+", "", value.lower())


def ignorable_missing_target(target: str) -> bool:
    """Return whether a missing graph target is expected documentation.

    Args:
        target: Graph edge target.

    Returns:
        True for vault README links that are intentionally not indexed.
    """

    return target == "README.md" or target.endswith("/README.md")


def string_list(value: Any) -> list[str]:
    """Convert frontmatter values into a clean string list.

    Args:
        value: Raw frontmatter value.

    Returns:
        List of non-empty strings.
    """

    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    text = str(value).strip()
    return [text] if text else []
