"""Command-line interface for creating and operating local memory vaults."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path

from .code_graph import list_code_sources, register_code_source, remove_code_source
from .config import MAX_EVIDENCE_TOKENS
from .doctor import run_doctor
from .derived_memory import (
    check_derived_memories,
    configure_derived_memory,
    derived_memory_stats,
    disable_derived_memory,
    rebuild_derived_memories,
    set_derived_memory_mode,
    wipe_derived_memories,
)
from .evaluation import evaluate_retrieval
from .extraction import (
    configure_extraction,
    disable_extraction,
    extract_relationship_candidates,
    extraction_status,
)
from .graph import (
    GRAPH_LAYER_CHOICES,
    GRAPH_PROJECTION_CHOICES,
    check_graph,
    enable_graph,
    export_graph,
    graph_insights,
    graphiti_export,
    list_relationships,
    rebuild_graph,
    related_nodes,
    relationship_by_id,
    search_graph_nodes,
    shortest_path,
    temporal_events,
)
from .graph_views import create_graph_canvas
from .indexer import check_index, rebuild_index
from .ingestion import ingest_source
from .linting import lint_memory
from .locking import VaultBusyError
from .mcp_server import serve_http, serve_stdio
from .obsidian import init_obsidian, obsidian_doctor, obsidian_open_uri, rebuild_obsidian_views
from .observability import OperationEvent
from .patches import (
    PATCH_LIFECYCLE_STATES,
    apply_patch,
    create_note_patch,
    create_patch,
    create_relationship_patch,
    create_relationships_patch,
    list_patches,
    resolve_patch,
    validate_patch,
)
from .relationship_audit import audit_relationship_coverage, render_relationship_audit_prompt
from .relationships import RELATIONSHIP_CONFIDENCE, RELATIONSHIP_STATUSES
from .retrieval import KNOWLEDGE_RESULT_TYPES, SEARCH_MODE_CHOICES, read_page, search
from .scaffold import scaffold_vault
from .schema_upgrades import propose_relationship_review_schema_upgrade, relationship_review_schema_status
from .setup import run_setup_wizard, setup_agent, wizard_dry_run
from .validate import validate_vault
from .vectors import enable_vector, install_vector_model, rebuild_vectors, search_vectors, vector_doctor, vector_stats, wipe_vectors


def main(argv: list[str] | None = None) -> int:
    """Run the ``mem`` command-line interface.

    Args:
        argv: Optional command arguments. When omitted, ``sys.argv`` is used.

    Returns:
        Process exit code.
    """
    configure_output()
    parser = build_parser()
    args = parser.parse_args(argv)
    global_verbose = int(getattr(args, "global_verbose", 0) or 0)
    if global_verbose:
        args.verbose = int(getattr(args, "verbose", 0) or 0) + global_verbose
    if not hasattr(args, "func"):
        parser.print_help()
        return 2
    try:
        result = args.func(args)
    except VaultBusyError as exc:
        if args.__dict__.get("json", False):
            print(json.dumps({"status": "busy", "error": exc.as_dict()}, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:  # noqa: BLE001 - CLI should report actionable failures
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if isinstance(result, dict):
        if result.get("rendered") and not args.__dict__.get("json", False):
            return 0 if result.get("status") in {None, "ok", "pass", "disabled", "approval_required"} else 1
        if args.__dict__.get("json", False):
            print(json.dumps(result, indent=2))
        else:
            print_human(result)
        return 0 if result.get("status") in {None, "ok", "pass", "disabled", "approval_required"} else 1
    return int(result or 0)


def configure_output() -> None:
    """Use resilient UTF-8 output when the host stream supports it."""

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _evidence_token_limit(value: str) -> int:
    """Parse one bounded evidence-token limit."""

    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if not 1 <= parsed <= MAX_EVIDENCE_TOKENS:
        raise argparse.ArgumentTypeError(
            f"must be between 1 and {MAX_EVIDENCE_TOKENS}"
        )
    return parsed


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI parser.

    Returns:
        Configured argument parser for all ``mem`` commands.
    """
    parser = argparse.ArgumentParser(prog="mem")
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        dest="global_verbose",
        help="Show metadata-only operation progress. Repeat for available timelines.",
    )
    sub = parser.add_subparsers(dest="command")

    install = sub.add_parser("install", help="Run the guided memory store installer.")
    install.add_argument("--vault", default=".", help="Default vault path used when selecting an existing vault.")
    install.add_argument("--dry-run", action="store_true", help="Show the setup plan without prompting or writing files.")
    install.add_argument("--verbose", action="store_true", help="Include diagnostic setup logs in JSON output. Not needed for normal installs.")
    install.add_argument("--json", action="store_true")
    install.set_defaults(func=cmd_install)

    init = sub.add_parser("init", help="Scaffold a new memory vault.")
    init.add_argument("--profile", default="general", choices=["general", "personal", "work", "client", "research"])
    init.add_argument("--path", required=True)
    init.add_argument("--name")
    init.add_argument("--scope", help="Optional vault scope identifier. Defaults to the selected profile scope.")
    init.add_argument("--no-git", action="store_true")
    init.add_argument("--no-hooks", action="store_true")
    init.add_argument("--initial-commit", action="store_true")
    init.add_argument("--verbose", action="store_true")
    init.set_defaults(func=cmd_init)

    validate = sub.add_parser("validate", help="Validate vault structure and memory files.")
    validate.add_argument("--vault", default=".")
    validate.add_argument("--changed-only", action="store_true")
    validate.add_argument("--strict", action="store_true")
    validate.add_argument("--json", action="store_true")
    validate.set_defaults(func=cmd_validate)

    audit = sub.add_parser("audit", help="Run strict validation, including broken-link errors.")
    audit.add_argument("--vault", default=".")
    audit.add_argument("--json", action="store_true")
    audit.set_defaults(func=cmd_audit)

    doctor = sub.add_parser("doctor", help="Check vault Git state, policy alignment, generated layers, and agent files.")
    doctor.add_argument("--vault", default=".")
    doctor.add_argument("--offline", action="store_true", help="Check remote-provider permissions in memory.yaml. Environment values are not inspected.")
    doctor.add_argument("--agent", choices=["claude", "codex", "opencode", "pi"])
    doctor.add_argument("--scope", default="project", choices=["project", "user"], help="Agent setup scope to verify.")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=cmd_doctor)

    setup = sub.add_parser("setup", help="Manual setup helpers for agent integration.")
    setup_sub = setup.add_subparsers(dest="setup_command", required=True)
    wizard = setup_sub.add_parser("wizard", help="Run the guided installer.")
    wizard.add_argument("--vault", default=".")
    wizard.add_argument("--dry-run", action="store_true")
    wizard.add_argument("--verbose", action="store_true", help="Include diagnostic setup logs in JSON output. Not needed for normal installs.")
    wizard.add_argument("--json", action="store_true")
    wizard.set_defaults(func=cmd_setup_wizard)
    agent = setup_sub.add_parser("agent", help="Generate agent integration files.")
    agent.add_argument("agent", choices=["claude", "codex", "opencode", "pi", "all"])
    agent.add_argument("--vault", default=".")
    agent.add_argument("--mode", default="cli", choices=["cli", "mcp", "mcp-adapter"])
    agent.add_argument("--scope", default="project", choices=["project", "user"])
    agent.add_argument("--dry-run", action="store_true")
    agent.add_argument("--force", action="store_true")
    agent.add_argument("--verbose", action="store_true")
    agent.add_argument("--json", action="store_true")
    agent.set_defaults(func=cmd_setup_agent)

    ingest = sub.add_parser("ingest", help="Ingest a raw source.")
    ingest.add_argument("source")
    ingest.add_argument("--vault", default=".")
    ingest.add_argument("--type", required=True, dest="source_type")
    ingest.add_argument("--title")
    ingest.add_argument("--candidate", action="store_true")
    ingest.add_argument("--json", action="store_true")
    ingest.set_defaults(func=cmd_ingest)

    search_cmd = sub.add_parser("search", help="Search a vault.")
    search_cmd.add_argument("query")
    search_cmd.add_argument("--vault", default=".")
    search_cmd.add_argument("--mode", default="auto", choices=SEARCH_MODE_CHOICES)
    search_cmd.add_argument("--limit", type=int)
    search_cmd.add_argument(
        "--max-evidence-tokens",
        type=_evidence_token_limit,
        help="Override the estimated evidence-token budget for this search.",
    )
    search_cmd.add_argument("--as-of", help="Rank relationship facts as visible on this YYYY-MM-DD date.")
    search_cmd.add_argument(
        "--knowledge-only",
        action="store_true",
        help="Filter top-level results to supported knowledge page types. Cited raw excerpts remain available.",
    )
    search_cmd.add_argument("--explain", action="store_true", help="Include retrieval stages, candidate counts, and index freshness.")
    search_cmd.add_argument("-v", "--verbose", action="count", default=0, help="Show live operation progress. Repeat for the result timeline.")
    search_cmd.add_argument("--json", action="store_true")
    search_cmd.set_defaults(func=cmd_search)

    read = sub.add_parser("read", help="Read an allowed page.")
    read.add_argument("path")
    read.add_argument("--vault", default=".")
    read.add_argument("--json", action="store_true")
    read.set_defaults(func=cmd_read)

    index = sub.add_parser("index", help="Index operations.")
    index_sub = index.add_subparsers(dest="index_command", required=True)
    rebuild = index_sub.add_parser("rebuild")
    rebuild.add_argument("--vault", default=".")
    rebuild.add_argument("--explain", action="store_true", help="Include the rebuild timeline.")
    rebuild.add_argument("-v", "--verbose", action="count", default=0, help="Show live rebuild progress. Repeat for the result timeline.")
    rebuild.add_argument("--json", action="store_true")
    rebuild.set_defaults(func=cmd_index_rebuild)
    check = index_sub.add_parser("check")
    check.add_argument("--vault", default=".")
    check.add_argument("--json", action="store_true")
    check.set_defaults(func=cmd_index_check)

    propose_note = sub.add_parser("propose-note", help="Create and validate a schema-complete memory note proposal.")
    propose_note.add_argument("--vault", default=".")
    propose_note.add_argument("--title", required=True)
    propose_note.add_argument(
        "--type",
        required=True,
        dest="memory_type",
        choices=["concept", "decision", "person", "project", "system", "preference", "question", "summary", "contradiction"],
    )
    content_group = propose_note.add_mutually_exclusive_group(required=True)
    content_group.add_argument("--content")
    content_group.add_argument("--content-file")
    evidence_group = propose_note.add_mutually_exclusive_group()
    evidence_group.add_argument("--evidence")
    evidence_group.add_argument("--evidence-file")
    propose_note.add_argument("--path")
    propose_note.add_argument("--source", action="append", default=[])
    propose_note.add_argument("--status")
    propose_note.add_argument("--confidence", default="medium")
    propose_note.add_argument("--sensitivity")
    propose_note.add_argument("--owner", action="append", default=[])
    propose_note.add_argument(
        "--relationship",
        action="append",
        default=[],
        metavar="PREDICATE=TARGET",
        help="Add a typed relationship to a page id or vault-relative path. Repeat as needed.",
    )
    propose_note.add_argument(
        "--relationship-json",
        action="append",
        default=[],
        metavar="JSON",
        help="Add a detailed relationship JSON object with predicate, target, statement, evidence, confidence, or validity dates.",
    )
    propose_note.add_argument(
        "--relationship-review-status",
        choices=["linked", "no_supported_relationship", "pending"],
        help="Record the page-level relationship review result.",
    )
    propose_note.add_argument(
        "--relationship-reviewed-at",
        help="ISO review date. Completed relationship reviews require this value.",
    )
    propose_note.add_argument(
        "--relationship-review-reason",
        help="Optional short explanation for the relationship review result.",
    )
    propose_note.add_argument(
        "--expected-content-sha256",
        help="Require the existing page to match this audit hash.",
    )
    propose_note.add_argument(
        "--reject-pending-overlap",
        action="store_true",
        help="Stop when another pending proposal targets the page.",
    )
    propose_note.add_argument("--rationale-file")
    propose_note.add_argument("--json", action="store_true")
    propose_note.set_defaults(func=cmd_propose_note)

    propose = sub.add_parser("propose", help="Create an advanced diff-based patch proposal.")
    propose.add_argument("--vault", default=".")
    propose.add_argument("--summary", required=True)
    propose.add_argument("--source", action="append", default=[])
    propose.add_argument("--diff-file")
    propose.add_argument("--rationale-file")
    propose.add_argument("--risk-level", default="medium")
    propose.add_argument("--json", action="store_true")
    propose.set_defaults(func=cmd_propose)

    patch = sub.add_parser("patch", help="Inspect and resolve patch proposal lifecycle.")
    patch_sub = patch.add_subparsers(dest="patch_command", required=True)
    patch_list = patch_sub.add_parser("list", help="List patch proposals and lifecycle state.")
    patch_list.add_argument("--vault", default=".")
    patch_list.add_argument("--lifecycle", choices=sorted(PATCH_LIFECYCLE_STATES))
    patch_list.add_argument("--json", action="store_true")
    patch_list.set_defaults(func=cmd_patch_list)
    patch_resolve = patch_sub.add_parser("resolve", help="Record an applied, superseded, or rejected patch outcome.")
    patch_resolve.add_argument("patch_id")
    patch_resolve.add_argument("--vault", default=".")
    patch_resolve.add_argument("--lifecycle", required=True, choices=sorted(PATCH_LIFECYCLE_STATES - {"pending"}))
    patch_resolve.add_argument("--reason", required=True)
    patch_resolve.add_argument("--superseded-by")
    patch_resolve.add_argument("--no-commit", action="store_true")
    patch_resolve.add_argument("--json", action="store_true")
    patch_resolve.set_defaults(func=cmd_patch_resolve)

    vp = sub.add_parser("validate-patch", help="Validate a proposed patch.")
    vp.add_argument("patch_id")
    vp.add_argument("--vault", default=".")
    vp.add_argument("--json", action="store_true")
    vp.set_defaults(func=cmd_validate_patch)

    ap = sub.add_parser("apply-patch", help="Apply a validated patch.")
    ap.add_argument("patch_id")
    ap.add_argument("--vault", default=".")
    branch_mode = ap.add_mutually_exclusive_group()
    branch_mode.add_argument(
        "--branch",
        action="store_true",
        help="Create a review branch before applying. Do not use in a worktree shared by several agents.",
    )
    branch_mode.add_argument(
        "--no-branch",
        action="store_true",
        help="Apply on the current branch. This is also the default behavior.",
    )
    ap.add_argument(
        "--skip-dirty-check",
        action="store_true",
        help="Apply a valid patch even when unrelated tracked vault files are dirty. Git still rejects conflicting patches.",
    )
    ap.add_argument("--explain", action="store_true", help="Include the patch application timeline.")
    ap.add_argument("-v", "--verbose", action="count", default=0, help="Show live application progress. Repeat for the result timeline.")
    ap.add_argument("--json", action="store_true")
    ap.set_defaults(func=cmd_apply_patch)

    graph = sub.add_parser("graph", help="Graph operations.")
    graph_sub = graph.add_subparsers(dest="graph_command", required=True)
    graph_enable = graph_sub.add_parser("enable", help="Enable graph indexing for a vault.")
    graph_enable.add_argument("--vault", default=".")
    graph_enable.add_argument("--backend", default="json", choices=["json", "kuzu"])
    graph_enable.add_argument("--json", action="store_true")
    graph_enable.set_defaults(func=cmd_graph_enable)
    graph_rebuild = graph_sub.add_parser("rebuild")
    graph_rebuild.add_argument("--vault", default=".")
    graph_rebuild.add_argument("--explain", action="store_true", help="Include the rebuild timeline.")
    graph_rebuild.add_argument("-v", "--verbose", action="count", default=0, help="Show live rebuild progress. Repeat for the result timeline.")
    graph_rebuild.add_argument("--json", action="store_true")
    graph_rebuild.set_defaults(func=cmd_graph_rebuild)
    graph_check = graph_sub.add_parser("check", help="Check graph artifacts.")
    graph_check.add_argument("--vault", default=".")
    graph_check.add_argument("--json", action="store_true")
    graph_check.set_defaults(func=cmd_graph_check)
    graph_find = graph_sub.add_parser("find", help="Find graph entities by id, title, path, or qualified symbol name.")
    graph_find.add_argument("query")
    graph_find.add_argument("--vault", default=".")
    graph_find.add_argument("--type", dest="node_type")
    graph_find.add_argument("--repository")
    graph_find.add_argument("--limit", type=int, default=20)
    graph_find.add_argument("--layer", choices=sorted(GRAPH_LAYER_CHOICES), help="Graph layer; defaults to retrieval.graph.default_layer.")
    graph_find.add_argument("--projection", choices=sorted(GRAPH_PROJECTION_CHOICES))
    graph_find.add_argument("--active-only", action="store_true")
    graph_find.add_argument("--json", action="store_true")
    graph_find.set_defaults(func=cmd_graph_find)
    graph_relationships = graph_sub.add_parser(
        "relationships",
        help="List explicit relationship assertions and enrichment inventory.",
    )
    graph_relationships.add_argument("--vault", default=".")
    graph_relationships.add_argument("--source", help="Limit results to one source page id or path.")
    graph_relationships.add_argument(
        "--missing-details",
        action="store_true",
        help="Return only structural relationships without a factual statement.",
    )
    graph_relationships.add_argument(
        "--status",
        dest="relationship_status",
        choices=sorted(RELATIONSHIP_STATUSES),
        help="Limit results to one relationship lifecycle status.",
    )
    graph_relationships.add_argument("--limit", type=int, default=200)
    graph_relationships.add_argument("--json", action="store_true")
    graph_relationships.set_defaults(func=cmd_graph_relationships)
    graph_relationship = graph_sub.add_parser(
        "relationship",
        help="Read one explicit relationship assertion by stable id.",
    )
    graph_relationship.add_argument("relationship_id")
    graph_relationship.add_argument("--vault", default=".")
    graph_relationship.add_argument("--source", help="Source page id or path when an id is ambiguous.")
    graph_relationship.add_argument("--json", action="store_true")
    graph_relationship.set_defaults(func=cmd_graph_relationship)
    graph_relationship_audit = graph_sub.add_parser(
        "relationship-audit",
        help="Audit relationship review coverage without changing durable pages.",
    )
    graph_relationship_audit.add_argument("--vault", default=".")
    graph_relationship_audit.add_argument("--page", help="Select one exact vault-relative wiki page.")
    graph_relationship_audit.add_argument(
        "--max-pages",
        type=int,
        default=1,
        help="Maximum prompt work items. The default is one.",
    )
    graph_relationship_audit.add_argument(
        "--prompt",
        action="store_true",
        help="Render a proposal-only agent prompt for the selected work.",
    )
    graph_relationship_audit.add_argument(
        "--propose-schema-upgrade",
        action="store_true",
        help="Create one reviewable schema-only proposal. This option never applies it.",
    )
    graph_relationship_audit.add_argument("--json", action="store_true")
    graph_relationship_audit.set_defaults(func=cmd_graph_relationship_audit)
    graph_propose_relationship = graph_sub.add_parser(
        "propose-relationship",
        help="Propose an add, update, or supersession without applying it.",
    )
    graph_propose_relationship.add_argument("--vault", default=".")
    graph_propose_relationship.add_argument("--source", required=True, dest="source_path")
    graph_propose_relationship.add_argument("--operation", required=True, choices=["add", "update", "supersede"])
    graph_propose_relationship.add_argument("--match-id", help="Existing stable or projected relationship id to change.")
    graph_propose_relationship.add_argument("--relationship-id", help="Stable id to store on the proposed assertion.")
    graph_propose_relationship.add_argument("--predicate")
    graph_propose_relationship.add_argument("--target")
    graph_propose_relationship.add_argument("--statement")
    graph_propose_relationship.add_argument(
        "--evidence-path",
        help="Existing vault-local raw source supporting the relationship statement.",
    )
    graph_propose_relationship.add_argument("--confidence", choices=sorted(RELATIONSHIP_CONFIDENCE))
    graph_propose_relationship.add_argument("--valid-from")
    graph_propose_relationship.add_argument("--valid-to")
    graph_propose_relationship.add_argument("--recorded-at")
    graph_propose_relationship.add_argument("--status", choices=sorted(RELATIONSHIP_STATUSES))
    graph_propose_relationship.add_argument("--supersedes")
    relationship_evidence = graph_propose_relationship.add_mutually_exclusive_group()
    relationship_evidence.add_argument("--evidence", help="New evidence text to preserve as a proposed raw source.")
    relationship_evidence.add_argument("--evidence-file", help="UTF-8 file containing new evidence text.")
    graph_propose_relationship.add_argument(
        "--clear-field",
        action="append",
        default=[],
        choices=["statement", "evidence", "confidence", "valid_from", "valid_to", "recorded_at", "status", "supersedes"],
        help="Remove one optional qualifier during an update. Repeat as needed.",
    )
    graph_propose_relationship.add_argument(
        "--effective-date",
        help="YYYY-MM-DD split date between a superseded assertion and its replacement.",
    )
    relationship_rationale = graph_propose_relationship.add_mutually_exclusive_group()
    relationship_rationale.add_argument("--rationale")
    relationship_rationale.add_argument("--rationale-file", help="UTF-8 file containing the proposal rationale.")
    graph_propose_relationship.add_argument("--json", action="store_true")
    graph_propose_relationship.set_defaults(func=cmd_graph_propose_relationship)
    graph_extraction = graph_sub.add_parser(
        "extraction",
        help="Configure the optional relationship extraction model.",
    )
    graph_extraction_sub = graph_extraction.add_subparsers(dest="graph_extraction_command", required=True)
    graph_extraction_configure = graph_extraction_sub.add_parser(
        "configure",
        help="Enable extraction and store non-secret provider settings.",
    )
    graph_extraction_configure.add_argument("--vault", default=".")
    graph_extraction_configure.add_argument(
        "--provider",
        required=True,
        choices=["ollama", "openai", "azure-openai", "openai-compatible"],
    )
    graph_extraction_configure.add_argument("--model", required=True)
    graph_extraction_configure.add_argument("--allow-remote", action="store_true")
    graph_extraction_configure.add_argument(
        "--remote-max-sensitivity",
        default="public",
        choices=["public", "internal", "private", "confidential", "restricted"],
    )
    graph_extraction_configure.add_argument("--json", action="store_true")
    graph_extraction_configure.set_defaults(func=cmd_graph_extraction_configure)
    graph_extraction_disable = graph_extraction_sub.add_parser("disable", help="Disable relationship extraction.")
    graph_extraction_disable.add_argument("--vault", default=".")
    graph_extraction_disable.add_argument("--json", action="store_true")
    graph_extraction_disable.set_defaults(func=cmd_graph_extraction_disable)
    graph_extraction_status = graph_extraction_sub.add_parser("status", help="Show sanitized extraction settings.")
    graph_extraction_status.add_argument("--vault", default=".")
    graph_extraction_status.add_argument("--json", action="store_true")
    graph_extraction_status.set_defaults(func=cmd_graph_extraction_status)
    graph_extract_relationships = graph_sub.add_parser(
        "extract-relationships",
        help="Extract relationship candidates with source-text evidence for review.",
    )
    graph_extract_relationships.add_argument("--vault", default=".")
    graph_extract_relationships.add_argument(
        "--source",
        required=True,
        dest="evidence_path",
        help="Vault-relative raw evidence page.",
    )
    graph_extract_relationships.add_argument(
        "--subject",
        required=True,
        dest="subject_path",
        help="Vault-relative wiki page that would own the relationships.",
    )
    graph_extract_relationships.add_argument("--max-facts", type=int)
    graph_extract_relationships.add_argument(
        "--propose",
        action="store_true",
        help="Create one validated patch proposal from resolved candidates; never applies it.",
    )
    graph_extract_relationships.add_argument(
        "--allow-partial",
        action="store_true",
        help="With --propose, include resolved candidates even when others need manual resolution.",
    )
    graph_extract_relationships.add_argument("--rationale")
    graph_extract_relationships.add_argument("--json", action="store_true")
    graph_extract_relationships.set_defaults(func=cmd_graph_extract_relationships)
    graph_code_index = graph_sub.add_parser("code-index", help="Register and index a machine-local source repository.")
    graph_code_index.add_argument("source")
    graph_code_index.add_argument("--vault", default=".")
    graph_code_index.add_argument("--id", dest="repository")
    graph_code_index.add_argument("--include", action="append", default=[])
    graph_code_index.add_argument("--exclude", action="append", default=[])
    graph_code_index.add_argument("--language", action="append", choices=["cpp", "java", "javascript", "python"])
    graph_code_index.add_argument("--max-file-bytes", type=int, default=1_000_000)
    graph_code_index.add_argument("--json", action="store_true")
    graph_code_index.set_defaults(func=cmd_graph_code_index)
    graph_code_list = graph_sub.add_parser("code-list", help="List configured source repositories.")
    graph_code_list.add_argument("--vault", default=".")
    graph_code_list.add_argument("--json", action="store_true")
    graph_code_list.set_defaults(func=cmd_graph_code_list)
    graph_code_remove = graph_sub.add_parser("code-remove", help="Remove a machine-local source repository from the graph.")
    graph_code_remove.add_argument("repository")
    graph_code_remove.add_argument("--vault", default=".")
    graph_code_remove.add_argument("--json", action="store_true")
    graph_code_remove.set_defaults(func=cmd_graph_code_remove)
    graph_related = graph_sub.add_parser("related", help="Show graph neighbors for a node id or path.")
    graph_related.add_argument("node")
    graph_related.add_argument("--vault", default=".")
    graph_related.add_argument("--depth", type=int, default=1)
    graph_related.add_argument("--limit", type=int, default=20)
    graph_related.add_argument("--layer", choices=sorted(GRAPH_LAYER_CHOICES), help="Graph layer; defaults to retrieval.graph.default_layer.")
    graph_related.add_argument("--projection", choices=sorted(GRAPH_PROJECTION_CHOICES))
    graph_related.add_argument("--active-only", action="store_true")
    graph_related.add_argument("--json", action="store_true")
    graph_related.set_defaults(func=cmd_graph_related)
    graph_path = graph_sub.add_parser("path", help="Find a graph path between two nodes.")
    graph_path.add_argument("source")
    graph_path.add_argument("target")
    graph_path.add_argument("--vault", default=".")
    graph_path.add_argument("--layer", choices=sorted(GRAPH_LAYER_CHOICES), help="Graph layer; defaults to retrieval.graph.default_layer.")
    graph_path.add_argument("--projection", choices=sorted(GRAPH_PROJECTION_CHOICES))
    graph_path.add_argument("--active-only", action="store_true")
    graph_path.add_argument("--json", action="store_true")
    graph_path.set_defaults(func=cmd_graph_path)
    graph_insights_cmd = graph_sub.add_parser("insights", help="Show graph component, degree, and centrality metrics.")
    graph_insights_cmd.add_argument("--vault", default=".")
    graph_insights_cmd.add_argument("--limit", type=int, default=20)
    graph_insights_cmd.add_argument("--layer", choices=sorted(GRAPH_LAYER_CHOICES), help="Graph layer; defaults to retrieval.graph.default_layer.")
    graph_insights_cmd.add_argument("--projection", choices=sorted(GRAPH_PROJECTION_CHOICES))
    graph_insights_cmd.add_argument("--active-only", action="store_true")
    graph_insights_cmd.add_argument("--json", action="store_true")
    graph_insights_cmd.set_defaults(func=cmd_graph_insights)
    graph_temporal = graph_sub.add_parser("temporal", help="Export dated graph events.")
    graph_temporal.add_argument("--vault", default=".")
    graph_temporal.add_argument("--json", action="store_true")
    graph_temporal.set_defaults(func=cmd_graph_temporal)
    graph_lint = graph_sub.add_parser("lint", help="Report duplicate entities and graph relationship issues.")
    graph_lint.add_argument("--vault", default=".")
    graph_lint.add_argument("--json", action="store_true")
    graph_lint.set_defaults(func=cmd_graph_lint)
    graph_export = graph_sub.add_parser("export", help="Export graph artifacts.")
    graph_export.add_argument("--vault", default=".")
    graph_export.add_argument("--format", default="json", choices=["json", "graphml", "kuzu", "graphiti"])
    graph_export.add_argument("--output")
    graph_export.add_argument("--layer", choices=sorted(GRAPH_LAYER_CHOICES))
    graph_export.add_argument("--projection", choices=sorted(GRAPH_PROJECTION_CHOICES))
    graph_export.add_argument("--active-only", action="store_true")
    graph_export.add_argument("--json", action="store_true")
    graph_export.set_defaults(func=cmd_graph_export)
    graph_canvas = graph_sub.add_parser("canvas", help="Create a focused Obsidian Canvas from the generated graph.")
    graph_canvas.add_argument("node", help="Center node id or vault-relative path.")
    graph_canvas.add_argument("--vault", default=".")
    graph_canvas.add_argument("--depth", type=int, default=2)
    graph_canvas.add_argument("--limit", type=int, default=50)
    graph_canvas.add_argument("--layer", default="memory", choices=sorted(GRAPH_LAYER_CHOICES))
    graph_canvas.add_argument("--projection", default="knowledge", choices=sorted(GRAPH_PROJECTION_CHOICES))
    graph_canvas.add_argument(
        "--include-inactive",
        action="store_false",
        dest="active_only",
        help="Include superseded, contradicted, and expired relationship assertions.",
    )
    graph_canvas.add_argument("--output", help="Output path below the vault canvases/ folder.")
    graph_canvas.add_argument("--force", action="store_true", help="Replace a different existing Canvas file.")
    graph_canvas.add_argument("--open", action="store_true", dest="open_after", help="Open the generated Canvas in Obsidian.")
    graph_canvas.add_argument("--json", action="store_true")
    graph_canvas.set_defaults(func=cmd_graph_canvas)

    evaluate = sub.add_parser("evaluate", help="Run a labeled retrieval evaluation suite.")
    evaluate_sub = evaluate.add_subparsers(dest="evaluate_command", required=True)
    evaluate_retrieval_cmd = evaluate_sub.add_parser("retrieval", help="Run a labeled retrieval evaluation suite.")
    evaluate_retrieval_cmd.add_argument("--vault", default=".")
    evaluate_retrieval_cmd.add_argument("--suite", required=True, help="Path to a retrieval evaluation JSON suite.")
    evaluate_retrieval_cmd.add_argument(
        "--output",
        help="Optional report path below the vault's .generated/reports directory.",
    )
    evaluate_retrieval_cmd.add_argument("--json", action="store_true")
    evaluate_retrieval_cmd.set_defaults(func=cmd_evaluate_retrieval)

    vector = sub.add_parser("vector", help="Vector operations.")
    vector_sub = vector.add_subparsers(dest="vector_command", required=True)
    vector_enable = vector_sub.add_parser("enable", help="Enable a vault vector index and select its embedding provider.")
    vector_enable.add_argument("--vault", default=".")
    vector_enable.add_argument("--backend", default="sqlite-vec", choices=["sqlite", "sqlite-vec"])
    vector_enable.add_argument("--embedder", default="sentence-transformers", choices=["sentence-transformers", "local-hash", "ollama", "openai", "azure-openai", "openai-compatible"])
    vector_enable.add_argument("--model")
    vector_enable.add_argument("--dimensions", type=int)
    vector_enable.add_argument("--json", action="store_true")
    vector_enable.set_defaults(func=cmd_vector_enable)
    vector_rebuild = vector_sub.add_parser("rebuild")
    vector_rebuild.add_argument("--vault", default=".")
    vector_rebuild.add_argument("--explain", action="store_true", help="Include the rebuild timeline.")
    vector_rebuild.add_argument("-v", "--verbose", action="count", default=0, help="Show live rebuild progress. Repeat for the result timeline.")
    vector_rebuild.add_argument("--json", action="store_true")
    vector_rebuild.set_defaults(func=cmd_vector_rebuild)
    vector_search = vector_sub.add_parser("search", help="Search the configured vault vector index.")
    vector_search.add_argument("query")
    vector_search.add_argument("--vault", default=".")
    vector_search.add_argument("--limit", type=int, default=10)
    vector_search.add_argument("--json", action="store_true")
    vector_search.set_defaults(func=cmd_vector_search)
    vector_doctor_cmd = vector_sub.add_parser("doctor", help="Check vector configuration and dependencies.")
    vector_doctor_cmd.add_argument("--vault", default=".")
    vector_doctor_cmd.add_argument("--json", action="store_true")
    vector_doctor_cmd.set_defaults(func=cmd_vector_doctor)
    vector_stats_cmd = vector_sub.add_parser("stats", help="Show vector index statistics.")
    vector_stats_cmd.add_argument("--vault", default=".")
    vector_stats_cmd.add_argument("--json", action="store_true")
    vector_stats_cmd.set_defaults(func=cmd_vector_stats)
    vector_wipe = vector_sub.add_parser("wipe", help="Delete generated vector artifacts.")
    vector_wipe.add_argument("--vault", default=".")
    vector_wipe.add_argument("--json", action="store_true")
    vector_wipe.set_defaults(func=cmd_vector_wipe)
    vector_derived = vector_sub.add_parser("derived", help="Derived proposition index operations.")
    vector_derived_sub = vector_derived.add_subparsers(dest="vector_derived_command", required=True)
    vector_derived_configure = vector_derived_sub.add_parser(
        "configure",
        help="Configure the proposition provider without calling it.",
    )
    vector_derived_configure.add_argument("--vault", default=".")
    vector_derived_configure.add_argument("--mode", required=True, choices=["shadow", "active"])
    vector_derived_configure.add_argument(
        "--provider",
        required=True,
        choices=["ollama", "openai", "azure-openai", "openai-compatible"],
    )
    vector_derived_configure.add_argument("--model", required=True)
    vector_derived_configure.add_argument("--max-memories-per-chunk", type=int, default=4)
    vector_derived_configure.add_argument("--max-memory-chars", type=int, default=480)
    vector_derived_configure.add_argument("--allow-remote", action="store_true")
    vector_derived_configure.add_argument(
        "--remote-max-sensitivity",
        default="public",
        choices=["public", "internal", "private", "confidential", "restricted"],
    )
    vector_derived_configure.add_argument("--base-url")
    vector_derived_configure.add_argument("--endpoint")
    vector_derived_configure.add_argument("--api-version")
    vector_derived_configure.add_argument("--timeout", type=int, default=60)
    vector_derived_configure.add_argument("--no-json-mode", action="store_false", dest="json_mode")
    vector_derived_configure.add_argument("--json", action="store_true")
    vector_derived_configure.set_defaults(func=cmd_vector_derived_configure)
    vector_derived_mode = vector_derived_sub.add_parser(
        "mode",
        help="Change derived retrieval mode without changing provider settings.",
    )
    vector_derived_mode.add_argument("mode", choices=["shadow", "active"])
    vector_derived_mode.add_argument("--vault", default=".")
    vector_derived_mode.add_argument("--json", action="store_true")
    vector_derived_mode.set_defaults(func=cmd_vector_derived_mode)
    for command_name, command_help, command_func in [
        ("disable", "Disable derived retrieval and keep generated files.", cmd_vector_derived_disable),
        ("rebuild", "Generate and publish a derived proposition index.", cmd_vector_derived_rebuild),
        ("check", "Check derived proposition freshness and provenance.", cmd_vector_derived_check),
        ("stats", "Show derived proposition index statistics.", cmd_vector_derived_stats),
        ("wipe", "Delete generated derived proposition indexes.", cmd_vector_derived_wipe),
    ]:
        command = vector_derived_sub.add_parser(command_name, help=command_help)
        command.add_argument("--vault", default=".")
        command.add_argument("--json", action="store_true")
        command.set_defaults(func=command_func)
    vector_model = vector_sub.add_parser("model", help="Vector model operations.")
    vector_model_sub = vector_model.add_subparsers(dest="vector_model_command", required=True)
    vector_model_install = vector_model_sub.add_parser("install", help="Download or verify a local embedding model.")
    vector_model_install.add_argument("model", nargs="?", default="BAAI/bge-small-en-v1.5")
    vector_model_install.add_argument("--output")
    vector_model_install.add_argument("--json", action="store_true")
    vector_model_install.set_defaults(func=cmd_vector_model_install)

    obsidian = sub.add_parser("obsidian", help="Generate optional Obsidian view files.")
    obsidian_sub = obsidian.add_subparsers(dest="obsidian_command", required=True)
    obsidian_init = obsidian_sub.add_parser("init", help="Create the Obsidian view pack.")
    obsidian_init.add_argument("--vault", default=".")
    obsidian_init.add_argument("--force", action="store_true")
    obsidian_init.add_argument("--open", action="store_true", dest="open_after")
    obsidian_init.add_argument("--json", action="store_true")
    obsidian_init.set_defaults(func=cmd_obsidian_init)
    obsidian_rebuild = obsidian_sub.add_parser("rebuild-views", help="Rebuild generated Obsidian views.")
    obsidian_rebuild.add_argument("--vault", default=".")
    obsidian_rebuild.add_argument("--force", action="store_true")
    obsidian_rebuild.add_argument("--json", action="store_true")
    obsidian_rebuild.set_defaults(func=cmd_obsidian_rebuild)
    obsidian_doctor_cmd = obsidian_sub.add_parser("doctor", help="Check managed Obsidian files and configuration.")
    obsidian_doctor_cmd.add_argument("--vault", default=".")
    obsidian_doctor_cmd.add_argument("--json", action="store_true")
    obsidian_doctor_cmd.set_defaults(func=cmd_obsidian_doctor)
    obsidian_open = obsidian_sub.add_parser("open", help="Print or launch an Obsidian open URI.")
    obsidian_open.add_argument("--vault", default=".")
    obsidian_open.add_argument("--launch", action="store_true")
    obsidian_open.add_argument("--json", action="store_true")
    obsidian_open.set_defaults(func=cmd_obsidian_open)

    mcp = sub.add_parser("mcp", help="MCP server operations.")
    mcp_sub = mcp.add_subparsers(dest="mcp_command", required=True)
    mcp_serve = mcp_sub.add_parser("serve", help="Run local MCP server.")
    mcp_serve.add_argument("--vault", default=".", help="Vault path. Generated agent configs pass an absolute vault path.")
    mcp_serve.add_argument("--scope")
    mcp_serve.add_argument("--transport", default="stdio", choices=["stdio", "http"])
    mcp_serve.add_argument(
        "--tool-profile",
        default="standard",
        choices=["minimal", "standard", "full", "proxy"],
        help="MCP tool set. Standard includes retrieval, proposal, relationship, and patch-validation tools.",
    )
    mcp_serve.add_argument("--host", default="127.0.0.1", help="HTTP host bind address.")
    mcp_serve.add_argument("--port", type=int, default=8765, help="HTTP port.")
    mcp_serve.add_argument("--auth-token-env", default="MEMORY_STORE_MCP_TOKEN", help="Environment variable containing an optional bearer token.")
    mcp_serve.add_argument("--allow-remote-bind", action="store_true", help="Allow non-loopback HTTP binding. Requires bearer auth.")
    mcp_serve.add_argument("--max-body-bytes", type=int, default=1024 * 1024, help="Maximum HTTP request body size.")
    mcp_serve.add_argument("--log-level", default="info", choices=["off", "info", "debug"], help="Write MCP lifecycle and tool logs to stderr.")
    mcp_serve.add_argument("--log-file", help="Append MCP lifecycle and tool logs to this local file.")
    mcp_serve.set_defaults(func=cmd_mcp_serve)
    return parser


