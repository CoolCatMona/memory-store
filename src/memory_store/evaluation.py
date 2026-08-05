"""Evaluate memory retrieval quality against a validated JSON suite."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from . import retrieval
from .chunking import estimate_tokens
from .config import MAX_EVIDENCE_TOKENS
from .markdown import read_markdown


SUITE_KEYS = {"cases"}
CASE_KEYS = {
    "query",
    "expected_paths",
    "forbidden_paths",
    "expected_passages",
    "forbidden_passages",
    "max_evidence_tokens",
    "mode",
    "limit",
    "filters",
    "as_of",
}
FILTER_KEYS = {"type", "status", "sensitivity"}
PASSAGE_EXPECTATION_KEYS = {"path", "text"}
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class RetrievalEvaluationError(ValueError):
    """Raised when an evaluation suite or report target is invalid."""


@dataclass(frozen=True)
class PassageExpectation:
    """One exact evidence substring expected at one vault path.

    The JSON form is ``{"path": "wiki/page.md", "text": "exact text"}``.
    ``text`` must occur verbatim in returned evidence at the same path.
    """

    path: str
    text: str

    def as_dict(self) -> dict[str, str]:
        """Return the stable JSON representation."""

        return {"path": self.path, "text": self.text}


@dataclass(frozen=True)
class ReturnedPassage:
    """One validated evidence passage from a search response."""

    path: str
    text: str
    estimated_tokens: int
    identity: tuple[Any, ...]
    invalid_conditions: tuple[str, ...]


@dataclass(frozen=True)
class ReturnedEvidence:
    """One text item that can expose forbidden evidence."""

    path: str
    text: str
    evidence_type: str


@dataclass(frozen=True)
class SearchMeasurements:
    """Validated paths, evidence, and legacy context measurements."""

    paths: tuple[str, ...]
    context_chars: int
    evidence_tokens: int
    passages: tuple[ReturnedPassage, ...]
    evidence: tuple[ReturnedEvidence, ...]


@dataclass(frozen=True)
class EvaluationCase:
    """One validated retrieval evaluation case.

    Attributes:
        query: Search query supplied to the retrieval layer.
        expected_paths: Vault-relative paths that should be returned.
        forbidden_paths: Vault-relative paths that must not be returned.
        mode: Canonical retrieval mode.
        limit: Optional result limit; ``None`` uses the vault default.
        filters: Validated metadata filters.
        as_of: Optional ISO date expressing temporal query intent.
        expected_passages: Exact evidence substrings that should be returned.
        forbidden_passages: Exact evidence substrings that must not be returned.
        max_evidence_tokens: Optional evidence-token limit for the response.
    """

    query: str
    expected_paths: tuple[str, ...]
    forbidden_paths: tuple[str, ...]
    mode: str
    limit: int | None
    filters: dict[str, list[str]]
    as_of: str | None
    expected_passages: tuple[PassageExpectation, ...]
    forbidden_passages: tuple[PassageExpectation, ...]
    max_evidence_tokens: int | None


def evaluate_retrieval(
    vault_path: str | Path,
    suite_path: str | Path,
    output_path: str | Path | None = None,
) -> dict[str, Any]:
    """Evaluate vault retrieval against a JSON test suite.

    Every case requires all expected paths and passages. It rejects forbidden
    paths, forbidden passage text, invalid provenance, duplicate passage
    identities, and evidence above its optional token limit. Suites that contain
    version 1 fields retain their path-based behavior. The whole suite is
    validated before any search runs. When ``output_path`` is supplied, a JSON
    report is written atomically below ``.generated/reports`` in the evaluated
    vault. Relative output paths are resolved from that directory.

    Args:
        vault_path: Path to the memory vault under evaluation.
        suite_path: Path to a JSON object containing a non-empty ``cases`` list.
        output_path: Optional absolute path below ``.generated/reports`` or a
            path relative to that directory.

    Returns:
        Per-case results and aggregate retrieval metrics.

    Raises:
        RetrievalEvaluationError: If the vault, suite, search response, or
            report target is invalid.
        OSError: If the suite cannot be read or the report cannot be written.
    """

    root = _validated_vault_root(vault_path)
    suite = _load_suite(suite_path)
    report_target = _report_target(root, output_path)

    case_reports = [_evaluate_case(root, case, index) for index, case in enumerate(suite, start=1)]
    passed_cases = sum(1 for case in case_reports if case["passed"])
    total_cases = len(case_reports)
    total_duration_ms = sum(float(case["duration_ms"]) for case in case_reports)
    total_context_chars = sum(int(case["returned_context_chars"]) for case in case_reports)
    leakage_cases = sum(1 for case in case_reports if case["forbidden_leakage"])
    leakage_count = sum(int(case["forbidden_leakage_count"]) for case in case_reports)
    evidence_leakage_cases = sum(1 for case in case_reports if case["forbidden_evidence_leakage"])
    evidence_leakage_count = sum(int(case["forbidden_evidence_leakage_count"]) for case in case_reports)
    invalid_passage_cases = sum(1 for case in case_reports if case["invalid_passage_count"])
    invalid_passage_count = sum(int(case["invalid_passage_count"]) for case in case_reports)
    invalid_provenance_count = sum(int(case["invalid_provenance_condition_count"]) for case in case_reports)
    duplicate_evidence_cases = sum(1 for case in case_reports if case["duplicate_evidence_count"])
    duplicate_evidence_count = sum(int(case["duplicate_evidence_count"]) for case in case_reports)
    total_evidence_tokens = sum(int(case["returned_evidence_tokens"]) for case in case_reports)
    token_budget_exceeded_cases = sum(1 for case in case_reports if case["evidence_token_budget_exceeded"])
    passed = passed_cases == total_cases

    report: dict[str, Any] = {
        "schema_version": 2,
        "status": "pass" if passed else "fail",
        "passed": passed,
        "suite": Path(suite_path).name,
        "summary": {
            "total_cases": total_cases,
            "passed_cases": passed_cases,
            "failed_cases": total_cases - passed_cases,
        },
        "metrics": {
            "mean_recall_at_k": _mean(case_reports, "recall_at_k"),
            "mean_reciprocal_rank": _mean(case_reports, "reciprocal_rank"),
            "mean_passage_recall": _mean_optional(case_reports, "passage_recall"),
            "mean_passage_precision": _mean_optional(case_reports, "passage_precision"),
            "forbidden_leakage_cases": leakage_cases,
            "forbidden_leakage_count": leakage_count,
            "forbidden_evidence_leakage_cases": evidence_leakage_cases,
            "forbidden_evidence_leakage_count": evidence_leakage_count,
            "invalid_passage_cases": invalid_passage_cases,
            "invalid_passage_count": invalid_passage_count,
            "invalid_provenance_condition_count": invalid_provenance_count,
            "duplicate_evidence_cases": duplicate_evidence_cases,
            "duplicate_evidence_count": duplicate_evidence_count,
            "mean_duplicate_evidence_rate": _mean(case_reports, "duplicate_evidence_rate"),
            "total_returned_evidence_tokens": total_evidence_tokens,
            "mean_returned_evidence_tokens": round(total_evidence_tokens / total_cases, 3),
            "evidence_token_budget_exceeded_cases": token_budget_exceeded_cases,
            "total_returned_context_chars": total_context_chars,
            "mean_returned_context_chars": round(total_context_chars / total_cases, 3),
            "total_duration_ms": round(total_duration_ms, 3),
            "mean_duration_ms": round(total_duration_ms / total_cases, 3),
        },
        "cases": case_reports,
    }
    if report_target is not None:
        report["report_path"] = report_target.relative_to(root).as_posix()
        _write_json_atomically(report_target, report)
    return report


def _validated_vault_root(vault_path: str | Path) -> Path:
    """Resolve and validate a vault directory.

    Args:
        vault_path: Candidate vault path.

    Returns:
        Resolved vault directory.

    Raises:
        RetrievalEvaluationError: If the path is not an existing directory.
    """

    try:
        root = Path(vault_path).expanduser().resolve()
    except (OSError, TypeError, ValueError) as exc:
        raise RetrievalEvaluationError("vault_path must be a valid filesystem path.") from exc
    if not root.is_dir():
        raise RetrievalEvaluationError(f"Vault directory does not exist: {root}")
    return root


def _load_suite(suite_path: str | Path) -> list[EvaluationCase]:
    """Read and validate all cases in an evaluation suite.

    Args:
        suite_path: JSON suite path.

    Returns:
        Validated evaluation cases.

    Raises:
        RetrievalEvaluationError: If the file or JSON schema is invalid.
        OSError: If the suite cannot be read.
    """

    try:
        path = Path(suite_path).expanduser().resolve()
    except (OSError, TypeError, ValueError) as exc:
        raise RetrievalEvaluationError("suite_path must be a valid filesystem path.") from exc
    if not path.is_file():
        raise RetrievalEvaluationError(f"Evaluation suite does not exist: {path}")
    try:
        data = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
    except json.JSONDecodeError as exc:
        raise RetrievalEvaluationError(f"Evaluation suite is not valid JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise RetrievalEvaluationError("Evaluation suite must be a JSON object.")
    _reject_unknown_keys(data, SUITE_KEYS, "suite")
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise RetrievalEvaluationError("suite.cases must be a non-empty array.")
    return [_validate_case(value, index) for index, value in enumerate(cases, start=1)]


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a JSON object while rejecting duplicate keys.

    Args:
        pairs: Key-value pairs emitted by the JSON decoder.

    Returns:
        Object containing each unique key.

    Raises:
        RetrievalEvaluationError: If an object repeats a key.
    """

    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RetrievalEvaluationError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    """Reject non-standard JSON numeric constants.

    Args:
        value: Invalid JSON constant such as ``NaN`` or ``Infinity``.

    Raises:
        RetrievalEvaluationError: Always, because the value is not valid JSON.
    """

    raise RetrievalEvaluationError(f"Non-standard JSON value is not allowed: {value}")


