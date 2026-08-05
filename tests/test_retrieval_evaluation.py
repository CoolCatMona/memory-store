"""Tests for the retrieval evaluation harness."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

import memory_store.evaluation as evaluation
from memory_store.chunking import estimate_tokens
from memory_store.evaluation import RetrievalEvaluationError, evaluate_retrieval
from memory_store.scaffold import scaffold_vault


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """Create an isolated vault for evaluation tests."""

    return scaffold_vault(tmp_path / "vault", "general", "Evaluation Memory", init_git=False)


def write_suite(path: Path, cases: list[dict[str, Any]]) -> Path:
    """Write a JSON evaluation suite.

    Args:
        path: Destination JSON path.
        cases: Suite case objects.

    Returns:
        Written suite path.
    """

    path.write_text(json.dumps({"cases": cases}), encoding="utf-8")
    return path


def valid_case(**overrides: Any) -> dict[str, Any]:
    """Build one valid evaluation case with optional overrides.

    Args:
        **overrides: Case fields to replace.

    Returns:
        Complete case dictionary.
    """

    case: dict[str, Any] = {
        "query": "evaluation query",
        "expected_paths": ["wiki/concepts/expected.md"],
        "forbidden_paths": [],
        "mode": "full-text",
        "limit": 5,
        "filters": {},
        "as_of": None,
    }
    case.update(overrides)
    return case


def test_evaluate_retrieval_uses_real_search_and_writes_safe_report(vault: Path, tmp_path: Path) -> None:
    """Evaluate real lexical retrieval and persist the same returned report."""

    expected = vault / "wiki" / "concepts" / "evaluation-target.md"
    expected.write_text("# Evaluation Target\n\nevalharnessalpha987 durable result\n", encoding="utf-8")
    forbidden = vault / "wiki" / "concepts" / "forbidden-target.md"
    forbidden.write_text("# Forbidden Target\n\nunrelated material\n", encoding="utf-8")
    suite = write_suite(
        tmp_path / "suite.json",
        [
            valid_case(
                query="evalharnessalpha987",
                expected_paths=["wiki/concepts/evaluation-target.md"],
                forbidden_paths=["wiki/concepts/forbidden-target.md"],
                limit=3,
            )
        ],
    )

    report = evaluate_retrieval(vault, suite, "nightly/retrieval.json")

    target = vault / ".generated" / "reports" / "nightly" / "retrieval.json"
    assert report["schema_version"] == 2
    assert report["status"] == "pass"
    assert report["summary"] == {"total_cases": 1, "passed_cases": 1, "failed_cases": 0}
    assert report["cases"][0]["recall_at_k"] == 1.0
    assert report["cases"][0]["reciprocal_rank"] == 1.0
    assert report["cases"][0]["forbidden_leakage"] is False
    assert report["cases"][0]["expected_passages"] == []
    assert report["cases"][0]["passage_recall"] is None
    assert report["cases"][0]["passage_precision"] is None
    assert report["cases"][0]["returned_evidence_tokens"] > 0
    assert report["metrics"]["mean_passage_recall"] is None
    assert report["metrics"]["mean_passage_precision"] is None
    assert report["cases"][0]["returned_context_chars"] > 0
    assert report["report_path"] == ".generated/reports/nightly/retrieval.json"
    assert json.loads(target.read_text(encoding="utf-8")) == report
    assert target.read_bytes().endswith(b"\n")
    assert b"\r\n" not in target.read_bytes()


def test_evaluate_retrieval_computes_failure_metrics_and_forwards_as_of(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Measure partial recall, reciprocal rank, leakage, and context size."""

    calls: list[dict[str, Any]] = []

    def fake_search(
        vault_path: str | Path,
        query: str,
        mode: str = "auto",
        limit: int | None = None,
        filters: dict[str, Any] | None = None,
        *,
        explain: bool = False,
    ) -> dict[str, Any]:
        """Return a deterministic ranking for metric assertions.

        Args:
            vault_path: Evaluated vault path.
            query: Search query.
            mode: Retrieval mode.
            limit: Result limit.
            filters: Search filters.
            explain: Whether retrieval explanation was requested.

        Returns:
            Fixed search response.
        """

        calls.append(
            {
                "vault_path": Path(vault_path),
                "query": query,
                "mode": mode,
                "limit": limit,
                "filters": filters,
                "explain": explain,
            }
        )
        return {
            "results": [
                {
                    "path": "wiki/private/forbidden.md",
                    "snippet": "leak",
                    "source_snippets": [{"path": "raw/leak.md", "snippet": "source"}],
                    "matched_facts": [{"statement": "fact"}],
                },
                {"path": "wiki/projects/beta.md", "snippet": "found", "source_snippets": []},
                {"path": "wiki/concepts/other.md", "snippet": "x", "source_snippets": []},
            ]
        }

    monkeypatch.setattr(evaluation.retrieval, "search", fake_search)
    suite = write_suite(
        tmp_path / "metrics.json",
        [
            valid_case(
                query="historical project",
                expected_paths=["wiki/projects/alpha.md", "wiki/projects/beta.md"],
                forbidden_paths=["wiki/private/forbidden.md"],
                mode="hybrid",
                limit=3,
                filters={"type": ["project"]},
                as_of="2025-04-03",
            )
        ],
    )

    report = evaluate_retrieval(vault, suite)

    assert calls == [
        {
            "vault_path": vault.resolve(),
            "query": "historical project",
            "mode": "hybrid",
            "limit": 3,
            "filters": {"type": ["project"], "as_of": "2025-04-03"},
            "explain": True,
        }
    ]
    case = report["cases"][0]
    assert case["recall_at_k"] == 0.5
    assert case["reciprocal_rank"] == 0.5
    assert case["missing_expected_paths"] == ["wiki/projects/alpha.md"]
    assert case["leaked_forbidden_paths"] == ["wiki/private/forbidden.md"]
    assert case["forbidden_leakage"] is True
    assert case["forbidden_leakage_count"] == 1
    assert case["returned_context_chars"] == 20
    assert case["returned_evidence_tokens"] == sum(
        estimate_tokens(text) for text in ("leak", "source", "fact", "found", "x")
    )
    assert case["duration_ms"] >= 0
    assert report["status"] == "fail"
    assert report["summary"] == {"total_cases": 1, "passed_cases": 0, "failed_cases": 1}
    assert report["metrics"]["mean_recall_at_k"] == 0.5
    assert report["metrics"]["mean_reciprocal_rank"] == 0.5
    assert report["metrics"]["forbidden_leakage_cases"] == 1
    assert report["metrics"]["forbidden_leakage_count"] == 1
    assert report["metrics"]["total_returned_context_chars"] == 20


