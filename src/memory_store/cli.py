from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .doctor import run_doctor
from .graph import rebuild_graph
from .indexer import check_index, rebuild_index
from .ingestion import ingest_source
from .mcp_server import serve_stdio
from .patches import apply_patch, create_patch, validate_patch
from .retrieval import read_page, search
from .scaffold import scaffold_vault
from .setup import setup_agent, wizard_dry_run
from .validate import validate_vault
from .vectors import rebuild_vectors


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 2
    try:
        result = args.func(args)
    except Exception as exc:  # noqa: BLE001 - CLI should report actionable failures
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if isinstance(result, dict):
        if args.__dict__.get("json", False):
            print(json.dumps(result, indent=2))
        else:
            print_human(result)
        return 0 if result.get("status") in {None, "ok", "pass", "disabled", "approval_required"} else 1
    return int(result or 0)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mem")
    sub = parser.add_subparsers(dest="command")

    init = sub.add_parser("init", help="Scaffold a new memory vault.")
    init.add_argument("--profile", default="general", choices=["general", "personal", "work", "client", "research"])
    init.add_argument("--path", required=True)
    init.add_argument("--name")
    init.add_argument("--scope", help="Optional vault scope identifier. Defaults to the selected profile scope.")
    init.add_argument("--no-git", action="store_true")
    init.add_argument("--no-hooks", action="store_true")
    init.add_argument("--initial-commit", action="store_true")
    init.set_defaults(func=cmd_init)

    validate = sub.add_parser("validate", help="Validate vault structure and memory files.")
    validate.add_argument("--vault", default=".")
    validate.add_argument("--changed-only", action="store_true")
    validate.add_argument("--strict", action="store_true")
    validate.add_argument("--json", action="store_true")
    validate.set_defaults(func=cmd_validate)

    audit = sub.add_parser("audit", help="Run broader safety checks.")
    audit.add_argument("--vault", default=".")
    audit.add_argument("--json", action="store_true")
    audit.set_defaults(func=cmd_audit)

    doctor = sub.add_parser("doctor", help="Explain local memory readiness.")
    doctor.add_argument("--vault", default=".")
    doctor.add_argument("--offline", action="store_true")
    doctor.add_argument("--agent", choices=["claude", "codex", "opencode", "pi"])
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=cmd_doctor)

    setup = sub.add_parser("setup", help="Setup helpers.")
    setup_sub = setup.add_subparsers(dest="setup_command", required=True)
    wizard = setup_sub.add_parser("wizard", help="Preview guided setup.")
    wizard.add_argument("--vault", default=".")
    wizard.add_argument("--dry-run", action="store_true", default=True)
    wizard.add_argument("--json", action="store_true")
    wizard.set_defaults(func=cmd_setup_wizard)
    agent = setup_sub.add_parser("agent", help="Generate agent integration files.")
    agent.add_argument("agent", choices=["claude", "codex", "opencode", "pi", "all"])
    agent.add_argument("--vault", default=".")
    agent.add_argument("--mode", default="cli", choices=["cli", "mcp", "mcp-adapter"])
    agent.add_argument("--scope", default="project", choices=["project", "user"])
    agent.add_argument("--dry-run", action="store_true")
    agent.add_argument("--force", action="store_true")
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
    search_cmd.add_argument("--mode", default="auto")
    search_cmd.add_argument("--limit", type=int)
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
    rebuild.add_argument("--json", action="store_true")
    rebuild.set_defaults(func=cmd_index_rebuild)
    check = index_sub.add_parser("check")
    check.add_argument("--vault", default=".")
    check.add_argument("--json", action="store_true")
    check.set_defaults(func=cmd_index_check)

    propose = sub.add_parser("propose", help="Create a proposed patch directory.")
    propose.add_argument("--vault", default=".")
    propose.add_argument("--summary", required=True)
    propose.add_argument("--source", action="append", default=[])
    propose.add_argument("--diff-file")
    propose.add_argument("--rationale-file")
    propose.add_argument("--risk-level", default="medium")
    propose.add_argument("--json", action="store_true")
    propose.set_defaults(func=cmd_propose)

    vp = sub.add_parser("validate-patch", help="Validate a proposed patch.")
    vp.add_argument("patch_id")
    vp.add_argument("--vault", default=".")
    vp.add_argument("--json", action="store_true")
    vp.set_defaults(func=cmd_validate_patch)

    ap = sub.add_parser("apply-patch", help="Apply a validated patch.")
    ap.add_argument("patch_id")
    ap.add_argument("--vault", default=".")
    ap.add_argument("--no-branch", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.set_defaults(func=cmd_apply_patch)

    graph = sub.add_parser("graph", help="Graph operations.")
    graph_sub = graph.add_subparsers(dest="graph_command", required=True)
    graph_rebuild = graph_sub.add_parser("rebuild")
    graph_rebuild.add_argument("--vault", default=".")
    graph_rebuild.add_argument("--json", action="store_true")
    graph_rebuild.set_defaults(func=lambda args: rebuild_graph(args.vault))

    vector = sub.add_parser("vector", help="Vector operations.")
    vector_sub = vector.add_subparsers(dest="vector_command", required=True)
    vector_rebuild = vector_sub.add_parser("rebuild")
    vector_rebuild.add_argument("--vault", default=".")
    vector_rebuild.add_argument("--json", action="store_true")
    vector_rebuild.set_defaults(func=lambda args: rebuild_vectors(args.vault))

    mcp = sub.add_parser("mcp", help="MCP server operations.")
    mcp_sub = mcp.add_subparsers(dest="mcp_command", required=True)
    mcp_serve = mcp_sub.add_parser("serve", help="Run local MCP server.")
    mcp_serve.add_argument("--vault", default=".")
    mcp_serve.add_argument("--scope")
    mcp_serve.add_argument("--transport", default="stdio", choices=["stdio"])
    mcp_serve.add_argument("--tool-profile", default="minimal", choices=["minimal", "standard", "full", "proxy"])
    mcp_serve.set_defaults(func=cmd_mcp_serve)
    return parser


def cmd_init(args: argparse.Namespace) -> dict:
    path = scaffold_vault(
        args.path,
        args.profile,
        name=args.name,
        scope=args.scope,
        init_git=not args.no_git,
        install_git_hooks=not args.no_hooks,
        initial_commit=args.initial_commit,
    )
    return {"status": "ok", "path": str(path)}


def cmd_validate(args: argparse.Namespace) -> dict:
    return validate_vault(args.vault, changed_only=args.changed_only, strict=args.strict)


def cmd_audit(args: argparse.Namespace) -> dict:
    return validate_vault(args.vault, strict=True)


def cmd_doctor(args: argparse.Namespace) -> dict:
    return run_doctor(args.vault, offline=args.offline, agent=args.agent)


def cmd_setup_wizard(args: argparse.Namespace) -> dict:
    return wizard_dry_run(args.vault)


def cmd_setup_agent(args: argparse.Namespace) -> dict:
    return setup_agent(args.vault, args.agent, mode=args.mode, scope=args.scope, dry_run=args.dry_run, force=args.force)


def cmd_ingest(args: argparse.Namespace) -> dict:
    return ingest_source(args.vault, args.source, args.source_type, title=args.title, create_candidate=args.candidate)


def cmd_search(args: argparse.Namespace) -> dict:
    return search(args.vault, args.query, mode=args.mode, limit=args.limit)


def cmd_read(args: argparse.Namespace) -> dict:
    return read_page(args.vault, args.path)


def cmd_index_rebuild(args: argparse.Namespace) -> dict:
    return rebuild_index(args.vault)


def cmd_index_check(args: argparse.Namespace) -> dict:
    return check_index(args.vault)


def cmd_propose(args: argparse.Namespace) -> dict:
    diff_text = Path(args.diff_file).read_text(encoding="utf-8") if args.diff_file else ""
    rationale = Path(args.rationale_file).read_text(encoding="utf-8") if args.rationale_file else ""
    return create_patch(args.vault, args.summary, sources=args.source, diff_text=diff_text, rationale=rationale, risk_level=args.risk_level)


def cmd_validate_patch(args: argparse.Namespace) -> dict:
    return validate_patch(args.vault, args.patch_id)


def cmd_apply_patch(args: argparse.Namespace) -> dict:
    return apply_patch(args.vault, args.patch_id, create_branch=not args.no_branch)


def cmd_mcp_serve(args: argparse.Namespace) -> int:
    return serve_stdio(args.vault, scope=args.scope, tool_profile=args.tool_profile)


def print_human(result: dict) -> None:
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
            changed = "changed" if item.get("changed") else "unchanged"
            print(f"- {changed}: {item['path']}")
            if item.get("diff"):
                print(item["diff"])
    if "results" in result:
        for item in result["results"]:
            print(f"- {item['path']} [{item['type']}] {item['title']}")
            if item.get("snippet"):
                print(f"  {item['snippet']}")
    for key in ["errors", "warnings"]:
        if result.get(key):
            print(f"{key}:")
            for item in result[key]:
                if isinstance(item, dict):
                    print(f"- {item.get('code', key)} {item.get('path', '')}: {item.get('message', item)}")
                else:
                    print(f"- {item}")


if __name__ == "__main__":
    raise SystemExit(main())