def _reject_unknown_keys(data: dict[str, Any], allowed: set[str], location: str) -> None:
    """Reject keys outside a declared JSON schema.

    Args:
        data: Object to inspect.
        allowed: Supported object keys.
        location: Human-readable object location.

    Raises:
        RetrievalEvaluationError: If unsupported keys are present.
    """

    unknown = sorted(set(data) - allowed)
    if unknown:
        raise RetrievalEvaluationError(f"{location} contains unsupported keys: {', '.join(unknown)}")


def _validate_case(value: Any, index: int) -> EvaluationCase:
    """Validate one suite case.

    Args:
        value: Decoded JSON case value.
        index: One-based case number.

    Returns:
        Validated evaluation case.

    Raises:
        RetrievalEvaluationError: If any case field is invalid.
    """

    location = f"suite.cases[{index - 1}]"
    if not isinstance(value, dict):
        raise RetrievalEvaluationError(f"{location} must be an object.")
    _reject_unknown_keys(value, CASE_KEYS, location)

    query = value.get("query")
    if not isinstance(query, str) or not query.strip():
        raise RetrievalEvaluationError(f"{location}.query must be a non-empty string.")
    expected_paths = _validate_path_list(value.get("expected_paths"), f"{location}.expected_paths", required=True)
    forbidden_paths = _validate_path_list(
        value.get("forbidden_paths", []),
        f"{location}.forbidden_paths",
        required=False,
    )
    overlap = sorted(set(_fold_paths(expected_paths)) & set(_fold_paths(forbidden_paths)))
    if overlap:
        raise RetrievalEvaluationError(f"{location} cannot expect and forbid the same path: {overlap[0]}")

    mode_value = value.get("mode", "auto")
    if not isinstance(mode_value, str) or not mode_value.strip():
        raise RetrievalEvaluationError(f"{location}.mode must be a non-empty string.")
    try:
        mode = retrieval.normalize_search_mode(mode_value)
    except ValueError as exc:
        raise RetrievalEvaluationError(f"{location}.mode is invalid: {exc}") from exc

    limit = value.get("limit")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
        raise RetrievalEvaluationError(f"{location}.limit must be a positive integer or null.")
    filters = _validate_filters(value.get("filters", {}), f"{location}.filters")
    as_of = _validate_as_of(value.get("as_of"), f"{location}.as_of")
    expected_passages = _validate_passage_expectations(
        value.get("expected_passages", []),
        f"{location}.expected_passages",
    )
    forbidden_passages = _validate_passage_expectations(
        value.get("forbidden_passages", []),
        f"{location}.forbidden_passages",
    )
    passage_overlap = sorted(
        set(_passage_expectation_keys(expected_passages))
        & set(_passage_expectation_keys(forbidden_passages))
    )
    if passage_overlap:
        overlap_path, _ = passage_overlap[0]
        raise RetrievalEvaluationError(
            f"{location} cannot expect and forbid the same passage at path: {overlap_path}"
        )
    max_evidence_tokens = value.get("max_evidence_tokens")
    if max_evidence_tokens is not None and (
        isinstance(max_evidence_tokens, bool)
        or not isinstance(max_evidence_tokens, int)
        or not 1 <= max_evidence_tokens <= MAX_EVIDENCE_TOKENS
    ):
        raise RetrievalEvaluationError(
            f"{location}.max_evidence_tokens must be an integer between 1 and "
            f"{MAX_EVIDENCE_TOKENS} or null."
        )
    return EvaluationCase(
        query=query.strip(),
        expected_paths=expected_paths,
        forbidden_paths=forbidden_paths,
        mode=mode,
        limit=limit,
        filters=filters,
        as_of=as_of,
        expected_passages=expected_passages,
        forbidden_passages=forbidden_passages,
        max_evidence_tokens=max_evidence_tokens,
    )


