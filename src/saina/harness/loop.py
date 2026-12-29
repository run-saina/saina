"""In-process Graph + Loop orchestrator (`Loop` and high-level `Harness`).

Zero required HTTP daemon: connects `GraphStore`, `ModelAdapter`, `WorkerAdapter`,
and `LocalSnapshotManager` directly in-process with atomic disk persistence so the
visualizer (`saina harness ui`) or static exporter (`saina harness export`) can
inspect live or finished runs at any time.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import inspect
import json
from pathlib import Path
import time
from typing import Any

from .packets import compile_worker_packet
from .planner import run_planner_turn
from .scanner import format_workspace_tree, scan_workspace
from .store import GraphStore
from .types import ModelAdapter, Receipt, RunResult, WorkerAdapter
from .workers import LocalSnapshotManager


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


class Loop:
    """Thin in-process DAG scheduler looping Stateless Planner -> Parallel/Sequential Workers -> Receipt Pool."""

    def __init__(
        self,
        *,
        store: GraphStore,
        model: ModelAdapter,
        worker: WorkerAdapter,
        workspace: Path | str,
        snapshots: Any | None = None,
        reasoning_effort: str = "high",
        max_turns: int | None = None,
        max_parallel: int | None = None,
        thinking_by_scope: dict[str, str] | None = None,
        max_consecutive_planner_errors: int = 2,
    ) -> None:
        self.store = store
        self.model = model
        self.worker = worker
        if snapshots is None:
            self.workspace = Path(workspace).expanduser().resolve()
            self.snapshots: Any = LocalSnapshotManager(
                self.workspace,
                self.store.dir / "snapshots",
                exclude_paths=[self.store.dir],
            )
        else:
            self.workspace = Path(str(workspace))
            self.snapshots = snapshots
        self.reasoning_effort = reasoning_effort
        self.max_turns = max_turns
        self.max_parallel = max_parallel
        self.thinking_by_scope = dict(thinking_by_scope) if thinking_by_scope is not None else None
        self.max_consecutive_planner_errors = max(1, int(max_consecutive_planner_errors))

    async def run(self) -> RunResult:
        t0 = time.perf_counter()
        packets_dir = self.store.dir / "packets"
        packets_dir.mkdir(parents=True, exist_ok=True)

        known_baseline_files = sorted(self.store.workspace_files.keys())
        await _maybe_await(self.snapshots.snapshot("snap_001"))
        active_snap = "snap_001"
        snap_seq = 1

        planner_calls: list[dict[str, Any]] = []
        worker_logs: list[dict[str, Any]] = []
        frontier_batches: list[dict[str, Any]] = []
        known_workers: set[str] = set()
        worker_seq = 0
        rollbacks = 0
        prev_inv_errors: list[str] | None = None
        consecutive_errors = 0

        turn_idx = 0
        while self.max_turns is None or turn_idx < self.max_turns:
            turn_idx += 1
            # Consume any live human steering messages written to `<state_dir>/steer.jsonl`
            self.store.consume_steer_inbox()

            # 1. Stateless Graph Planner turn
            pt = await run_planner_turn(
                self.store,
                self.model,
                reasoning_effort=self.reasoning_effort,
                prev_invariant_errors=prev_inv_errors,
            )
            planner_calls.append(
                {
                    "turn": turn_idx,
                    "ok": pt["ok"],
                    "cost_usd": pt["cost_usd"],
                    "input_tokens": pt["input_tokens"],
                    "cache_tokens": pt.get("cache_tokens", 0),
                    "output_tokens": pt["output_tokens"],
                    "elapsed_s": pt["elapsed_s"],
                    "fallback_effort_used": pt.get("fallback_effort_used"),
                    "effective_outcome": (pt.get("patch_result") or {}).get("effective_outcome"),
                    "invariant_errors": (pt.get("patch_result") or {}).get("invariant_errors") or [],
                    "error": pt.get("error"),
                }
            )
            if not pt["ok"]:
                consecutive_errors += 1
                prev_inv_errors = [f"Previous Graph Planner turn failed ({pt.get('error')}); emit valid JSON patch."]
                if consecutive_errors >= self.max_consecutive_planner_errors:
                    break
                continue
            consecutive_errors = 0

            pr = pt["patch_result"]
            outcome = pr["effective_outcome"]
            prev_inv_errors = pr.get("invariant_errors") or None

            if outcome in ("verified", "stop_unresolved"):
                break
            if outcome == "blocked_finish":
                continue
            if outcome == "rollback":
                rollbacks += 1
                target_snap = pr.get("rollback_snapshot_id") or "snap_001"
                if target_snap in self.snapshots.manifests:
                    await _maybe_await(self.snapshots.rollback(target_snap))
                    active_snap = target_snap

            # 2. Fetch runnable Action DAG frontier
            frontier = self.store.get_frontier(max_parallel=self.max_parallel)
            actions = frontier.get("actions") or []
            mode = frontier.get("mode") or "empty"
            if self.thinking_by_scope:
                for act in actions:
                    override_t = self.thinking_by_scope.get(str(act.get("tool_scope") or ""))
                    if override_t:
                        act["thinking"] = override_t
            if not actions:
                prev_inv_errors = (prev_inv_errors or []) + [
                    "No open runnable actions in DAG frontier; add concrete actions or verify and finish."
                ]
                continue

            frontier_batches.append(
                {
                    "turn": turn_idx,
                    "mode": mode,
                    "actions": [{"id": a["id"], "scope": a["tool_scope"], "thinking": a["thinking"]} for a in actions],
                }
            )

            graph_now = self.store.get_state_payload()["graph"]
            base_files = sorted((self.snapshots.manifests.get("snap_001") or {}).keys())
            cur_diff = self.snapshots.diff("snap_001", active_snap)
            baseline_snap_path = self.snapshots.snapshot_path("snap_001")

            async def exec_one(act: dict[str, Any]) -> Receipt:
                nonlocal worker_seq
                worker_seq += 1
                smode = str(act.get("session_mode") or "fresh")
                use_continue = False
                if act["tool_scope"] == "read_write" and smode.startswith("continue:"):
                    cand = smode.split(":", 1)[1].strip()
                    if cand in known_workers:
                        worker_id = cand
                        use_continue = True
                    else:
                        worker_id = f"worker_{worker_seq:02d}_{act['id']}"
                else:
                    worker_id = f"worker_{worker_seq:02d}_{act['id']}"

                ref_recs: list[dict[str, Any]] = []
                for rid in act.get("context_receipt_ids") or []:
                    rec_obj = self.store.get_receipt(str(rid))
                    if rec_obj is not None:
                        ref_recs.append(rec_obj)

                packet = compile_worker_packet(
                    act,
                    graph_now,
                    ref_recs,
                    is_continue=use_continue,
                    workspace_path=self.workspace,
                    baseline_snapshot_path=baseline_snap_path,
                    baseline_files=base_files,
                    worker_added_files=cur_diff.added,
                )
                packet_path = packets_dir / f"turn{turn_idx:02d}_{worker_id}_{act['tool_scope']}.md"
                packet_path.write_text(packet, encoding="utf-8")

                receipt = await self.worker.execute(
                    action=act,
                    worker_id=worker_id,
                    packet=packet,
                    packet_path=packet_path,
                    workspace=self.workspace,
                    use_continue=use_continue,
                    known_baseline_files=known_baseline_files,
                )
                known_workers.add(worker_id)
                return receipt

            # 3. Execute frontier (parallel for read_only/blind_verify; exclusive sequential for read_write)
            if mode == "parallel" and len(actions) > 1:
                receipts = list(await asyncio.gather(*(exec_one(a) for a in actions)))
            else:
                receipts = [await exec_one(actions[0])]

            # 4. Snapshot check, read-only enforcement, diff capture, and pool receipts into GraphStore
            snap_seq += 1
            post_snap = f"snap_{snap_seq:03d}"
            await _maybe_await(self.snapshots.snapshot(post_snap))
            batch_diff = self.snapshots.diff(active_snap, post_snap)
            base_diff = self.snapshots.diff("snap_001", post_snap)
            batch_mutated = batch_diff.mutated

            all_read_safe = all(a["tool_scope"] in ("read_only", "blind_verify") for a in actions)
            code_diff = ""
            if all_read_safe and batch_mutated:
                await _maybe_await(self.snapshots.rollback(active_snap))
                batch_mutated = False
            elif not all_read_safe:
                active_snap = post_snap
                code_diff = await _maybe_await(
                    self.snapshots.code_diff("snap_001", base_diff.modified + base_diff.added)
                )

            for rec in receipts:
                is_writer = rec.tool_scope == "read_write"
                rec.snapshot_id = active_snap
                rec.workspace_mutated = bool(batch_mutated and is_writer)
                if is_writer:
                    rec.modified_files = list(base_diff.modified)
                    rec.added_files = list(base_diff.added)
                    rec.diff_summary = base_diff.summary()
                    rec.code_diff = code_diff
                stored = self.store.add_receipt(rec)
                worker_logs.append(
                    {k: v for k, v in stored.items() if k not in ("summary", "tool_receipts", "code_diff")}
                )

        # Finalize telemetry & Mechanism Fidelity Report
        fg = self.store.to_dict()
        t1_path = self.store.dir / "phase_snapshots" / "turn_01.json"
        t1_conds = len(json.loads(t1_path.read_text(encoding="utf-8"))["conditions"]) if t1_path.is_file() else 0

        final_conds = fg["conditions"]
        hyps = [f for f in fg["facts"].values() if f.get("type") == "predicted"]
        obs = [f for f in fg["facts"].values() if f.get("type") == "observed"]
        blind_workers = [w for w in worker_logs if w.get("tool_scope") == "blind_verify"]
        planner_cost = sum(float(c.get("cost_usd") or 0.0) for c in planner_calls)
        worker_cost = sum(float(w.get("cost_usd") or 0.0) for w in worker_logs)
        tot_in = sum(int(w.get("input_tokens") or 0) for w in worker_logs)
        tot_cache = sum(int(w.get("cache_tokens") or 0) for w in worker_logs)
        kv_pct = round(100.0 * tot_cache / tot_in, 1) if tot_in > 0 else 0.0
        p_in = sum(int(c.get("input_tokens") or 0) for c in planner_calls)
        p_cache = sum(int(c.get("cache_tokens") or 0) for c in planner_calls)
        planner_kv_pct = round(100.0 * p_cache / p_in, 1) if p_in > 0 else 0.0

        conn = fg.get("connectivity") or {}
        confs = list((fg.get("conflicts") or {}).values())
        fidelity = {
            "planner_turns": len(planner_calls),
            "t0_conditions": t1_conds,
            "final_conditions": len(final_conds),
            "hierarchical_sub_conditions": sum(
                1 for c in final_conds.values() if c.get("parent_id") not in (None, "", "g1")
            ),
            "conditions_verified": sum(1 for c in final_conds.values() if c.get("status") == "satisfied"),
            "observed_facts": len(obs),
            "pointer_grounded_facts": sum(1 for f in obs if f.get("pointers")),
            "hypotheses_total": len(hyps),
            "hypotheses_falsified": sum(1 for h in hyps if h.get("status") == "falsified"),
            "hypothesis_depends_on_edges": sum(len(h.get("depends_on") or []) for h in hyps),
            "conflicts_total": len(confs),
            "conflicts_resolved": sum(1 for x in confs if x.get("status") == "resolved"),
            "total_non_root_nodes": int(conn.get("total_non_root_nodes", 0)),
            "connected_nodes": int(conn.get("connected_nodes", 0)),
            "orphan_nodes": int(conn.get("orphan_nodes", 0)),
            "max_tree_depth": int(conn.get("max_tree_depth", 0)),
            "workers_total": len(worker_logs),
            "parallel_frontiers_run": sum(1 for b in frontier_batches if b["mode"] == "parallel"),
            "blind_verify_workers_run": len(blind_workers),
            "blind_verify_workers_with_exec_cmds": sum(1 for w in blind_workers if int(w.get("tool_calls") or 0) >= 1),
            "blind_verify_workers_complete": sum(1 for w in blind_workers if bool(w.get("complete"))),
            "code_invariant_blocks": len(fg.get("invariant_blocks") or []),
            "rollbacks": rollbacks,
        }
        elapsed_s = round(time.perf_counter() - t0, 2)
        telemetry = {
            "goal_status": fg["goal_status"],
            "planner_cost_usd": round(planner_cost, 6),
            "worker_cost_usd": round(worker_cost, 6),
            "total_cost_usd": round(planner_cost + worker_cost, 6),
            "planner_kv_cache_pct": planner_kv_pct,
            "worker_kv_cache_pct": kv_pct,
            "elapsed_s": elapsed_s,
            "mechanism_fidelity": fidelity,
            "frontier_batches": frontier_batches,
            "planner_calls": planner_calls,
            "workers": worker_logs,
        }
        (self.store.dir / "harness_telemetry.json").write_text(
            json.dumps(telemetry, indent=2) + "\n", encoding="utf-8"
        )

        return RunResult(
            goal_status=str(fg["goal_status"]),
            turns=int(fg["turn"]),
            write_revision=int(fg["latest_write_revision"]),
            state_dir=self.store.dir,
            planner_cost_usd=round(planner_cost, 6),
            worker_cost_usd=round(worker_cost, 6),
            total_cost_usd=round(planner_cost + worker_cost, 6),
            worker_kv_cache_pct=kv_pct,
            elapsed_s=elapsed_s,
            connectivity={k: int(v) for k, v in conn.items()},
            mechanism_fidelity=fidelity,
            telemetry=telemetry,
        )


class Harness:
    """High-level ergonomic entrypoint for running the Saina Graph + Loop harness in-process."""

    def __init__(
        self,
        *,
        model: ModelAdapter,
        worker: WorkerAdapter,
        workspace: Path | str = ".",
        state_dir: Path | str | None = None,
        reasoning_effort: str = "high",
        max_turns: int | None = None,
        max_parallel: int | None = None,
        thinking_by_scope: dict[str, str] | None = None,
    ) -> None:
        self.model = model
        self.worker = worker
        self.workspace = Path(workspace).expanduser().resolve()
        self.state_dir = Path(state_dir).expanduser().resolve() if state_dir else None
        self.reasoning_effort = reasoning_effort
        self.max_turns = max_turns
        self.max_parallel = max_parallel
        self.thinking_by_scope = dict(thinking_by_scope) if thinking_by_scope is not None else None

    def _resolve_state_dir(self) -> Path:
        if self.state_dir is not None:
            return self.state_dir
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        return self.workspace / ".saina-runs" / f"run-{stamp}"

    async def run(self, goal: str) -> RunResult:
        state_dir = self._resolve_state_dir()
        state_dir.mkdir(parents=True, exist_ok=True)
        ws_graph = scan_workspace(self.workspace)
        ws_tree = format_workspace_tree(ws_graph)
        (state_dir / "workspace_graph_t0.json").write_text(json.dumps(ws_graph, indent=2) + "\n", encoding="utf-8")

        store = GraphStore(
            state_dir,
            goal,
            workspace_tree=ws_tree,
            workspace_graph=ws_graph,
        )
        loop = Loop(
            store=store,
            model=self.model,
            worker=self.worker,
            workspace=self.workspace,
            reasoning_effort=self.reasoning_effort,
            max_turns=self.max_turns,
            max_parallel=self.max_parallel,
            thinking_by_scope=self.thinking_by_scope,
        )
        return await loop.run()

    def run_sync(self, goal: str) -> RunResult:
        return asyncio.run(self.run(goal))
