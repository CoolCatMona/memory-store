from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from memory_store.config import load_config  # noqa: E402
from memory_store.gitops import run_git, working_tree_clean  # noqa: E402
from memory_store.indexer import check_index, rebuild_index  # noqa: E402
from memory_store.ingestion import ingest_source  # noqa: E402
from memory_store.patches import apply_patch, create_patch, validate_patch  # noqa: E402
from memory_store.retrieval import read_page, search  # noqa: E402
from memory_store.scaffold import scaffold_vault  # noqa: E402
from memory_store.validate import validate_vault  # noqa: E402


class MemoryStoreTests(unittest.TestCase):
    def test_scaffold_personal_and_work_vaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            personal = scaffold_vault(base / "personal-memory", "personal", "Personal Memory", init_git=True)
            work = scaffold_vault(base / "work-memory", "work", "Work Memory", init_git=True)

            self.assertEqual(load_config(personal)["vault"]["scope"], "personal")
            self.assertEqual(load_config(work)["vault"]["scope"], "work")
            self.assertTrue((personal / ".git").exists())
            self.assertTrue((work / ".git").exists())
            self.assertEqual(validate_vault(personal)["status"], "pass")
            self.assertEqual(validate_vault(work)["status"], "pass")
            self.assertIn("sensitivity: internal", (work / "templates" / "decision.md").read_text(encoding="utf-8"))

    def test_validation_catches_missing_sources_and_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = scaffold_vault(Path(tmp) / "vault", "work", "Work Memory", init_git=False)
            page = vault / "wiki" / "decisions" / "missing-source.md"
            page.write_text(
                """---
id: decision_2026_06_25_missing_source
type: decision
scope: work
status: active
title: Missing source
created: 2026-06-25
updated: 2026-06-25
last_verified: 2026-06-25
confidence: high
sensitivity: internal
owners: []
sources: []
supersedes: []
superseded_by: []
---

# Missing source

## Decision

Use the thing.

## Rationale

Because.

## Consequences

Unknown.

## Sources

## Open questions
""",
                encoding="utf-8",
            )
            secret = vault / "wiki" / "concepts" / "secret.md"
            secret.write_text("password = supersecretvalue\n", encoding="utf-8")

            report = validate_vault(vault)
            codes = {item["code"] for item in report["errors"]}
            self.assertIn("missing_source", codes)
            self.assertIn("secret_pattern", codes)

    def test_ingest_candidate_index_and_search(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vault = scaffold_vault(base / "vault", "personal", "Personal Memory", init_git=False)
            source = base / "meeting.md"
            source.write_text("# Planning Notes\n\nThe memory store should keep personal and work vaults separate.\n", encoding="utf-8")

            ingest = ingest_source(vault, source, "meeting", title="Planning Notes", create_candidate=True)
            self.assertTrue((vault / ingest["source"]).exists())
            self.assertTrue((vault / ingest["candidate"]).exists())
            self.assertEqual(validate_vault(vault)["status"], "pass")

            index = rebuild_index(vault)
            self.assertGreaterEqual(index["documents"], 1)
            self.assertEqual(check_index(vault)["status"], "pass")
            bundle = search(vault, "separate vaults", limit=5)
            self.assertTrue(any(result["path"] == ingest["source"] for result in bundle["results"]))

    def test_denied_read_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = scaffold_vault(Path(tmp) / "vault", "personal", "Personal Memory", init_git=False)
            blocked = vault / "credentials"
            blocked.mkdir()
            (blocked / "note.md").write_text("secret note\n", encoding="utf-8")
            with self.assertRaises(PermissionError):
                read_page(vault, "credentials/note.md")

    def test_changed_only_scans_staged_non_markdown_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = scaffold_vault(
                Path(tmp) / "vault",
                "personal",
                "Personal Memory",
                init_git=True,
                install_git_hooks=False,
                initial_commit=True,
            )
            secret = vault / "notes.txt"
            secret.write_text("token = supersecretvalue\n", encoding="utf-8")
            run_git(vault, ["add", "notes.txt"])

            report = validate_vault(vault, changed_only=True)
            codes = {item["code"] for item in report["errors"]}
            self.assertIn("secret_pattern", codes)

    def test_patch_workflow_applies_git_commit_and_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            vault = scaffold_vault(
                base / "vault",
                "personal",
                "Personal Memory",
                init_git=True,
                install_git_hooks=False,
                initial_commit=True,
            )
            source = base / "source.md"
            source.write_text("# Source\n\nDecision source.\n", encoding="utf-8")
            ingest = ingest_source(vault, source, "manual_note", title="Decision Source")
            run_git(vault, ["add", "-A"])
            run_git(
                vault,
                [
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "commit",
                    "-m",
                    "memory(personal): add source",
                ],
            )

            new_page = """---
id: decision_2026_06_25_test_decision
type: decision
scope: personal
status: active
title: Test Decision
created: 2026-06-25
updated: 2026-06-25
last_verified: 2026-06-25
confidence: high
sensitivity: private
owners: []
sources:
  - SOURCE_PATH
supersedes: []
superseded_by: []
---

# Test Decision

## Decision

Use patch workflow.

## Rationale

It keeps durable writes reviewable.

## Consequences

Patches can be diffed.

## Sources

SOURCE_PATH

## Open questions
""".replace("SOURCE_PATH", ingest["source"])
            target = "wiki/decisions/test-decision.md"
            diff = make_new_file_diff(target, new_page)
            created = create_patch(vault, "Add test decision", sources=[ingest["source"]], diff_text=diff)
            validation = validate_patch(vault, created["patch_id"])
            self.assertEqual(validation["status"], "pass", validation)
            applied = apply_patch(vault, created["patch_id"], create_branch=False)
            self.assertEqual(applied["status"], "ok", applied)
            self.assertTrue((vault / target).exists())
            self.assertIn(created["patch_id"], (vault / "log.md").read_text(encoding="utf-8"))
            self.assertTrue(working_tree_clean(vault))


def make_new_file_diff(path: str, content: str) -> str:
    lines = content.splitlines()
    plus_lines = "\n".join(f"+{line}" for line in lines)
    return f"""diff --git a/{path} b/{path}
new file mode 100644
index 0000000..1111111
--- /dev/null
+++ b/{path}
@@ -0,0 +1,{len(lines)} @@
{plus_lines}
"""


if __name__ == "__main__":
    unittest.main()