def _validate_path_list(value: Any, location: str, *, required: bool) -> tuple[str, ...]:
    """Validate a list of unique vault-relative paths.

    Args:
        value: Decoded JSON value.
        location: Human-readable field location.
        required: Whether at least one path is required.

    Returns:
        Validated paths in input order.

    Raises:
        RetrievalEvaluationError: If the value is malformed or unsafe.
    """

    if not isinstance(value, list):
        raise RetrievalEvaluationError(f"{location} must be an array of vault-relative paths.")
    if required and not value:
        raise RetrievalEvaluationError(f"{location} must contain at least one path.")
    paths = tuple(_validate_relative_path(path, f"{location}[{index}]") for index, path in enumerate(value))
    folded = _fold_paths(paths)
    if len(folded) != len(set(folded)):
        raise RetrievalEvaluationError(f"{location} must not contain duplicate paths.")
    return paths


def _validate_relative_path(value: Any, location: str) -> str:
    """Validate one canonical vault-relative POSIX path.

    Args:
        value: Candidate path value.
        location: Human-readable field location.

    Returns:
        Validated path string.

    Raises:
        RetrievalEvaluationError: If the path is empty, absolute, or traversing.
    """

    if not isinstance(value, str) or not value or value != value.strip():
        raise RetrievalEvaluationError(f"{location} must be a non-empty path without surrounding whitespace.")
    if "\\" in value:
        raise RetrievalEvaluationError(f"{location} must use forward slashes.")
    windows_path = PureWindowsPath(value)
    parts = value.split("/")
    if (
        PurePosixPath(value).is_absolute()
        or windows_path.is_absolute()
        or bool(windows_path.drive)
        or any(part in {"", ".", ".."} for part in parts)
    ):
        raise RetrievalEvaluationError(f"{location} must remain inside the vault.")
    return PurePosixPath(value).as_posix()


