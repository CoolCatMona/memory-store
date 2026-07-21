"""Tests for the retrieval evaluation harness."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import memory_store.evaluation as evaluation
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
    assert report["status"] == "pass"
    assert report["summary"] == {"total_cases": 1, "passed_cases": 1, "failed_cases": 0}
    assert report["cases"][0]["recall_at_k"] == 1.0
    assert report["cases"][0]["reciprocal_rank"] == 1.0
    assert report["cases"][0]["forbidden_leakage"] is False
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
    assert case["duration_ms"] >= 0
    assert report["status"] == "fail"
    assert report["summary"] == {"total_cases": 1, "passed_cases": 0, "failed_cases": 1}
    assert report["metrics"]["mean_recall_at_k"] == 0.5
    assert report["metrics"]["mean_reciprocal_rank"] == 0.5
    assert report["metrics"]["forbidden_leakage_cases"] == 1
    assert report["metrics"]["forbidden_leakage_count"] == 1
    assert report["metrics"]["total_returned_context_chars"] == 20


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
