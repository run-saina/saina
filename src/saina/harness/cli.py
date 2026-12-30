"""CLI subcommands for `saina harness` (`ui`, `export`, `steer`, `scan`, `run`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .dataset import export_dataset
from .loop import Harness
from .models import OpenAICompatibleModel
from .scanner import format_workspace_tree, scan_workspace
from .ui import append_steer, export_html, serve_ui
from .workers import PiWorker


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="saina harness",
        description="Graph-backed epistemic harness SDK: run, scan, steer, visualize, and export traces.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_ui = sub.add_parser("ui", help="Start the live desktop + mobile Reasoning Graph Visualizer")
    p_ui.add_argument("roots", nargs="*", default=["."], help="Directories to scan for harness runs (default: .)")
    p_ui.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_ui.add_argument("--port", type=int, default=8878, help="Bind port (default: 8878)")

    p_exp = sub.add_parser("export", help="Export a single-file self-contained offline HTML trace")
    p_exp.add_argument("session_dir", help="Path to a harness run directory containing state.json")
    p_exp.add_argument("-o", "--output", default="trace.html", help="Output HTML file path (default: trace.html)")

    p_ds = sub.add_parser("dataset", help="Export 4-role ChatML SFT dataset JSONL from completed runs")
    p_ds.add_argument("roots", nargs="+", help="Run directories to scan")
    p_ds.add_argument("-o", "--output", default="saina_harness_sft.jsonl", help="Output JSONL path")
    p_ds.add_argument("--include-failed", action="store_true", help="Include non-passing runs (default: passing only)")
    p_ds.add_argument("--allow-unverified", action="store_true", help="Include runs whose goal_status != verified")

    p_steer = sub.add_parser("steer", help="Queue a live steering command into <session_dir>/steer.jsonl")
    p_steer.add_argument("session_dir", help="Path to a harness run directory")
    grp = p_steer.add_mutually_exclusive_group(required=True)
    grp.add_argument("--add-condition", metavar="TEXT", help="Add a human constraint/condition node")
    grp.add_argument("--challenge-fact", metavar="ID", help="Falsify an existing fact or hypothesis ID")
    grp.add_argument("--mark-advisory", metavar="ID", help="Downgrade a blocking conflict ID to advisory")
    p_steer.add_argument("--parent-id", default="g1", help="Parent node ID for --add-condition (default: g1)")

    p_scan = sub.add_parser("scan", help="Run the deterministic t=0 workspace file & call-stack scanner")
    p_scan.add_argument("workspace", nargs="?", default=".", help="Workspace directory to scan (default: .)")
    p_scan.add_argument("--json", action="store_true", help="Emit full JSON workspace graph")

    p_run = sub.add_parser("run", help="Run the in-process Saina Harness against a workspace")
    goal_grp = p_run.add_mutually_exclusive_group(required=True)
    goal_grp.add_argument("--goal", help="Goal / task specification string")
    goal_grp.add_argument("--goal-file", help="Path to a file containing the task specification")
    p_run.add_argument("--workspace", default=".", help="Target workspace directory (default: .)")
    p_run.add_argument("--state-dir", default=None, help="Directory for graph state, receipts, and snapshots")
    p_run.add_argument("--model", required=True, help="Planner model ID (OpenAI-compatible / OpenRouter)")
    p_run.add_argument("--base-url", default="https://openrouter.ai/api/v1", help="OpenAI-compatible API base URL")
    p_run.add_argument("--worker-model", default=None, help="Worker model (provider/model for PiWorker)")
    p_run.add_argument("--effort", default="high", choices=["off", "low", "medium", "high"], help="Planner reasoning effort (default: high)")
    p_run.add_argument("--max-turns", type=int, default=None, help="Optional maximum planner turns (default: uncapped)")

    args = parser.parse_args(argv)

    if args.subcommand == "ui":
        serve_ui(args.roots, host=args.host, port=args.port, block=True)
        return 0

    if args.subcommand == "export":
        out = export_html(args.session_dir, args.output)
        print(f"Exported offline trace to {out}")
        return 0

    if args.subcommand == "dataset":
        stats = export_dataset(
            args.roots,
            args.output,
            only_passing=not args.include_failed,
            require_verified=not args.allow_unverified,
        )
        print(json.dumps(stats, indent=2))
        return 0

    if args.subcommand == "steer":
        if args.add_condition:
            payload = {"op": "add_condition", "text": args.add_condition, "parent_id": args.parent_id}
        elif args.challenge_fact:
            payload = {"op": "challenge_fact", "id": args.challenge_fact}
        else:
            payload = {"op": "mark_conflict_advisory", "id": args.mark_advisory}
        inbox = append_steer(args.session_dir, payload)
        print(f"Queued steer command to {inbox}: {json.dumps(payload)}")
        return 0

    if args.subcommand == "scan":
        wg = scan_workspace(args.workspace)
        if args.json:
            print(json.dumps(wg, indent=2))
        else:
            print(
                f"Workspace: {Path(args.workspace).expanduser().resolve()} | "
                f"files={wg['total_files']} | file_links={len(wg['file_links'])} | "
                f"call_edges={len(wg['call_edges'])} | uncalled_public_symbols={len(wg['uncalled_public_symbols'])}"
            )
            print(format_workspace_tree(wg))
        return 0

    if args.subcommand == "run":
        goal = Path(args.goal_file).read_text(encoding="utf-8") if args.goal_file else str(args.goal)
        model = OpenAICompatibleModel(args.model, base_url=args.base_url)
        worker = PiWorker(model=args.worker_model or args.model)
        harness = Harness(
            model=model,
            worker=worker,
            workspace=args.workspace,
            state_dir=args.state_dir,
            reasoning_effort=args.effort,
            max_turns=args.max_turns,
        )
        result = harness.run_sync(goal)
        print(
            json.dumps(
                {
                    "goal_status": result.goal_status,
                    "turns": result.turns,
                    "write_revision": result.write_revision,
                    "state_dir": str(result.state_dir),
                    "total_cost_usd": result.total_cost_usd,
                    "worker_kv_cache_pct": result.worker_kv_cache_pct,
                    "elapsed_s": result.elapsed_s,
                    "connectivity": result.connectivity,
                },
                indent=2,
            )
        )
        return 0 if result.goal_status == "verified" else 1

    print(f"Unknown subcommand: {args.subcommand}", file=sys.stderr)
    return 2