def _fold_paths(paths: tuple[str, ...]) -> tuple[str, ...]:
    """Return case-insensitive comparison keys for vault paths.

    Args:
        paths: Vault-relative paths.

    Returns:
        Case-folded path keys.
    """

    return tuple(path.casefold() for path in paths)


def _validate_passage_expectations(value: Any, location: str) -> tuple[PassageExpectation, ...]:
    """Validate exact passage substring labels.

    Each array item has this JSON shape:
    ``{"path": "wiki/page.md", "text": "exact evidence substring"}``.
    Both fields are required. Extra fields and duplicate labels are invalid.

    Args:
        value: Decoded JSON array.
        location: Human-readable field location.

    Returns:
        Validated passage labels in input order.

    Raises:
        RetrievalEvaluationError: If the array or an item is malformed.
    """

    if not isinstance(value, list):
        raise RetrievalEvaluationError(f"{location} must be an array of passage objects.")
    expectations: list[PassageExpectation] = []
    for index, item in enumerate(value):
        item_location = f"{location}[{index}]"
        if not isinstance(item, dict):
            raise RetrievalEvaluationError(f"{item_location} must be an object.")
        _reject_unknown_keys(item, PASSAGE_EXPECTATION_KEYS, item_location)
        if set(item) != PASSAGE_EXPECTATION_KEYS:
            missing = sorted(PASSAGE_EXPECTATION_KEYS - set(item))
            raise RetrievalEvaluationError(f"{item_location} is missing required keys: {', '.join(missing)}")
        path = _validate_relative_path(item["path"], f"{item_location}.path")
        text = item["text"]
        if not isinstance(text, str) or not text.strip():
            raise RetrievalEvaluationError(f"{item_location}.text must be a non-empty string.")
        expectations.append(PassageExpectation(path=path, text=text))
    keys = _passage_expectation_keys(tuple(expectations))
    if len(keys) != len(set(keys)):
        raise RetrievalEvaluationError(f"{location} must not contain duplicate passage labels.")
    return tuple(expectations)


def _passage_expectation_keys(
    expectations: tuple[PassageExpectation, ...],
) -> tuple[tuple[str, str], ...]:
    """Return stable keys for passage label comparisons."""

    return tuple((expectation.path.casefold(), expectation.text) for expectation in expectations)


def _validate_filters(value: Any, location: str) -> dict[str, list[str]]:
    """Validate supported retrieval filters.

    Args:
        value: Decoded filter object or ``null``.
        location: Human-readable field location.

    Returns:
        Filter names mapped to non-empty string lists.

    Raises:
        RetrievalEvaluationError: If a filter is unknown or malformed.
    """

    if value is None:
        return {}
    if not isinstance(value, dict):
        raise RetrievalEvaluationError(f"{location} must be an object or null.")
    _reject_unknown_keys(value, FILTER_KEYS, location)
    filters: dict[str, list[str]] = {}
    for name, allowed in value.items():
        field_location = f"{location}.{name}"
        if not isinstance(allowed, list) or not allowed:
            raise RetrievalEvaluationError(f"{field_location} must be a non-empty string array.")
        normalized: list[str] = []
        for index, item in enumerate(allowed):
            if not isinstance(item, str) or not item.strip() or item != item.strip():
                raise RetrievalEvaluationError(f"{field_location}[{index}] must be a non-empty trimmed string.")
            normalized.append(item)
        if len({item.casefold() for item in normalized}) != len(normalized):
            raise RetrievalEvaluationError(f"{field_location} must not contain duplicate values.")
        filters[name] = normalized
    return filters


def _validate_as_of(value: Any, location: str) -> str | None:
    """Validate an optional ISO calendar date.

    Args:
        value: Decoded date value or ``null``.
        location: Human-readable field location.

    Returns:
        Canonical ``YYYY-MM-DD`` date or ``None``.

    Raises:
        RetrievalEvaluationError: If the value is not a canonical date.
    """

    if value is None:
        return None
    if not isinstance(value, str):
        raise RetrievalEvaluationError(f"{location} must be a YYYY-MM-DD string or null.")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise RetrievalEvaluationError(f"{location} must be a valid YYYY-MM-DD date.") from exc
    if parsed.isoformat() != value:
        raise RetrievalEvaluationError(f"{location} must use canonical YYYY-MM-DD form.")
    return value