def cmd_init(args: argparse.Namespace) -> dict:
    """Scaffold a new memory vault.

    Args:
        args: Parsed CLI arguments for ``mem init``.

    Returns:
        Command result dictionary.
    """
    path = scaffold_vault(
        args.path,
        args.profile,
        name=args.name,
        scope=args.scope,
        init_git=not args.no_git,
        install_git_hooks=not args.no_hooks,
        initial_commit=args.initial_commit,
        verbose=args.verbose,
        log=print if args.verbose else None,
    )
    return {"status": "ok", "path": str(path)}


def cmd_install(args: argparse.Namespace) -> dict:
    """Run the guided installer.

    Args:
        args: Parsed CLI arguments for ``mem install``.

    Returns:
        Wizard result dictionary.
    """
    if args.dry_run:
        return wizard_dry_run(args.vault)
    return run_setup_wizard(args.vault, dry_run=False)


def cmd_validate(args: argparse.Namespace) -> dict:
    """Validate a vault.

    Args:
        args: Parsed CLI arguments for ``mem validate``.

    Returns:
        Validation report dictionary.
    """
    return validate_vault(args.vault, changed_only=args.changed_only, strict=args.strict)


def cmd_audit(args: argparse.Namespace) -> dict:
    """Run strict validation checks.

    Args:
        args: Parsed CLI arguments for ``mem audit``.

    Returns:
        Validation report dictionary.
    """
    return validate_vault(args.vault, strict=True)


