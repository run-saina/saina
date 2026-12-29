"""4-role SFT & `blind_verify` RL dataset extractor for `saina.harness` runs.

Extracts clean, training-ready ChatML JSONL records directly from run directories on disk:
  1. `planner`:      1-turn `(GRAPH_PLANNER_SYSTEM, user_prompt) -> exact JSON patch`
  2. `read_only`:    scoped multi-turn tool trace from `read_only` probe workers
  3. `read_write`:   scoped multi-turn tool trace from `read_write` builder workers
  4. `blind_verify`: hypothesis-blind multi-turn verification trace from `blind_verify` workers

Supports both native `saina.harness` layouts (`<run>/state.json` + `worker_sessions/`)
and nested external runner layouts (`<trial>/agent/graphd/state.json` + `<trial>/agent/pi/sessions/` + `<trial>/result.json`).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .ui import discover_sessions


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _pi_jsonl_to_chatml(jsonl_path: Path, packet_text: str) -> list[dict[str, Any]]:
    """Convert one Pi worker session JSONL into clean ChatML messages (tool calls + tool results + assistant text)."""
    messages: list[dict[str, Any]] = []
    if packet_text:
        messages.append({"role": "user", "content": packet_text})

    lines = jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines()
    for raw in lines:
        if not raw.strip():
            continue
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if ev.get("type") != "message":
            continue
        msg = ev.get("message") or {}
        role = msg.get("role")
        content = msg.get("content") or []

        if role == "user":
            if not packet_text:
                if isinstance(content, str):
                    messages.append({"role": "user", "content": content})
                elif isinstance(content, list):
                    txt = "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("text"))
                    if txt.strip():
                        messages.append({"role": "user", "content": txt})
        elif role == "assistant" and isinstance(content, list):
            text_parts: list[str] = []
            thinking_parts: list[str] = []
            tool_calls: list[dict[str, Any]] = []
            for blk in content:
                if not isinstance(blk, dict):
                    continue
                bt = blk.get("type")
                if bt == "thinking" and blk.get("thinking"):
                    thinking_parts.append(str(blk["thinking"]))
                elif bt == "text" and blk.get("text"):
                    text_parts.append(str(blk["text"]))
                elif bt == "toolCall":
                    args = blk.get("arguments")
                    args_str = json.dumps(args) if not isinstance(args, str) else args
                    tool_calls.append(
                        {
                            "id": str(blk.get("id") or f"call_{len(tool_calls) + 1}"),
                            "type": "function",
                            "function": {
                                "name": str(blk.get("name") or "tool"),
                                "arguments": args_str,
                            },
                        }
                    )
            asst_msg: dict[str, Any] = {"role": "assistant", "content": "\n".join(text_parts).strip()}
            if thinking_parts:
                asst_msg["reasoning_content"] = "\n".join(thinking_parts).strip()
            if tool_calls:
                asst_msg["tool_calls"] = tool_calls
            if asst_msg["content"] or tool_calls or thinking_parts:
                messages.append(asst_msg)
        elif role == "toolResult":
            if isinstance(content, list):
                txt = "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("text"))
            elif isinstance(content, str):
                txt = content
            else:
                txt = ""
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(msg.get("toolCallId") or ""),
                    "name": str(msg.get("toolName") or "tool"),
                    "content": txt,
                }
            )
    return messages


def _find_worker_session_dir(gdir: Path, worker_id: str) -> Path | None:
    candidates = [
        gdir / "worker_sessions" / worker_id,
        gdir.parent / "pi" / "sessions" / worker_id,
        gdir.parent / "sessions" / worker_id,
    ]
    for cand in candidates:
        if cand.is_dir():
            return cand
    return None


def _find_packet_text(gdir: Path, worker_id: str, scope: str) -> str:
    pdir = gdir / "packets"
    if not pdir.is_dir():
        return ""
    matches = sorted(pdir.glob(f"*_{worker_id}_{scope}.md"))
    if not matches:
        matches = sorted(pdir.glob(f"*_{worker_id}_*.md"))
    if matches:
        return matches[0].read_text(encoding="utf-8", errors="replace")
    return ""


def extract_run_examples(
    session_dir: Path | str,
    *,
    only_passing: bool = True,
    require_verified: bool = True,
    exclude_blocked_planner_turns: bool = True,
) -> list[dict[str, Any]]:
    """Extract 4-role ChatML SFT examples from one completed run directory."""
    gdir = Path(session_dir).expanduser().resolve()
    if (gdir / "graphd" / "state.json").is_file() and not (gdir / "state.json").is_file():
        gdir = gdir / "graphd"
    st = _load_json(gdir / "state.json")
    if not isinstance(st, dict):
        return []

    trial_dir = gdir.parent.parent if gdir.name == "graphd" else gdir.parent
    result_doc = _load_json(trial_dir / "result.json")
    reward = None
    if isinstance(result_doc, dict):
        reward = ((result_doc.get("verifier_result") or {}).get("rewards") or {}).get("reward")

    verified = st.get("goal_status") == "verified"
    passed = (reward is not None and float(reward) >= 1.0) or (reward is None and verified)
    if only_passing and not passed:
        return []
    if require_verified and not verified:
        return []

    task_label = trial_dir.name if gdir.name == "graphd" else gdir.name
    examples: list[dict[str, Any]] = []

    # 1. Planner turns (`phase_snapshots/turn_NN_planner.json`)
    snaps_dir = gdir / "phase_snapshots"
    if snaps_dir.is_dir():
        for pf in sorted(snaps_dir.glob("turn_*_planner.json")):
            rec = _load_json(pf)
            if not isinstance(rec, dict) or not isinstance(rec.get("patch"), dict):
                continue
            pr = rec.get("patch_result") or {}
            inv_errors = pr.get("invariant_errors") or []
            if exclude_blocked_planner_turns and inv_errors:
                continue
            examples.append(
                {
                    "role": "planner",
                    "task": task_label,
                    "session_dir": str(gdir),
                    "turn": int(rec.get("turn") or 0),
                    "reward": reward,
                    "goal_status": st.get("goal_status"),
                    "effective_outcome": pr.get("effective_outcome"),
                    "cost_usd": float(rec.get("cost_usd") or 0.0),
                    "messages": [
                        {"role": "system", "content": str(rec.get("system_prompt") or "")},
                        {"role": "user", "content": str(rec.get("user_prompt") or "")},
                        {"role": "assistant", "content": json.dumps(rec["patch"], indent=2)},
                    ],
                }
            )

    # 2-4. Disposable Worker traces (`read_only`, `read_write`, `blind_verify`)
    rec_dir = gdir / "receipts"
    seen_workers: set[str] = set()
    if rec_dir.is_dir():
        for rf in sorted(rec_dir.glob("r*.json"), key=lambda p: (len(p.stem), p.stem)):
            rec = _load_json(rf)
            if not isinstance(rec, dict):
                continue
            scope = str(rec.get("tool_scope") or "")
            if scope not in ("read_only", "read_write", "blind_verify"):
                continue
            if not bool(rec.get("complete", True)):
                continue
            wid = str(
                rec.get("worker_id")
                or next((v for k, v in rec.items() if k.endswith("_id") and k not in ("action_id", "snapshot_id", "receipt_id")), "")
            )
            if not wid or wid in seen_workers:
                continue
            seen_workers.add(wid)

            sdir = _find_worker_session_dir(gdir, wid)
            packet_text = _find_packet_text(gdir, wid, scope)
            messages: list[dict[str, Any]] = []
            if sdir is not None:
                jsonls = sorted(sdir.glob("*.jsonl"))
                if jsonls:
                    messages = _pi_jsonl_to_chatml(jsonls[0], packet_text)
            if not messages and packet_text and rec.get("summary"):
                # Fallback compact trace when raw worker JSONL wasn't captured
                messages = [
                    {"role": "user", "content": packet_text},
                    {"role": "assistant", "content": str(rec["summary"])},
                ]
            if len(messages) < 2:
                continue

            examples.append(
                {
                    "role": scope,
                    "task": task_label,
                    "session_dir": str(gdir),
                    "receipt_id": rec.get("id"),
                    "action_id": rec.get("action_id"),
                    "worker_id": wid,
                    "write_revision": int(rec.get("write_revision") or 0),
                    "tool_calls": int(rec.get("tool_calls") or 0),
                    "reward": reward,
                    "goal_status": st.get("goal_status"),
                    "cost_usd": float(rec.get("cost_usd") or 0.0),
                    "messages": messages,
                }
            )

    return examples


def export_dataset(
    roots: list[Path | str],
    output_path: Path | str,
    *,
    only_passing: bool = True,
    require_verified: bool = True,
    exclude_blocked_planner_turns: bool = True,
) -> dict[str, Any]:
    """Scan `roots` for harness runs and export a 4-role ChatML JSONL training dataset."""
    sessions = discover_sessions(roots)
    all_examples: list[dict[str, Any]] = []
    included_sessions = 0
    for sess in sessions:
        exs = extract_run_examples(
            sess["path"],
            only_passing=only_passing,
            require_verified=require_verified,
            exclude_blocked_planner_turns=exclude_blocked_planner_turns,
        )
        if exs:
            included_sessions += 1
            all_examples.extend(exs)

    out = Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fp:
        for ex in all_examples:
            fp.write(json.dumps(ex) + "\n")

    by_role: dict[str, int] = {"planner": 0, "read_only": 0, "read_write": 0, "blind_verify": 0}
    chars_by_role: dict[str, list[int]] = {k: [] for k in by_role}
    for ex in all_examples:
        r = str(ex.get("role") or "")
        if r in by_role:
            by_role[r] += 1
            chars_by_role[r].append(sum(len(json.dumps(m)) for m in ex.get("messages") or []))

    avg_chars = {
        r: (round(sum(v) / len(v)) if v else 0)
        for r, v in chars_by_role.items()
    }
    return {
        "output_path": str(out),
        "sessions_scanned": len(sessions),
        "sessions_included": included_sessions,
        "total_examples": len(all_examples),
        "by_role": by_role,
        "avg_chars_by_role": avg_chars,
    }