def _evaluate_case(root: Path, case: EvaluationCase, index: int) -> dict[str, Any]:
    """Run and score one validated evaluation case.

    Args:
        root: Resolved vault root.
        case: Validated case definition.
        index: One-based case number.

    Returns:
        Per-case measurements and pass state.

    Raises:
        RetrievalEvaluationError: If search returns a malformed payload.
    """

    started = time.perf_counter()
    payload = _run_search(root, case)
    duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
    measurements = _validate_search_results(root, payload, index)
    returned_paths = list(measurements.paths)
    context_chars = measurements.context_chars
    if case.limit is not None and len(returned_paths) > case.limit:
        raise RetrievalEvaluationError(
            f"Search for suite.cases[{index - 1}] returned {len(returned_paths)} results with limit {case.limit}."
        )

    returned_keys = [path.casefold() for path in returned_paths]
    expected_keys = set(_fold_paths(case.expected_paths))
    forbidden_keys = set(_fold_paths(case.forbidden_paths))
    matched_paths = [path for path in returned_paths if path.casefold() in expected_keys]
    missing_paths = [path for path in case.expected_paths if path.casefold() not in set(returned_keys)]
    leaked_paths = [path for path in returned_paths if path.casefold() in forbidden_keys]
    first_relevant_rank = next(
        (rank for rank, path in enumerate(returned_paths, start=1) if path.casefold() in expected_keys),
        None,
    )
    recall_at_k = len(matched_paths) / len(case.expected_paths)
    reciprocal_rank = 0.0 if first_relevant_rank is None else 1.0 / first_relevant_rank
    forbidden_leakage = bool(leaked_paths)

    matched_expected_passages = [
        expectation
        for expectation in case.expected_passages
        if any(
            _passage_matches(expectation, passage) and not passage.invalid_conditions
            for passage in measurements.passages
        )
    ]
    missing_expected_passages = [
        expectation
        for expectation in case.expected_passages
        if expectation not in matched_expected_passages
    ]
    leaked_forbidden_evidence = [
        expectation
        for expectation in case.forbidden_passages
        if any(_evidence_matches(expectation, evidence) for evidence in measurements.evidence)
    ]
    valid_expected_returns = sum(
        1
        for passage in measurements.passages
        if not passage.invalid_conditions
        and any(_passage_matches(expectation, passage) for expectation in case.expected_passages)
    )
    passage_recall = (
        None
        if not case.expected_passages
        else len(matched_expected_passages) / len(case.expected_passages)
    )
    passage_precision = (
        None
        if not case.expected_passages
        else valid_expected_returns / len(measurements.passages)
        if measurements.passages
        else 0.0
    )
    invalid_conditions = [
        condition
        for passage in measurements.passages
        for condition in passage.invalid_conditions
    ]
    invalid_passage_count = sum(1 for passage in measurements.passages if passage.invalid_conditions)
    duplicate_evidence_count = _duplicate_evidence_count(measurements.passages)
    duplicate_evidence_rate = (
        duplicate_evidence_count / len(measurements.passages)
        if measurements.passages
        else 0.0
    )
    returned_evidence_tokens = measurements.evidence_tokens
    evidence_token_budget_exceeded = (
        case.max_evidence_tokens is not None
        and returned_evidence_tokens > case.max_evidence_tokens
    )
    forbidden_evidence_leakage = bool(leaked_forbidden_evidence)
    passage_requirements_met = passage_recall is None or passage_recall == 1.0
    passed = (
        recall_at_k == 1.0
        and not forbidden_leakage
        and passage_requirements_met
        and not forbidden_evidence_leakage
        and not invalid_conditions
        and duplicate_evidence_count == 0
        and not evidence_token_budget_exceeded
    )
    return {
        "case": index,
        "query": case.query,
        "mode": case.mode,
        "limit": case.limit,
        "filters": case.filters,
        "as_of": case.as_of,
        "expected_paths": list(case.expected_paths),
        "forbidden_paths": list(case.forbidden_paths),
        "expected_passages": [expectation.as_dict() for expectation in case.expected_passages],
        "forbidden_passages": [expectation.as_dict() for expectation in case.forbidden_passages],
        "max_evidence_tokens": case.max_evidence_tokens,
        "returned_paths": returned_paths,
        "matched_expected_paths": matched_paths,
        "missing_expected_paths": missing_paths,
        "leaked_forbidden_paths": leaked_paths,
        "recall_at_k": round(recall_at_k, 6),
        "reciprocal_rank": round(reciprocal_rank, 6),
        "forbidden_leakage": forbidden_leakage,
        "forbidden_leakage_count": len(leaked_paths),
        "returned_passage_count": len(measurements.passages),
        "matched_expected_passages": [
            expectation.as_dict() for expectation in matched_expected_passages
        ],
        "missing_expected_passages": [
            expectation.as_dict() for expectation in missing_expected_passages
        ],
        "leaked_forbidden_evidence": [
            expectation.as_dict() for expectation in leaked_forbidden_evidence
        ],
        "passage_recall": None if passage_recall is None else round(passage_recall, 6),
        "passage_precision": None if passage_precision is None else round(passage_precision, 6),
        "forbidden_evidence_leakage": forbidden_evidence_leakage,
        "forbidden_evidence_leakage_count": len(leaked_forbidden_evidence),
        "invalid_passage_count": invalid_passage_count,
        "invalid_provenance_condition_count": len(invalid_conditions),
        "invalid_provenance_conditions": invalid_conditions,
        "duplicate_evidence_count": duplicate_evidence_count,
        "duplicate_evidence_rate": round(duplicate_evidence_rate, 6),
        "returned_evidence_tokens": returned_evidence_tokens,
        "evidence_token_budget_exceeded": evidence_token_budget_exceeded,
        "returned_context_chars": context_chars,
        "duration_ms": duration_ms,
        "passed": passed,
        "status": "pass" if passed else "fail",
    }