def cmd_doctor(args: argparse.Namespace) -> dict:
    """Check vault configuration and optional agent integration files.

    Args:
        args: Parsed CLI arguments for ``mem doctor``.

    Returns:
        Doctor check result dictionary.
    """
    return run_doctor(args.vault, offline=args.offline, agent=args.agent, setup_scope=args.scope)


def cmd_setup_wizard(args: argparse.Namespace) -> dict:
    """Run the guided setup command.

    Args:
        args: Parsed CLI arguments for ``mem setup wizard``.

    Returns:
        Wizard result dictionary.
    """
    if args.dry_run:
        return wizard_dry_run(args.vault)
    return run_setup_wizard(args.vault, dry_run=False)


def cmd_setup_agent(args: argparse.Namespace) -> dict:
    """Generate or preview agent integration files.

    Args:
        args: Parsed CLI arguments for ``mem setup agent``.

    Returns:
        Setup result dictionary.
    """
    return setup_agent(
        args.vault,
        args.agent,
        mode=args.mode,
        scope=args.scope,
        dry_run=args.dry_run,
        force=args.force,
        verbose=args.verbose,
        log=print if args.verbose and not args.json else None,
    )


def cmd_ingest(args: argparse.Namespace) -> dict:
    """Ingest a raw source into the vault.

    Args:
        args: Parsed CLI arguments for ``mem ingest``.

    Returns:
        Ingestion result dictionary.
    """
    return ingest_source(args.vault, args.source, args.source_type, title=args.title, create_candidate=args.candidate)


