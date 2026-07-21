"""End-to-end retrieval refresh tests for approved memory patches."""

from __future__ import annotations

from pathlib import Path

from memory_store.gitops import commit_all
from memory_store.graph import check_graph, enable_graph
from memory_store.patches import apply_patch, create_note_patch
from memory_store.scaffold import scaffold_vault
from memory_store.vectors import check_vectors, enable_vector


def test_apply_patch_refreshes_all_enabled_indexes(tmp_path: Path) -> None:
    """Approved writes should leave every enabled retrieval layer fresh."""

    vault = tmp_path / "vault"
    scaffold_vault(vault, "general", scope="general", init_git=True, initial_commit=True)
    enable_vector(vault, backend="sqlite", embedder="local-hash", model="local-hash-v1", dimensions=32)
    enable_graph(vault, backend="json")
    commit_all(vault, "chore: enable retrieval layers")
    proposal = create_note_patch(
        vault,
        title="Retrieval refresh contract",
        memory_type="concept",
        content="Approved durable writes refresh every enabled generated index.",
        evidence="This test records the retrieval refresh behavior.",
    )

    result = apply_patch(vault, proposal["patch_id"])

    assert result["status"] == "ok"
    assert result["indexes"]["catalog"]["status"] == "ok"
    assert result["indexes"]["vector"]["status"] == "ok"
    assert result["indexes"]["graph"]["status"] == "ok"
    assert check_vectors(vault)["status"] == "pass"
    assert check_graph(vault)["status"] == "pass"