def _run_search(root: Path, case: EvaluationCase) -> dict[str, Any]:
    """Call the retrieval search API with backward-compatible temporal intent.

    Current retrieval versions expose a dedicated ``as_of`` keyword. The
    filter fallback keeps evaluation suites usable with older search callables.

    Args:
        root: Resolved vault root.
        case: Validated case definition.

    Returns:
        Search response payload.
    """

    filters: dict[str, Any] = {name: list(values) for name, values in case.filters.items()}
    kwargs: dict[str, Any] = {
        "mode": case.mode,
        "limit": case.limit,
        "filters": filters or None,
        "explain": True,
    }
    if case.max_evidence_tokens is not None and _accepts_keyword(
        retrieval.search,
        "max_evidence_tokens",
    ):
        kwargs["max_evidence_tokens"] = case.max_evidence_tokens
    if case.as_of is not None:
        if _accepts_keyword(retrieval.search, "as_of"):
            kwargs["as_of"] = case.as_of
        else:
            filters["as_of"] = case.as_of
            kwargs["filters"] = filters
    result = retrieval.search(root, case.query, **kwargs)
    if not isinstance(result, dict):
        raise RetrievalEvaluationError("retrieval.search must return an object.")
    return result


def _accepts_keyword(function: Any, keyword: str) -> bool:
    """Check whether a callable accepts a named keyword.

    Args:
        function: Callable to inspect.
        keyword: Keyword argument name.

    Returns:
        True when the callable declares the keyword or arbitrary keywords.
    """

    try:
        parameters = inspect.signature(function).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(parameter.name == keyword or parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters)


def _validate_search_results(root: Path, payload: dict[str, Any], case_index: int) -> SearchMeasurements:
    """Validate search results and measure their evidence.

    Args:
        root: Resolved vault root used for source validation.
        payload: Search response object.
        case_index: One-based suite case number.

    Returns:
        Returned paths, legacy context characters, and evidence passages.

    Raises:
        RetrievalEvaluationError: If result data violates the search contract.
    """

    results = payload.get("results")
    if not isinstance(results, list):
        raise RetrievalEvaluationError(f"Search for suite.cases[{case_index - 1}] returned a non-array results field.")
    paths: list[str] = []
    context_chars = 0
    evidence_tokens = 0
    passages: list[ReturnedPassage] = []
    evidence: list[ReturnedEvidence] = []
    for result_index, result in enumerate(results):
        location = f"search results[{result_index}] for suite.cases[{case_index - 1}]"
        if not isinstance(result, dict):
            raise RetrievalEvaluationError(f"{location} must be an object.")
        path = _validate_relative_path(result.get("path"), f"{location}.path")
        paths.append(path)
        snippet = result.get("snippet", "")
        if not isinstance(snippet, str):
            raise RetrievalEvaluationError(f"{location}.snippet must be a string when present.")
        if snippet:
            evidence.append(
                ReturnedEvidence(path=path, text=snippet, evidence_type="result_snippet")
            )
        source_texts: list[str] = []
        source_snippets = result.get("source_snippets", [])
        if not isinstance(source_snippets, list):
            raise RetrievalEvaluationError(f"{location}.source_snippets must be an array when present.")
        for source_index, source in enumerate(source_snippets):
            source_location = f"{location}.source_snippets[{source_index}]"
            if not isinstance(source, dict) or not isinstance(source.get("snippet", ""), str):
                raise RetrievalEvaluationError(f"{source_location} must be an object with a string snippet.")
            source_path = _validate_relative_path(source.get("path"), f"{source_location}.path")
            source_text = str(source.get("snippet", ""))
            source_texts.append(source_text)
            if source_text:
                evidence.append(
                    ReturnedEvidence(
                        path=source_path,
                        text=source_text,
                        evidence_type="source_snippet",
                    )
                )
        matched_facts = result.get("matched_facts", [])
        if not isinstance(matched_facts, list):
            raise RetrievalEvaluationError(f"{location}.matched_facts must be an array when present.")
        for fact_index, fact in enumerate(matched_facts):
            fact_location = f"{location}.matched_facts[{fact_index}]"
            if not isinstance(fact, dict):
                raise RetrievalEvaluationError(f"{fact_location} must be an object.")
            for field in ("predicate", "target", "statement", "evidence"):
                value = fact.get(field)
                if value is not None and not isinstance(value, str):
                    raise RetrievalEvaluationError(
                        f"{fact_location}.{field} must be a string or null when present."
                    )
            fact_text = retrieval.fact_evidence_text(fact)
            source_texts.append(fact_text)
            if fact_text:
                evidence.append(
                    ReturnedEvidence(
                        path=path,
                        text=fact_text,
                        evidence_type="relationship_fact",
                    )
                )
        result_passages = result.get("passages", [])
        if not isinstance(result_passages, list):
            raise RetrievalEvaluationError(f"{location}.passages must be an array when present.")
        validated_result_passages: list[ReturnedPassage] = []
        for passage_index, passage in enumerate(result_passages):
            passage_location = f"{location}.passages[{passage_index}]"
            validated = _validate_returned_passage(
                root,
                passage,
                result_path=path,
                location=passage_location,
            )
            validated_result_passages.append(validated)
            passages.append(validated)
            evidence.append(
                ReturnedEvidence(
                    path=validated.path,
                    text=validated.text,
                    evidence_type="passage",
                )
            )
        main_texts = [passage.text for passage in validated_result_passages] or [snippet]
        evidence_texts = [*main_texts, *source_texts]
        context_chars += sum(len(text) for text in evidence_texts)
        evidence_tokens += sum(_estimate_evidence_tokens(text) for text in evidence_texts if text)
    if len({path.casefold() for path in paths}) != len(paths):
        raise RetrievalEvaluationError(f"Search for suite.cases[{case_index - 1}] returned duplicate paths.")
    return SearchMeasurements(
        paths=tuple(paths),
        context_chars=context_chars,
        evidence_tokens=evidence_tokens,
        passages=tuple(passages),
        evidence=tuple(evidence),
    )


