"""CLI coverage for relationship management and retrieval evaluation surfaces."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import memory_store.cli as cli
from memory_store.graph import enable_graph, rebuild_graph
from memory_store.scaffold import scaffold_vault


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """Create a graph-enabled vault containing one legacy relationship.

    Args:
        tmp_path: Pytest temporary directory.

    Returns:
        Path to the prepared vault.
    """

    root = scaffold_vault(tmp_path / "vault", "general", "Relationship CLI", init_git=False)
    write_page(
        root / "wiki" / "projects" / "target.md",
        page_id="project_target",
        page_type="project",
        title="Target",
    )
    write_page(
        root / "wiki" / "concepts" / "subject.md",
        page_id="concept_subject",
        page_type="concept",
        title="Subject",
        relationships=(
            "relationships:\n"
            "  - predicate: DEPENDS_ON\n"
            "    target: wiki/projects/target.md"
        ),
    )
    enable_graph(root)
    rebuild_graph(root)
    return root


def write_page(
    path: Path,
    *,
    page_id: str,
    page_type: str,
    title: str,
    relationships: str = "relationships: []",
) -> None:
    """Write one schema-valid durable page.

    Args:
        path: Destination Markdown file.
        page_id: Stable page identifier.
        page_type: Durable memory type.
        title: Human-readable page title.
        relationships: YAML relationship block.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"id: {page_id}\n"
        f"type: {page_type}\n"
        "scope: general\n"
        "status: draft\n"
        f"title: {title}\n"
        "created: 2026-07-21\n"
        "updated: 2026-07-21\n"
        "last_verified: 2026-07-21\n"
        "confidence: high\n"
        "sensitivity: private\n"
        "sources: []\n"
        f"{relationships}\n"
        "review_after: null\n"
        "---\n\n"
        f"# {title}\n",
        encoding="utf-8",
    )


def test_graph_relationship_commands_read_legacy_assertion_by_projected_id(vault: Path) -> None:
    """List and fetch a legacy two-field relationship without migrating it."""

    parser = cli.build_parser()
    listed_args = parser.parse_args(
        [
            "graph",
            "relationships",
            "--vault",
            str(vault),
            "--source",
            "wiki/concepts/subject.md",
            "--missing-details",
            "--limit",
            "10",
            "--json",
        ]
    )

    listed = listed_args.func(listed_args)
    relationship_id = listed["relationships"][0]["relationship_id"]
    fetched_args = parser.parse_args(
        [
            "graph",
            "relationship",
            relationship_id,
            "--vault",
            str(vault),
            "--source",
            "wiki/concepts/subject.md",
            "--json",
        ]
    )
    fetched = fetched_args.func(fetched_args)

    assert listed["summary"]["structural"] == 1
    assert listed["summary"]["facts"] == 0
    assert relationship_id.startswith("rel_")
    assert fetched["relationship"]["relationship_id"] == relationship_id
    assert fetched["relationship"]["predicate"] == "DEPENDS_ON"


