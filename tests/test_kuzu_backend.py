"""Focused coverage for the optional Kuzu graph backend."""

from __future__ import annotations

import builtins
import importlib.util
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

import memory_store.graph as graph_module
from memory_store.config import load_config
from memory_store.graph import check_graph, enable_graph, export_graph, graph_insights, rebuild_graph, related_nodes, shortest_path
from memory_store.scaffold import scaffold_vault


KUZU_AVAILABLE = importlib.util.find_spec("kuzu") is not None
requires_kuzu = pytest.mark.skipif(not KUZU_AVAILABLE, reason="kuzu is not installed")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """Create a small vault with one graph relationship."""

    root = scaffold_vault(tmp_path / "vault", "personal", "Personal Memory", init_git=False)
    concepts = root / "wiki" / "concepts"
    concepts.mkdir(parents=True, exist_ok=True)
    (concepts / "alpha.md").write_text("# Alpha\n\n[[wiki/concepts/beta.md]]\n", encoding="utf-8")
    (concepts / "beta.md").write_text("# Beta\n\nA related concept.\n", encoding="utf-8")
    return root


def error_codes(report: dict[str, Any]) -> set[str]:
    """Return error codes from a graph check.

    Args:
        report: Graph check result.

    Returns:
        Error code strings from the report.
    """

    return {str(error["code"]) for error in report.get("errors", [])}


def test_json_backend_remains_the_default(vault: Path) -> None:
    """Build and query only JSON artifacts for the default configuration."""

    result = rebuild_graph(vault)

    assert load_config(vault)["retrieval"]["graph"]["backend"] == "json"
    assert result["backend"] == "json"
    assert (vault / ".generated" / "indexes" / "graph.json").exists()
    assert not graph_module.kuzu_database_path(vault).exists()
    assert related_nodes(vault, "wiki/concepts/alpha.md")["related"][0]["node"]["id"] == "wiki/concepts/beta.md"