def cmd_search(args: argparse.Namespace) -> dict:
    """Search a vault.

    Args:
        args: Parsed CLI arguments for ``mem search``.

    Returns:
        Search result dictionary.
    """
    verbose = int(args.verbose or 0)
    return search(
        args.vault,
        args.query,
        mode=args.mode,
        limit=args.limit,
        filters={"type": KNOWLEDGE_RESULT_TYPES} if getattr(args, "knowledge_only", False) else None,
        as_of=getattr(args, "as_of", None),
        explain=bool(args.explain or verbose >= 2),
        progress=terminal_progress_sink(verbose),
        max_evidence_tokens=getattr(args, "max_evidence_tokens", None),
    )


def cmd_read(args: argparse.Namespace) -> dict:
    """Read a vault-relative Markdown page.

    Args:
        args: Parsed CLI arguments for ``mem read``.

    Returns:
        Page content dictionary.
    """
    return read_page(args.vault, args.path)


def cmd_index_rebuild(args: argparse.Namespace) -> dict:
    """Rebuild generated search indexes.

    Args:
        args: Parsed CLI arguments for ``mem index rebuild``.

    Returns:
        Index rebuild result dictionary.
    """
    verbose = int(args.verbose or 0)
    return rebuild_index(
        args.vault,
        progress=terminal_progress_sink(verbose),
        explain=bool(args.explain or verbose >= 2),
    )