def _validate_returned_passage(
    root: Path,
    value: Any,
    *,
    result_path: str,
    location: str,
) -> ReturnedPassage:
    """Validate one additive search passage.

    ``path`` and ``text`` are required. Source hash, character coordinates,
    line coordinates, and estimated tokens are required for valid provenance.
    Missing or malformed provenance produces measured validation conditions.

    Args:
        root: Resolved vault root used for source validation.
        value: Decoded passage value.
        result_path: Path of the result that contains the passage.
        location: Human-readable payload location.

    Returns:
        Passage evidence with its token count and validation conditions.

    Raises:
        RetrievalEvaluationError: If the passage lacks usable path or text.
    """

    if not isinstance(value, dict):
        raise RetrievalEvaluationError(f"{location} must be an object.")
    path = _validate_relative_path(value.get("path"), f"{location}.path")
    text = value.get("text")
    if not isinstance(text, str) or not text.strip():
        raise RetrievalEvaluationError(f"{location}.text must be a non-empty string.")

    conditions: list[str] = []
    if path.casefold() != result_path.casefold():
        conditions.append(f"{location}.path does not match its result path.")

    chunk_id = value.get("chunk_id")
    if "chunk_id" in value and (not isinstance(chunk_id, str) or not chunk_id.strip()):
        conditions.append(f"{location}.chunk_id must be a non-empty string when present.")

    heading_path = value.get("heading_path")
    if "heading_path" in value and (
        not isinstance(heading_path, list)
        or any(not isinstance(heading, str) or not heading.strip() for heading in heading_path)
    ):
        conditions.append(f"{location}.heading_path must be an array of non-empty strings when present.")

    source_hash = value.get("source_hash")
    if "source_hash" not in value:
        conditions.append(f"{location}.source_hash is required.")
    elif (
        not isinstance(source_hash, str) or SHA256_RE.fullmatch(source_hash) is None
    ):
        conditions.append(f"{location}.source_hash must contain 64 hexadecimal characters when present.")

    line_coordinates = _validate_coordinate_pair(
        value,
        start_name="start_line",
        end_name="end_line",
        minimum=1,
        allow_equal=True,
        location=location,
        conditions=conditions,
        required=True,
    )
    char_coordinates = _validate_coordinate_pair(
        value,
        start_name="start_char",
        end_name="end_char",
        minimum=0,
        allow_equal=False,
        location=location,
        conditions=conditions,
        required=True,
    )
    if char_coordinates is not None:
        start_char, end_char = char_coordinates
        if end_char - start_char != len(text):
            conditions.append(
                f"{location}.start_char and end_char do not span the passage text length."
            )

    source_path = (root / Path(path)).resolve()
    try:
        source_path.relative_to(root)
    except ValueError:
        source_path_valid = False
    else:
        source_path_valid = source_path.is_file()
    if not source_path_valid:
        conditions.append(f"{location}.path does not identify a current vault source file.")
    else:
        actual_hash = hashlib.sha256(source_path.read_bytes()).hexdigest()
        if isinstance(source_hash, str) and SHA256_RE.fullmatch(source_hash) and source_hash.lower() != actual_hash:
            conditions.append(f"{location}.source_hash does not match the current source file.")
        try:
            _, source_body = read_markdown(source_path)
        except (OSError, UnicodeError, ValueError):
            conditions.append(f"{location}.path cannot be read as a Markdown source file.")
        else:
            if char_coordinates is not None:
                start_char, end_char = char_coordinates
                if end_char > len(source_body) or source_body[start_char:end_char] != text:
                    conditions.append(f"{location}.text does not match its current source coordinates.")
            if char_coordinates is not None and line_coordinates is not None:
                start_char, _ = char_coordinates
                expected_start_line = source_body.count("\n", 0, start_char) + 1
                expected_end_line = expected_start_line + text[:-1].count("\n")
                if line_coordinates != (expected_start_line, expected_end_line):
                    conditions.append(f"{location}.line coordinates do not match its current source text.")

    retrieval_value = value.get("retrieval")
    if "retrieval" in value and not isinstance(retrieval_value, dict):
        conditions.append(f"{location}.retrieval must be an object when present.")

    derived_memory_id = value.get("derived_memory_id")
    if "derived_memory_id" in value and (
        not isinstance(derived_memory_id, str) or not derived_memory_id.strip()
    ):
        conditions.append(f"{location}.derived_memory_id must be a non-empty string when present.")

    estimated_tokens_value = value.get("estimated_tokens")
    estimated_tokens = _estimate_evidence_tokens(text)
    if "estimated_tokens" not in value:
        conditions.append(f"{location}.estimated_tokens is required.")
    elif (
        isinstance(estimated_tokens_value, bool)
        or not isinstance(estimated_tokens_value, int)
        or estimated_tokens_value < 1
    ):
        conditions.append(f"{location}.estimated_tokens must be a positive integer when present.")
    elif isinstance(estimated_tokens_value, int) and estimated_tokens_value != estimated_tokens:
        conditions.append(f"{location}.estimated_tokens does not match the measured evidence text.")

    if char_coordinates is not None:
        identity: tuple[Any, ...] = (
            "span",
            path.casefold(),
            char_coordinates[0],
            char_coordinates[1],
        )
    elif isinstance(chunk_id, str) and chunk_id.strip():
        identity = ("chunk", path.casefold(), chunk_id)
    else:
        identity = ("text", path.casefold(), text)
    return ReturnedPassage(
        path=path,
        text=text,
        estimated_tokens=estimated_tokens,
        identity=identity,
        invalid_conditions=tuple(conditions),
    )