def test_kuzu_dependency_errors_are_actionable(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Explain how to install Kuzu when its configured backend is unavailable."""

    enable_graph(vault, backend="kuzu")
    real_import = builtins.__import__

    def import_without_kuzu(name: str, *args: Any, **kwargs: Any) -> Any:
        """Raise only for the optional Kuzu import."""

        if name == "kuzu":
            raise ImportError("kuzu intentionally unavailable")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_kuzu)

    with pytest.raises(graph_module.KuzuUnavailableError, match="graph-db"):
        rebuild_graph(vault)

    report = check_graph(vault)
    assert "kuzu_unavailable" in error_codes(report)
    assert "graph-db" in next(error["message"] for error in report["errors"] if error["code"] == "kuzu_unavailable")


@requires_kuzu
def test_kuzu_rebuild_and_queries_use_the_database(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Build both artifacts and route related, path, and insight queries through Kuzu."""

    import kuzu

    enable_graph(vault, backend="kuzu")
    result = rebuild_graph(vault)
    json_path = vault / ".generated" / "indexes" / "graph.json"
    kuzu_path = graph_module.kuzu_database_path(vault)

    assert result["backend"] == "kuzu"
    assert result["kuzu_path"] == kuzu_path.as_posix()
    assert json_path.exists()
    assert kuzu_path.exists()
    assert check_graph(vault)["status"] == "pass"

    json_graph = json.loads(json_path.read_text(encoding="utf-8"))
    assert graph_module.load_kuzu_graph(vault) == graph_module.kuzu_graph_projection(json_graph)

    database = kuzu.Database(str(kuzu_path), read_only=True)
    conn = kuzu.Connection(database)
    try:
        rows = graph_module.kuzu_query_rows(
            conn,
            "MATCH ()-[edge:LINKS_TO]->() RETURN count(edge) AS relationship_count",
        )
    finally:
        conn.close()
        database.close()
    assert rows == [{"relationship_count": 1}]

    calls: list[Path] = []
    original_load = graph_module.load_kuzu_graph

    def tracked_load(vault_path: str | Path) -> dict[str, Any]:
        """Record Kuzu loads while retaining the real query behavior."""

        calls.append(Path(vault_path))
        return original_load(vault_path)

    monkeypatch.setattr(graph_module, "load_kuzu_graph", tracked_load)

    related = related_nodes(vault, "wiki/concepts/alpha.md")
    path = shortest_path(vault, "wiki/concepts/alpha.md", "wiki/concepts/beta.md")
    insights = graph_insights(vault, limit=5)

    assert {item["node"]["id"] for item in related["related"]} == {"wiki/concepts/beta.md"}
    assert [item["id"] for item in path["path"]] == ["wiki/concepts/alpha.md", "wiki/concepts/beta.md"]
    assert any(item["id"] == "wiki/concepts/alpha.md" for item in insights["central_nodes"])
    assert len(calls) == 3


@requires_kuzu
def test_kuzu_check_covers_source_and_database_freshness(vault: Path) -> None:
    """Detect stale Markdown snapshots, missing databases, and changed Kuzu rows."""

    import kuzu

    enable_graph(vault, backend="kuzu")
    rebuild_graph(vault)
    alpha = vault / "wiki" / "concepts" / "alpha.md"
    alpha.write_text("# Alpha\n\n[[wiki/concepts/beta.md]]\n\nChanged canonical text.\n", encoding="utf-8")

    assert "stale_document" in error_codes(check_graph(vault))
    related_nodes(vault, "wiki/concepts/alpha.md")
    assert check_graph(vault)["status"] == "pass"

    kuzu_path = graph_module.kuzu_database_path(vault)
    if kuzu_path.is_dir():
        shutil.rmtree(kuzu_path)
    else:
        kuzu_path.unlink()
    assert "missing_kuzu" in error_codes(check_graph(vault))
    related_nodes(vault, "wiki/concepts/alpha.md")
    assert check_graph(vault)["status"] == "pass"

    database = kuzu.Database(str(kuzu_path))
    conn = kuzu.Connection(database)
    try:
        graph_module.execute_kuzu(
            conn,
            "MATCH (n:Node {id: $id}) SET n.title = $title",
            {"id": "wiki/concepts/alpha.md", "title": "Stale Alpha"},
        )
    finally:
        conn.close()
        database.close()

    assert "stale_kuzu" in error_codes(check_graph(vault))
    insights = graph_insights(vault, limit=5)
    assert any(item["title"] == "Alpha" for item in insights["central_nodes"])
    assert check_graph(vault)["status"] == "pass"


@requires_kuzu
def test_kuzu_export_stays_under_generated_graph(vault: Path, tmp_path: Path) -> None:
    """Reject Kuzu export targets outside the generated graph directory."""

    rebuild_graph(vault)
    outside = tmp_path / "outside-kuzu"

    with pytest.raises(ValueError, match="under the vault .generated/graph"):
        export_graph(vault, output_format="kuzu", output_path=outside)

    assert not outside.exists()


@requires_kuzu
def test_kuzu_round_trips_relationship_fact_properties(tmp_path: Path) -> None:
    """Persist content-fact provenance and validity fields in Kuzu."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    source = vault / "raw" / "imports" / "evidence.md"
    target = vault / "wiki" / "projects" / "target.md"
    subject = vault / "wiki" / "concepts" / "subject.md"
    source.write_text("# Evidence\n\nRelease dependency verified.\n", encoding="utf-8")
    target.write_text("# Target\n", encoding="utf-8")
    subject.write_text(
        "---\n"
        "relationships:\n"
        "  - predicate: DEPENDS_ON\n"
        "    target: wiki/projects/target.md\n"
        "    statement: Subject requires Target before release.\n"
        "    evidence: raw/imports/evidence.md\n"
        "    confidence: high\n"
        "    valid_from: 2026-07-21\n"
        "---\n\n# Subject\n",
        encoding="utf-8",
    )
    enable_graph(vault, backend="kuzu")
    rebuild_graph(vault)

    graph = graph_module.load_kuzu_graph(vault)
    edge = next(item for item in graph["edges"] if item["predicate"] == "DEPENDS_ON")

    assert edge["statement"] == "Subject requires Target before release."
    assert edge["evidence"] == "raw/imports/evidence.md"
    assert edge["confidence"] == "high"
    assert edge["valid_from"] == "2026-07-21"
    assert edge["layer"] == "memory"