def cmd_index_check(args: argparse.Namespace) -> dict:
    """Check generated search index freshness.

    Args:
        args: Parsed CLI arguments for ``mem index check``.

    Returns:
        Index check result dictionary.
    """
    return check_index(args.vault)


def cmd_propose(args: argparse.Namespace) -> dict:
    """Create a proposed patch directory.

    Args:
        args: Parsed CLI arguments for ``mem propose``.

    Returns:
        Patch creation result dictionary.
    """
    diff_text = Path(args.diff_file).read_text(encoding="utf-8") if args.diff_file else ""
    rationale = Path(args.rationale_file).read_text(encoding="utf-8") if args.rationale_file else ""
    return create_patch(args.vault, args.summary, sources=args.source, diff_text=diff_text, rationale=rationale, risk_level=args.risk_level)


def cmd_propose_note(args: argparse.Namespace) -> dict:
    """Create a validated structured note proposal.

    Args:
        args: Parsed CLI arguments for ``mem propose-note``.

    Returns:
        Structured proposal and validation result.
    """

    content = Path(args.content_file).read_text(encoding="utf-8") if args.content_file else args.content
    evidence = Path(args.evidence_file).read_text(encoding="utf-8") if args.evidence_file else args.evidence
    rationale = Path(args.rationale_file).read_text(encoding="utf-8") if args.rationale_file else ""
    relationships = []
    for value in args.relationship:
        predicate, separator, target = value.partition("=")
        if not separator or not predicate.strip() or not target.strip():
            raise ValueError("--relationship must use PREDICATE=TARGET.")
        relationships.append({"predicate": predicate, "target": target})
    for value in args.relationship_json:
        try:
            relationship = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("--relationship-json must contain one JSON object.") from exc
        if not isinstance(relationship, dict):
            raise ValueError("--relationship-json must contain one JSON object.")
        relationships.append(relationship)
    review_values = (
        args.relationship_review_status,
        args.relationship_reviewed_at,
        args.relationship_review_reason,
    )
    relationship_review = None
    if any(value is not None for value in review_values):
        if args.relationship_review_status is None:
            raise ValueError("--relationship-review-status is required with other relationship-review options.")
        relationship_review = {
            "status": args.relationship_review_status,
            "reviewed_at": args.relationship_reviewed_at,
        }
        if args.relationship_review_reason is not None:
            relationship_review["reason"] = args.relationship_review_reason
    return create_note_patch(
        args.vault,
        title=args.title,
        content=content,
        memory_type=args.memory_type,
        path=args.path,
        sources=args.source,
        evidence=evidence,
        status=args.status,
        confidence=args.confidence,
        sensitivity=args.sensitivity,
        owners=args.owner,
        relationships=relationships,
        relationship_review=relationship_review,
        expected_content_sha256=args.expected_content_sha256,
        reject_pending_overlap=args.reject_pending_overlap,
        rationale=rationale,
    )


