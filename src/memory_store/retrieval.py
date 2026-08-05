"""Search and safe-read operations for local memory vaults."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .chunking import estimate_tokens
from .config import MAX_EVIDENCE_TOKENS, load_config, retrieval_settings, to_posix_path
from .derived_memory import DerivedMemoryError, derived_memory_config, search_derived_memories
from .indexer import check_index, rebuild_index, search_document_chunks
from .locking import vault_operation_lock
from .markdown import read_markdown
from .observability import EventSink, OperationReporter
from .security import is_cross_vault_reference, is_denied_path
from .vectors import search_vectors

KNOWLEDGE_RESULT_TYPES = (
    "concept",
    "contradiction",
    "decision",
    "person",
    "preference",
    "project",
    "question",
    "summary",
    "system",
)

SEARCH_MODE_CHOICES = ("auto", "hybrid", "exact", "full-text", "fulltext", "fts", "lexical", "semantic", "vector")
SEARCH_MODE_ALIASES = {"fulltext": "full-text", "fts": "full-text", "lexical": "full-text"}


def read_page(vault_path: str | Path, page_path: str | Path) -> dict[str, Any]:
    """Read one allowed page from a vault.

    Args:
        vault_path: Path to the memory vault.
        page_path: Vault-relative path to read.

    Returns:
        Page path, frontmatter, and body.

    Raises:
        PermissionError: If the path crosses vault boundaries or is denied.
        FileNotFoundError: If the page does not exist.
    """
    root = Path(vault_path).resolve()
    config = load_config(root)
    rel = to_posix_path(page_path)
    if is_cross_vault_reference(rel):
        raise PermissionError(f"Cross-vault read is not allowed: {rel}")
    if is_denied_path(rel, config.get("access", {}).get("denied_paths", [])):
        raise PermissionError(f"Denied path cannot be read: {rel}")
    path = (root / rel).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise PermissionError(f"Cross-vault read is not allowed: {rel}") from exc
    if not path.exists():
        raise FileNotFoundError(rel)
    frontmatter, body = read_markdown(path)
    return {"path": rel, "frontmatter": frontmatter, "body": body}


@vault_operation_lock("catalog", "search")
def search(
    vault_path: str | Path,
    query: str,
    mode: str = "auto",
    limit: int | None = None,
    filters: dict[str, Any] | None = None,
    as_of: str | None = None,
    *,
    explain: bool = False,
    progress: EventSink | None = None,
    operation_id: str | None = None,
    max_evidence_tokens: int | None = None,
) -> dict[str, Any]:
    """Search a vault using lexical, semantic, or fused local rankings.

    Args:
        vault_path: Path to the memory vault.
        query: Search query.
        mode: Search mode.
        limit: Optional maximum number of results.
        filters: Optional metadata filters.
        as_of: Optional ISO date used to rank relationship assertions by their
            visible validity interval.
        explain: Whether to include a metadata-only retrieval explanation.
        progress: Optional operation progress callback.
        operation_id: Optional correlation identifier.
        max_evidence_tokens: Optional per-call evidence-token budget.

    Returns:
        Search result payload with snippets, sources, and related pages.
    """
    reporter = OperationReporter("search", sink=progress, operation_id=operation_id)
    reporter.emit("prepare", "Preparing memory search.", status="started", current=0, total=7)
    mode = normalize_search_mode(mode)
    root = Path(vault_path).resolve()
    config = load_config(root)
    scope = config.get("vault", {}).get("scope")
    settings = retrieval_settings(config)
    if max_evidence_tokens is not None:
        if (
            isinstance(max_evidence_tokens, bool)
            or not isinstance(max_evidence_tokens, int)
            or not 1 <= max_evidence_tokens <= MAX_EVIDENCE_TOKENS
        ):
            raise ValueError(
                f"max_evidence_tokens must be between 1 and {MAX_EVIDENCE_TOKENS}."
            )
        settings["context_max_tokens"] = max_evidence_tokens
    temporal_query = resolve_temporal_query(query, as_of)
    result_limit = settings["default_limit"] if limit is None else limit
    if isinstance(result_limit, bool) or not isinstance(result_limit, int) or result_limit < 1:
        raise ValueError("limit must be a positive integer.")
    if result_limit > settings["max_limit"]:
        raise ValueError(f"limit must not exceed retrieval.max_limit ({settings['max_limit']}).")
    candidate_limit = result_limit * settings["candidate_multiplier"]
    catalog_path = root / ".generated" / "indexes" / "catalog.sqlite"
    index_check = check_index(root)
    catalog_rebuilt = index_check.get("status") != "pass"
    rebuild_reasons = [str(item.get("code", "unknown")) for item in index_check.get("errors", [])]
    reporter.emit("catalog", "Checked catalog freshness.", current=1, total=7)
    if catalog_rebuilt:
        reporter.emit("catalog", "Refreshing a stale catalog.", current=1, total=7)
        rebuild_index(root)
    conn = sqlite3.connect(catalog_path)
    conn.row_factory = sqlite3.Row
    try:
        return _search_open_catalog(
            conn=conn,
            root=root,
            query=query,
            mode=mode,
            config=config,
            scope=scope,
            settings=settings,
            temporal_query=temporal_query,
            result_limit=result_limit,
            candidate_limit=candidate_limit,
            filters=filters,
            explain=explain,
            reporter=reporter,
            index_check=index_check,
            catalog_rebuilt=catalog_rebuilt,
            rebuild_reasons=rebuild_reasons,
        )
    finally:
        conn.close()


def _search_open_catalog(
    *,
    conn: sqlite3.Connection,
    root: Path,
    query: str,
    mode: str,
    config: dict[str, Any],
    scope: Any,
    settings: dict[str, Any],
    temporal_query: dict[str, str | None],
    result_limit: int,
    candidate_limit: int,
    filters: dict[str, Any] | None,
    explain: bool,
    reporter: OperationReporter,
    index_check: dict[str, Any],
    catalog_rebuilt: bool,
    rebuild_reasons: list[str],
) -> dict[str, Any]:
    """Run search work that needs one open catalog connection."""

    denied_paths = config.get("access", {}).get("denied_paths", [])
    excluded_paths = config.get("access", {}).get("excluded_from_index", [])

    exact_candidates: list[tuple[float, sqlite3.Row]] = []
    full_text_candidates: list[tuple[float, sqlite3.Row]] = []
    lexical_passage_rows: list[sqlite3.Row] = []
    if mode in {"auto", "hybrid", "exact", "full-text", "fulltext", "fts"}:
        exact_candidates = exact_rows(conn, query, scope, candidate_limit)
    if mode in {"auto", "hybrid", "full-text", "fulltext", "fts"}:
        full_text_candidates = fts_rows(conn, query, scope, candidate_limit)
        lexical_passage_rows = search_document_chunks(
            conn,
            query,
            str(scope or ""),
            candidate_limit * 3,
            max_per_path=max(2, settings["passage_limit_per_result"]),
        )
    rows = exact_candidates + full_text_candidates

    lexical_by_path: dict[str, tuple[float, sqlite3.Row]] = {}
    raw_lexical_paths = {row["path"] for _, row in rows}
    for score, row in sorted(rows, key=lambda item: item[0], reverse=True):
        if is_denied_path(row["path"], denied_paths) or is_denied_path(row["path"], excluded_paths):
            continue
        if filters and not matches_filters(row, filters):
            continue
        lexical_by_path.setdefault(row["path"], (score, row))
    lexical_paths = list(lexical_by_path)
    document_rows = {path: item[1] for path, item in lexical_by_path.items()}
    exact_path_set = {str(row["path"]) for _, row in exact_candidates}
    exact_paths = [path for path in lexical_paths if path in exact_path_set]
    lexical_passages_by_path: dict[str, list[dict[str, Any]]] = {}
    passage_filtered = 0
    for row in lexical_passage_rows:
        path = str(row["path"])
        if is_denied_path(path, denied_paths) or is_denied_path(path, excluded_paths):
            passage_filtered += 1
            continue
        doc_row = document_rows.get(path)
        if doc_row is None:
            doc_row = conn.execute("SELECT * FROM documents WHERE path = ?", (path,)).fetchone()
        if doc_row is None or (filters and not matches_filters(doc_row, filters)):
            passage_filtered += 1
            continue
        document_rows[path] = doc_row
        passages = lexical_passages_by_path.setdefault(path, [])
        if len(passages) < settings["passage_limit_per_result"]:
            passages.append(catalog_passage(row, source="full-text"))
    passage_paths = list(lexical_passages_by_path)
    for path in lexical_paths:
        if path not in passage_paths and path not in exact_paths:
            passage_paths.append(path)
    lexical_filtered = len(raw_lexical_paths) - len(lexical_by_path)
    reporter.emit("lexical", "Ranked lexical candidates.", current=2, total=7)

    raw_fact_rows: list[sqlite3.Row] = []
    facts_by_path: dict[str, list[sqlite3.Row]] = {}
    fact_paths: list[str] = []
    temporal_paths: list[str] = []
    fact_filtered = 0
    wants_facts = mode in {"auto", "hybrid", "full-text", "fulltext", "fts"}
    if wants_facts:
        raw_fact_rows = relationship_fact_rows(conn, query, scope, candidate_limit * 2)
        fact_iteration = rank_relationship_facts(raw_fact_rows, temporal_query)
        for fact in fact_iteration:
            path = str(fact["source_path"])
            if is_denied_path(path, denied_paths) or is_denied_path(path, excluded_paths):
                fact_filtered += 1
                continue
            doc_row = document_rows.get(path)
            if doc_row is None:
                doc_row = conn.execute("SELECT * FROM documents WHERE path = ?", (path,)).fetchone()
            if doc_row is None or (filters and not matches_filters(doc_row, filters)):
                fact_filtered += 1
                continue
            if path not in facts_by_path and len(fact_paths) >= candidate_limit:
                continue
            document_rows[path] = doc_row
            facts_by_path.setdefault(path, []).append(fact)
            if path not in fact_paths:
                fact_paths.append(path)
        for path, facts in facts_by_path.items():
            facts_by_path[path] = rank_relationship_facts(facts, temporal_query)
        if temporal_query.get("intent") != "unspecified":
            for fact in rank_relationship_facts(raw_fact_rows, temporal_query):
                path = str(fact["source_path"])
                if path in facts_by_path and path not in temporal_paths:
                    temporal_paths.append(path)

    vector_warnings: list[str] = []
    wants_vector = mode in {"auto", "hybrid", "semantic", "vector"}
    vector_enabled = bool(config.get("retrieval", {}).get("enable_vector", False))
    semantic_by_path: dict[str, dict[str, Any]] = {}
    semantic_passages_by_path: dict[str, list[dict[str, Any]]] = {}
    vector_status_before = "not-requested"
    vector_rebuilt = False
    semantic_raw_count = 0
    if wants_vector and vector_enabled:
        reporter.emit("semantic", "Searching the semantic index.", current=3, total=7)
        vector_bundle = search_vectors(
            root,
            query,
            limit=candidate_limit * max(3, settings["passage_limit_per_result"]),
            filters=filters,
            max_per_path=max(2, settings["passage_limit_per_result"]),
        )
        vector_status_before = str(vector_bundle.get("freshness_before") or "unknown")
        vector_rebuilt = bool(vector_bundle.get("rebuilt", False))
        vector_warnings.extend(vector_bundle.get("warnings", []))
        vector_results = sorted(vector_bundle.get("results", []), key=lambda value: float(value["score"]), reverse=True)
        semantic_raw_count = len(vector_results)
        for item in vector_results:
            path = item["path"]
            passage = item.get("passage")
            if isinstance(passage, dict):
                existing_passages = semantic_passages_by_path.setdefault(path, [])
                if (
                    len(existing_passages) < settings["passage_limit_per_result"]
                    and all(value.get("chunk_id") != passage.get("chunk_id") for value in existing_passages)
                ):
                    existing_passages.append(dict(passage))
            relationship_id = str(item.get("relationship_id") or "")
            if relationship_id:
                fact = conn.execute(
                    """
                    SELECT * FROM relationship_assertions
                    WHERE source_path = ? AND relationship_id = ? AND source_scope = ?
                    """,
                    (path, relationship_id, scope),
                ).fetchone()
                if fact is not None and all(
                    str(existing["relationship_id"]) != relationship_id
                    for existing in facts_by_path.get(path, [])
                ):
                    facts_by_path.setdefault(path, []).append(fact)
            if path in semantic_by_path:
                continue
            if is_denied_path(path, denied_paths) or is_denied_path(path, excluded_paths):
                continue
            doc_row = document_rows.get(path)
            if doc_row is None:
                doc_row = conn.execute("SELECT * FROM documents WHERE path = ?", (path,)).fetchone()
            if filters and doc_row is not None and not matches_filters(doc_row, filters):
                continue
            if doc_row is not None:
                document_rows[path] = doc_row
            semantic_by_path[path] = item
        for path, facts in facts_by_path.items():
            facts_by_path[path] = rank_relationship_facts(facts, temporal_query)
    elif mode in {"semantic", "vector"}:
        vector_warnings.append("Vector search is disabled for this vault.")
    reporter.emit("semantic", "Ranked semantic candidates.", current=4, total=7)

    derived_mode = "disabled"
    derived_status = "disabled"
    derived_by_path: dict[str, dict[str, Any]] = {}
    derived_passages_by_path: dict[str, list[dict[str, Any]]] = {}
    derived_diagnostics: list[dict[str, Any]] = []
    derived_raw_count = 0
    if wants_vector and vector_enabled:
        try:
            derived_mode = str(derived_memory_config(config)["mode"])
            if derived_mode in {"shadow", "active"}:
                derived_bundle = search_derived_memories(
                    root,
                    query,
                    limit=min(100, candidate_limit * 3),
                    filters=filters,
                    max_per_path=max(2, settings["passage_limit_per_result"]),
                )
                derived_status = str(derived_bundle.get("status") or "unavailable")
                vector_warnings.extend(str(value) for value in derived_bundle.get("warnings", []))
                derived_results = sorted(
                    derived_bundle.get("results", []),
                    key=lambda value: float(value["score"]),
                    reverse=True,
                )
                derived_raw_count = len(derived_results)
                for item in derived_results:
                    path = str(item["path"])
                    if is_denied_path(path, denied_paths) or is_denied_path(path, excluded_paths):
                        continue
                    doc_row = document_rows.get(path)
                    if doc_row is None:
                        doc_row = conn.execute("SELECT * FROM documents WHERE path = ?", (path,)).fetchone()
                    if doc_row is None or (filters and not matches_filters(doc_row, filters)):
                        continue
                    document_rows[path] = doc_row
                    derived_by_path.setdefault(path, item)
                    passage = item.get("passage")
                    if isinstance(passage, dict):
                        passages = derived_passages_by_path.setdefault(path, [])
                        if (
                            len(passages) < settings["passage_limit_per_result"]
                            and all(value.get("derived_memory_id") != passage.get("derived_memory_id") for value in passages)
                        ):
                            passages.append(dict(passage))
                    if len(derived_diagnostics) < candidate_limit:
                        derived_diagnostics.append(
                            {
                                "path": path,
                                "memory_id": item.get("memory_id"),
                                "source_chunk_id": item.get("source_chunk_id"),
                                "score": round(float(item["score"]), 4),
                                "text": str(item.get("derived_text") or ""),
                            }
                        )
        except DerivedMemoryError as exc:
            derived_status = "unavailable"
            vector_warnings.append(f"Derived-memory search is unavailable: {exc}")
        except Exception:
            conn.close()
            raise

    semantic_paths = list(semantic_by_path)
    derived_paths = list(derived_by_path)
    hybrid = mode in {"auto", "hybrid"} and vector_enabled
    ranking_lists: list[list[str]] = []
    ranking_names: list[str] = []
    lexical_signal_paths = list(dict.fromkeys(exact_paths + passage_paths + lexical_paths))
    if lexical_signal_paths:
        ranking_lists.append(lexical_signal_paths)
        ranking_names.append("lexical")
    if semantic_paths and mode in {"auto", "hybrid", "semantic", "vector"}:
        ranking_lists.append(semantic_paths)
        ranking_names.append("semantic-passage")
    if derived_mode == "active" and derived_paths and mode in {"auto", "hybrid", "semantic", "vector"}:
        ranking_lists.append(derived_paths)
        ranking_names.append("derived-memory")
    if fact_paths and wants_facts:
        ranking_lists.append(fact_paths)
        ranking_names.append("fact-entity")
    if temporal_paths:
        ranking_lists.append(temporal_paths)
        ranking_names.append("temporal")
    if mode in {"semantic", "vector"} and len(ranking_lists) > 1:
        ranked = reciprocal_rank_fusion(ranking_lists)
    elif mode in {"semantic", "vector"} and semantic_paths:
        ranked = [(path, float(semantic_by_path[path]["score"])) for path in semantic_paths]
    elif mode in {"semantic", "vector"} and derived_mode == "active":
        ranked = [(path, float(derived_by_path[path]["score"])) for path in derived_paths]
    elif len(ranking_lists) > 1:
        ranked = reciprocal_rank_fusion(ranking_lists)
    elif fact_paths and not lexical_paths:
        ranked = [(path, relationship_fact_score(facts_by_path[path][0], temporal_query)) for path in fact_paths]
    else:
        fallback_paths = lexical_signal_paths
        ranked = [
            (path, float(lexical_by_path[path][0]) if path in lexical_by_path else 50.0)
            for path in fallback_paths
        ]
    fusion_strategy = (
        "reciprocal-rank-fusion"
        if len(ranking_lists) > 1
        else "semantic"
        if mode in {"semantic", "vector"}
        else "fact-entity"
        if fact_paths and not lexical_paths
        else "lexical"
    )
    reporter.emit("fusion", "Combined retrieval rankings.", current=5, total=7)

    lexical_ranks = {path: rank for rank, path in enumerate(lexical_signal_paths, start=1)}
    exact_ranks = {path: rank for rank, path in enumerate(exact_paths, start=1)}
    passage_ranks = {path: rank for rank, path in enumerate(passage_paths, start=1)}
    semantic_ranks = {path: rank for rank, path in enumerate(semantic_paths, start=1)}
    derived_ranks = {path: rank for rank, path in enumerate(derived_paths, start=1)}
    fact_ranks = {path: rank for rank, path in enumerate(fact_paths, start=1)}
    temporal_ranks = {path: rank for rank, path in enumerate(temporal_paths, start=1)}
    results: list[dict[str, Any]] = []
    for path, score in ranked[:result_limit]:
        doc_row = document_rows.get(path)
        semantic_item = semantic_by_path.get(path)
        frontmatter = json.loads(doc_row["frontmatter_json"] or "{}") if doc_row else {}
        sources = [str(item) for item in frontmatter.get("sources") or []]
        returned_sources = sources[: settings["source_path_limit"]]
        matched_facts = [
            relationship_fact_payload(item, temporal_query, settings["fact_statement_chars"])
            for item in facts_by_path.get(path, [])[: settings["fact_limit_per_result"]]
        ]
        passage_candidates = ranked_passage_candidates(
            path,
            lexical_passages=lexical_passages_by_path.get(path, []),
            semantic_passages=semantic_passages_by_path.get(path, []),
            derived_passages=(derived_passages_by_path.get(path, []) if derived_mode == "active" else []),
            lexical_rank=passage_ranks.get(path),
            semantic_rank=semantic_ranks.get(path),
            derived_rank=derived_ranks.get(path),
        )
        passages = unique_passages(passage_candidates, settings["passage_limit_per_result"])
        if not passages and not matched_facts:
            fallback_passage = first_catalog_passage(conn, path)
            if fallback_passage is not None:
                passages = [fallback_passage]
        main_evidence = str(passages[0]["text"]) if passages else (
            ""
            if matched_facts
            else
            snippet(doc_row["body_text"], query, width=settings["snippet_chars"])
            if doc_row
            else clip_text(str(semantic_item["snippet"]), settings["snippet_chars"])
        )
        result = {
            "path": path,
            "id": doc_row["id"] if doc_row else path,
            "title": doc_row["title"] if doc_row else semantic_item["title"],
            "type": doc_row["type"] if doc_row else "unknown",
            "score": round(float(score), 4),
            "status": doc_row["status"] if doc_row else None,
            "confidence": frontmatter.get("confidence", "unknown"),
            "sensitivity": doc_row["sensitivity"] if doc_row else semantic_item.get("sensitivity"),
            "snippet": main_evidence,
            "passages": passages,
            "sources": returned_sources,
            "source_snippets": source_snippets(
                root,
                returned_sources,
                query,
                config,
                limit=settings["source_snippet_limit"],
                width=settings["source_snippet_chars"],
            ),
            "matched_facts": matched_facts,
            "warnings": result_warnings(doc_row, frontmatter) if doc_row else [],
        }
        if any(item.get("active_at_query") is False for item in matched_facts):
            result["warnings"].append("A matched relationship fact is outside the requested validity interval.")
        if len(sources) > len(returned_sources):
            result["source_count"] = len(sources)
            result["sources_truncated"] = True
        if len(ranking_lists) > 1:
            result["match"] = {
                "mode": "hybrid" if hybrid else "multi-signal",
                "exact_rank": exact_ranks.get(path),
                "lexical_rank": lexical_ranks.get(path),
                "lexical_passage_rank": passage_ranks.get(path),
                "semantic_rank": semantic_ranks.get(path),
                "derived_rank": derived_ranks.get(path) if derived_mode == "active" else None,
                "fact_rank": fact_ranks.get(path),
                "temporal_rank": temporal_ranks.get(path),
            }
            if semantic_item:
                result["match"].update(semantic_item.get("match", {}))
                result["match"]["mode"] = "hybrid" if hybrid else "multi-signal"
        elif mode in {"semantic", "vector"} and semantic_item:
            result["match"] = semantic_item.get("match", {"mode": "vector"})
            if derived_mode == "active":
                result["match"]["derived_rank"] = derived_ranks.get(path)
        elif derived_mode == "active" and path in derived_by_path:
            result["match"] = {
                "mode": "derived-memory",
                "derived_rank": derived_ranks.get(path),
            }
        elif matched_facts:
            result["match"] = {"mode": "fact-entity", "fact_rank": fact_ranks.get(path)}
        results.append(result)

    results, context_chars = bound_result_context(
        results,
        settings["context_max_chars"],
        maximum_tokens=settings["context_max_tokens"],
        query=query,
        snippet_chars=settings["snippet_chars"],
    )
    context_tokens = sum(result_context_tokens(item) for item in results)
    related = related_pages(
        root,
        [item["path"] for item in results],
        denied_paths + excluded_paths,
        per_result_limit=settings["related_per_result"],
        total_limit=settings["related_limit"],
    )
    reporter.emit("evidence", "Collected source snippets and related pages.", current=6, total=7)
    warnings = []
    if any(item["warnings"] for item in results):
        warnings.append("Some results include stale, superseded, deprecated, or contradictory pages.")
    warnings.extend(vector_warnings)
    reporter.emit("complete", "Memory search completed.", status="completed", current=7, total=7)
    result: dict[str, Any] = {
        "query": query,
        "scope": scope,
        "mode": mode,
        "results": results,
        "related": related,
        "warnings": warnings,
        "evidence": {
            "characters": context_chars,
            "estimated_tokens": context_tokens,
            "character_budget": settings["context_max_chars"],
            "estimated_token_budget": settings["context_max_tokens"],
            "token_counter": "memory-store-estimate-v1",
            "token_measurement": "estimated",
        },
    }
    if explain:
        result["explain"] = {
            "operation": reporter.explanation(),
            "index": {
                "catalog_status_before": index_check.get("status"),
                "catalog_rebuilt": catalog_rebuilt,
                "catalog_rebuild_reasons": rebuild_reasons,
                "vector_status_before": vector_status_before,
                "vector_rebuilt": vector_rebuilt,
            },
            "retrieval": {
                "strategy": fusion_strategy,
                "signals": ranking_names,
                "result_limit": result_limit,
                "candidate_limit": candidate_limit,
                "context_max_chars": settings["context_max_chars"],
                "context_chars_returned": context_chars,
                "context_max_tokens": settings["context_max_tokens"],
                "context_tokens_returned": context_tokens,
                "token_counter": "memory-store-estimate-v1",
                "token_measurement": "estimated",
                "vector_enabled": vector_enabled,
                "derived_memory_mode": derived_mode,
                "derived_memory_status": derived_status,
                "temporal_intent": temporal_query["intent"],
                "as_of": temporal_query.get("as_of"),
            },
            "candidates": {
                "exact": len(exact_candidates),
                "full_text": len(full_text_candidates),
                "lexical_unique": len(lexical_paths),
                "lexical_filtered": lexical_filtered,
                "semantic_raw": semantic_raw_count,
                "semantic_unique": len(semantic_paths),
                "semantic_filtered": semantic_raw_count - len(semantic_paths),
                "lexical_passages": len(lexical_passage_rows),
                "lexical_passage_paths": len(passage_paths),
                "lexical_passages_filtered": passage_filtered,
                "derived_raw": derived_raw_count,
                "derived_unique": len(derived_paths),
                "relationship_facts": len(raw_fact_rows),
                "relationship_fact_paths": len(fact_paths),
                "relationship_facts_filtered": fact_filtered,
                "returned": len(results),
            },
        }
        if derived_diagnostics:
            result["explain"]["derived_matches"] = derived_diagnostics
    return result


def normalize_search_mode(mode: str) -> str:
    """Return a canonical retrieval mode or reject an unsupported value.

    Args:
        mode: Requested retrieval mode.

    Returns:
        Canonical retrieval mode.

    Raises:
        ValueError: If the retrieval mode is unsupported.
    """

    normalized = mode.strip().lower()
    if normalized not in SEARCH_MODE_CHOICES:
        choices = ", ".join(SEARCH_MODE_CHOICES)
        raise ValueError(f"Unsupported search mode: {mode}. Expected one of: {choices}.")
    return SEARCH_MODE_ALIASES.get(normalized, normalized)


def reciprocal_rank_fusion(
    rankings: list[list[str]],
    rank_constant: int = 60,
) -> list[tuple[str, float]]:
    """Fuse path rankings without comparing incompatible raw scores.

    Args:
        rankings: Ordered path lists from independent retrieval methods.
        rank_constant: Constant that limits the impact of top-rank differences.

    Returns:
        Paths ordered by summed reciprocal rank score.
    """

    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, path in enumerate(ranking, start=1):
            scores[path] = scores.get(path, 0.0) + 1.0 / (rank_constant + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def exact_rows(conn: sqlite3.Connection, query: str, scope: str, limit: int) -> list[tuple[float, sqlite3.Row]]:
    """Find exact title, path, or id matches.

    Args:
        conn: Open SQLite connection.
        query: Search query.
        scope: Vault scope.
        limit: Maximum number of rows.

    Returns:
        Scored SQLite rows.
    """
    q = f"%{query.lower()}%"
    rows = conn.execute(
        """
        SELECT DISTINCT d.* FROM documents d
        LEFT JOIN aliases a ON a.path = d.path
        WHERE d.scope = ? AND (
          lower(d.title) LIKE ? OR lower(d.path) LIKE ? OR lower(d.id) LIKE ? OR lower(a.alias) LIKE ?
        )
        ORDER BY d.path
        LIMIT ?
        """,
        (scope, q, q, q, q, limit),
    ).fetchall()
    return [(100.0, row) for row in rows]


def fts_rows(conn: sqlite3.Connection, query: str, scope: str, limit: int) -> list[tuple[float, sqlite3.Row]]:
    """Find local full-text search matches.

    Args:
        conn: Open SQLite connection.
        query: Search query.
        scope: Vault scope.
        limit: Maximum number of rows.

    Returns:
        Scored SQLite rows.
    """
    terms = [term for term in re.findall(r"[A-Za-z0-9_]+", query) if term]
    if not terms:
        return []
    match = " OR ".join(terms)
    try:
        rows = conn.execute(
            """
            SELECT d.*, bm25(documents_fts) AS rank
            FROM documents_fts
            JOIN documents d ON d.path = documents_fts.path
            WHERE documents_fts MATCH ? AND d.scope = ?
            ORDER BY rank
            LIMIT ?
            """,
            (match, scope, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [(50.0 - float(row["rank"]), row) for row in rows]


def catalog_passage(row: sqlite3.Row, *, source: str) -> dict[str, Any]:
    """Return one exact source passage from a catalog chunk row.

    Args:
        row: Joined document chunk row.
        source: Retrieval lane that selected the passage.

    Returns:
        Passage text, source coordinates, and retrieval metadata.
    """

    keys = set(row.keys())
    heading_path = json.loads(str(row["heading_path_json"] or "[]"))
    rank = float(row["fts_rank"]) if "fts_rank" in keys and row["fts_rank"] is not None else None
    retrieval: dict[str, Any] = {"source": source}
    if rank is not None:
        retrieval["score"] = round(50.0 - rank, 4)
    return {
        "chunk_id": str(row["chunk_id"]),
        "path": str(row["path"] if "path" in keys else row["document_path"]),
        "text": str(row["text"]),
        "heading_path": [str(value) for value in heading_path],
        "start_char": int(row["start_char"]),
        "end_char": int(row["end_char"]),
        "start_line": int(row["start_line"]),
        "end_line": int(row["end_line"]),
        "source_hash": str(row["source_hash"]),
        "estimated_tokens": int(row["estimated_tokens"]),
        "retrieval": retrieval,
    }


def first_catalog_passage(conn: sqlite3.Connection, path: str) -> dict[str, Any] | None:
    """Return the first exact passage for one indexed document.

    Args:
        conn: Open catalog connection.
        path: Vault-relative document path.

    Returns:
        First passage, or ``None`` for an empty document.
    """

    row = conn.execute(
        """
        SELECT chunk_id, document_path, text, heading_path_json, start_char,
               end_char, start_line, end_line, source_hash, estimated_tokens
        FROM document_chunks
        WHERE document_path = ?
        ORDER BY chunk_index
        LIMIT 1
        """,
        (path,),
    ).fetchone()
    return catalog_passage(row, source="document") if row is not None else None


def unique_passages(passages: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Keep ordered, non-overlapping evidence passages.

    Args:
        passages: Ranked passage candidates.
        limit: Maximum passages to retain.

    Returns:
        Passage copies with duplicate and overlapping spans removed.
    """

    selected: list[dict[str, Any]] = []
    spans: list[tuple[str, int, int]] = []
    for passage in passages:
        path = str(passage.get("path") or "")
        try:
            start = int(passage.get("start_char"))
            end = int(passage.get("end_char"))
        except (TypeError, ValueError):
            continue
        if not path or start < 0 or end <= start:
            continue
        if any(path == other_path and start < other_end and end > other_start for other_path, other_start, other_end in spans):
            continue
        selected.append(dict(passage))
        spans.append((path, start, end))
        if len(selected) >= limit:
            break
    return selected