def test_graph_propose_relationship_forwards_every_qualifier_and_file_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Map CLI qualifier, lifecycle, evidence, and rationale arguments exactly."""

    evidence_file = tmp_path / "evidence.txt"
    evidence_file.write_text("Reviewed deployment evidence.", encoding="utf-8")
    rationale_file = tmp_path / "rationale.md"
    rationale_file.write_text("# Rationale\n\nReplace the old dependency.", encoding="utf-8")
    captured: dict[str, Any] = {}

    def fake_create_relationship_patch(vault_path: str | Path, **kwargs: Any) -> dict[str, Any]:
        """Capture the proposal call without writing a proposal.

        Args:
            vault_path: Vault path supplied by the CLI.
            **kwargs: Relationship proposal keyword arguments.

        Returns:
            Minimal successful proposal result.
        """

        captured["vault_path"] = vault_path
        captured.update(kwargs)
        return {"status": "pass", "patch_id": "patch_relationship"}

    monkeypatch.setattr(cli, "create_relationship_patch", fake_create_relationship_patch)
    args = cli.build_parser().parse_args(
        [
            "graph",
            "propose-relationship",
            "--vault",
            str(tmp_path / "vault"),
            "--source",
            "wiki/concepts/subject.md",
            "--operation",
            "supersede",
            "--match-id",
            "rel_old",
            "--relationship-id",
            "rel_new",
            "--predicate",
            "DEPENDS_ON",
            "--target",
            "wiki/projects/new-target.md",
            "--statement",
            "Subject now depends on the new target.",
            "--evidence-path",
            "raw/imports/dependency.md",
            "--confidence",
            "high",
            "--valid-from",
            "2026-07-21",
            "--valid-to",
            "2027-01-01",
            "--recorded-at",
            "2026-07-21",
            "--status",
            "active",
            "--supersedes",
            "rel_older",
            "--evidence-file",
            str(evidence_file),
            "--clear-field",
            "valid_to",
            "--effective-date",
            "2026-07-21",
            "--rationale-file",
            str(rationale_file),
            "--json",
        ]
    )

    result = args.func(args)

    assert result["patch_id"] == "patch_relationship"
    assert captured["operation"] == "supersede"
    assert captured["match_id"] == "rel_old"
    assert captured["effective_date"] == "2026-07-21"
    assert captured["evidence"] == "Reviewed deployment evidence."
    assert captured["clear_fields"] == ["valid_to"]
    assert captured["rationale"].startswith("# Rationale")
    assert captured["relationship"] == {
        "relationship_id": "rel_new",
        "predicate": "DEPENDS_ON",
        "target": "wiki/projects/new-target.md",
        "statement": "Subject now depends on the new target.",
        "evidence": "raw/imports/dependency.md",
        "confidence": "high",
        "valid_from": "2026-07-21",
        "valid_to": "2027-01-01",
        "recorded_at": "2026-07-21",
        "status": "active",
        "supersedes": "rel_older",
    }


def test_search_and_evaluation_commands_forward_temporal_and_suite_arguments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Forward explicit temporal intent and retrieval evaluation paths."""

    calls: dict[str, Any] = {}

    def fake_search(vault_path: str | Path, query: str, **kwargs: Any) -> dict[str, Any]:
        """Capture one CLI search call.

        Args:
            vault_path: Searched vault path.
            query: Search query.
            **kwargs: Retrieval options.

        Returns:
            Minimal successful search result.
        """

        calls["search"] = {"vault_path": vault_path, "query": query, **kwargs}
        return {"status": "ok", "results": []}

    def fake_evaluate(
        vault_path: str | Path,
        suite_path: str | Path,
        output_path: str | Path | None,
    ) -> dict[str, Any]:
        """Capture one CLI evaluation call.

        Args:
            vault_path: Evaluated vault path.
            suite_path: Evaluation suite path.
            output_path: Optional report path.

        Returns:
            Minimal successful evaluation result.
        """

        calls["evaluate"] = (vault_path, suite_path, output_path)
        return {"status": "pass", "passed": True}

    monkeypatch.setattr(cli, "search", fake_search)
    monkeypatch.setattr(cli, "evaluate_retrieval", fake_evaluate)
    parser = cli.build_parser()
    search_args = parser.parse_args(
        [
            "search",
            "current dependency",
            "--vault",
            str(tmp_path),
            "--as-of",
            "2026-07-01",
            "--max-evidence-tokens",
            "321",
            "--json",
        ]
    )
    evaluation_args = parser.parse_args(
        [
            "evaluate",
            "retrieval",
            "--vault",
            str(tmp_path),
            "--suite",
            str(tmp_path / "suite.json"),
            "--output",
            "nightly/report.json",
            "--json",
        ]
    )

    search_args.func(search_args)
    evaluation_args.func(evaluation_args)

    assert calls["search"]["as_of"] == "2026-07-01"
    assert calls["search"]["mode"] == "auto"
    assert calls["search"]["max_evidence_tokens"] == 321
    assert calls["evaluate"] == (str(tmp_path), str(tmp_path / "suite.json"), "nightly/report.json")