def cmd_patch_list(args: argparse.Namespace) -> dict:
    """List patch proposals and their current lifecycle state.

    Args:
        args: Parsed CLI arguments for ``mem patch list``.

    Returns:
        Patch listing result.
    """

    return list_patches(args.vault, lifecycle_status=args.lifecycle)


def cmd_patch_resolve(args: argparse.Namespace) -> dict:
    """Record a reviewed patch lifecycle outcome.

    Args:
        args: Parsed CLI arguments for ``mem patch resolve``.

    Returns:
        Patch resolution result.
    """

    return resolve_patch(
        args.vault,
        args.patch_id,
        args.lifecycle,
        args.reason,
        superseded_by_patch=args.superseded_by,
        commit=not args.no_commit,
    )


def cmd_validate_patch(args: argparse.Namespace) -> dict:
    """Validate a proposed patch.

    Args:
        args: Parsed CLI arguments for ``mem validate-patch``.

    Returns:
        Patch validation report dictionary.
    """
    return validate_patch(args.vault, args.patch_id)


def cmd_apply_patch(args: argparse.Namespace) -> dict:
    """Apply a validated patch.

    Args:
        args: Parsed CLI arguments for ``mem apply-patch``.

    Returns:
        Patch application result dictionary.
    """
    verbose = int(args.verbose or 0)
    create_branch = True if args.branch else False if args.no_branch else None
    return apply_patch(
        args.vault,
        args.patch_id,
        create_branch=create_branch,
        check_dirty=not args.skip_dirty_check,
        progress=terminal_progress_sink(verbose),
        explain=bool(args.explain or verbose >= 2),
    )


def cmd_mcp_serve(args: argparse.Namespace) -> int:
    """Run the local MCP server.

    Args:
        args: Parsed CLI arguments for ``mem mcp serve``.

    Returns:
        Process exit code.
    """
    if args.transport == "http":
        return serve_http(
            args.vault,
            scope=args.scope,
            tool_profile=args.tool_profile,
            host=args.host,
            port=args.port,
            auth_token_env=args.auth_token_env,
            allow_remote_bind=args.allow_remote_bind,
            max_body_bytes=args.max_body_bytes,
            log_level=args.log_level,
            log_file=args.log_file,
        )
    return serve_stdio(args.vault, scope=args.scope, tool_profile=args.tool_profile, log_level=args.log_level, log_file=args.log_file)


def cmd_graph_enable(args: argparse.Namespace) -> dict:
    """Enable graph indexing for a vault.

    Args:
        args: Parsed CLI arguments for ``mem graph enable``.

    Returns:
        Graph enable result dictionary.
    """
    return enable_graph(args.vault, backend=args.backend)


def cmd_graph_rebuild(args: argparse.Namespace) -> dict:
    """Rebuild graph artifacts.

    Args:
        args: Parsed CLI arguments for ``mem graph rebuild``.

    Returns:
        Graph rebuild result dictionary.
    """
    verbose = int(args.verbose or 0)
    return rebuild_graph(
        args.vault,
        progress=terminal_progress_sink(verbose),
        explain=bool(args.explain or verbose >= 2),
    )


def cmd_graph_check(args: argparse.Namespace) -> dict:
    """Check graph artifacts.

    Args:
        args: Parsed CLI arguments for ``mem graph check``.

    Returns:
        Graph check result dictionary.
    """
    return check_graph(args.vault)


def cmd_graph_find(args: argparse.Namespace) -> dict:
    """Find graph nodes by semantic identity properties.

    Args:
        args: Parsed CLI arguments for ``mem graph find``.

    Returns:
        Graph node search result.
    """

    return search_graph_nodes(
        args.vault,
        args.query,
        node_type=args.node_type,
        repository=args.repository,
        limit=args.limit,
        layer=args.layer,
        projection=args.projection,
        active_only=args.active_only,
    )


def cmd_graph_relationships(args: argparse.Namespace) -> dict:
    """List explicit relationship assertions and inventory counts.

    Args:
        args: Parsed CLI arguments for ``mem graph relationships``.

    Returns:
        Relationship records and inventory summary.
    """

    return list_relationships(
        args.vault,
        source=args.source,
        missing_details=bool(args.missing_details),
        relationship_status=args.relationship_status,
        limit=args.limit,
    )


def cmd_graph_relationship(args: argparse.Namespace) -> dict:
    """Read one explicit relationship assertion by stable identifier.

    Args:
        args: Parsed CLI arguments for ``mem graph relationship``.

    Returns:
        Matching relationship assertion.
    """

    return relationship_by_id(args.vault, args.relationship_id, source=args.source)


def cmd_graph_relationship_audit(args: argparse.Namespace) -> dict:
    """Audit relationship coverage or render one bounded proposal prompt.

    Args:
        args: Parsed CLI arguments for ``mem graph relationship-audit``.

    Returns:
        Audit, prompt, or schema proposal result.
    """

    if not 1 <= args.max_pages <= 50:
        raise ValueError("--max-pages must be between 1 and 50.")
    if args.propose_schema_upgrade:
        if args.prompt or args.page:
            raise ValueError("--propose-schema-upgrade cannot be combined with --prompt or --page.")
        return propose_relationship_review_schema_upgrade(args.vault)

    schema = relationship_review_schema_status(args.vault)
    report = audit_relationship_coverage(args.vault)
    report["schema"] = schema
    if args.prompt:
        if not schema["supported"]:
            return {
                "status": "fail",
                "schema": schema,
                "errors": [
                    {
                        "code": "relationship_review_schema_required",
                        "path": schema["path"],
                        "message": (
                            "Create and apply the schema-only proposal before relationship-review backfill. "
                            "Run `mem graph relationship-audit --vault <vault> --propose-schema-upgrade`."
                        ),
                    }
                ],
            }
        prompt = render_relationship_audit_prompt(
            report,
            max_pages=args.max_pages,
            page_path=args.page,
        )
        prompt = prompt.replace(
            "<RELATIONSHIP_AUDIT_COMMAND>",
            "mem graph relationship-audit --vault <vault> --json",
        ).replace(
            "`<PROPOSAL_COMMAND>`",
            "`memory_propose_note`, `memory_propose_patch`, `mem propose-note`, or `mem propose`",
        )
        if args.json:
            return {
                "status": "ok",
                "schema": schema,
                "summary": report["summary"],
                "agent_prompt": prompt,
            }
        print(prompt)
        return {"status": "ok", "rendered": True}

    if args.page:
        selected_path = args.page.replace("\\", "/")
        selected = [item for item in report["pages"] if item["path"] == selected_path]
        if not selected:
            raise ValueError(f"The audit does not contain page `{selected_path}`.")
        return {
            "status": "ok",
            "schema": schema,
            "summary": report["summary"],
            "page": selected[0],
        }
    if args.json:
        return report
    return {
        "status": "ok",
        "schema": schema,
        "summary": report["summary"],
        "predicate_inventory": report["predicate_inventory"],
        "next_work_items": report["work_items"][: args.max_pages],
    }


def cmd_graph_propose_relationship(args: argparse.Namespace) -> dict:
    """Create a reviewable relationship add, update, or supersession proposal.

    Args:
        args: Parsed CLI arguments for ``mem graph propose-relationship``.

    Returns:
        Proposal metadata and validation results.
    """

    relationship_fields = {
        "relationship_id": args.relationship_id,
        "predicate": args.predicate,
        "target": args.target,
        "statement": args.statement,
        "evidence": args.evidence_path,
        "confidence": args.confidence,
        "valid_from": args.valid_from,
        "valid_to": args.valid_to,
        "recorded_at": args.recorded_at,
        "status": args.status,
        "supersedes": args.supersedes,
    }
    relationship = {key: value for key, value in relationship_fields.items() if value is not None}
    evidence = Path(args.evidence_file).read_text(encoding="utf-8") if args.evidence_file else args.evidence
    rationale = Path(args.rationale_file).read_text(encoding="utf-8") if args.rationale_file else args.rationale or ""
    return create_relationship_patch(
        args.vault,
        source_path=args.source_path,
        operation=args.operation,
        relationship=relationship,
        match_id=args.match_id,
        effective_date=args.effective_date,
        evidence=evidence,
        clear_fields=args.clear_field,
        rationale=rationale,
    )


