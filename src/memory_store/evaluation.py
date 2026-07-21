"""Evaluate memory retrieval quality against a validated JSON suite."""

from __future__ import annotations

import inspect
import json
import os
import tempfile
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from . import retrieval


SUITE_KEYS = {"cases"}
CASE_KEYS = {"query", "expected_paths", "forbidden_paths", "mode", "limit", "filters", "as_of"}
FILTER_KEYS = {"type", "status", "sensitivity"}


class RetrievalEvaluationError(ValueError):
    """Raised when an evaluation suite or report target is invalid."""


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
    """

    query: str
    expected_paths: tuple[str, ...]
    forbidden_paths: tuple[str, ...]
    mode: str
    limit: int | None
    filters: dict[str, list[str]]
    as_of: str | None


def evaluate_retrieval(
    vault_path: str | Path,
    suite_path: str | Path,
    output_path: str | Path | None = None,
) -> dict[str, Any]:
    """Evaluate vault retrieval against a JSON test suite.

    Every case is considered passing when all expected paths appear within the
    returned results and no forbidden path leaks into those results. The whole
    suite is validated before any search runs. When ``output_path`` is supplied,
    a JSON report is written atomically below ``.generated/reports`` in the
    evaluated vault. Relative output paths are resolved from that directory.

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
    passed = passed_cases == total_cases

    report: dict[str, Any] = {
        "schema_version": 1,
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
            "forbidden_leakage_cases": leakage_cases,
            "forbidden_leakage_count": leakage_count,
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
    return EvaluationCase(
        query=query.strip(),
        expected_paths=expected_paths,
        forbidden_paths=forbidden_paths,
        mode=mode,
        limit=limit,
        filters=filters,
        as_of=as_of,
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
    returned_paths, context_chars = _validate_search_results(payload, index)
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
    passed = recall_at_k == 1.0 and not forbidden_leakage
    return {
        "case": index,
        "query": case.query,
        "mode": case.mode,
        "limit": case.limit,
        "filters": case.filters,
        "as_of": case.as_of,
        "expected_paths": list(case.expected_paths),
        "forbidden_paths": list(case.forbidden_paths),
        "returned_paths": returned_paths,
        "matched_expected_paths": matched_paths,
        "missing_expected_paths": missing_paths,
        "leaked_forbidden_paths": leaked_paths,
        "recall_at_k": round(recall_at_k, 6),
        "reciprocal_rank": round(reciprocal_rank, 6),
        "forbidden_leakage": forbidden_leakage,
        "forbidden_leakage_count": len(leaked_paths),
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


def _validate_search_results(payload: dict[str, Any], case_index: int) -> tuple[list[str], int]:
    """Validate search results and count their context-bearing text.

    Args:
        payload: Search response object.
        case_index: One-based suite case number.

    Returns:
        Returned paths and total snippet character count.

    Raises:
        RetrievalEvaluationError: If result data violates the search contract.
    """

    results = payload.get("results")
    if not isinstance(results, list):
        raise RetrievalEvaluationError(f"Search for suite.cases[{case_index - 1}] returned a non-array results field.")
    paths: list[str] = []
    context_chars = 0
    for result_index, result in enumerate(results):
        location = f"search results[{result_index}] for suite.cases[{case_index - 1}]"
        if not isinstance(result, dict):
            raise RetrievalEvaluationError(f"{location} must be an object.")
        path = _validate_relative_path(result.get("path"), f"{location}.path")
        paths.append(path)
        snippet = result.get("snippet", "")
        if not isinstance(snippet, str):
            raise RetrievalEvaluationError(f"{location}.snippet must be a string when present.")
        context_chars += len(snippet)
        source_snippets = result.get("source_snippets", [])
        if not isinstance(source_snippets, list):
            raise RetrievalEvaluationError(f"{location}.source_snippets must be an array when present.")
        for source_index, source in enumerate(source_snippets):
            source_location = f"{location}.source_snippets[{source_index}]"
            if not isinstance(source, dict) or not isinstance(source.get("snippet", ""), str):
                raise RetrievalEvaluationError(f"{source_location} must be an object with a string snippet.")
            context_chars += len(source.get("snippet", ""))
        matched_facts = result.get("matched_facts", [])
        if not isinstance(matched_facts, list):
            raise RetrievalEvaluationError(f"{location}.matched_facts must be an array when present.")
        for fact_index, fact in enumerate(matched_facts):
            fact_location = f"{location}.matched_facts[{fact_index}]"
            if not isinstance(fact, dict) or not isinstance(fact.get("statement", ""), str):
                raise RetrievalEvaluationError(f"{fact_location} must be an object with a string statement.")
            context_chars += len(fact.get("statement", ""))
    if len({path.casefold() for path in paths}) != len(paths):
        raise RetrievalEvaluationError(f"Search for suite.cases[{case_index - 1}] returned duplicate paths.")
    return paths, context_chars


def _mean(cases: list[dict[str, Any]], field: str) -> float:
    """Calculate a rounded arithmetic mean across case reports.

    Args:
        cases: Per-case reports.
        field: Numeric field to average.

    Returns:
        Mean rounded to six decimal places.
    """

    return round(sum(float(case[field]) for case in cases) / len(cases), 6)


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
