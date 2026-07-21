"""Content-level source-code graph behavior."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

import memory_store.graph as graph_module
from memory_store.code_graph import register_code_source
from memory_store.graph import check_graph, enable_graph, rebuild_graph, related_nodes, search_graph_nodes
from memory_store.scaffold import scaffold_vault


KUZU_AVAILABLE = importlib.util.find_spec("kuzu") is not None
requires_kuzu = pytest.mark.skipif(not KUZU_AVAILABLE, reason="kuzu is not installed")


def write_code_fixture(root: Path) -> None:
    """Write equivalent definitions and relationships in four languages."""

    source = root / "src"
    source.mkdir(parents=True)
    (source / "service.py").write_text(
        "class Base:\n"
        "    pass\n\n"
        "class Service(Base):\n"
        "    def run(self):\n"
        "        return python_only()\n\n"
        "def python_only():\n"
        "    return 1\n",
        encoding="utf-8",
    )
    (source / "Service.java").write_text(
        "interface Runner { void run(); }\n"
        "class Service implements Runner {\n"
        "  public void run() { helper(); }\n"
        "  private void helper() {}\n"
        "}\n",
        encoding="utf-8",
    )
    (source / "service.js").write_text(
        "class Base {}\n"
        "class Service extends Base { run() { return helper(); } }\n"
        "const helper = () => 1;\n",
        encoding="utf-8",
    )
    (source / "service.cpp").write_text(
        "class Base {};\n"
        "class Service : public Base { public: void run() { helper(); } void helper() {} };\n",
        encoding="utf-8",
    )
    ignored = root / "node_modules"
    ignored.mkdir()
    (ignored / "ignored.js").write_text("function ignored() {}\n", encoding="utf-8")


def write_feature_page(vault: Path) -> None:
    """Write a durable page with exact code references in its content."""

    page = vault / "wiki" / "concepts" / "service-feature.md"
    page.write_text(
        "---\n"
        "id: concept_service_feature\n"
        "type: concept\n"
        "scope: general\n"
        "status: draft\n"
        "title: Service Feature\n"
        "created: 2026-07-14\n"
        "updated: 2026-07-14\n"
        "last_verified: 2026-07-14\n"
        "confidence: high\n"
        "sensitivity: private\n"
        "sources: []\n"
        "relationships: []\n"
        "review_after: null\n"
        "---\n\n"
        "# Service Feature\n\n"
        "The implementation is in `src/service.py`, including `python_only`.\n",
        encoding="utf-8",
    )


def configured_vault(tmp_path: Path, *, kuzu: bool = False) -> tuple[Path, Path]:
    """Create a vault attached to the multi-language code fixture."""

    vault = scaffold_vault(tmp_path / "vault", "general", "Memory", init_git=False)
    repository = tmp_path / "fixture-repository"
    write_code_fixture(repository)
    write_feature_page(vault)
    if kuzu:
        enable_graph(vault, backend="kuzu")
    register_code_source(
        vault,
        repository,
        repository="fixture",
        include=["src"],
        languages=["python", "java", "javascript", "cpp"],
    )
    return vault, repository


def test_code_graph_extracts_symbols_and_semantic_edges(tmp_path: Path) -> None:
    """Build content-level nodes and conservative source relationships."""

    vault, _repository = configured_vault(tmp_path)
    result = rebuild_graph(vault)
    graph = json.loads(Path(result["path"]).read_text(encoding="utf-8"))
    triples = {(edge["source"], edge["predicate"], edge["target"]) for edge in graph["edges"]}

    assert graph["schema_version"] == 5
    assert graph["layers"] == ["memory", "code"]
    assert result["code"] == {
        "repositories": 1,
        "files": 4,
        "symbols": 17,
        "calls": 4,
        "unresolved_calls": 0,
        "type_relationships": 4,
        "unresolved_type_relationships": 0,
        "content_references": 2,
    }
    predicates = {edge["predicate"] for edge in graph["edges"]}
    assert {"HAS_FILE", "DEFINES", "CALLS", "EXTENDS", "IMPLEMENTS", "REFERENCES_CODE"}.issubset(predicates)
    assert (
        "code:repository:fixture",
        "HAS_FILE",
        "code:file:fixture:src/service.py",
    ) in triples

    file_neighbors = related_nodes(vault, "code:file:fixture:src/service.py", limit=20, layer="code")
    assert any(item["via"]["predicate"] == "DEFINES" for item in file_neighbors["related"])
    found = search_graph_nodes(vault, "python_only", node_type="function", repository="fixture", layer="code")
    assert len(found["results"]) == 1
    assert found["results"][0]["qualified_name"] == "python_only"
    assert check_graph(vault)["status"] == "pass"


def test_code_graph_freshness_tracks_source_content(tmp_path: Path) -> None:
    """Mark the graph stale when an attached source file changes."""

    vault, repository = configured_vault(tmp_path)
    rebuild_graph(vault)
    path = repository / "src" / "service.py"
    path.write_text(path.read_text(encoding="utf-8") + "\ndef later():\n    return 2\n", encoding="utf-8")

    report = check_graph(vault)

    assert report["status"] == "fail"
    assert report["errors"]
    rebuilt = rebuild_graph(vault)
    assert rebuilt["code"]["symbols"] == 18
    assert check_graph(vault)["status"] == "pass"


@requires_kuzu
def test_kuzu_exposes_code_predicates_and_symbol_properties(tmp_path: Path) -> None:
    """Query code entities through named Kuzu relationship tables."""

    import kuzu

    vault, _repository = configured_vault(tmp_path, kuzu=True)
    rebuild_graph(vault)
    database = kuzu.Database(str(graph_module.kuzu_database_path(vault)), read_only=True)
    conn = kuzu.Connection(database)
    try:
        definitions = graph_module.kuzu_query_rows(
            conn,
            "MATCH (:Node)-[edge:DEFINES]->(symbol:Node) "
            "WHERE symbol.kind = 'function' RETURN count(edge) AS count",
        )
        symbols = graph_module.kuzu_query_rows(
            conn,
            "MATCH (symbol:Node) WHERE symbol.qualified_name = 'python_only' "
            "RETURN symbol.repository AS repository, symbol.path AS path",
        )
    finally:
        conn.close()
        database.close()

    assert definitions[0]["count"] >= 2
    assert symbols == [{"repository": "fixture", "path": "src/service.py"}]