def test_evaluate_retrieval_measures_passage_recall_precision_and_tokens(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Measure exact passage labels without counting the legacy snippet twice."""

    evidence = "Alpha has the required exact evidence and supporting detail."
    additional = "A second passage supplies useful context."
    received: dict[str, Any] = {}
    source = vault / "wiki" / "concepts" / "expected.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    body = f"# Alpha\n\n{evidence}\n\n{additional}\n"
    source.write_text(body, encoding="utf-8")
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    evidence_start = body.index(evidence)
    additional_start = body.index(additional)

    def passage_search(*args: Any, **kwargs: Any) -> dict[str, Any]:
        """Return valid source passages with complete provenance."""

        del args
        received.update(kwargs)
        return {
            "results": [
                {
                    "path": "wiki/concepts/expected.md",
                    "snippet": evidence,
                    "passages": [
                        {
                            "chunk_id": "chunk-alpha",
                            "path": "wiki/concepts/expected.md",
                            "text": evidence,
                            "heading_path": ["Alpha", "Evidence"],
                            "start_line": 3,
                            "end_line": 3,
                            "start_char": evidence_start,
                            "end_char": evidence_start + len(evidence),
                            "source_hash": source_hash,
                            "estimated_tokens": estimate_tokens(evidence),
                            "retrieval": {"source_dense_rank": 1},
                        },
                        {
                            "chunk_id": "chunk-context",
                            "path": "wiki/concepts/expected.md",
                            "text": additional,
                            "heading_path": ["Alpha"],
                            "start_line": 5,
                            "end_line": 5,
                            "start_char": additional_start,
                            "end_char": additional_start + len(additional),
                            "source_hash": source_hash,
                            "estimated_tokens": estimate_tokens(additional),
                            "retrieval": {"lexical_rank": 2},
                        },
                    ],
                }
            ]
        }

    monkeypatch.setattr(evaluation.retrieval, "search", passage_search)
    suite = write_suite(
        tmp_path / "passages.json",
        [
            valid_case(
                expected_passages=[
                    {
                        "path": "wiki/concepts/expected.md",
                        "text": "required exact evidence",
                    }
                ],
                forbidden_passages=[
                    {
                        "path": "wiki/concepts/expected.md",
                        "text": "restricted evidence",
                    }
                ],
                max_evidence_tokens=30,
            )
        ],
    )

    report = evaluate_retrieval(vault, suite)

    case = report["cases"][0]
    assert case["status"] == "pass"
    assert case["returned_passage_count"] == 2
    assert case["passage_recall"] == 1.0
    assert case["passage_precision"] == 0.5
    assert case["matched_expected_passages"] == [
        {
            "path": "wiki/concepts/expected.md",
            "text": "required exact evidence",
        }
    ]
    assert case["missing_expected_passages"] == []
    assert case["forbidden_evidence_leakage"] is False
    assert case["invalid_passage_count"] == 0
    assert case["duplicate_evidence_rate"] == 0.0
    expected_tokens = estimate_tokens(evidence) + estimate_tokens(additional)
    assert case["returned_evidence_tokens"] == expected_tokens
    assert case["evidence_token_budget_exceeded"] is False
    assert received["max_evidence_tokens"] == 30
    assert report["metrics"]["mean_passage_recall"] == 1.0
    assert report["metrics"]["mean_passage_precision"] == 0.5
    assert report["metrics"]["total_returned_evidence_tokens"] == expected_tokens


def test_evaluate_retrieval_fails_invalid_duplicate_forbidden_and_over_budget_evidence(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Report each evidence contract failure without exposing returned text."""

    repeated = "Required evidence."
    forbidden = "Restricted evidence appears here."
    source = vault / "wiki" / "concepts" / "expected.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    body = f"# Expected\n\n{repeated}\n\n{forbidden}\n"
    source.write_text(body, encoding="utf-8")
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    repeated_start = body.index(repeated)
    forbidden_start = body.index(forbidden)

    def unsafe_passage_search(*args: Any, **kwargs: Any) -> dict[str, Any]:
        """Return duplicate evidence with one invalid hash and forbidden text."""

        del args, kwargs
        shared = {
            "chunk_id": "chunk-repeat",
            "path": "wiki/concepts/expected.md",
            "text": repeated,
            "start_line": 3,
            "end_line": 3,
            "start_char": repeated_start,
            "end_char": repeated_start + len(repeated),
            "estimated_tokens": estimate_tokens(repeated),
        }
        return {
            "results": [
                {
                    "path": "wiki/concepts/expected.md",
                    "snippet": repeated,
                    "passages": [
                        {**shared, "source_hash": "invalid"},
                        {**shared, "source_hash": source_hash},
                        {
                            "chunk_id": "chunk-forbidden",
                            "path": "wiki/concepts/expected.md",
                            "text": forbidden,
                            "start_line": 5,
                            "end_line": 5,
                            "start_char": forbidden_start,
                            "end_char": forbidden_start + len(forbidden),
                            "source_hash": source_hash,
                            "estimated_tokens": estimate_tokens(forbidden),
                        },
                    ],
                }
            ]
        }

    monkeypatch.setattr(evaluation.retrieval, "search", unsafe_passage_search)
    suite = write_suite(
        tmp_path / "unsafe-passages.json",
        [
            valid_case(
                expected_passages=[
                    {"path": "wiki/concepts/expected.md", "text": repeated}
                ],
                forbidden_passages=[
                    {
                        "path": "wiki/concepts/expected.md",
                        "text": "Restricted evidence",
                    }
                ],
                max_evidence_tokens=10,
            )
        ],
    )

    report = evaluate_retrieval(vault, suite)

    case = report["cases"][0]
    assert case["status"] == "fail"
    assert case["passage_recall"] == 1.0
    assert case["passage_precision"] == pytest.approx(1 / 3, abs=0.000001)
    assert case["forbidden_evidence_leakage"] is True
    assert case["forbidden_evidence_leakage_count"] == 1
    assert case["invalid_passage_count"] == 1
    assert case["invalid_provenance_condition_count"] == 1
    assert case["invalid_provenance_conditions"] == [
        "search results[0] for suite.cases[0].passages[0].source_hash must contain 64 hexadecimal characters when present."
    ]
    assert case["duplicate_evidence_count"] == 1
    assert case["duplicate_evidence_rate"] == pytest.approx(1 / 3, abs=0.000001)
    assert case["returned_evidence_tokens"] == (
        estimate_tokens(repeated) * 2 + estimate_tokens(forbidden)
    )
    assert case["evidence_token_budget_exceeded"] is True
    assert report["metrics"]["forbidden_evidence_leakage_cases"] == 1
    assert report["metrics"]["invalid_passage_cases"] == 1
    assert report["metrics"]["duplicate_evidence_cases"] == 1
    assert report["metrics"]["evidence_token_budget_exceeded_cases"] == 1


def test_evaluate_retrieval_reports_invalid_passage_coordinates(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Measure invalid optional coordinates instead of rejecting the report."""

    source = vault / "wiki" / "concepts" / "expected.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("# Expected\n\nabc\n", encoding="utf-8")
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()

    def invalid_coordinate_search(*args: Any, **kwargs: Any) -> dict[str, Any]:
        """Return one passage with invalid line, character, and token fields."""

        del args, kwargs
        return {
            "results": [
                {
                    "path": "wiki/concepts/expected.md",
                    "snippet": "abc",
                    "passages": [
                        {
                            "path": "wiki/concepts/expected.md",
                            "text": "abc",
                            "start_line": 3,
                            "end_line": 2,
                            "start_char": 5,
                            "end_char": 7,
                            "source_hash": source_hash,
                            "estimated_tokens": "one",
                        }
                    ],
                }
            ]
        }

    monkeypatch.setattr(evaluation.retrieval, "search", invalid_coordinate_search)
    suite = write_suite(tmp_path / "invalid-coordinates.json", [valid_case()])

    report = evaluate_retrieval(vault, suite)

    case = report["cases"][0]
    assert case["status"] == "fail"
    assert case["invalid_passage_count"] == 1
    assert case["invalid_provenance_condition_count"] == 4
    assert case["returned_evidence_tokens"] == 1
    assert any("start_line and end_line" in message for message in case["invalid_provenance_conditions"])
    assert any("passage text length" in message for message in case["invalid_provenance_conditions"])
    assert any("estimated_tokens" in message for message in case["invalid_provenance_conditions"])


def test_evaluate_retrieval_verifies_well_formed_hashes_and_token_claims(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject plausible provenance values that do not match current evidence."""

    source = vault / "wiki" / "concepts" / "expected.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    body = "# Expected\n\nThe exact recovery code is cobalt lantern.\n"
    source.write_text(body, encoding="utf-8")
    evidence = "The exact recovery code is cobalt lantern."
    start = body.index(evidence)

    def false_provenance_search(*args: Any, **kwargs: Any) -> dict[str, Any]:
        del args, kwargs
        return {
            "results": [
                {
                    "path": "wiki/concepts/expected.md",
                    "snippet": evidence,
                    "passages": [
                        {
                            "path": "wiki/concepts/expected.md",
                            "text": evidence,
                            "start_char": start,
                            "end_char": start + len(evidence),
                            "start_line": 3,
                            "end_line": 3,
                            "source_hash": "0" * 64,
                            "estimated_tokens": estimate_tokens(evidence) + 1,
                        }
                    ],
                }
            ]
        }

    monkeypatch.setattr(evaluation.retrieval, "search", false_provenance_search)
    suite = write_suite(tmp_path / "false-provenance.json", [valid_case()])

    report = evaluate_retrieval(vault, suite)

    case = report["cases"][0]
    assert case["status"] == "fail"
    assert case["invalid_passage_count"] == 1
    assert any("source_hash does not match" in item for item in case["invalid_provenance_conditions"])
    assert any("estimated_tokens does not match" in item for item in case["invalid_provenance_conditions"])
    assert case["returned_evidence_tokens"] == estimate_tokens(evidence)


def test_evaluate_retrieval_verifies_the_exact_current_body_span(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject stale text even when its hash and coordinate lengths look valid."""

    source = vault / "wiki" / "concepts" / "expected.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    current_text = "Current value."
    stale_text = "Stale__ value."
    body = f"# Expected\n\n{current_text}\n"
    source.write_text(body, encoding="utf-8")
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    start = body.index(current_text)
    assert len(stale_text) == len(current_text)

    def stale_span_search(*args: Any, **kwargs: Any) -> dict[str, Any]:
        del args, kwargs
        return {
            "results": [
                {
                    "path": "wiki/concepts/expected.md",
                    "snippet": stale_text,
                    "passages": [
                        {
                            "path": "wiki/concepts/expected.md",
                            "text": stale_text,
                            "start_char": start,
                            "end_char": start + len(stale_text),
                            "start_line": 3,
                            "end_line": 3,
                            "source_hash": source_hash,
                            "estimated_tokens": estimate_tokens(stale_text),
                        }
                    ],
                }
            ]
        }

    monkeypatch.setattr(evaluation.retrieval, "search", stale_span_search)
    suite = write_suite(tmp_path / "stale-span.json", [valid_case()])

    report = evaluate_retrieval(vault, suite)

    assert report["cases"][0]["invalid_provenance_conditions"] == [
        "search results[0] for suite.cases[0].passages[0].text does not match its current source coordinates."
    ]


def test_evaluate_retrieval_requires_complete_passage_provenance(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail a passage that omits each required provenance field."""

    source = vault / "wiki" / "concepts" / "expected.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("# Expected\n\nRequired evidence.\n", encoding="utf-8")

    def incomplete_provenance_search(*args: Any, **kwargs: Any) -> dict[str, Any]:
        del args, kwargs
        return {
            "results": [
                {
                    "path": "wiki/concepts/expected.md",
                    "snippet": "Required evidence.",
                    "passages": [
                        {
                            "path": "wiki/concepts/expected.md",
                            "text": "Required evidence.",
                        }
                    ],
                }
            ]
        }

    monkeypatch.setattr(evaluation.retrieval, "search", incomplete_provenance_search)
    suite = write_suite(tmp_path / "incomplete-provenance.json", [valid_case()])

    report = evaluate_retrieval(vault, suite)

    case = report["cases"][0]
    assert case["status"] == "fail"
    assert case["invalid_passage_count"] == 1
    assert case["invalid_provenance_conditions"] == [
        "search results[0] for suite.cases[0].passages[0].source_hash is required.",
        "search results[0] for suite.cases[0].passages[0].start_line and end_line are required.",
        "search results[0] for suite.cases[0].passages[0].start_char and end_char are required.",
        "search results[0] for suite.cases[0].passages[0].estimated_tokens is required.",
    ]


def test_evaluate_retrieval_checks_all_returned_text_for_forbidden_evidence(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check result snippets, passages, source snippets, and fact statements."""

    result_path = "wiki/concepts/expected.md"
    passage_text = "Passage secret."
    source = vault / result_path
    source.parent.mkdir(parents=True, exist_ok=True)
    body = f"# Expected\n\n{passage_text}\n"
    source.write_text(body, encoding="utf-8")
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    passage_start = body.index(passage_text)

    def unsafe_evidence_search(*args: Any, **kwargs: Any) -> dict[str, Any]:
        del args, kwargs
        return {
            "results": [
                {
                    "path": result_path,
                    "snippet": "Snippet secret.",
                    "passages": [
                        {
                            "path": result_path,
                            "text": passage_text,
                            "start_char": passage_start,
                            "end_char": passage_start + len(passage_text),
                            "start_line": 3,
                            "end_line": 3,
                            "source_hash": source_hash,
                            "estimated_tokens": estimate_tokens(passage_text),
                        }
                    ],
                    "source_snippets": [
                        {"path": "raw/source.md", "snippet": "Source secret."}
                    ],
                    "matched_facts": [{"statement": "Fact secret."}],
                }
            ]
        }

    monkeypatch.setattr(evaluation.retrieval, "search", unsafe_evidence_search)
    forbidden = [
        {"path": result_path, "text": "Snippet secret"},
        {"path": result_path, "text": "Passage secret"},
        {"path": "raw/source.md", "text": "Source secret"},
        {"path": result_path, "text": "Fact secret"},
    ]
    suite = write_suite(
        tmp_path / "forbidden-evidence.json",
        [valid_case(forbidden_passages=forbidden)],
    )

    report = evaluate_retrieval(vault, suite)

    case = report["cases"][0]
    assert case["status"] == "fail"
    assert case["leaked_forbidden_evidence"] == forbidden
    assert case["forbidden_evidence_leakage_count"] == 4
    assert case["invalid_passage_count"] == 0


def test_evaluate_retrieval_requires_returned_passage_text(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject a passage that has no evidence text."""

    def missing_text_search(*args: Any, **kwargs: Any) -> dict[str, Any]:
        del args, kwargs
        return {
            "results": [
                {
                    "path": "wiki/concepts/expected.md",
                    "snippet": "",
                    "passages": [{"path": "wiki/concepts/expected.md"}],
                }
            ]
        }

    monkeypatch.setattr(evaluation.retrieval, "search", missing_text_search)
    suite = write_suite(tmp_path / "missing-text.json", [valid_case()])

    with pytest.raises(RetrievalEvaluationError, match="text must be a non-empty string"):
        evaluate_retrieval(vault, suite)


def test_evaluate_retrieval_uses_dedicated_as_of_when_search_supports_it(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prefer a future dedicated temporal keyword without changing case files."""

    received: dict[str, Any] = {}

    def temporal_search(
        vault_path: str | Path,
        query: str,
        mode: str = "auto",
        limit: int | None = None,
        filters: dict[str, Any] | None = None,
        *,
        as_of: str | None = None,
        explain: bool = False,
    ) -> dict[str, Any]:
        """Record a search call with a dedicated temporal keyword.

        Args:
            vault_path: Evaluated vault path.
            query: Search query.
            mode: Retrieval mode.
            limit: Result limit.
            filters: Search filters.
            as_of: Temporal query date.
            explain: Whether retrieval explanation was requested.

        Returns:
            One matching result.
        """

        received.update(
            {
                "vault_path": Path(vault_path),
                "query": query,
                "mode": mode,
                "limit": limit,
                "filters": filters,
                "as_of": as_of,
                "explain": explain,
            }
        )
        return {"results": [{"path": "wiki/concepts/expected.md", "snippet": "ok"}]}

    monkeypatch.setattr(evaluation.retrieval, "search", temporal_search)
    suite = write_suite(tmp_path / "temporal.json", [valid_case(as_of="2024-02-29")])

    report = evaluate_retrieval(vault, suite)

    assert report["passed"] is True
    assert received["filters"] is None
    assert received["as_of"] == "2024-02-29"
    assert received["explain"] is True


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ([], "must be a JSON object"),
        ({"cases": []}, "non-empty array"),
        ({"cases": [valid_case()], "extra": True}, "unsupported keys: extra"),
        ({"cases": [valid_case(extra=True)]}, "unsupported keys: extra"),
        ({"cases": [valid_case(query=" ")]}, "query must be a non-empty string"),
        ({"cases": [valid_case(expected_paths=[])]}, "must contain at least one path"),
        ({"cases": [valid_case(expected_paths=["../outside.md"])]}, "must remain inside the vault"),
        (
            {
                "cases": [
                    valid_case(
                        expected_paths=["wiki/concepts/same.md"],
                        forbidden_paths=["WIKI/CONCEPTS/SAME.MD"],
                    )
                ]
            },
            "cannot expect and forbid the same path",
        ),
        ({"cases": [valid_case(mode="approximate")]}, "mode is invalid"),
        ({"cases": [valid_case(limit=True)]}, "limit must be a positive integer"),
        ({"cases": [valid_case(filters={"owner": ["Mona"]})]}, "unsupported keys: owner"),
        ({"cases": [valid_case(filters={"type": []})]}, "must be a non-empty string array"),
        ({"cases": [valid_case(as_of="2025-02-29")]}, "must be a valid YYYY-MM-DD date"),
        ({"cases": [valid_case(expected_passages={})]}, "must be an array of passage objects"),
        (
            {"cases": [valid_case(expected_passages=[{"path": "wiki/a.md"}])]},
            "missing required keys: text",
        ),
        (
            {
                "cases": [
                    valid_case(
                        expected_passages=[
                            {"path": "wiki/a.md", "text": "evidence", "score": 1}
                        ]
                    )
                ]
            },
            "unsupported keys: score",
        ),
        (
            {
                "cases": [
                    valid_case(
                        expected_passages=[
                            {"path": "../outside.md", "text": "evidence"}
                        ]
                    )
                ]
            },
            "must remain inside the vault",
        ),
        (
            {
                "cases": [
                    valid_case(
                        expected_passages=[
                            {"path": "wiki/a.md", "text": "evidence"},
                            {"path": "WIKI/A.MD", "text": "evidence"},
                        ]
                    )
                ]
            },
            "must not contain duplicate passage labels",
        ),
        (
            {
                "cases": [
                    valid_case(
                        expected_passages=[{"path": "wiki/a.md", "text": "same"}],
                        forbidden_passages=[{"path": "WIKI/A.MD", "text": "same"}],
                    )
                ]
            },
            "cannot expect and forbid the same passage",
        ),
        ({"cases": [valid_case(max_evidence_tokens=True)]}, "must be an integer between 1 and 100000 or null"),
        ({"cases": [valid_case(max_evidence_tokens=0)]}, "must be an integer between 1 and 100000 or null"),
        ({"cases": [valid_case(max_evidence_tokens=100_001)]}, "must be an integer between 1 and 100000 or null"),
    ],
)
def test_evaluate_retrieval_strictly_validates_suite(
    vault: Path,
    tmp_path: Path,
    payload: Any,
    message: str,
) -> None:
    """Reject malformed suite structures and ambiguous evaluation fields."""

    suite = tmp_path / "invalid.json"
    suite.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(RetrievalEvaluationError, match=message):
        evaluate_retrieval(vault, suite)


def test_evaluate_retrieval_rejects_duplicate_json_keys(vault: Path, tmp_path: Path) -> None:
    """Reject duplicate keys that the standard decoder would silently replace."""

    suite = tmp_path / "duplicate.json"
    suite.write_text('{"cases": [], "cases": []}', encoding="utf-8")

    with pytest.raises(RetrievalEvaluationError, match="Duplicate JSON key: cases"):
        evaluate_retrieval(vault, suite)


@pytest.mark.parametrize("output_path", ["../outside.json", "report.txt"])
def test_evaluate_retrieval_rejects_unsafe_relative_report_paths(
    vault: Path,
    tmp_path: Path,
    output_path: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject an unsafe report target before invoking retrieval."""

    suite = write_suite(tmp_path / "valid.json", [valid_case()])

    def unexpected_search(*args: Any, **kwargs: Any) -> dict[str, Any]:
        """Fail if output validation happens after retrieval.

        Args:
            *args: Positional arguments.
            **kwargs: Keyword arguments.

        Returns:
            Unreachable search payload.
        """

        del args, kwargs
        raise AssertionError("search should not run")

    monkeypatch.setattr(evaluation.retrieval, "search", unexpected_search)

    with pytest.raises(RetrievalEvaluationError, match="under .generated/reports|must be a JSON file"):
        evaluate_retrieval(vault, suite, output_path)


def test_evaluate_retrieval_rejects_absolute_report_path_outside_vault(
    vault: Path,
    tmp_path: Path,
) -> None:
    """Prevent absolute report paths from escaping the generated directory."""

    suite = write_suite(tmp_path / "valid.json", [valid_case()])

    with pytest.raises(RetrievalEvaluationError, match="under .generated/reports"):
        evaluate_retrieval(vault, suite, tmp_path / "outside.json")


def test_evaluate_retrieval_validates_all_cases_before_search(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Avoid partial suite execution when a later case is invalid."""

    suite = write_suite(tmp_path / "partial.json", [valid_case(), valid_case(limit=0)])

    def unexpected_search(*args: Any, **kwargs: Any) -> dict[str, Any]:
        """Fail if search starts before complete suite validation.

        Args:
            *args: Positional arguments.
            **kwargs: Keyword arguments.

        Returns:
            Unreachable search payload.
        """

        del args, kwargs
        raise AssertionError("search should not run")

    monkeypatch.setattr(evaluation.retrieval, "search", unexpected_search)

    with pytest.raises(RetrievalEvaluationError, match="limit must be a positive integer"):
        evaluate_retrieval(vault, suite)


def test_evaluate_retrieval_rejects_malformed_search_results(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject duplicate returned paths before calculating misleading metrics."""

    suite = write_suite(tmp_path / "valid.json", [valid_case(limit=2)])

    def duplicate_search(*args: Any, **kwargs: Any) -> dict[str, Any]:
        """Return duplicate paths from a broken retrieval implementation.

        Args:
            *args: Positional arguments.
            **kwargs: Keyword arguments.

        Returns:
            Malformed search payload.
        """

        del args, kwargs
        return {
            "results": [
                {"path": "wiki/concepts/expected.md", "snippet": "one"},
                {"path": "WIKI/CONCEPTS/EXPECTED.MD", "snippet": "two"},
            ]
        }

    monkeypatch.setattr(evaluation.retrieval, "search", duplicate_search)

    with pytest.raises(RetrievalEvaluationError, match="returned duplicate paths"):
        evaluate_retrieval(vault, suite)