def _validate_coordinate_pair(
    value: dict[str, Any],
    *,
    start_name: str,
    end_name: str,
    minimum: int,
    allow_equal: bool,
    location: str,
    conditions: list[str],
    required: bool,
) -> tuple[int, int] | None:
    """Validate one coordinate pair and its ordering rule."""

    start_present = start_name in value
    end_present = end_name in value
    if not start_present and not end_present:
        if required:
            conditions.append(f"{location}.{start_name} and {end_name} are required.")
        return None
    if start_present != end_present:
        conditions.append(f"{location}.{start_name} and {end_name} must occur together.")
        return None
    start = value[start_name]
    end = value[end_name]
    if (
        isinstance(start, bool)
        or not isinstance(start, int)
        or isinstance(end, bool)
        or not isinstance(end, int)
    ):
        conditions.append(f"{location}.{start_name} and {end_name} must be integers.")
        return None
    invalid_order = end < start if allow_equal else end <= start
    if start < minimum or invalid_order:
        conditions.append(
            f"{location}.{start_name} and {end_name} must form a valid increasing range."
        )
        return None
    return start, end


def _estimate_evidence_tokens(text: str) -> int:
    """Estimate evidence tokens with the retrieval-layer counter."""

    return estimate_tokens(text)


def _passage_matches(expectation: PassageExpectation, passage: ReturnedPassage) -> bool:
    """Match one exact substring label to returned evidence."""

    return expectation.path.casefold() == passage.path.casefold() and expectation.text in passage.text


def _evidence_matches(expectation: PassageExpectation, evidence: ReturnedEvidence) -> bool:
    """Match one forbidden substring label to any returned evidence text."""

    return expectation.path.casefold() == evidence.path.casefold() and expectation.text in evidence.text


def _duplicate_evidence_count(passages: tuple[ReturnedPassage, ...]) -> int:
    """Count evidence entries that repeat an earlier source identity."""

    identities = [passage.identity for passage in passages]
    return len(identities) - len(set(identities))


def _mean(cases: list[dict[str, Any]], field: str) -> float:
    """Calculate a rounded arithmetic mean across case reports.

    Args:
        cases: Per-case reports.
        field: Numeric field to average.

    Returns:
        Mean rounded to six decimal places.
    """

    return round(sum(float(case[field]) for case in cases) / len(cases), 6)


def _mean_optional(cases: list[dict[str, Any]], field: str) -> float | None:
    """Calculate a mean for cases that contain a numeric measurement.

    Passage recall and precision are undefined when a case has no expected
    passage labels. The report uses ``null`` when no case supplies labels.
    """

    values = [float(case[field]) for case in cases if case[field] is not None]
    if not values:
        return None
    return round(sum(values) / len(values), 6)


def _report_target(root: Path, output_path: str | Path | None) -> Path | None:
    """Resolve an optional report path below ``.generated/reports``.

    Args:
        root: Resolved vault root.
        output_path: Optional absolute or report-directory-relative path.

    Returns:
        Resolved report path, or ``None`` when no report was requested.

    Raises:
        RetrievalEvaluationError: If the target escapes the reports directory
            or is not a JSON file path.
    """

    if output_path is None:
        return None
    try:
        candidate = Path(output_path).expanduser()
    except (TypeError, ValueError) as exc:
        raise RetrievalEvaluationError("output_path must be a valid filesystem path.") from exc
    if not str(candidate).strip():
        raise RetrievalEvaluationError("output_path must not be empty.")
    reports_root = (root / ".generated" / "reports").resolve()
    if candidate.is_absolute():
        target = candidate.resolve()
    elif candidate.parts[:2] == (".generated", "reports"):
        target = (root / candidate).resolve()
    else:
        target = (reports_root / candidate).resolve()
    try:
        target.relative_to(reports_root)
    except ValueError as exc:
        raise RetrievalEvaluationError("Evaluation report output must be under .generated/reports.") from exc
    if target == reports_root or target.suffix.lower() != ".json":
        raise RetrievalEvaluationError("Evaluation report output must be a JSON file under .generated/reports.")
    if target.exists() and not target.is_file():
        raise RetrievalEvaluationError(f"Evaluation report output is not a file: {target}")
    return target


def _write_json_atomically(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write a UTF-8 JSON report with LF line endings.

    Args:
        path: Validated report destination.
        payload: JSON-serializable report object.

    Raises:
        OSError: If the report cannot be written or replaced.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            json.dump(payload, handle, indent=2, sort_keys=True, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
