"""Role projections and compact graph views."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import memory_store.graph as graph_module
from memory_store.graph import export_graph, graph_subgraph, project_graph


def sample_graph() -> dict[str, Any]:
    """Return a small graph with every supported projection role."""

    nodes = [
        {"id": "index.md", "path": "index.md", "title": "Index", "type": "", "layer": "memory"},
        {
            "id": "wiki/concepts/alpha.md",
            "path": "wiki/concepts/alpha.md",
            "title": "Alpha",
            "type": "concept",
            "layer": "memory",
        },
        {
            "id": "wiki/concepts/beta.md",
            "path": "wiki/concepts/beta.md",
            "title": "Beta",
            "type": "concept",
            "layer": "memory",
        },
        {"id": "owner:team", "title": "Team", "type": "owner", "layer": "memory"},
        {
            "id": "raw/imports/evidence.md",
            "path": "raw/imports/evidence.md",
            "title": "Evidence",
            "type": "source",
            "layer": "memory",
        },
        {"id": "log.md", "path": "log.md", "title": "Log", "type": "", "layer": "memory"},
        {
            "id": "inbox/proposed-patches/patch_one/patch.md",
            "path": "inbox/proposed-patches/patch_one/patch.md",
            "title": "Patch one",
            "type": "proposal",
            "layer": "memory",
        },
        {"id": "code:repo", "title": "Repo", "type": "code_repository", "layer": "code"},
        {"id": "code:file", "title": "File", "type": "code_file", "layer": "code"},
    ]
    edges = [
        {
            "edge_id": "active-fact",
            "source": "wiki/concepts/alpha.md",
            "target": "wiki/concepts/beta.md",
            "predicate": "DEPENDS_ON",
            "source_field": "relationships",
            "status": "active",
        },
        {
            "edge_id": "old-fact",
            "source": "wiki/concepts/alpha.md",
            "target": "wiki/concepts/beta.md",
            "predicate": "REPLACED",
            "source_field": "relationships",
            "status": "superseded",
        },
        {
            "edge_id": "citation",
            "source": "wiki/concepts/alpha.md",
            "target": "raw/imports/evidence.md",
            "predicate": "CITES",
            "source_field": "sources",
        },
        {
            "edge_id": "evidence",
            "source": "raw/imports/evidence.md",
            "target": "wiki/concepts/beta.md",
            "predicate": "EVIDENCE_FOR",
            "source_field": "related_pages",
        },
        {
            "edge_id": "owner",
            "source": "wiki/concepts/alpha.md",
            "target": "owner:team",
            "predicate": "OWNED_BY",
            "source_field": "owners",
        },
        {
            "edge_id": "proposal",
            "source": "inbox/proposed-patches/patch_one/patch.md",
            "target": "wiki/concepts/alpha.md",
            "predicate": "PROPOSES_CHANGE_TO",
            "source_field": "changes",
        },
        {
            "edge_id": "recorded",
            "source": "inbox/proposed-patches/patch_one/patch.md",
            "target": "log.md",
            "predicate": "RECORDED_IN",
            "source_field": "lifecycle",
        },
        {
            "edge_id": "code-file",
            "source": "code:repo",
            "target": "code:file",
            "predicate": "HAS_FILE",
            "source_field": "code",
        },
        {
            "edge_id": "code-reference",
            "source": "wiki/concepts/alpha.md",
            "target": "code:file",
            "predicate": "REFERENCES_CODE",
            "source_field": "body",
        },
    ]
    return {
        "schema_version": 5,
        "model": "typed-property-graph",
        "layers": ["memory", "code"],
        "nodes": nodes,
        "edges": edges,
    }


def ids(graph: dict[str, Any]) -> set[str]:
    """Return graph node identifiers."""

    return {str(node["id"]) for node in graph["nodes"]}


def edge_ids(graph: dict[str, Any]) -> set[str]:
    """Return graph edge identifiers."""

    return {str(edge["edge_id"]) for edge in graph["edges"]}


def test_project_graph_separates_roles_and_keeps_old_default() -> None:
    """Select role views without changing the complete graph default."""

    graph = sample_graph()

    assert project_graph(graph) is graph
    assert ids(project_graph(graph, projection="knowledge")) == {
        "wiki/concepts/alpha.md",
        "wiki/concepts/beta.md",
        "owner:team",
    }
    assert edge_ids(project_graph(graph, projection="knowledge")) == {"active-fact", "old-fact", "owner"}
    assert ids(project_graph(graph, projection="provenance")) == {
        "wiki/concepts/alpha.md",
        "wiki/concepts/beta.md",
        "owner:team",
        "raw/imports/evidence.md",
    }
    assert edge_ids(project_graph(graph, projection="provenance")) == {
        "active-fact",
        "old-fact",
        "citation",
        "evidence",
        "owner",
    }
    assert ids(project_graph(graph, projection="audit")) == {
        "wiki/concepts/alpha.md",
        "log.md",
        "inbox/proposed-patches/patch_one/patch.md",
    }
    assert edge_ids(project_graph(graph, projection="audit")) == {"proposal", "recorded"}
    assert ids(project_graph(graph, projection="code")) == {"code:repo", "code:file"}
    assert edge_ids(project_graph(graph, projection="code")) == {"code-file"}


def test_project_graph_active_filter_treats_legacy_edges_as_active() -> None:
    """Remove inactive facts while keeping structural edges without status."""

    graph = project_graph(sample_graph(), projection="provenance", active_only=True)

    assert "old-fact" not in edge_ids(graph)
    assert {"active-fact", "citation", "evidence", "owner"} <= edge_ids(graph)


@pytest.mark.parametrize("selector", ["everything", "sources", ""])
def test_project_graph_rejects_unknown_projection(selector: str) -> None:
    """Reject projection names outside the public contract."""

    with pytest.raises(ValueError, match="Unsupported graph projection"):
        project_graph(sample_graph(), projection=selector)


def test_graph_subgraph_returns_all_directed_edges_between_selected_nodes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Discover nodes without direction and retain complete directed edges."""

    monkeypatch.setattr(graph_module, "load_query_graph", lambda _vault: sample_graph())

    result = graph_subgraph(
        tmp_path,
        "wiki/concepts/alpha.md",
        depth=1,
        limit=4,
        layer="memory",
        projection="provenance",
        active_only=True,
    )

    assert [node["id"] for node in result["nodes"]] == [
        "wiki/concepts/alpha.md",
        "owner:team",
        "raw/imports/evidence.md",
        "wiki/concepts/beta.md",
    ]
    assert edge_ids(result) == {"active-fact", "citation", "evidence", "owner"}
    evidence = next(edge for edge in result["edges"] if edge["edge_id"] == "evidence")
    assert evidence["source"] == "raw/imports/evidence.md"
    assert evidence["target"] == "wiki/concepts/beta.md"
    assert result["projection"] == "provenance"
    assert result["active_only"] is True

    with_history = graph_subgraph(
        tmp_path,
        "wiki/concepts/alpha.md",
        depth=1,
        layer="memory",
        projection="knowledge",
    )
    assert {"active-fact", "old-fact"} <= edge_ids(with_history)


