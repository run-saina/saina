"""In-process persistent GraphStore owning the Reasoning Tree, Receipt Pool, Workspace Graph & Code Invariants.

Zero required network/daemon overhead — operates directly in-process with atomic disk persistence:
  - state.json / plan.md          (WorkGraph + WorkspaceGraph + HealthSignals)
  - receipts/r1.json..rN.json     (Persistent Receipt Pool)
  - phase_snapshots/turn_NN.json  (Immutable turn snapshots)
  - events.jsonl                  (Append-only audit log)
  - steer.jsonl                   (Optional live human steering inbox)
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

from .scanner import blast_radius
from .types import (
    ActionNode,
    ConditionNode,
    ConflictNode,
    FactNode,
    QuestionNode,
    ROOT_ID,
    Receipt,
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class GraphStore:
    """Thread-safe in-process persistent store for the Epistemic Tree, Receipt Pool & Workspace Graph."""

    def __init__(
        self,
        state_dir: Path | str,
        goal_statement: str,
        *,
        workspace_tree: str = "",
        workspace_graph: dict[str, Any] | None = None,
        seed_receipts: list[Receipt] | None = None,
    ) -> None:
        self.dir = Path(state_dir).expanduser().resolve()
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "receipts").mkdir(exist_ok=True)
        (self.dir / "phase_snapshots").mkdir(exist_ok=True)
        self.lock = threading.Lock()

        self.goal_statement: str = goal_statement
        self.workspace_tree: str = workspace_tree
        self.goal_status: str = "open"  # open | verified | unresolved
        self.final_summary: str = ""
        self.turn: int = 0
        self.latest_write_revision: int = 0
        self.current_snapshot_id: str = "snap_001"
        self.best_snapshot_id: str = "snap_001"
        self.pending_rollback_snapshot: str | None = None

        self.conditions: dict[str, ConditionNode] = {}
        self.facts: dict[str, FactNode] = {}
        self.conflicts: dict[str, ConflictNode] = {}
        self.questions: dict[str, QuestionNode] = {}
        self.actions: dict[str, ActionNode] = {}
        self.receipts: dict[str, dict[str, Any]] = {}
        self.counters: dict[str, int] = {"c": 0, "f": 0, "h": 0, "x": 0, "q": 0, "a": 0, "r": 0}
        self.steer_log: list[dict[str, Any]] = []
        self._steer_cursor: int = 0
        self.invariant_blocks: list[dict[str, Any]] = []
        self.started_monotonic: float = time.monotonic()
        self.diff_hashes: list[dict[str, Any]] = []
        self.verify_cycle_history: list[dict[str, Any]] = []
        self.conflicts_added_post_write: int = 0
        self.conflicts_downgraded_by_planner: list[dict[str, Any]] = []

        # Separate Workspace Artifact & Call-Stack Graph layer (built deterministically at t=0)
        wg = workspace_graph or {}
        self.workspace_files: dict[str, dict[str, Any]] = {}
        for rel, meta in (wg.get("files") or {}).items():
            self.workspace_files[str(rel)] = {
                "status": str(meta.get("status") or "uninspected"),
                "size_bytes": int(meta.get("size_bytes") or 0),
                "ext": str(meta.get("ext") or ""),
                "symbols": list(meta.get("symbols") or []),
                "read_receipt_ids": list(meta.get("read_receipt_ids") or []),
                "write_receipt_ids": list(meta.get("write_receipt_ids") or []),
                "fact_ids": list(meta.get("fact_ids") or []),
                "conflict_ids": list(meta.get("conflict_ids") or []),
            }
        self.file_links: list[dict[str, Any]] = list(wg.get("file_links") or [])
        self.call_edges: list[dict[str, str]] = list(wg.get("call_edges") or [])
        self.uncalled_public_symbols: list[str] = list(wg.get("uncalled_public_symbols") or [])

        self.seed_ids: list[str] = []
        for seed in seed_receipts or []:
            if seed.tool_scope not in ("read_only", "read_write"):
                raise ValueError("A seed worker cannot be an independent verifier")
            if not seed.action_id or seed.action_id in self._all_ids() or seed.action_id in (ROOT_ID, "r1"):
                raise ValueError("Missing or duplicate seed action ID")
            self.actions[seed.action_id] = ActionNode(
                id=seed.action_id, title="Initial single worker", instruction=goal_statement,
                tool_scope=seed.tool_scope, thinking=seed.thinking,
            )
        if not seed_receipts:
            self._persist()
        self._emit(
            "STORE_INIT",
            {
                "goal_len": len(goal_statement),
                "workspace_files": len(self.workspace_files),
                "call_edges": len(self.call_edges),
            },
        )

        for seed in seed_receipts or []:
            self.current_snapshot_id = seed.snapshot_id or self.current_snapshot_id
            stored = self.add_receipt(seed)
            self.seed_ids.append(stored["id"])
            self._emit("ESCALATED", {"receipt": stored["id"], **seed.escalation})
        if seed_receipts:
            self._persist(snapshot_tag="turn_00")

    def _all_ids(self) -> set[str]:
        return (
            {ROOT_ID}
            | set(self.conditions)
            | set(self.facts)
            | set(self.conflicts)
            | set(self.questions)
            | set(self.actions)
            | set(self.receipts)
        )

    def _next_id(self, prefix: str) -> str:
        used = self._all_ids()
        while True:
            self.counters[prefix] = self.counters.get(prefix, 0) + 1
            cand = f"{prefix}{self.counters[prefix]}"
            if cand not in used:
                return cand

    def _alloc_id(self, requested: Any, prefix: str) -> str:
        cand = str(requested or "").strip()
        if cand and cand not in self._all_ids():
            return cand
        return self._next_id(prefix)

    def _emit(self, kind: str, payload: dict[str, Any]) -> None:
        ev = {"ts": utc_now(), "turn": self.turn, "kind": kind, "payload": payload}
        with (self.dir / "events.jsonl").open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(ev) + "\n")

    def _all_node_parents(self) -> dict[str, str | None]:
        parents: dict[str, str | None] = {ROOT_ID: None}
        for k, v in self.conditions.items():
            parents[k] = v.parent_id
        for k, v in self.facts.items():
            parents[k] = v.parent_id
        for k, v in self.conflicts.items():
            parents[k] = v.parent_id
        for k, v in self.questions.items():
            parents[k] = v.parent_id
        for k, v in self.actions.items():
            parents[k] = v.parent_id
        return parents

    def _reaches_root(self, nid: str, parents: dict[str, str | None]) -> tuple[bool, int]:
        seen: set[str] = set()
        cur: str | None = nid
        depth = 0
        while cur is not None:
            if cur == ROOT_ID:
                return True, depth
            if cur in seen or cur not in parents:
                return False, depth
            seen.add(cur)
            cur = parents[cur]
            depth += 1
        return False, depth

    def _resolve_parent_id(self, candidate: Any, node_id: str, fallbacks: list[str] | None = None) -> str:
        """Enforce single connected rooted tree invariant: every non-root node reaches g1 acyclically."""
        parents = self._all_node_parents()
        cands: list[str] = []
        if candidate is not None and str(candidate).strip():
            c = str(candidate).strip()
            if c.upper() == "GOAL":
                c = ROOT_ID
            cands.append(c)
        for fb in fallbacks or []:
            if fb and str(fb).strip():
                cands.append(str(fb).strip())
        cands.append(ROOT_ID)
        for c in cands:
            if c == node_id:
                continue
            if c in parents and self._reaches_root(c, parents)[0]:
                return c
        return ROOT_ID

    def _connectivity_stats(self) -> dict[str, int]:
        parents = self._all_node_parents()
        non_root = [nid for nid in parents if nid != ROOT_ID]
        connected = 0
        max_depth = 0
        for nid in non_root:
            ok, d = self._reaches_root(nid, parents)
            if ok:
                connected += 1
                if d > max_depth:
                    max_depth = d
        return {
            "total_non_root_nodes": len(non_root),
            "connected_nodes": connected,
            "orphan_nodes": len(non_root) - connected,
            "max_tree_depth": max_depth,
        }

    def _normalize_workspace_path(self, raw_ref: str) -> str | None:
        """Resolve a pointer like '/app/pkg/mod.py:15-26' or 'pkg/mod.py' to a tracked file key."""
        s = str(raw_ref or "").strip()
        if not s:
            return None
        base = s.split(":", 1)[0].split("#", 1)[0].strip()
        for prefix in ("/app/", "/workspace/", "./"):
            if base.startswith(prefix):
                base = base[len(prefix):]
        if base in self.workspace_files:
            return base
        matches = [k for k in self.workspace_files if k.endswith("/" + base) or k == base]
        if len(matches) == 1:
            return matches[0]
        return None

    def _ensure_file_entry(self, rel: str, status: str = "added") -> dict[str, Any]:
        if rel not in self.workspace_files:
            self.workspace_files[rel] = {
                "status": status,
                "size_bytes": 0,
                "ext": Path(rel).suffix.lower(),
                "symbols": [],
                "read_receipt_ids": [],
                "write_receipt_ids": [],
                "fact_ids": [],
                "conflict_ids": [],
            }
        return self.workspace_files[rel]

    def _add_file_link(
        self,
        src: str,
        dst: str,
        relation: str,
        *,
        source: str = "planner",
        conflict_id: str | None = None,
    ) -> None:
        if not src or not dst or src == dst:
            return
        for existing in self.file_links:
            if existing.get("from") == src and existing.get("to") == dst and existing.get("relation") == relation:
                if conflict_id and conflict_id not in (existing.get("conflict_ids") or []):
                    existing.setdefault("conflict_ids", []).append(conflict_id)
                return
        entry: dict[str, Any] = {"from": src, "to": dst, "relation": relation, "source": source}
        if conflict_id:
            entry["conflict_ids"] = [conflict_id]
        self.file_links.append(entry)

    def _compute_blast_radius(self) -> list[str]:
        changed = {f for f, m in self.workspace_files.items() if m["status"] in ("modified", "added", "deleted")}
        return blast_radius(changed, self.file_links)

    def _workspace_graph_view(self, max_full_files: int = 150) -> dict[str, Any]:
        """Two-tier view: full table & edges <= 150 files; directory rollup + active/touched files & edges > 150."""
        total = len(self.workspace_files)
        uninspected = sorted(f for f, m in self.workspace_files.items() if m.get("status") == "uninspected")
        inspected_n = sum(1 for m in self.workspace_files.values() if m.get("status") in ("inspected", "modified", "added"))
        out_of_scope_n = sum(1 for m in self.workspace_files.values() if m.get("status") == "out_of_scope")
        coverage = {
            "total_files": total,
            "inspected_files": inspected_n,
            "out_of_scope_files": out_of_scope_n,
            "uninspected_count": len(uninspected),
            "uninspected_files": uninspected[:150],
            "blast_radius_files": self._compute_blast_radius(),
        }
        if total <= max_full_files:
            return {
                "mode": "full",
                "coverage": coverage,
                "dir_summary": None,
                "files": self.workspace_files,
                "file_links": self.file_links,
                "call_edges": self.call_edges,
                "uncalled_public_symbols": self.uncalled_public_symbols,
            }

        dir_summary: dict[str, dict[str, int]] = {}
        files_view: dict[str, dict[str, Any]] = {}
        for rel, meta in self.workspace_files.items():
            top = rel.split("/", 1)[0] if "/" in rel else "."
            ds = dir_summary.setdefault(top, {"total": 0, "inspected": 0, "uninspected": 0, "modified": 0, "conflicts": 0})
            ds["total"] += 1
            st = meta.get("status")
            if st == "uninspected":
                ds["uninspected"] += 1
            elif st in ("modified", "added"):
                ds["modified"] += 1
                ds["inspected"] += 1
            elif st == "inspected":
                ds["inspected"] += 1
            ds["conflicts"] += len(meta.get("conflict_ids") or [])
            if st != "uninspected" or meta.get("fact_ids") or meta.get("conflict_ids"):
                files_view[rel] = meta

        # Roll up file_links & call_edges to active/touched files (plus semantic/conflict links) to avoid 800-edge bloat
        active = set(files_view.keys())
        links_view = [
            link for link in self.file_links
            if link.get("source") != "static_scan" or link.get("from") in active or link.get("to") in active
        ]
        calls_view = [
            c for c in self.call_edges
            if c.get("caller", "").split(":", 1)[0] in active or c.get("callee", "").split(":", 1)[0] in active
        ]
        uncalled_view = [s for s in self.uncalled_public_symbols if s.split(":", 1)[0] in active]
        return {
            "mode": "rollup",
            "coverage": coverage,
            "dir_summary": dir_summary,
            "files": files_view,
            "file_links": links_view,
            "total_file_links_count": len(self.file_links),
            "call_edges": calls_view,
            "total_call_edges_count": len(self.call_edges),
            "uncalled_public_symbols": uncalled_view,
        }

    def _health_signals(self) -> dict[str, Any]:
        """Deterministic cycle, stall, scope-creep, and probe-burn detector (0 LLM cost)."""
        elapsed_s = round(time.monotonic() - self.started_monotonic, 1)
        ro_tools_pre_write = sum(
            int(r.get("tool_calls") or 0)
            for r in self.receipts.values()
            if r.get("tool_scope") == "read_only" and int(r.get("write_revision") or 0) == 0
        )
        signals: list[dict[str, Any]] = []

        if len(self.verify_cycle_history) >= 2:
            prev, cur = self.verify_cycle_history[-2], self.verify_cycle_history[-1]
            if (
                cur["write_revision"] > prev["write_revision"]
                and cur["satisfied_conditions"] <= prev["satisfied_conditions"]
                and cur["open_blocking_conflicts"] >= prev["open_blocking_conflicts"]
                and (cur["open_blocking_conflicts"] > 0 or cur["satisfied_conditions"] < cur["total_conditions"])
            ):
                signals.append({
                    "kind": "zero_progress_streak",
                    "detail": (
                        f"2 consecutive write-verify cycles (rev {prev['write_revision']} -> {cur['write_revision']}) "
                        f"made zero net progress (satisfied {prev['satisfied_conditions']}->{cur['satisfied_conditions']}, "
                        f"open_blocking_conflicts {prev['open_blocking_conflicts']}->{cur['open_blocking_conflicts']}). "
                        "Consider rollback + competing hypothesis or stop_unresolved."
                    ),
                })

        if len(self.diff_hashes) >= 2:
            latest = self.diff_hashes[-1]
            prior_same = [d["write_revision"] for d in self.diff_hashes[:-1] if d["hash"] == latest["hash"]]
            if prior_same:
                signals.append({
                    "kind": "diff_cycle",
                    "detail": (
                        f"write_revision {latest['write_revision']} repeated identical code_diff hash {latest['hash']} "
                        f"from revision(s) {prior_same} (edit oscillation). Pivot via rollback or stop_unresolved."
                    ),
                })

        if len(self.verify_cycle_history) >= 2:
            prev_open = set(self.verify_cycle_history[-2].get("open_blocking_conflict_ids") or [])
            cur_open = set(self.verify_cycle_history[-1].get("open_blocking_conflict_ids") or [])
            stuck = sorted(prev_open & cur_open)
            if stuck:
                signals.append({
                    "kind": "repeated_open_conflict",
                    "ids": stuck,
                    "detail": (
                        f"Blocking conflict(s) {stuck} remained unresolved across 2 consecutive blind_verify cycles. "
                        "Re-examine root cause, rollback to competing hypothesis, or verify spec_basis."
                    ),
                })

        if self.conflicts_added_post_write >= 4:
            signals.append({
                "kind": "scope_creep_warning",
                "detail": (
                    f"{self.conflicts_added_post_write} new blocking conflicts were added after write_revision >= 1. "
                    "Audit whether each cites an explicit spec_basis and downgrade unstated preferences to advisory."
                ),
            })

        if self.latest_write_revision == 0 and ro_tools_pre_write >= 120:
            signals.append({
                "kind": "probe_burn_warning",
                "detail": (
                    f"{ro_tools_pre_write} read_only tool calls executed before any write revision (elapsed {elapsed_s}s). "
                    "Synthesize existing receipts and transition to read_write."
                ),
            })

        if len(self.verify_cycle_history) >= 3:
            signals.append({
                "kind": "batch_convergence_warning",
                "detail": (
                    f"{len(self.verify_cycle_history)} blind_verify cycles executed. Ensure blind_verify audits "
                    "all conditions/artifacts in ONE exhaustive pass and read_write fixes ALL failures together."
                ),
            })

        uninspected = sorted(f for f, m in self.workspace_files.items() if m.get("status") == "uninspected")
        return {
            "elapsed_s": elapsed_s,
            "read_only_tools_before_first_write": ro_tools_pre_write,
            "verify_cycles": len(self.verify_cycle_history),
            "conflicts_added_post_write": self.conflicts_added_post_write,
            "uninspected_file_count": len(uninspected),
            "uninspected_files_preview": uninspected[:30],
            "blast_radius_files": self._compute_blast_radius(),
            "stall_detected": len(signals) > 0,
            "stall_signals": signals,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "root_id": ROOT_ID,
            "turn": self.turn,
            "goal_statement": self.goal_statement,
            "goal_status": self.goal_status,
            "workspace_tree": self.workspace_tree,
            "latest_write_revision": self.latest_write_revision,
            "current_snapshot_id": self.current_snapshot_id,
            "best_snapshot_id": self.best_snapshot_id,
            "pending_rollback_snapshot": self.pending_rollback_snapshot,
            "connectivity": self._connectivity_stats(),
            "health_signals": self._health_signals(),
            "workspace_graph": self._workspace_graph_view(),
            "conditions": {k: asdict(v) for k, v in self.conditions.items()},
            "facts": {k: asdict(v) for k, v in self.facts.items()},
            "conflicts": {k: asdict(v) for k, v in self.conflicts.items()},
            "questions": {k: asdict(v) for k, v in self.questions.items()},
            "actions": {k: asdict(v) for k, v in self.actions.items()},
            "receipt_index": [
                {
                    "id": rid,
                    "action_id": r.get("action_id"),
                    "worker_id": r.get("worker_id"),
                    "tool_scope": r.get("tool_scope"),
                    "thinking": r.get("thinking"),
                    "status": r.get("status"),
                    "write_revision": r.get("write_revision"),
                    "tool_calls": r.get("tool_calls"),
                    "exit_code": r.get("exit_code"),
                    "diff_summary": r.get("diff_summary"),
                    "summary_preview": str(r.get("summary") or "")[:240],
                }
                for rid, r in self.receipts.items()
            ],
            "invariant_blocks": self.invariant_blocks,
            "conflicts_downgraded_by_planner": self.conflicts_downgraded_by_planner,
            "steer_log": self.steer_log,
        }

    def render_markdown(self) -> str:
        sat = sum(1 for c in self.conditions.values() if c.status == "satisfied")
        tot = len(self.conditions)
        lines = [
            f"# Saina Harness Plan & World Model (Turn {self.turn})",
            "",
            f"**Goal Status:** `{self.goal_status}` | **Conditions Verified:** `{sat}/{tot}` | **Write Revision:** `{self.latest_write_revision}` | **Snapshot:** `{self.current_snapshot_id}`",
            "",
            "## Conditions & Sub-Conditions",
        ]
        for c in self.conditions.values():
            ev = f" [receipts: {', '.join(c.evidence_receipt_ids)}]" if c.evidence_receipt_ids else ""
            lines.append(f"- **`{c.id}`** [{c.kind} | **{c.status}**] (parent: `{c.parent_id}`): {c.text}{ev}")

        lines.append("\n## Competing Hypotheses")
        hyps = [f for f in self.facts.values() if f.type == "predicted"]
        if not hyps:
            lines.append("- *(none yet)*")
        for h in hyps:
            deps = f", deps={h.depends_on}" if h.depends_on else ""
            lines.append(f"- **`{h.id}`** [{h.status}, p={h.confidence:.2f}, parent=`{h.parent_id}`{deps}]: {h.statement}")
            if h.falsifier:
                lines.append(f"  - *Falsifier:* {h.falsifier}")

        lines.append("\n## Conflicts & Unexpected Outcomes")
        if not self.conflicts:
            lines.append("- *(none)*")
        for x in self.conflicts.values():
            ptrs = f" ({', '.join(x.pointers)})" if x.pointers else ""
            res = f" | resolution: {x.resolution}" if x.resolution else ""
            lines.append(f"- **`{x.id}`** [{x.kind} | **{x.status}**, parent=`{x.parent_id}`]{ptrs}: {x.statement}{res}")
            if x.spec_basis:
                lines.append(f"  - *Spec basis:* {x.spec_basis}")
            if x.side_a or x.side_b:
                lines.append(f"  - *Side A:* {x.side_a} | *Side B:* {x.side_b}")

        lines.append("\n## Open & Answered Questions")
        for q in self.questions.values():
            ans = f" -> `{','.join(q.answer_receipt_ids)}`" if q.answer_receipt_ids else ""
            lines.append(f"- **`{q.id}`** [{q.status}, parent=`{q.parent_id}`]: {q.prompt}{ans}")

        lines.append("\n## Observed Facts (Pointer-Grounded)")
        obs = [f for f in self.facts.values() if f.type == "observed"]
        if not obs:
            lines.append("- *(none yet)*")
        for f in obs:
            ptrs = f" ({', '.join(f.pointers)})" if f.pointers else ""
            rids = f" [from {','.join(f.receipt_ids)}]" if f.receipt_ids else ""
            lines.append(f"- **`{f.id}`** (parent=`{f.parent_id}`){ptrs}{rids}: {f.statement}")

        lines.append("\n## Action Dependency DAG")
        for a in self.actions.values():
            pre = f" pre={a.preconditions}" if a.preconditions else ""
            rec = f" -> `{a.receipt_id}`" if a.receipt_id else ""
            lines.append(f"- **`{a.id}`** [{a.status} | `{a.tool_scope}` | `{a.thinking}` | `{a.session_mode}` | parent=`{a.parent_id}`]{pre}: {a.title}{rec}")

        lines.append("\n## Receipt Pool")
        for rid, r in self.receipts.items():
            lines.append(
                f"- **`{rid}`** [{r.get('status')} | `{r.get('tool_scope')}` | `{r.get('worker_id')}` | "
                f"tools={r.get('tool_calls')} | rev={r.get('write_revision')} | diff={r.get('diff_summary') or 'none'}]"
            )
        return "\n".join(lines) + "\n"

    def _persist(self, snapshot_tag: str | None = None) -> None:
        d = self.to_dict()
        tmp = self.dir / "state.json.tmp"
        tmp.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.dir / "state.json")
        md = self.render_markdown()
        (self.dir / "plan.md").write_text(md, encoding="utf-8")
        if snapshot_tag:
            (self.dir / "phase_snapshots" / f"{snapshot_tag}.json").write_text(
                json.dumps(d, indent=2) + "\n", encoding="utf-8"
            )
            (self.dir / "phase_snapshots" / f"{snapshot_tag}.md").write_text(md, encoding="utf-8")

    def consume_steer_inbox(self) -> int:
        """Consume any new JSONL lines appended to `<state_dir>/steer.jsonl` by a human or UI."""
        inbox = self.dir / "steer.jsonl"
        if not inbox.is_file():
            return 0
        # A concurrent append may still be writing its last record.
        lines = inbox.read_text(encoding="utf-8", errors="replace").split("\n")[:-1]
        applied = 0
        while self._steer_cursor < len(lines):
            raw = lines[self._steer_cursor].strip()
            self._steer_cursor += 1
            if not raw:
                continue
            try:
                cmd = json.loads(raw)
            except ValueError:
                continue
            if isinstance(cmd, dict):
                self.apply_steer(cmd)
                applied += 1
        return applied

    def get_state_payload(self) -> dict[str, Any]:
        with self.lock:
            pending = [r for r in self.receipts.values() if r.get("status") == "pending"]
            return {"graph": self.to_dict(), "pending_receipts": pending}

    def get_receipt(self, rid: str) -> dict[str, Any] | None:
        with self.lock:
            return self.receipts.get(rid)

    def add_receipt(self, receipt: Receipt | dict[str, Any]) -> dict[str, Any]:
        payload = receipt.to_dict() if isinstance(receipt, Receipt) else dict(receipt)
        with self.lock:
            rid = self._next_id("r")
            scope = str(payload.get("tool_scope") or "read_only")
            diff_summary = str(payload.get("diff_summary") or "")
            mutated = bool(payload.get("workspace_mutated"))
            if scope == "read_write" and mutated:
                self.latest_write_revision += 1
                diff_text = str(payload.get("code_diff") or "")
                manifest_text = str(payload.get("artifact_manifest") or "")
                hash_basis = (manifest_text + "\n" + diff_text).strip()
                if hash_basis:
                    dh = hashlib.sha256(hash_basis.encode("utf-8")).hexdigest()[:12]
                    self.diff_hashes.append({"write_revision": self.latest_write_revision, "hash": dh})
                if payload.get("snapshot_id"):
                    self.current_snapshot_id = str(payload["snapshot_id"])
                for c in self.conditions.values():
                    if c.status == "satisfied":
                        c.status = "unknown"
                for x in self.conflicts.values():
                    if x.status == "resolved":
                        x.status = "open"
            rec = {
                "id": rid,
                "ts": utc_now(),
                "status": "pending",
                "write_revision": self.latest_write_revision,
                "action_id": payload.get("action_id"),
                "worker_id": payload.get("worker_id"),
                "tool_scope": scope,
                "thinking": payload.get("thinking"),
                "use_continue": bool(payload.get("use_continue", False)),
                "exit_code": int(payload.get("exit_code") or 0),
                "timed_out": bool(payload.get("timed_out", False)),
                "complete": bool(payload.get("complete", True)),
                "stop_reason": str(payload.get("stop_reason") or "completed"),
                "tool_calls": int(payload.get("tool_calls") or 0),
                "snapshot_id": payload.get("snapshot_id"),
                "workspace_mutated": mutated,
                "inspected_files": list(payload.get("inspected_files") or []),
                "modified_files": list(payload.get("modified_files") or []),
                "added_files": list(payload.get("added_files") or []),
                "deleted_files": list(payload.get("deleted_files") or []),
                "escalation": dict(payload.get("escalation") or {}),
                "trajectory": list(payload.get("trajectory") or []),
                "diff_summary": diff_summary,
                "artifact_manifest": str(payload.get("artifact_manifest") or ""),
                "code_diff": str(payload.get("code_diff") or ""),
                "summary": str(payload.get("summary") or ""),
                "tool_receipts": str(payload.get("tool_receipts") or ""),
                "cost_usd": float(payload.get("cost_usd") or 0.0),
                "input_tokens": int(payload.get("input_tokens") or 0),
                "cache_tokens": int(payload.get("cache_tokens") or 0),
                "output_tokens": int(payload.get("output_tokens") or 0),
                "kv_cache_pct": float(payload.get("kv_cache_pct") or 0.0),
                "elapsed_s": float(payload.get("elapsed_s") or 0.0),
            }
            self.receipts[rid] = rec
            (self.dir / "receipts" / f"{rid}.json").write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
            aid = rec.get("action_id")
            if aid and aid in self.actions:
                self.actions[aid].status = "failed" if rec["timed_out"] else "done"
                self.actions[aid].receipt_id = rid
                self.actions[aid].worker_id = rec.get("worker_id")
            for raw_f in payload.get("inspected_files") or []:
                nf = self._normalize_workspace_path(str(raw_f))
                if nf:
                    entry = self.workspace_files[nf]
                    if entry["status"] == "uninspected":
                        entry["status"] = "inspected"
                    if rid not in entry["read_receipt_ids"]:
                        entry["read_receipt_ids"].append(rid)
            for raw_f in payload.get("modified_files") or []:
                nf = self._normalize_workspace_path(str(raw_f)) or str(raw_f).strip().lstrip("./")
                if nf:
                    entry = self._ensure_file_entry(nf, status="modified")
                    entry["status"] = "modified"
                    if rid not in entry["write_receipt_ids"]:
                        entry["write_receipt_ids"].append(rid)
            for raw_f in rec["deleted_files"]:
                entry = self._ensure_file_entry(raw_f, status="deleted")
                entry["status"] = "deleted"
                entry["write_receipt_ids"].append(rid)
            for raw_f in payload.get("added_files") or []:
                nf = str(raw_f).strip().lstrip("./")
                if nf:
                    entry = self._ensure_file_entry(nf, status="added")
                    entry["status"] = "added"
                    if rid not in entry["write_receipt_ids"]:
                        entry["write_receipt_ids"].append(rid)
            self._persist()
            self._emit(
                "RECEIPT_ADDED",
                {
                    "id": rid,
                    "action_id": aid,
                    "tool_scope": scope,
                    "tool_calls": rec["tool_calls"],
                    "write_revision": rec["write_revision"],
                },
            )
            return rec

    def _is_valid_blind_verify_receipt(self, rid: str) -> tuple[bool, str]:
        r = self.receipts.get(rid)
        if not r:
            return False, f"unknown receipt {rid}"
        if r.get("tool_scope") != "blind_verify":
            return False, f"{rid} has tool_scope={r.get('tool_scope')} (must be blind_verify)"
        if not r.get("complete", False):
            return False, f"{rid} is INCOMPLETE (stop_reason={r.get('stop_reason')}); cannot satisfy conditions"
        if int(r.get("tool_calls") or 0) < 1:
            return False, f"{rid} executed 0 commands (must run executable verification)"
        if int(r.get("write_revision") or 0) != self.latest_write_revision:
            return False, f"{rid} tested write_revision={r.get('write_revision')} != latest {self.latest_write_revision}"
        return True, "ok"

    def apply_patch(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            self.turn += 1
            errors: list[str] = []
            added = {"conditions": 0, "facts": 0, "hypotheses": 0, "conflicts": 0, "questions": 0, "actions": 0, "falsified": 0}

            incorporated_ids: list[str] = []
            for rid, r in self.receipts.items():
                if r.get("status") == "pending":
                    r["status"] = "incorporated"
                    incorporated_ids.append(rid)
                    (self.dir / "receipts" / f"{rid}.json").write_text(json.dumps(r, indent=2) + "\n", encoding="utf-8")

            for c in patch.get("add_conditions") or []:
                if not isinstance(c, dict) or not str(c.get("text") or "").strip():
                    continue
                cid = self._alloc_id(c.get("id"), "c")
                kind = c.get("kind") if c.get("kind") in ("necessary", "constraint", "acceptance") else "necessary"
                par = self._resolve_parent_id(c.get("parent_id"), cid)
                self.conditions[cid] = ConditionNode(id=cid, text=str(c["text"]).strip(), kind=kind, parent_id=par)
                added["conditions"] += 1

            for f in patch.get("add_facts") or []:
                if not isinstance(f, dict) or not str(f.get("statement") or "").strip():
                    continue
                fid = self._alloc_id(f.get("id"), "f")
                rids = [str(x) for x in (f.get("receipt_ids") or incorporated_ids) if str(x) in self.receipts]
                ptrs = [str(x) for x in (f.get("pointers") or []) if str(x).strip()]
                rec_actions = [str(self.receipts[r].get("action_id") or "") for r in rids if self.receipts[r].get("action_id")]
                par = self._resolve_parent_id(f.get("parent_id"), fid, fallbacks=rec_actions)
                self.facts[fid] = FactNode(
                    id=fid,
                    statement=str(f["statement"]).strip(),
                    type="observed",
                    parent_id=par,
                    status="active",
                    confidence=1.0,
                    receipt_ids=rids,
                    pointers=ptrs,
                )
                for p in ptrs:
                    nf = self._normalize_workspace_path(p)
                    if nf:
                        entry = self.workspace_files[nf]
                        if entry["status"] == "uninspected":
                            entry["status"] = "inspected"
                        if fid not in entry["fact_ids"]:
                            entry["fact_ids"].append(fid)
                added["facts"] += 1

            for h in patch.get("add_hypotheses") or []:
                if not isinstance(h, dict) or not str(h.get("statement") or "").strip():
                    continue
                hid = self._alloc_id(h.get("id"), "h")
                deps = [str(d) for d in (h.get("depends_on") or []) if str(d) in self.facts]
                try:
                    conf = max(0.0, min(1.0, float(h.get("confidence", 0.6))))
                except (TypeError, ValueError):
                    conf = 0.6
                par = self._resolve_parent_id(h.get("parent_id"), hid, fallbacks=deps)
                self.facts[hid] = FactNode(
                    id=hid,
                    statement=str(h["statement"]).strip(),
                    type="predicted",
                    parent_id=par,
                    status="active",
                    confidence=conf,
                    falsifier=str(h.get("falsifier") or "").strip(),
                    depends_on=deps,
                    receipt_ids=[str(x) for x in (h.get("receipt_ids") or []) if str(x) in self.receipts],
                )
                added["hypotheses"] += 1

            for fid in patch.get("confirm_fact_ids") or []:
                if str(fid) in self.facts:
                    self.facts[str(fid)].status = "confirmed"
            for item in patch.get("falsify_facts") or []:
                if not isinstance(item, dict):
                    continue
                fid = str(item.get("id") or "")
                if fid in self.facts:
                    self.facts[fid].status = "falsified"
                    added["falsified"] += 1
                    for other in self.facts.values():
                        if fid in other.depends_on and other.status == "active":
                            other.status = "invalidated"

            for x in patch.get("add_conflicts") or []:
                if not isinstance(x, dict) or not str(x.get("statement") or "").strip():
                    continue
                xid = self._alloc_id(x.get("id"), "x")
                rids = [str(r) for r in (x.get("receipt_ids") or incorporated_ids) if str(r) in self.receipts]
                ptrs = [str(p) for p in (x.get("pointers") or []) if str(p).strip()]
                rec_actions = [str(self.receipts[r].get("action_id") or "") for r in rids if self.receipts[r].get("action_id")]
                par = self._resolve_parent_id(x.get("parent_id"), xid, fallbacks=rec_actions)
                kind = str(x.get("kind") or "spec_violation").strip().lower()
                if kind not in ("spec_violation", "contradiction", "advisory"):
                    kind = "spec_violation"
                self.conflicts[xid] = ConflictNode(
                    id=xid,
                    statement=str(x["statement"]).strip(),
                    parent_id=par,
                    kind=kind,
                    spec_basis=str(x.get("spec_basis") or "").strip(),
                    side_a=str(x.get("side_a") or "").strip(),
                    side_b=str(x.get("side_b") or "").strip(),
                    status="open",
                    pointers=ptrs,
                    receipt_ids=rids,
                )
                if self.latest_write_revision >= 1 and kind != "advisory":
                    self.conflicts_added_post_write += 1
                cited_files: list[str] = []
                for p in ptrs:
                    nf = self._normalize_workspace_path(p)
                    if nf:
                        entry = self.workspace_files[nf]
                        if entry["status"] == "uninspected":
                            entry["status"] = "inspected"
                        if xid not in entry["conflict_ids"]:
                            entry["conflict_ids"].append(xid)
                        if nf not in cited_files:
                            cited_files.append(nf)
                for i in range(len(cited_files)):
                    for j in range(i + 1, len(cited_files)):
                        self._add_file_link(
                            cited_files[i],
                            cited_files[j],
                            "conflicts_with",
                            source="auto_conflict",
                            conflict_id=xid,
                        )
                added["conflicts"] += 1

            for fl in patch.get("add_file_links") or []:
                if not isinstance(fl, dict):
                    continue
                src = self._normalize_workspace_path(str(fl.get("from") or "")) or str(fl.get("from") or "").strip().lstrip("./")
                dst = self._normalize_workspace_path(str(fl.get("to") or "")) or str(fl.get("to") or "").strip().lstrip("./")
                rel_kind = str(fl.get("relation") or "references").strip().lower()
                if rel_kind not in ("governs", "depends_on", "generates", "verifies", "derived_from", "imports", "includes", "references", "conflicts_with"):
                    rel_kind = "references"
                if src and dst:
                    self._add_file_link(src, dst, rel_kind, source="planner")
            for raw_f in patch.get("mark_files_out_of_scope") or []:
                nf = self._normalize_workspace_path(str(raw_f))
                if nf and self.workspace_files[nf]["status"] == "uninspected":
                    self.workspace_files[nf]["status"] = "out_of_scope"

            requested_outcome = str(patch.get("outcome") or "run_frontier").strip().lower()
            for did in patch.get("downgrade_conflict_ids") or []:
                xid = str(did)
                if xid not in self.conflicts:
                    continue
                conf = self.conflicts[xid]
                if conf.status != "open" or conf.kind == "advisory":
                    continue
                if requested_outcome == "finish":
                    reason = (
                        f"Blocked downgrading conflict {xid} to advisory on the same turn as finish(): "
                        "reclassify before verification or resolve with a complete current-revision blind_verify receipt."
                    )
                    errors.append(reason)
                    self.invariant_blocks.append({"turn": self.turn, "reason": reason})
                    continue
                raised_by_current_bv = any(
                    self.receipts.get(r, {}).get("tool_scope") == "blind_verify"
                    and int(self.receipts.get(r, {}).get("write_revision") or 0) == self.latest_write_revision
                    for r in conf.receipt_ids
                )
                if raised_by_current_bv:
                    reason = (
                        f"Blocked downgrading conflict {xid}: it was raised by a current-revision blind_verify "
                        "receipt and must be resolved via fix + blind_verify (or human steer), not downgraded by the planner."
                    )
                    errors.append(reason)
                    self.invariant_blocks.append({"turn": self.turn, "reason": reason})
                    continue
                prev_kind = conf.kind
                conf.kind = "advisory"
                self.conflicts_downgraded_by_planner.append(
                    {"turn": self.turn, "id": xid, "prev_kind": prev_kind, "statement": conf.statement[:200]}
                )

            for res_x in patch.get("resolve_conflicts") or []:
                if not isinstance(res_x, dict):
                    continue
                xid = str(res_x.get("id") or "")
                if xid not in self.conflicts:
                    continue
                if self.conflicts[xid].kind == "advisory":
                    self.conflicts[xid].status = "resolved"
                    self.conflicts[xid].resolution = str(res_x.get("resolution") or "acknowledged advisory").strip()
                    continue
                ev_rids = [str(r) for r in (res_x.get("evidence_receipt_ids") or incorporated_ids) if str(r) in self.receipts]
                valid_blind = [rid for rid in ev_rids if self._is_valid_blind_verify_receipt(rid)[0]]
                if not valid_blind:
                    reason = (
                        f"Blocked resolving conflict {xid}: requires >=1 complete current-revision `blind_verify` "
                        f"receipt with executed commands (got {ev_rids})."
                    )
                    errors.append(reason)
                    self.invariant_blocks.append({"turn": self.turn, "reason": reason})
                    continue
                self.conflicts[xid].status = "resolved"
                self.conflicts[xid].resolution = str(res_x.get("resolution") or "verified").strip()
                self.conflicts[xid].resolution_receipt_ids = valid_blind

            for q in patch.get("add_questions") or []:
                if not isinstance(q, dict) or not str(q.get("prompt") or "").strip():
                    continue
                qid = self._alloc_id(q.get("id"), "q")
                tid = str(q.get("target_id") or "").strip()
                par = self._resolve_parent_id(q.get("parent_id"), qid, fallbacks=[tid])
                self.questions[qid] = QuestionNode(
                    id=qid,
                    prompt=str(q["prompt"]).strip(),
                    parent_id=par,
                    target_id=tid or par,
                    why=str(q.get("why") or "").strip(),
                    evidence_criteria=str(q.get("evidence_criteria") or "").strip(),
                )
                added["questions"] += 1
            for qid in patch.get("answer_question_ids") or []:
                if str(qid) in self.questions:
                    self.questions[str(qid)].status = "answered"
                    self.questions[str(qid)].answer_receipt_ids.extend(incorporated_ids)

            for upd in patch.get("update_conditions") or []:
                if not isinstance(upd, dict):
                    continue
                cid = str(upd.get("id") or "")
                st = str(upd.get("status") or "")
                if cid not in self.conditions or st not in ("satisfied", "unsatisfied", "unknown", "conflicting"):
                    continue
                ev_rids = [str(x) for x in (upd.get("evidence_receipt_ids") or incorporated_ids) if str(x) in self.receipts]
                if st == "satisfied":
                    valid_blind = [rid for rid in ev_rids if self._is_valid_blind_verify_receipt(rid)[0]]
                    if not valid_blind:
                        reason = (
                            f"Blocked marking {cid}=satisfied: requires >=1 complete current-revision `blind_verify` "
                            f"receipt with executed commands (got {ev_rids})."
                        )
                        errors.append(reason)
                        self.invariant_blocks.append({"turn": self.turn, "reason": reason})
                        continue
                    self.conditions[cid].status = "satisfied"
                    self.conditions[cid].evidence_receipt_ids = valid_blind
                else:
                    self.conditions[cid].status = st
                    if ev_rids:
                        self.conditions[cid].evidence_receipt_ids = ev_rids

            for aid in patch.get("cancel_action_ids") or []:
                if str(aid) in self.actions and self.actions[str(aid)].status == "open":
                    self.actions[str(aid)].status = "cancelled"

            for a in patch.get("add_actions") or []:
                if not isinstance(a, dict) or not str(a.get("instruction") or "").strip():
                    continue
                aid = self._alloc_id(a.get("id"), "a")
                scope = str(a.get("tool_scope") or "read_only")
                if scope not in ("read_only", "read_write", "blind_verify"):
                    scope = "read_only"
                default_thinking = "low" if scope == "read_only" else "high"
                thinking = str(a.get("thinking") or default_thinking).strip().lower()
                if thinking not in ("low", "medium", "high"):
                    thinking = default_thinking
                smode = str(a.get("session_mode") or "fresh")
                if scope == "blind_verify":
                    smode = "fresh"
                t_conds = [str(c) for c in (a.get("target_condition_ids") or []) if str(c) in self.conditions]
                t_qs = [str(q) for q in (a.get("target_question_ids") or []) if str(q) in self.questions]
                t_hyps = [str(h) for h in (a.get("target_hypothesis_ids") or []) if str(h) in self.facts]
                preconds = [str(p) for p in (a.get("preconditions") or []) if str(p).strip()]
                par = self._resolve_parent_id(a.get("parent_id"), aid, fallbacks=t_qs + t_hyps + t_conds + preconds)
                self.actions[aid] = ActionNode(
                    id=aid,
                    title=str(a.get("title") or f"Action {aid}").strip(),
                    instruction=str(a["instruction"]).strip(),
                    parent_id=par,
                    tool_scope=scope,
                    thinking=thinking,
                    session_mode=smode,
                    preconditions=preconds,
                    target_condition_ids=t_conds,
                    target_question_ids=t_qs,
                    target_hypothesis_ids=t_hyps,
                    context_receipt_ids=[str(r) for r in (a.get("context_receipt_ids") or []) if str(r) in self.receipts],
                    expected_observation=str(a.get("expected_observation") or "").strip(),
                )
                added["actions"] += 1

            outcome = str(patch.get("outcome") or "run_frontier").strip().lower()
            effective_outcome = outcome
            self.pending_rollback_snapshot = None
            fs = str(patch.get("final_summary") or "").strip()
            if fs:
                self.final_summary = fs

            if outcome == "finish":
                unmet = [
                    cid for cid, c in self.conditions.items()
                    if c.status != "satisfied" or not any(self._is_valid_blind_verify_receipt(r)[0] for r in c.evidence_receipt_ids)
                ]
                open_conflicts = [
                    xid for xid, x in self.conflicts.items()
                    if x.kind != "advisory"
                    and (x.status != "resolved" or not any(self._is_valid_blind_verify_receipt(r)[0] for r in x.resolution_receipt_ids))
                ]
                if not self.conditions or unmet or open_conflicts:
                    reason = (
                        f"Blocked finish(): unmet conditions={unmet}, unresolved conflicts={open_conflicts} "
                        f"(all require complete current-revision blind_verify executable receipts)."
                    )
                    errors.append(reason)
                    self.invariant_blocks.append({"turn": self.turn, "reason": reason})
                    effective_outcome = "blocked_finish"
                else:
                    self.goal_status = "verified"
                    effective_outcome = "verified"
            elif outcome == "rollback":
                self.pending_rollback_snapshot = str(patch.get("rollback_snapshot_id") or "snap_001")
                self.latest_write_revision += 1
                for c in self.conditions.values():
                    if c.status == "satisfied":
                        c.status = "unknown"
                for x in self.conflicts.values():
                    if x.status == "resolved":
                        x.status = "open"
                effective_outcome = "rollback"
            elif outcome == "stop_unresolved":
                self.goal_status = "unresolved"
                effective_outcome = "stop_unresolved"

            if any(self.receipts[r].get("tool_scope") == "blind_verify" for r in incorporated_ids if r in self.receipts):
                open_blk = [xid for xid, x in self.conflicts.items() if x.kind != "advisory" and x.status != "resolved"]
                self.verify_cycle_history.append({
                    "turn": self.turn,
                    "write_revision": self.latest_write_revision,
                    "satisfied_conditions": sum(1 for c in self.conditions.values() if c.status == "satisfied"),
                    "total_conditions": len(self.conditions),
                    "open_blocking_conflicts": len(open_blk),
                    "open_blocking_conflict_ids": open_blk,
                })

            self._persist(snapshot_tag=f"turn_{self.turn:02d}")
            self._emit(
                "PATCH_APPLIED",
                {
                    "turn": self.turn,
                    "incorporated_receipts": incorporated_ids,
                    "added": added,
                    "requested_outcome": outcome,
                    "effective_outcome": effective_outcome,
                    "invariant_errors": errors,
                    "rationale": str(patch.get("rationale") or "")[:240],
                },
            )
            return {
                "ok": len(errors) == 0,
                "turn": self.turn,
                "effective_outcome": effective_outcome,
                "rollback_snapshot_id": self.pending_rollback_snapshot,
                "added": added,
                "invariant_errors": errors,
                "goal_status": self.goal_status,
            }

    def record_rollback(self, snapshot_id: str, diff: Any) -> None:
        """Update file status only after the snapshot manager successfully restores disk."""
        with self.lock:
            self.current_snapshot_id = snapshot_id
            for name, entry in list(self.workspace_files.items()):
                if entry["status"] not in ("added", "modified", "deleted"):
                    continue
                if name in diff.modified:
                    entry["status"] = "modified"
                elif name in diff.added:
                    entry["status"] = "added"
                elif name in diff.deleted:
                    entry["status"] = "deleted"
                elif entry["status"] == "added":
                    del self.workspace_files[name]
                else:
                    entry["status"] = "inspected" if entry["read_receipt_ids"] else "uninspected"
            self._persist()
            self._emit("ROLLBACK_APPLIED", {"snapshot_id": snapshot_id})

    def get_frontier(self, *, max_parallel: int | None = None) -> dict[str, Any]:
        """Compute runnable Action DAG frontier (parallel read-safe OR exclusive read-write)."""
        with self.lock:
            ready: list[ActionNode] = []
            for a in self.actions.values():
                if a.status != "open":
                    continue
                satisfied = True
                for pre in a.preconditions:
                    if pre in self.actions and self.actions[pre].status != "done":
                        satisfied = False
                        break
                    if pre in self.questions and self.questions[pre].status != "answered":
                        satisfied = False
                        break
                if satisfied:
                    ready.append(a)

            read_safe = [a for a in ready if a.tool_scope in ("read_only", "blind_verify")]
            writers = [a for a in ready if a.tool_scope == "read_write"]
            if read_safe:
                chosen = read_safe[:max_parallel] if max_parallel is not None and max_parallel > 0 else read_safe
                mode = "parallel" if len(chosen) > 1 else "sequential"
            elif writers:
                chosen = [writers[0]]
                mode = "sequential"
            else:
                chosen = []
                mode = "empty"
            for a in chosen:
                a.status = "running"
            if chosen:
                self._persist()
            return {"mode": mode, "actions": [asdict(a) for a in chosen]}

    def apply_steer(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            op = payload.get("op")
            if op == "user_message":
                payload = {**payload, "step": self.turn + 1}
            self.steer_log.append({"ts": utc_now(), **payload})
            if op == "add_condition" and payload.get("text"):
                cid = self._next_id("c")
                par = self._resolve_parent_id(payload.get("parent_id"), cid)
                self.conditions[cid] = ConditionNode(
                    id=cid,
                    text=str(payload["text"]),
                    kind=str(payload.get("kind") or "constraint"),
                    parent_id=par,
                    author="human",
                )
            elif op == "challenge_fact" and payload.get("id") in self.facts:
                self.facts[payload["id"]].status = "falsified"
            elif op == "mark_conflict_advisory" and payload.get("id") in self.conflicts:
                self.conflicts[payload["id"]].kind = "advisory"
            self._persist()
            self._emit("STEER", payload)
            return {"ok": True}