def ranked_passage_candidates(
    path: str,
    *,
    lexical_passages: list[dict[str, Any]],
    semantic_passages: list[dict[str, Any]],
    derived_passages: list[dict[str, Any]],
    lexical_rank: int | None,
    semantic_rank: int | None,
    derived_rank: int | None,
) -> list[dict[str, Any]]:
    """Order evidence by the strongest retrieval lane for one result path.

    A direct lexical passage wins an equal-rank tie. A derived quote wins an
    equal-rank semantic tie because it is the smaller exact source span.
    """

    lanes = [
        (lexical_rank, 0, lexical_passages),
        (derived_rank, 1, derived_passages),
        (semantic_rank, 2, semantic_passages),
    ]
    candidates: list[dict[str, Any]] = []
    for _, _, passages in sorted(
        (lane for lane in lanes if lane[0] is not None and lane[2]),
        key=lambda lane: (int(lane[0] or 0), lane[1]),
    ):
        for passage in passages:
            if str(passage.get("path") or "") == path:
                candidates.append(dict(passage))
    return candidates


def relationship_fact_rows(
    conn: sqlite3.Connection,
    query: str,
    scope: str,
    limit: int,
) -> list[sqlite3.Row]:
    """Find explicit relationship assertions matching text or entities.

    Relationship statements and target names live in a separate generated FTS
    table so a fact can participate in retrieval without copying it into the
    Markdown body.

    Args:
        conn: Open catalog connection.
        query: Search query.
        scope: Required vault scope.
        limit: Maximum number of assertion rows.

    Returns:
        Matching assertion rows ordered by FTS relevance.
    """

    terms = [term for term in re.findall(r"[A-Za-z0-9_]+", query) if term]
    if not terms:
        return []
    match = " OR ".join(terms)
    try:
        return conn.execute(
            """
            SELECT a.*, bm25(relationship_assertions_fts) AS fts_rank
            FROM relationship_assertions_fts
            JOIN relationship_assertions a
              ON a.source_path = relationship_assertions_fts.source_path
             AND a.relationship_id = relationship_assertions_fts.relationship_id
            WHERE relationship_assertions_fts MATCH ? AND a.source_scope = ?
            ORDER BY fts_rank, a.source_path, a.relationship_id
            LIMIT ?
            """,
            (match, scope, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []


def resolve_temporal_query(query: str, as_of: str | None) -> dict[str, str | None]:
    """Resolve explicit or conservative natural-language temporal intent.

    Args:
        query: Search query.
        as_of: Optional caller-provided ISO date.

    Returns:
        Mapping containing ``intent`` and an effective ``as_of`` date.

    Raises:
        ValueError: If an explicit date is not a valid ISO calendar date.
    """

    explicit = str(as_of).strip() if as_of else ""
    if not explicit:
        match = re.search(r"\bas\s+of\s+(\d{4}-\d{2}-\d{2})\b", query, flags=re.IGNORECASE)
        explicit = match.group(1) if match else ""
    if explicit:
        try:
            date.fromisoformat(explicit)
        except ValueError as exc:
            raise ValueError("as_of must use a valid YYYY-MM-DD date.") from exc
        return {"intent": "as_of", "as_of": explicit}
    if re.search(r"\b(current|currently|now|latest|today|still|present)\b", query, flags=re.IGNORECASE):
        return {"intent": "current", "as_of": datetime.now(timezone.utc).date().isoformat()}
    return {"intent": "unspecified", "as_of": None}


def rank_relationship_facts(
    rows: list[sqlite3.Row],
    temporal_query: dict[str, str | None],
) -> list[sqlite3.Row]:
    """Rank relationship facts by temporal fit and textual relevance.

    Args:
        rows: FTS-matched assertion rows.
        temporal_query: Resolved temporal search intent.

    Returns:
        Ranked assertion rows.
    """

    return sorted(
        rows,
        key=lambda row: (
            -relationship_temporal_score(row, temporal_query),
            relationship_fts_rank(row),
            str(row["source_path"]),
            str(row["relationship_id"]),
        ),
    )


def relationship_temporal_score(
    row: sqlite3.Row,
    temporal_query: dict[str, str | None],
) -> int:
    """Return a small deterministic temporal ranking score.

    Args:
        row: Relationship assertion row.
        temporal_query: Resolved temporal search intent.

    Returns:
        Integer score where larger values are preferred.
    """

    intent = temporal_query.get("intent")
    effective_date = str(temporal_query.get("as_of") or datetime.now(timezone.utc).date().isoformat())
    active = relationship_active_at(row, effective_date, current=intent in {"current", "unspecified"})
    return 2 if active else -1


def relationship_active_at(row: sqlite3.Row, as_of: str, *, current: bool) -> bool:
    """Return whether an assertion is visible at a date.

    Validity intervals are half-open: ``valid_from`` is inclusive and
    ``valid_to`` is exclusive. This allows a predecessor and successor to use
    the same transition date without both being current.

    Args:
        row: Relationship assertion row.
        as_of: ISO date to evaluate.
        current: Whether present-day lifecycle status should also be enforced.

    Returns:
        Whether the assertion is active for the requested date.
    """

    valid_from = str(row["valid_from"] or "")
    valid_to = str(row["valid_to"] or "")
    if valid_from and as_of < valid_from:
        return False
    if valid_to and as_of >= valid_to:
        return False
    status = str(row["status"] or "active")
    if status == "contradicted":
        return False
    if current and status in {"superseded", "expired"}:
        return False
    return True


def relationship_fact_score(
    row: sqlite3.Row,
    temporal_query: dict[str, str | None],
) -> float:
    """Return a display score when facts are the only retrieval signal.

    Args:
        row: Relationship assertion row.
        temporal_query: Resolved temporal search intent.

    Returns:
        Deterministic positive score.
    """

    temporal = relationship_temporal_score(row, temporal_query)
    lexical = 1.0 / (1.0 + abs(relationship_fts_rank(row)))
    return max(0.0, lexical + temporal)


def relationship_fts_rank(row: sqlite3.Row) -> float:
    """Return an assertion's FTS rank or a neutral semantic-only rank.

    Args:
        row: Relationship assertion row, optionally joined to its FTS table.

    Returns:
        Floating-point FTS rank, or zero for vector-only assertion matches.
    """

    return float(row["fts_rank"]) if "fts_rank" in row.keys() else 0.0


def relationship_fact_payload(
    row: sqlite3.Row,
    temporal_query: dict[str, str | None],
    statement_chars: int,
) -> dict[str, Any]:
    """Convert one generated assertion row into a search evidence record.

    Args:
        row: Relationship assertion row.
        temporal_query: Resolved temporal search intent.
        statement_chars: Maximum returned statement characters.

    Returns:
        Structured relationship evidence.
    """

    payload = {
        "relationship_id": row["relationship_id"],
        "kind": "fact" if row["statement"] else "structural",
        "predicate": clip_text(str(row["predicate"] or ""), statement_chars),
        "target": clip_text(str(row["target_path"] or row["target"] or ""), statement_chars),
        "statement": clip_text(str(row["statement"] or ""), statement_chars),
        "evidence": (
            clip_text(str(row["evidence"]), statement_chars)
            if row["evidence"] is not None
            else None
        ),
        "confidence": row["confidence"] or "unknown",
        "valid_from": row["valid_from"],
        "valid_to": row["valid_to"],
        "recorded_at": row["recorded_at"],
        "status": row["status"] or "active",
        "supersedes": row["supersedes"],
    }
    if temporal_query.get("as_of"):
        payload["active_at_query"] = relationship_active_at(
            row,
            str(temporal_query["as_of"]),
            current=temporal_query.get("intent") == "current",
        )
    return payload


def matches_filters(row: sqlite3.Row, filters: dict[str, Any]) -> bool:
    """Check whether a search row matches metadata filters.

    Args:
        row: SQLite document row.
        filters: Metadata filters.

    Returns:
        True when the row matches all supplied filters.
    """
    for field_name in ["type", "status", "sensitivity"]:
        allowed = filters.get(field_name)
        if not allowed:
            continue
        allowed_values = (
            {str(value) for value in allowed}
            if isinstance(allowed, (list, tuple, set, frozenset))
            else {str(allowed)}
        )
        if str(row[field_name] or "") not in allowed_values:
            return False
    return True


def snippet(text: str, query: str, width: int = 240) -> str:
    """Build a compact search snippet.

    Args:
        text: Document body text.
        query: Search query.
        width: Maximum snippet width.

    Returns:
        Snippet text.
    """
    lowered = text.lower()
    terms = [term.lower() for term in re.findall(r"[A-Za-z0-9_]+", query)]
    positions = [lowered.find(term) for term in terms if lowered.find(term) >= 0]
    start = max(min(positions) - 60, 0) if positions else 0
    result = " ".join(text[start : start + width].split())
    return result


def clip_text(text: str, maximum: int) -> str:
    """Trim text to a visible, bounded character count.

    Args:
        text: Text to trim.
        maximum: Inclusive maximum character count.

    Returns:
        Original text when it fits, otherwise an ASCII-ellipsized prefix.
    """

    if len(text) <= maximum:
        return text
    if maximum <= 3:
        return text[:maximum]
    return text[: maximum - 3].rstrip() + "..."


def result_context_chars(result: dict[str, Any]) -> int:
    """Count evidence text that can enter an agent context through one result.

    Args:
        result: Search result dictionary.

    Returns:
        Combined snippet character count.
    """

    passages = result.get("passages") or []
    main_chars = (
        sum(len(str(item.get("text", ""))) for item in passages)
        if passages
        else len(str(result.get("snippet", "")))
    )
    source_chars = sum(len(str(item.get("snippet", ""))) for item in result.get("source_snippets", []))
    fact_chars = sum(len(fact_evidence_text(item)) for item in result.get("matched_facts", []))
    return main_chars + source_chars + fact_chars


def result_context_tokens(result: dict[str, Any]) -> int:
    """Estimate evidence tokens in one search result.

    Args:
        result: Search result dictionary.

    Returns:
        Model-neutral estimated token count.
    """

    passages = result.get("passages") or []
    if passages:
        main_tokens = sum(estimate_tokens(str(item.get("text", ""))) for item in passages)
    else:
        main_tokens = estimate_tokens(str(result.get("snippet", "")))
    source_tokens = sum(estimate_tokens(str(item.get("snippet", ""))) for item in result.get("source_snippets", []))
    fact_tokens = sum(estimate_tokens(fact_evidence_text(item)) for item in result.get("matched_facts", []))
    return main_tokens + source_tokens + fact_tokens


def fact_evidence_text(fact: dict[str, Any], *, include_statement: bool = True) -> str:
    """Return the relationship text that consumes the evidence budget."""

    fields = ["predicate", "target"]
    if include_statement:
        fields.append("statement")
    fields.append("evidence")
    return "\n".join(
        str(fact.get(field) or "")
        for field in fields
        if str(fact.get(field) or "")
    )


def bound_result_context(
    results: list[dict[str, Any]],
    maximum: int,
    *,
    maximum_tokens: int | None = None,
    query: str = "",
    snippet_chars: int = 240,
) -> tuple[list[dict[str, Any]], int]:
    """Keep returned evidence within character and estimated-token budgets.

    The first allocation pass gives each ranked result one primary evidence
    item. Later passes add passages, facts, and source snippets in rank order.
    Low-ranked results without retained evidence are omitted.

    Args:
        results: Ranked search result dictionaries.
        maximum: Maximum total characters across result and source snippets.
        maximum_tokens: Optional estimated-token budget.
        query: Search query used to retain relevant text during truncation.
        snippet_chars: Maximum compatibility-snippet length for passage results.

    Returns:
        Bounded result dictionaries and the number of evidence characters kept.
    """

    remaining = max(0, maximum)
    remaining_tokens = max(0, maximum_tokens if maximum_tokens is not None else 100_000_000)
    states: list[dict[str, Any]] = []
    for result in results:
        item = dict(result)
        item["snippet"] = ""
        item["passages"] = []
        item["source_snippets"] = []
        item["matched_facts"] = []
        states.append(
            {
                "result": result,
                "item": item,
                "has_evidence": False,
                "primary_passage": False,
                "primary_fact": False,
                "primary_source": False,
            }
        )

    def consume(text: str) -> None:
        nonlocal remaining, remaining_tokens
        remaining -= len(text)
        remaining_tokens -= estimate_tokens(text)

    def add_passage(state: dict[str, Any], source: dict[str, Any]) -> bool:
        if remaining <= 0 or remaining_tokens <= 0:
            return False
        passage = bounded_passage(
            dict(source),
            remaining,
            remaining_tokens,
            query=query,
        )
        text = str(passage.get("text", ""))
        if not text:
            return False
        state["item"]["passages"].append(passage)
        state["has_evidence"] = True
        consume(text)
        return True

    def add_fact(state: dict[str, Any], source: dict[str, Any]) -> bool:
        if remaining <= 0 or remaining_tokens <= 0:
            return False
        original_statement = str(source.get("statement", ""))
        drop_variants = (
            [(), ("evidence",), ("evidence", "target"), ("evidence", "target", "predicate")]
            if original_statement
            else [(), ("evidence",)]
        )
        for dropped_fields in drop_variants:
            assertion = dict(source)
            for field in dropped_fields:
                assertion.pop(field, None)
            fixed_text = fact_evidence_text(assertion, include_statement=False)
            fixed_chars = len(fixed_text)
            fixed_tokens = estimate_tokens(fixed_text)
            if fixed_chars > remaining or fixed_tokens > remaining_tokens:
                continue
            if original_statement:
                separator_chars = 1 if fixed_text else 0
                statement, _ = bounded_query_text(
                    original_statement,
                    query,
                    remaining - fixed_chars - separator_chars,
                    remaining_tokens - fixed_tokens,
                    require_anchor=False,
                )
                if not statement:
                    continue
                query_phrase = query.strip().lower()
                if (
                    query_phrase
                    and query_phrase in original_statement.lower()
                    and query_phrase not in statement.lower()
                ):
                    continue
                assertion["statement"] = statement
            fact_text = fact_evidence_text(assertion)
            if (
                not fact_text
                or len(fact_text) > remaining
                or estimate_tokens(fact_text) > remaining_tokens
            ):
                continue
            if dropped_fields:
                assertion["metadata_truncated"] = True
            state["item"]["matched_facts"].append(assertion)
            state["has_evidence"] = True
            consume(fact_text)
            return True
        return False

    def add_source(state: dict[str, Any], source: dict[str, Any]) -> bool:
        if remaining <= 0 or remaining_tokens <= 0:
            return False
        evidence = dict(source)
        text, _ = bounded_query_text(
            str(evidence.get("snippet", "")),
            query,
            remaining,
            remaining_tokens,
            require_anchor=False,
        )
        if not text:
            return False
        evidence["snippet"] = text
        state["item"]["source_snippets"].append(evidence)
        state["has_evidence"] = True
        consume(text)
        return True

    # Give each ranked result one direct evidence item before auxiliary evidence.
    for state in states:
        if remaining <= 0 or remaining_tokens <= 0:
            break
        result = state["result"]
        passages = result.get("passages") or []
        facts = result.get("matched_facts") or []
        sources = result.get("source_snippets") or []
        passage_relevance = query_relevance(str(passages[0].get("text", "")), query) if passages else -1
        fact_relevance = query_relevance(str(facts[0].get("statement", "")), query) if facts else -1
        if facts and fact_relevance >= passage_relevance and add_fact(state, facts[0]):
            state["primary_fact"] = True
            continue
        if passages and add_passage(state, passages[0]):
            state["primary_passage"] = True
            continue
        main_snippet = str(result.get("snippet", ""))
        if main_snippet and not passages:
            selected, _ = bounded_query_text(
                main_snippet,
                query,
                remaining,
                remaining_tokens,
                require_anchor=False,
            )
            if selected:
                state["item"]["snippet"] = selected
                state["has_evidence"] = True
                consume(selected)
                continue
        if facts and add_fact(state, facts[0]):
            state["primary_fact"] = True
            continue
        if sources and add_source(state, sources[0]):
            state["primary_source"] = True

    # Add further passages one position at a time across ranked results.
    next_passage = 1
    while remaining > 0 and remaining_tokens > 0:
        found = False
        added = False
        for state in states:
            passages = state["result"].get("passages") or []
            index = next_passage - (0 if state["primary_passage"] else 1)
            if index < 0 or index >= len(passages):
                continue
            found = True
            added = add_passage(state, passages[index]) or added
        if not found:
            break
        next_passage += 1
        if not added and (remaining <= 0 or remaining_tokens <= 0):
            break

    # Add facts, then source excerpts, one position at a time across results.
    next_fact = 0
    while remaining > 0 and remaining_tokens > 0:
        found = False
        for state in states:
            facts = state["result"].get("matched_facts") or []
            index = next_fact + (1 if state["primary_fact"] else 0)
            if index >= len(facts):
                continue
            found = True
            add_fact(state, facts[index])
        if not found:
            break
        next_fact += 1

    next_source = 0
    while remaining > 0 and remaining_tokens > 0:
        found = False
        for state in states:
            sources = state["result"].get("source_snippets") or []
            index = next_source + (1 if state["primary_source"] else 0)
            if index >= len(sources):
                continue
            found = True
            add_source(state, sources[index])
        if not found:
            break
        next_source += 1

    bounded: list[dict[str, Any]] = []
    for state in states:
        if not state["has_evidence"]:
            continue
        item = state["item"]
        passages = item.get("passages") or []
        if passages:
            item["snippet"] = bounded_text(
                str(passages[0].get("text", "")),
                snippet_chars,
                100_000_000,
            )
        bounded.append(item)
    return bounded, sum(result_context_chars(item) for item in bounded)


def bounded_text(text: str, maximum_chars: int, maximum_tokens: int) -> str:
    """Return the longest exact prefix that fits both evidence budgets.

    Args:
        text: Evidence text.
        maximum_chars: Remaining character budget.
        maximum_tokens: Remaining estimated-token budget.

    Returns:
        Exact text prefix.
    """

    high = min(len(text), max(0, maximum_chars))
    if high <= 0 or maximum_tokens <= 0:
        return ""
    if estimate_tokens(text[:high]) <= maximum_tokens:
        return text[:high]
    low = 0
    while low < high:
        middle = (low + high + 1) // 2
        if estimate_tokens(text[:middle]) <= maximum_tokens:
            low = middle
        else:
            high = middle - 1
    return text[:low]


def bounded_query_text(
    text: str,
    query: str,
    maximum_chars: int,
    maximum_tokens: int,
    *,
    require_anchor: bool,
) -> tuple[str, int]:
    """Select an exact query-focused span that fits both evidence budgets.

    Args:
        text: Evidence text.
        query: Search query.
        maximum_chars: Remaining character budget.
        maximum_tokens: Remaining estimated-token budget.
        require_anchor: Whether truncated text requires a complete query term.

    Returns:
        Selected text and its character offset in the supplied text.
    """

    if not text or maximum_chars <= 0 or maximum_tokens <= 0:
        return "", 0
    full = bounded_text(text, maximum_chars, maximum_tokens)
    if len(full) == len(text):
        return text, 0

    lowered = text.lower()
    query_terms = list(dict.fromkeys(re.findall(r"[A-Za-z0-9_]+", query.lower())))
    needles = [query.strip().lower(), *sorted(query_terms, key=len, reverse=True)]
    anchors: list[tuple[int, int]] = []
    for needle in needles:
        if not needle:
            continue
        start = 0
        while True:
            position = lowered.find(needle, start)
            if position < 0:
                break
            anchor = (position, position + len(needle))
            if anchor not in anchors:
                anchors.append(anchor)
            start = position + max(1, len(needle))

    if not anchors:
        return ("", 0) if require_anchor else (full, 0)

    candidates: list[tuple[int, int, int, str]] = []
    for anchor_start, anchor_end in anchors:
        pre_context = min(60, max(0, maximum_chars // 3))
        candidate_start = max(0, anchor_start - pre_context)
        if candidate_start > 0:
            boundary = max(
                text.rfind("\n", candidate_start, anchor_start),
                text.rfind(". ", candidate_start, anchor_start),
                text.rfind("! ", candidate_start, anchor_start),
                text.rfind("? ", candidate_start, anchor_start),
            )
            if boundary >= candidate_start:
                candidate_start = boundary + 1
                while candidate_start < anchor_start and text[candidate_start].isspace():
                    candidate_start += 1
            elif candidate_start > 0 and not text[candidate_start - 1].isspace():
                whitespace = text.find(" ", candidate_start, anchor_start)
                if whitespace >= 0:
                    candidate_start = whitespace + 1
        candidate = bounded_text(text[candidate_start:], maximum_chars, maximum_tokens)
        if anchor_end > candidate_start + len(candidate):
            candidate_start = anchor_start
            candidate = bounded_text(text[candidate_start:], maximum_chars, maximum_tokens)
        if anchor_end > candidate_start + len(candidate):
            continue
        if candidate_start + len(candidate) < len(text):
            final_anchor_end = anchor_end - candidate_start
            last_space = max(candidate.rfind(" "), candidate.rfind("\n"))
            if last_space >= final_anchor_end:
                candidate = candidate[:last_space].rstrip()
        if not candidate:
            continue
        candidates.append(
            (
                query_relevance(candidate, query),
                len(candidate),
                -candidate_start,
                candidate,
            )
        )

    if not candidates:
        return ("", 0) if require_anchor else (full, 0)
    _, _, negative_start, selected = max(candidates)
    return selected, -negative_start


def bounded_passage(
    passage: dict[str, Any],
    maximum_chars: int,
    maximum_tokens: int,
    *,
    query: str = "",
) -> dict[str, Any]:
    """Fit one exact passage to the remaining evidence budgets.

    Args:
        passage: Passage with source coordinates.
        maximum_chars: Remaining character budget.
        maximum_tokens: Remaining estimated-token budget.
        query: Search query used to keep a relevant exact subspan.

    Returns:
        Original passage or a coordinate-correct exact subspan.
    """

    original = str(passage.get("text", ""))
    text, relative_start = bounded_query_text(
        original,
        query,
        maximum_chars,
        maximum_tokens,
        require_anchor=True,
    )
    passage["text"] = text
    passage["estimated_tokens"] = estimate_tokens(text)
    if relative_start == 0 and len(text) == len(original):
        return passage
    original_start_char = int(passage.get("start_char") or 0)
    original_start_line = int(passage.get("start_line") or 1)
    start_char = original_start_char + relative_start
    start_line = original_start_line + original[:relative_start].count("\n")
    passage["start_char"] = start_char
    passage["start_line"] = start_line
    passage["end_char"] = start_char + len(text)
    passage["end_line"] = start_line + text[:-1].count("\n") if text else start_line
    passage["truncated"] = True
    return passage


def query_relevance(text: str, query: str) -> int:
    """Score text by bounded lexical relevance to a query.

    Args:
        text: Text to score.
        query: Search query.

    Returns:
        Integer relevance score that favors term coverage and phrase matches.
    """

    terms = [term.lower() for term in re.findall(r"[A-Za-z0-9_]+", query)]
    if not terms:
        return 0
    lowered = text.lower()
    matched_terms = sum(1 for term in set(terms) if term in lowered)
    occurrences = sum(min(lowered.count(term), 10) for term in set(terms))
    phrase_bonus = 200 if " ".join(terms) in lowered else 0
    return phrase_bonus + matched_terms * 100 + occurrences


def result_warnings(row: sqlite3.Row, frontmatter: dict[str, Any]) -> list[str]:
    """Return warnings for stale or risky search results.

    Args:
        row: SQLite document row.
        frontmatter: Parsed document frontmatter.

    Returns:
        Warning strings for the result.
    """
    warnings: list[str] = []
    if row["status"] in {"superseded", "deprecated", "archived"}:
        warnings.append(f"Result status is {row['status']}.")
    if row["type"] == "contradiction" and row["status"] == "unresolved":
        warnings.append("Contradiction is unresolved.")
    review_after = frontmatter.get("review_after")
    if review_after:
        warnings.append(f"Review after {review_after}.")
    return warnings


def related_pages(
    root: Path,
    paths: list[str],
    denied_paths: list[str] | None = None,
    *,
    per_result_limit: int = 3,
    total_limit: int | None = None,
) -> list[dict[str, str]]:
    """Read related page links from generated backlink indexes.

    Args:
        root: Resolved vault root.
        paths: Result paths to expand.
        denied_paths: Optional path patterns to suppress.
        per_result_limit: Maximum backlinks and outlinks to retain per result.
        total_limit: Optional maximum number of related page descriptors.

    Returns:
        Related page descriptors.
    """
    backlinks_path = root / ".generated" / "indexes" / "backlinks.json"
    if not backlinks_path.exists():
        return []
    data = json.loads(backlinks_path.read_text(encoding="utf-8"))
    related: list[dict[str, str]] = []
    for path in paths:
        if total_limit is not None and len(related) >= total_limit:
            break
        entry = data.get(path) or {}
        for backlink in entry.get("backlinks", [])[:per_result_limit]:
            if is_denied_path(backlink, denied_paths):
                continue
            related.append({"path": backlink, "relationship": "backlink"})
            if total_limit is not None and len(related) >= total_limit:
                return related
        for outlink in entry.get("outlinks", [])[:per_result_limit]:
            if is_denied_path(outlink, denied_paths):
                continue
            related.append({"path": outlink, "relationship": "outlink"})
            if total_limit is not None and len(related) >= total_limit:
                return related
    return related


def source_snippets(
    root: Path,
    sources: list[str],
    query: str,
    config: dict[str, Any],
    limit: int = 3,
    width: int = 360,
) -> list[dict[str, str]]:
    """Read short source excerpts for a search result.

    Args:
        root: Resolved vault root.
        sources: Source paths from frontmatter.
        query: Search query for snippet positioning.
        config: Loaded vault configuration.
        limit: Maximum snippets.
        width: Maximum characters per source snippet.

    Returns:
        Source snippet dictionaries.
    """

    ranked_snippets: list[tuple[int, int, dict[str, str]]] = []
    denied_paths = config.get("access", {}).get("denied_paths", [])
    for position, source in enumerate(sources):
        if not isinstance(source, str):
            continue
        if is_cross_vault_reference(source) or is_denied_path(source, denied_paths):
            continue
        path = (root / source).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            continue
        if not path.exists() or not path.is_file():
            continue
        try:
            _, body = read_markdown(path)
        except Exception:  # noqa: BLE001 - snippets are best-effort retrieval evidence
            continue
        ranked_snippets.append(
            (
                query_relevance(body, query),
                position,
                {"path": to_posix_path(path.relative_to(root)), "snippet": snippet(body, query, width=width)},
            )
        )
    ranked_snippets.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in ranked_snippets[:limit]]