def test_graph_subgraph_enforces_projection_and_bounds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject an excluded center and invalid traversal bounds."""

    monkeypatch.setattr(graph_module, "load_query_graph", lambda _vault: sample_graph())

    with pytest.raises(ValueError, match="outside the memory/knowledge graph selection"):
        graph_subgraph(
            tmp_path,
            "raw/imports/evidence.md",
            layer="memory",
            projection="knowledge",
        )
    with pytest.raises(ValueError, match="non-negative"):
        graph_subgraph(tmp_path, "wiki/concepts/alpha.md", depth=-1, layer="memory")
    with pytest.raises(ValueError, match="between 1 and 10000"):
        graph_subgraph(tmp_path, "wiki/concepts/alpha.md", limit=0, layer="memory")


def test_filtered_export_uses_a_noncanonical_default_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep filtered exports separate from the canonical complete graph."""

    monkeypatch.setattr(graph_module, "load_graph", lambda _vault: sample_graph())

    filtered = export_graph(
        tmp_path,
        output_format="json",
        layer="memory",
        projection="knowledge",
        active_only=True,
    )
    filtered_path = Path(filtered["path"])
    exported = json.loads(filtered_path.read_text(encoding="utf-8"))

    assert filtered_path == tmp_path / ".generated" / "graph" / "graph-memory-knowledge-active.json"
    assert not (tmp_path / ".generated" / "indexes" / "graph.json").exists()
    assert ids(exported) == {"wiki/concepts/alpha.md", "wiki/concepts/beta.md", "owner:team"}
    assert edge_ids(exported) == {"active-fact", "owner"}
    assert filtered["nodes"] == 3
    assert filtered["edges"] == 2

    complete = export_graph(tmp_path, output_format="json")
    assert Path(complete["path"]) == tmp_path / ".generated" / "indexes" / "graph.json"
    assert complete["nodes"] == len(sample_graph()["nodes"])
    assert complete["edges"] == len(sample_graph()["edges"])
