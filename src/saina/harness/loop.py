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
from .routing import RoutingPolicy, SingleWorkerMonitor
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
        seeds = [self.store.receipts[rid] for rid in self.store.seed_ids]
        if seeds:
            if not {"snap_001", "snap_002"} <= self.snapshots.manifests.keys():
                raise ValueError("Seeded runs require their original pre- and post-worker snapshots")
            active_snap, snap_seq = "snap_002", 2
        else:
            await _maybe_await(self.snapshots.snapshot("snap_001"))
            active_snap, snap_seq = "snap_001", 1

        planner_calls: list[dict[str, Any]] = []
        def worker_metrics(record: dict[str, Any]) -> dict[str, Any]:
            return {k: v for k, v in record.items() if k not in ("summary", "tool_receipts", "code_diff", "trajectory")}

        worker_logs = [worker_metrics(seed) for seed in seeds]
        frontier_batches: list[dict[str, Any]] = []
        known_workers: set[str] = set()
        worker_seq = len(seeds)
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
                    self.store.record_rollback(target_snap, self.snapshots.diff("snap_001", target_snap))
                else:
                    raise ValueError(f"Unknown rollback snapshot: {target_snap}")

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
                    self.snapshots.code_diff("snap_001", base_diff.modified + base_diff.added + base_diff.deleted)
                )

            for rec in receipts:
                is_writer = rec.tool_scope == "read_write"
                rec.snapshot_id = active_snap
                rec.workspace_mutated = bool(batch_mutated and is_writer)
                if is_writer:
                    rec.modified_files = list(base_diff.modified)
                    rec.added_files = list(base_diff.added)
                    rec.deleted_files = list(base_diff.deleted)
                    rec.diff_summary = base_diff.summary()
                    rec.code_diff = code_diff
                stored = self.store.add_receipt(rec)
                worker_logs.append(worker_metrics(stored))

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
            "conflicts_downgraded_by_planner": len(fg.get("conflicts_downgraded_by_planner") or []),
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
            final_summary=self.store.final_summary,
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
        routing_policy: RoutingPolicy | None = None,
        snapshot_factory: Any = LocalSnapshotManager,
        reasoning_effort: str = "high",
        max_turns: int | None = None,
        max_parallel: int | None = None,
        thinking_by_scope: dict[str, str] | None = None,
    ) -> None:
        self.model = model
        self.worker = worker
        self.workspace = Path(workspace).expanduser().resolve()
        self.routing_policy = routing_policy or RoutingPolicy()
        self.snapshot_factory = snapshot_factory
        self.store: GraphStore | None = None
        self.state_dir = Path(state_dir).expanduser().resolve() if state_dir else None
        self.reasoning_effort = reasoning_effort
        self.max_turns = max_turns
        self.max_parallel = max_parallel
        self.thinking_by_scope = dict(thinking_by_scope) if thinking_by_scope is not None else None

    def _resolve_state_dir(self) -> Path:
        if self.state_dir is not None:
            return self.state_dir
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        return self.workspace / ".saina-runs" / f"run-{stamp}"

    def _scan(self, state_dir: Path) -> dict[str, Any]:
        state_dir.mkdir(parents=True, exist_ok=True)
        graph = scan_workspace(self.workspace, exclude=state_dir)
        (state_dir / "workspace_graph_t0.json").write_text(json.dumps(graph, indent=2) + "\n", encoding="utf-8")
        return graph

    def prepare_baseline(self) -> LocalSnapshotManager:
        """Capture the workspace graph and rollback point before an external or managed single worker."""
        state = self._resolve_state_dir()
        snapshots = self.snapshot_factory(self.workspace, state / "snapshots", exclude_paths=[state])
        if snapshots.snapshot_path("snap_001").exists() or (state / "state.json").exists():
            raise FileExistsError("Single workers require a fresh run directory")
        snapshots.workspace_graph = self._scan(state)
        snapshots.snapshot("snap_001", strict=True)
        return snapshots

    async def dispatch(self, goal: str, context: dict[str, Any]) -> RunResult | Receipt | None:
        """Opt-in routing. The caller owns the chat response when the policy selects chat."""
        route = self.routing_policy.route(goal, context)
        if route == "chat":
            self.store = None
            return None
        if route == "harness":
            return await self.run(goal)
        if route != "single_worker":
            raise ValueError(f"Unknown route: {route}")
        return await self.run_single(goal, read_only=context.get("read_only") is not False)

    async def run_single(self, goal: str, *, read_only: bool = True) -> Receipt | RunResult:
        """Execute a bounded task, promoting to the full loop on an objective trigger."""
        self.store = None
        baseline = self.prepare_baseline()
        state = baseline.snapshots_dir.parent
        graph = baseline.workspace_graph
        assert graph is not None
        scope = "read_only" if read_only else "read_write"
        monitor = SingleWorkerMonitor(self.routing_policy, baseline, graph, not read_only)
        packet = monitor.packet(goal, getattr(self.worker, "escalation_command", None))
        path = state / "packets" / "single_worker.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text(packet, encoding="utf-8")
        action = dict(id="initial", tool_scope=scope, title="Inspect workspace" if read_only else "Edit workspace",
                      instruction=goal, thinking=(self.thinking_by_scope or {}).get(scope, "low" if read_only else "high"))
        kwargs = dict(action=action, worker_id="worker_01_initial", packet=packet, packet_path=path,
                      workspace=self.workspace, use_continue=False, known_baseline_files=sorted(graph["files"]))
        try:
            live = getattr(self.worker, "execute_single", None)
            receipt: Receipt = await live(monitor=monitor, **kwargs) if live else await self.worker.execute(**kwargs)
        except BaseException:
            if read_only and baseline.changed_since_baseline():
                baseline.rollback("snap_001")
            raise
        receipt.action_id, receipt.worker_id, receipt.tool_scope = "initial", "worker_01_initial", scope
        changed = baseline.changed_since_baseline()
        if read_only and changed:
            baseline.rollback("snap_001")
            raise PermissionError("The read-only single worker changed files. Restored snap_001.")
        monitor.finish(receipt, changed)
        if monitor.should_escalate:
            return await self.escalate_from_receipt(goal, receipt, baseline)
        if changed:
            baseline.snapshot("snap_002", strict=True)
            self._attach_diff(receipt, baseline)
        else:
            receipt.snapshot_id = "snap_001"
        receipt.status = "completed" if receipt.complete else "incomplete"
        (state / "single.json").write_text(json.dumps(receipt.to_dict(), indent=2) + "\n", encoding="utf-8")
        return receipt

    @staticmethod
    def _attach_diff(receipt: Receipt, snapshots: LocalSnapshotManager) -> None:
        diff = snapshots.diff("snap_001", "snap_002")
        if diff.mutated and receipt.tool_scope != "read_write":
            raise ValueError("A read-only handoff cannot carry edits")
        receipt.snapshot_id = "snap_002"
        receipt.workspace_mutated = diff.mutated
        receipt.modified_files, receipt.added_files, receipt.deleted_files = diff.modified, diff.added, diff.deleted
        receipt.diff_summary = diff.summary()
        receipt.code_diff = snapshots.code_diff("snap_001", diff.modified + diff.added + diff.deleted, max_file_bytes=None)

    async def escalate_from_receipt(
        self, goal: str, seed_receipt: Receipt, baseline_snap: LocalSnapshotManager
    ) -> RunResult:
        """Resume at the edited workspace, retaining the original baseline and all seed evidence."""
        state = baseline_snap.snapshots_dir.parent
        if baseline_snap.workspace != self.workspace or (self.state_dir and state != self.state_dir):
            raise ValueError("Baseline belongs to a different workspace or run")
        if (state / "state.json").exists() or baseline_snap.snapshot_path("snap_002").exists():
            raise FileExistsError("This handoff has already been consumed")
        if (baseline_snap.workspace_graph is None or "snap_001" not in baseline_snap.manifests
                or not baseline_snap.snapshot_path("snap_001").is_file()):
            raise ValueError("Use prepare_baseline() before executing the single worker")
        if seed_receipt.tool_scope not in ("read_only", "read_write"):
            raise ValueError("A seed receipt cannot serve as independent verification")
        if not seed_receipt.escalation:
            seed_receipt.escalation = {"trigger": "external", "reason": "Escalation requested by the caller."}
        baseline_snap.snapshot("snap_002", strict=True)
        self._attach_diff(seed_receipt, baseline_snap)
        return await self._run_graph(goal, state, baseline_snap.workspace_graph, baseline_snap, seed_receipt)

    async def run(self, goal: str) -> RunResult:
        """Explicit graph execution always starts the full harness."""
        state = self._resolve_state_dir()
        snapshots = self.snapshot_factory(self.workspace, state / "snapshots", exclude_paths=[state])
        return await self._run_graph(goal, state, self._scan(state), snapshots)

    async def _run_graph(
        self, goal: str, state_dir: Path, ws_graph: dict[str, Any],
        snapshots: LocalSnapshotManager | None = None, seed: Receipt | None = None,
    ) -> RunResult:
        self.store = GraphStore(
            state_dir, goal, workspace_tree=format_workspace_tree(ws_graph), workspace_graph=ws_graph,
            seed_receipts=[seed] if seed else None,
        )
        loop = Loop(
            store=self.store, model=self.model, worker=self.worker, workspace=self.workspace, snapshots=snapshots,
            reasoning_effort=self.reasoning_effort, max_turns=self.max_turns,
            max_parallel=self.max_parallel, thinking_by_scope=self.thinking_by_scope,
        )
        return await loop.run()

    def run_sync(self, goal: str) -> RunResult:
        return asyncio.run(self.run(goal))