def test_cli_parses_and_dispatches_derived_vector_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Parse and dispatch all derived proposition commands."""

    calls: dict[str, Any] = {}

    def fake_configure(vault_path: str | Path, **kwargs: Any) -> dict[str, Any]:
        calls["configure"] = {"vault_path": vault_path, **kwargs}
        return {"status": "ok"}

    def fake_mode(vault_path: str | Path, mode: str) -> dict[str, Any]:
        calls["mode"] = (vault_path, mode)
        return {"status": "ok"}

    def operation(name: str) -> Callable[[str | Path], dict[str, Any]]:
        def fake_operation(vault_path: str | Path) -> dict[str, Any]:
            calls[name] = vault_path
            return {"status": "ok"}

        return fake_operation

    monkeypatch.setattr(cli, "configure_derived_memory", fake_configure)
    monkeypatch.setattr(cli, "set_derived_memory_mode", fake_mode)
    monkeypatch.setattr(cli, "disable_derived_memory", operation("disable"))
    monkeypatch.setattr(cli, "rebuild_derived_memories", operation("rebuild"))
    monkeypatch.setattr(cli, "check_derived_memories", operation("check"))
    monkeypatch.setattr(cli, "derived_memory_stats", operation("stats"))
    monkeypatch.setattr(cli, "wipe_derived_memories", operation("wipe"))
    parser = cli.build_parser()
    configure_args = parser.parse_args(
        [
            "vector",
            "derived",
            "configure",
            "--vault",
            str(tmp_path),
            "--mode",
            "shadow",
            "--provider",
            "ollama",
            "--model",
            "local-model",
            "--timeout",
            "45",
            "--no-json-mode",
        ]
    )

    configure_args.func(configure_args)
    mode_args = parser.parse_args(
        ["vector", "derived", "mode", "active", "--vault", str(tmp_path)]
    )
    mode_args.func(mode_args)
    for command in ("disable", "rebuild", "check", "stats", "wipe"):
        args = parser.parse_args(
            ["vector", "derived", command, "--vault", str(tmp_path)]
        )
        args.func(args)

    assert calls["configure"]["vault_path"] == str(tmp_path)
    assert calls["configure"]["mode"] == "shadow"
    assert calls["configure"]["provider"] == "ollama"
    assert calls["configure"]["model"] == "local-model"
    assert calls["configure"]["timeout"] == 45
    assert isinstance(calls["configure"]["timeout"], int)
    assert calls["configure"]["json_mode"] is False
    assert calls["mode"] == (str(tmp_path), "active")
    operation_names = ("disable", "rebuild", "check", "stats", "wipe")
    assert {name: calls[name] for name in operation_names} == {
        name: str(tmp_path) for name in operation_names
    }


def test_cli_rejects_excessive_search_evidence_budget() -> None:
    """Reject a search evidence budget above the shared limit."""

    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(
            ["search", "query", "--max-evidence-tokens", "100001"]
        )


def test_extract_relationships_can_create_one_bulk_proposal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Forward resolved extraction output to one proposal without applying it."""

    calls: dict[str, Any] = {}
    candidate = {
        "predicate": "DEPENDS_ON",
        "target": "wiki/projects/target.md",
        "statement": "Subject depends on Target.",
        "evidence": "raw/imports/evidence.md",
        "confidence": "high",
    }

    def fake_extract(*args: Any, **kwargs: Any) -> dict[str, Any]:
        """Return one deterministic resolved candidate.

        Args:
            *args: Positional extraction arguments.
            **kwargs: Named extraction arguments.

        Returns:
            Candidate extraction result.
        """

        calls["extract"] = (args, kwargs)
        return {
            "status": "ok",
            "resolved": [candidate],
            "unresolved": [],
            "conflicts": [],
            "duplicates": [],
        }

    def fake_bulk(vault_path: str | Path, **kwargs: Any) -> dict[str, Any]:
        """Capture one bulk proposal call.

        Args:
            vault_path: Proposed vault path.
            **kwargs: Bulk proposal arguments.

        Returns:
            Minimal proposal result.
        """

        calls["proposal"] = (vault_path, kwargs)
        return {"status": "pass", "patch_id": "patch_bulk"}

    monkeypatch.setattr(cli, "extract_relationship_candidates", fake_extract)
    monkeypatch.setattr(cli, "create_relationships_patch", fake_bulk)
    args = cli.build_parser().parse_args(
        [
            "graph",
            "extract-relationships",
            "--vault",
            str(tmp_path / "vault"),
            "--source",
            "raw/imports/evidence.md",
            "--subject",
            "wiki/concepts/subject.md",
            "--max-facts",
            "4",
            "--propose",
            "--json",
        ]
    )

    result = args.func(args)

    assert result["proposal"]["patch_id"] == "patch_bulk"
    assert calls["extract"][1]["max_facts"] == 4
    assert calls["proposal"][1]["relationships"] == [candidate]