def cmd_graph_extract_relationships(args: argparse.Namespace) -> dict:
    """Extract relationship candidates and optionally create one proposal.

    Args:
        args: Parsed CLI arguments for ``mem graph extract-relationships``.

    Returns:
        Read-only extraction results and optional proposal metadata.

    Raises:
        ValueError: If partial extraction results are proposed without an
            explicit ``--allow-partial`` choice.
    """

    extraction = extract_relationship_candidates(
        args.vault,
        args.evidence_path,
        args.subject_path,
        max_facts=args.max_facts,
    )
    if not args.propose:
        return extraction
    blocking = len(extraction["unresolved"]) + len(extraction["conflicts"])
    if blocking and not args.allow_partial:
        raise ValueError(
            "Extraction has unresolved or conflicting candidates. Review them first or repeat with --allow-partial."
        )
    if not extraction["resolved"]:
        raise ValueError("Extraction produced no resolved relationship candidates to propose.")
    proposal = create_relationships_patch(
        args.vault,
        source_path=args.subject_path,
        relationships=extraction["resolved"],
        rationale=args.rationale or "",
    )
    return {"status": proposal["status"], "extraction": extraction, "proposal": proposal}


def cmd_graph_extraction_configure(args: argparse.Namespace) -> dict:
    """Enable and configure relationship extraction.

    Args:
        args: Parsed CLI arguments for ``mem graph extraction configure``.

    Returns:
        Sanitized extraction configuration.
    """

    return configure_extraction(
        args.vault,
        provider=args.provider,
        model=args.model,
        allow_remote=args.allow_remote,
        remote_max_sensitivity=args.remote_max_sensitivity,
    )


def cmd_graph_extraction_disable(args: argparse.Namespace) -> dict:
    """Disable relationship extraction for a vault.

    Args:
        args: Parsed CLI arguments for ``mem graph extraction disable``.

    Returns:
        Disabled extraction status.
    """

    return disable_extraction(args.vault)


def cmd_graph_extraction_status(args: argparse.Namespace) -> dict:
    """Show non-secret relationship extraction settings.

    Args:
        args: Parsed CLI arguments for ``mem graph extraction status``.

    Returns:
        Sanitized extraction status.
    """

    return extraction_status(args.vault)


def cmd_graph_code_index(args: argparse.Namespace) -> dict:
    """Register a local code source and rebuild the combined graph.

    Args:
        args: Parsed CLI arguments for ``mem graph code-index``.

    Returns:
        Registration and rebuilt graph results.
    """

    registration = register_code_source(
        args.vault,
        args.source,
        repository=args.repository,
        include=args.include or None,
        exclude=args.exclude or None,
        languages=args.language,
        max_file_bytes=args.max_file_bytes,
    )
    result = rebuild_graph(args.vault)
    return {"status": "ok", "registration": registration, "graph": result}


def cmd_graph_code_list(args: argparse.Namespace) -> dict:
    """List local and durable code source descriptors.

    Args:
        args: Parsed CLI arguments for ``mem graph code-list``.

    Returns:
        Configured code source descriptors.
    """

    return list_code_sources(args.vault)


def cmd_graph_code_remove(args: argparse.Namespace) -> dict:
    """Remove a local code source and rebuild the combined graph.

    Args:
        args: Parsed CLI arguments for ``mem graph code-remove``.

    Returns:
        Removal and rebuilt graph results.
    """

    removal = remove_code_source(args.vault, args.repository)
    result = rebuild_graph(args.vault)
    return {"status": "ok", "removal": removal, "graph": result}


def cmd_graph_related(args: argparse.Namespace) -> dict:
    """Return graph neighbors for a node.

    Args:
        args: Parsed CLI arguments for ``mem graph related``.

    Returns:
        Graph related result dictionary.
    """
    return related_nodes(
        args.vault,
        args.node,
        depth=args.depth,
        limit=args.limit,
        layer=args.layer,
        projection=args.projection,
        active_only=args.active_only,
    )


def cmd_graph_path(args: argparse.Namespace) -> dict:
    """Return a graph path between two nodes.

    Args:
        args: Parsed CLI arguments for ``mem graph path``.

    Returns:
        Graph path result dictionary.
    """
    return shortest_path(
        args.vault,
        args.source,
        args.target,
        layer=args.layer,
        projection=args.projection,
        active_only=args.active_only,
    )


def cmd_graph_insights(args: argparse.Namespace) -> dict:
    """Return graph insight report.

    Args:
        args: Parsed CLI arguments for ``mem graph insights``.

    Returns:
        Graph insights dictionary.
    """
    return graph_insights(
        args.vault,
        limit=args.limit,
        layer=args.layer,
        projection=args.projection,
        active_only=args.active_only,
    )


def cmd_graph_temporal(args: argparse.Namespace) -> dict:
    """Return temporal graph events.

    Args:
        args: Parsed CLI arguments for ``mem graph temporal``.

    Returns:
        Temporal event dictionary.
    """
    return temporal_events(args.vault)


def cmd_graph_lint(args: argparse.Namespace) -> dict:
    """Report graph relationship and duplicate entity findings.

    Args:
        args: Parsed CLI arguments for ``mem graph lint``.

    Returns:
        Graph lint result dictionary.
    """
    return lint_memory(args.vault)


def cmd_graph_export(args: argparse.Namespace) -> dict:
    """Export graph artifacts.

    Args:
        args: Parsed CLI arguments for ``mem graph export``.

    Returns:
        Graph export result dictionary.
    """
    if args.format == "graphiti":
        return graphiti_export(
            args.vault,
            output_path=args.output,
            layer=args.layer,
            projection=args.projection,
            active_only=args.active_only,
        )
    return export_graph(
        args.vault,
        output_format=args.format,
        output_path=args.output,
        layer=args.layer,
        projection=args.projection,
        active_only=args.active_only,
    )


def cmd_graph_canvas(args: argparse.Namespace) -> dict:
    """Create one focused Obsidian Canvas graph.

    Args:
        args: Parsed CLI arguments for ``mem graph canvas``.

    Returns:
        Canvas creation result dictionary.
    """

    return create_graph_canvas(
        args.vault,
        args.node,
        depth=args.depth,
        limit=args.limit,
        layer=args.layer,
        projection=args.projection,
        active_only=args.active_only,
        output_path=args.output,
        force=args.force,
        open_after=args.open_after,
    )


def cmd_evaluate_retrieval(args: argparse.Namespace) -> dict:
    """Run a labeled retrieval evaluation suite.

    Args:
        args: Parsed CLI arguments for ``mem evaluate retrieval``.

    Returns:
        Per-case and aggregate retrieval metrics.
    """

    return evaluate_retrieval(args.vault, args.suite, args.output)


def cmd_vector_enable(args: argparse.Namespace) -> dict:
    """Enable vector search for a vault.

    Args:
        args: Parsed CLI arguments for ``mem vector enable``.

    Returns:
        Vector enable result dictionary.
    """
    return enable_vector(args.vault, backend=args.backend, embedder=args.embedder, model=args.model, dimensions=args.dimensions)


def cmd_vector_rebuild(args: argparse.Namespace) -> dict:
    """Rebuild vector artifacts.

    Args:
        args: Parsed CLI arguments for ``mem vector rebuild``.

    Returns:
        Vector rebuild result dictionary.
    """
    verbose = int(args.verbose or 0)
    return rebuild_vectors(
        args.vault,
        progress=terminal_progress_sink(verbose),
        explain=bool(args.explain or verbose >= 2),
    )


def cmd_vector_search(args: argparse.Namespace) -> dict:
    """Search vector artifacts.

    Args:
        args: Parsed CLI arguments for ``mem vector search``.

    Returns:
        Vector search result dictionary.
    """
    return search_vectors(args.vault, args.query, limit=args.limit)


def cmd_vector_doctor(args: argparse.Namespace) -> dict:
    """Check vector readiness.

    Args:
        args: Parsed CLI arguments for ``mem vector doctor``.

    Returns:
        Vector readiness result dictionary.
    """
    return vector_doctor(args.vault)


def cmd_vector_stats(args: argparse.Namespace) -> dict:
    """Show vector statistics.

    Args:
        args: Parsed CLI arguments for ``mem vector stats``.

    Returns:
        Vector statistics dictionary.
    """
    return vector_stats(args.vault)


def cmd_vector_wipe(args: argparse.Namespace) -> dict:
    """Delete vector artifacts.

    Args:
        args: Parsed CLI arguments for ``mem vector wipe``.

    Returns:
        Vector wipe result dictionary.
    """
    return wipe_vectors(args.vault)


def cmd_vector_derived_configure(args: argparse.Namespace) -> dict:
    """Configure optional derived proposition retrieval.

    Args:
        args: Parsed CLI arguments for ``mem vector derived configure``.

    Returns:
        Sanitized derived-memory configuration.
    """

    return configure_derived_memory(
        args.vault,
        mode=args.mode,
        provider=args.provider,
        model=args.model,
        max_memories_per_chunk=args.max_memories_per_chunk,
        max_memory_chars=args.max_memory_chars,
        allow_remote=args.allow_remote,
        remote_max_sensitivity=args.remote_max_sensitivity,
        base_url=args.base_url,
        endpoint=args.endpoint,
        api_version=args.api_version,
        timeout=args.timeout,
        json_mode=args.json_mode,
    )


def cmd_vector_derived_mode(args: argparse.Namespace) -> dict:
    """Change the derived retrieval mode and preserve provider settings."""

    return set_derived_memory_mode(args.vault, args.mode)


def cmd_vector_derived_disable(args: argparse.Namespace) -> dict:
    """Disable derived proposition retrieval."""

    return disable_derived_memory(args.vault)


def cmd_vector_derived_rebuild(args: argparse.Namespace) -> dict:
    """Build and publish derived propositions."""

    return rebuild_derived_memories(args.vault)


def cmd_vector_derived_check(args: argparse.Namespace) -> dict:
    """Check the derived proposition index."""

    return check_derived_memories(args.vault)


def cmd_vector_derived_stats(args: argparse.Namespace) -> dict:
    """Return derived proposition statistics."""

    return derived_memory_stats(args.vault)


def cmd_vector_derived_wipe(args: argparse.Namespace) -> dict:
    """Delete generated derived proposition indexes."""

    return wipe_derived_memories(args.vault)


def cmd_vector_model_install(args: argparse.Namespace) -> dict:
    """Install or verify a local embedding model.

    Args:
        args: Parsed CLI arguments for ``mem vector model install``.

    Returns:
        Model installation result dictionary.
    """
    return install_vector_model(args.model, output_path=args.output)


def cmd_obsidian_init(args: argparse.Namespace) -> dict:
    """Create the Obsidian view pack.

    Args:
        args: Parsed CLI arguments for ``mem obsidian init``.

    Returns:
        Obsidian init result.
    """
    return init_obsidian(args.vault, force=args.force, open_after=args.open_after)


def cmd_obsidian_rebuild(args: argparse.Namespace) -> dict:
    """Rebuild Obsidian views.

    Args:
        args: Parsed CLI arguments for ``mem obsidian rebuild-views``.

    Returns:
        Rebuild result.
    """
    return rebuild_obsidian_views(args.vault, force=args.force)


def cmd_obsidian_doctor(args: argparse.Namespace) -> dict:
    """Check managed Obsidian files and configuration.

    Args:
        args: Parsed CLI arguments for ``mem obsidian doctor``.

    Returns:
        Doctor result.
    """
    return obsidian_doctor(args.vault)


def cmd_obsidian_open(args: argparse.Namespace) -> dict:
    """Print or launch an Obsidian open URI.

    Args:
        args: Parsed CLI arguments for ``mem obsidian open``.

    Returns:
        URI result.
    """
    return obsidian_open_uri(args.vault, launch=args.launch)


def terminal_progress_sink(verbosity: int) -> Callable[[OperationEvent], None] | None:
    """Build a stderr progress renderer for CLI operations.

    Args:
        verbosity: Requested verbosity count.

    Returns:
        Progress callback, or ``None`` when progress is disabled.
    """

    if verbosity <= 0:
        return None

    def render(event: OperationEvent) -> None:
        """Render one content-free operation event.

        Args:
            event: Operation event to render.
        """

        count = ""
        if event.current is not None and event.total is not None:
            count = f" {event.current}/{event.total}"
        item_count = ""
        if event.items_current is not None and event.items_total is not None:
            item_count = f", items {event.items_current}/{event.items_total}"
        print(
            f"[{event.operation}{count}{item_count}] {event.phase}: {event.message} ({event.elapsed_ms} ms)",
            file=sys.stderr,
            flush=True,
        )

    return render


def print_human(result: dict) -> None:
    """Print a command result in a human-readable form.

    Args:
        result: Command result dictionary.
    """
    if result.get("kind") == "installer_plan":
        print_installer_plan(result)
        return
    if result.get("kind") == "installer_result":
        print_installer_result(result)
        return
    status = result.get("status")
    if status:
        print(f"status: {status}")
    if "path" in result:
        print(f"path: {result['path']}")
    if "patch_id" in result:
        print(f"patch_id: {result['patch_id']}")
    if "documents" in result:
        print(f"documents: {result['documents']}")
    if "checks" in result:
        for item in result["checks"]:
            print(f"- {item['status']} {item['code']}: {item['message']}")
    if "files" in result:
        for item in result["files"]:
            changed = item.get("action") or ("changed" if item.get("changed") else "unchanged")
            print(f"- {changed}: {item['path']}")
            if item.get("diff"):
                print(item["diff"])
    if "message" in result:
        print(result["message"])
    if "summary" in result and isinstance(result["summary"], dict):
        summary = ", ".join(f"{key}: {value}" for key, value in result["summary"].items())
        if summary:
            print(f"summary: {summary}")
    if "steps" in result:
        print("steps:")
        for item in result["steps"]:
            print(f"- {item}")
    if "example_commands" in result:
        print("example commands:")
        for item in result["example_commands"]:
            print(f"- {item}")
    if "results" in result:
        for item in result["results"]:
            item_type = item.get("type") or item.get("match", {}).get("mode", "result")
            title = item.get("title") or item.get("path", "")
            print(f"- {item['path']} [{item_type}] {title}")
            if item.get("snippet"):
                print(f"  {item['snippet']}")
    if "explain" in result and isinstance(result["explain"], dict):
        explanation = result["explain"]
        print("retrieval explanation:")
        retrieval = explanation.get("retrieval") or {}
        if retrieval:
            print(f"- strategy: {retrieval.get('strategy')}")
            print(f"- result limit: {retrieval.get('result_limit')}")
        index = explanation.get("index") or {}
        if index:
            print(f"- catalog before search: {index.get('catalog_status_before')}")
            print(f"- catalog rebuilt: {index.get('catalog_rebuilt')}")
            print(f"- vector before search: {index.get('vector_status_before')}")
            print(f"- vector rebuilt: {index.get('vector_rebuilt')}")
        candidates = explanation.get("candidates") or {}
        if candidates:
            counts = ", ".join(f"{key}={value}" for key, value in candidates.items())
            print(f"- candidates: {counts}")
        print_operation_timeline(explanation.get("operation"))
    if "operation" in result:
        print_operation_timeline(result.get("operation"))
    if "duplicate_entities" in result and result["duplicate_entities"]:
        print("duplicate entities:")
        for item in result["duplicate_entities"]:
            print(f"- {item['code']} ({item.get('confidence', 'unknown')}): {', '.join(item.get('paths', []))}")
    if "relationship_warnings" in result and result["relationship_warnings"]:
        print("relationship warnings:")
        for item in result["relationship_warnings"]:
            target = f" -> {item['target']}" if item.get("target") else ""
            print(f"- {item['code']} {item.get('path', '')}{target}: {item.get('message', '')}")
    for key in ["errors", "warnings"]:
        if result.get(key):
            print(f"{key}:")
            for item in result[key]:
                if isinstance(item, dict):
                    print(f"- {item.get('code', key)} {item.get('path', '')}: {item.get('message', item)}")
                else:
                    print(f"- {item}")


def print_operation_timeline(operation: object) -> None:
    """Print a collected operation timeline.

    Args:
        operation: Operation explanation dictionary.
    """

    if not isinstance(operation, dict):
        return
    timeline = operation.get("timeline")
    if not isinstance(timeline, list):
        return
    print(f"operation: {operation.get('operation')} ({operation.get('duration_ms')} ms)")
    for event in timeline:
        if not isinstance(event, dict):
            continue
        count = ""
        if event.get("current") is not None and event.get("total") is not None:
            count = f" {event['current']}/{event['total']}"
        item_count = ""
        if event.get("items_current") is not None and event.get("items_total") is not None:
            item_count = f", items {event['items_current']}/{event['items_total']}"
        print(f"- {event.get('status')} {event.get('phase')}{count}{item_count}: {event.get('message')}")


def print_installer_plan(result: dict) -> None:
    """Print a concise installer dry-run plan.

    Args:
        result: Installer plan dictionary.
    """

    print("Memory Store installer plan")
    print("No files were written.")
    for index, step in enumerate(result.get("steps", []), start=1):
        print(f"{index}. {step}")
    if result.get("example_commands"):
        print("Manual commands:")
        for item in result["example_commands"]:
            print(f"- {item}")


def print_installer_result(result: dict) -> None:
    """Print a concise installer result.

    Args:
        result: Installer result dictionary.
    """

    print(f"status: {result.get('status', 'ok')}")
    if result.get("vault"):
        print(f"vault: {result['vault']}")
    if result.get("message"):
        print(result["message"])
    if result.get("mode") and result.get("scope"):
        print(f"agent setup: {result['scope']} / {result['mode']}")
    files = result.get("files", [])
    if files:
        print("files:")
        for item in files:
            action = item.get("action") or ("changed" if item.get("changed") else "unchanged")
            print(f"- {action}: {item.get('path')}")


if __name__ == "__main__":
    raise SystemExit(main())
