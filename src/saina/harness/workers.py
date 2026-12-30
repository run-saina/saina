"""Local workspace snapshot manager and built-in disposable worker adapters (stdlib only)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil
import tarfile
import time
from typing import Any

from .scanner import IGNORE_DIRS, is_venv
from .types import Receipt


@dataclass
class ManifestDiff:
    added: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)

    @property
    def mutated(self) -> bool:
        return bool(self.added or self.modified or self.deleted)

    def summary(self) -> str:
        parts = []
        if self.modified:
            parts.append(f"modified({len(self.modified)}): {', '.join(self.modified[:8])}")
        if self.added:
            parts.append(f"added({len(self.added)}): {', '.join(self.added[:8])}")
        if self.deleted:
            parts.append(f"deleted({len(self.deleted)}): {', '.join(self.deleted[:8])}")
        return "; ".join(parts)


class LocalSnapshotManager:
    """Stdlib tar.gz + sha256 workspace snapshots for read-only enforcement, rollback, and full unified diffs."""

    def __init__(
        self,
        workspace: Path | str,
        snapshots_dir: Path | str,
        *,
        exclude_paths: list[Path | str] | None = None,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.snapshots_dir = Path(snapshots_dir).expanduser().resolve()
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self._exclude_abs: set[Path] = {self.snapshots_dir}
        for p in exclude_paths or []:
            self._exclude_abs.add(Path(p).expanduser().resolve())
        self.manifests: dict[str, dict[str, str]] = {}
        self._baseline_stats: dict[str, tuple[int, int, int]] = {}
        self.workspace_graph: dict[str, Any] | None = None

    @staticmethod
    def _stamp(path: Path) -> tuple[int, int, int]:
        info = path.stat()
        return (info.st_ino, info.st_size, info.st_ctime_ns)

    def changed_since_baseline(self) -> set[str]:
        """Hash only files with changed metadata at tool boundaries."""
        before = self.manifests["snap_001"]
        current = dict(self._iter_files())
        changed = set(before) ^ set(current)
        for name in before.keys() & current.keys():
            path = current[name]
            if self._baseline_stats.get(name) != self._stamp(path):
                if hashlib.sha256(path.read_bytes()).hexdigest() != before[name]:
                    changed.add(name)
        return changed

    def _is_excluded(self, path: Path) -> bool:
        resolved = path.resolve()
        for ex in self._exclude_abs:
            if resolved == ex or ex in resolved.parents:
                return True
        return False

    def _iter_files(self) -> list[tuple[str, Path]]:
        files: list[tuple[str, Path]] = []
        for dirpath, dirnames, filenames in os.walk(self.workspace):
            cur_dir = Path(dirpath)
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in IGNORE_DIRS and not d.startswith(".saina") and not self._is_excluded(cur_dir / d) and not is_venv(cur_dir / d)
            )
            for fn in sorted(filenames):
                full = cur_dir / fn
                if full.is_symlink() or not full.is_file() or self._is_excluded(full):
                    continue
                rel = full.relative_to(self.workspace).as_posix()
                files.append((rel, full))
        return files

    def snapshot_path(self, snap_id: str) -> Path:
        return self.snapshots_dir / f"{snap_id}.tar.gz"

    def snapshot(self, snap_id: str, *, strict: bool = False) -> dict[str, str]:
        """Capture a tar.gz snapshot and return `{rel_path: sha256}` manifest."""
        manifest: dict[str, str] = {}
        tpath = self.snapshot_path(snap_id)
        with tarfile.open(tpath, "w:gz", compresslevel=1) as tf:
            for rel, full in self._iter_files():
                try:
                    data = full.read_bytes()
                    if snap_id == "snap_001":
                        self._baseline_stats[rel] = self._stamp(full)
                except OSError:
                    if strict:
                        raise
                    continue
                manifest[rel] = hashlib.sha256(data).hexdigest()
                tf.add(full, arcname=rel, recursive=False)
        self.manifests[snap_id] = manifest
        return manifest

    def diff(self, snap_a: str, snap_b: str) -> ManifestDiff:
        ma = self.manifests.get(snap_a) or {}
        mb = self.manifests.get(snap_b) or {}
        added = sorted(k for k in mb if k not in ma)
        deleted = sorted(k for k in ma if k not in mb)
        modified = sorted(k for k in mb if k in ma and mb[k] != ma[k])
        return ManifestDiff(added=added, modified=modified, deleted=deleted)

    def rollback(self, snap_id: str) -> None:
        """Restore workspace files cleanly to `snap_id`, removing files added since `snap_id`."""
        tpath = self.snapshot_path(snap_id)
        if not tpath.is_file():
            raise FileNotFoundError(f"Snapshot {snap_id} not found at {tpath}")
        target_manifest = self.manifests.get(snap_id) or {}
        for rel, full in self._iter_files():
            if rel not in target_manifest:
                try:
                    full.unlink()
                except OSError:
                    pass
        with tarfile.open(tpath, "r:gz") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                dest = (self.workspace / member.name).resolve()
                if self.workspace not in dest.parents and dest != self.workspace:
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is not None:
                    dest.write_bytes(extracted.read())

    def code_diff(self, base_snap_id: str, changed_files: list[str], *, max_file_bytes: int | None = 500_000) -> str:
        """Compute FULL unified diff of ALL modified/added text files without silent truncation."""
        if not changed_files:
            return ""
        tpath = self.snapshot_path(base_snap_id)
        if not tpath.is_file():
            return ""
        out: list[str] = []
        with tarfile.open(tpath, "r:gz") as tf:
            members = {m.name: m for m in tf.getmembers()}
            for rel in changed_files:
                p = self.workspace / rel
                # A previously tracked regular file can have become a symlink
                # inside a worker namespace. Never follow it from the host.
                if p.is_symlink() or not p.resolve().is_relative_to(self.workspace):
                    continue
                deleted = not p.exists() and rel in members
                if not deleted and (not p.is_file() or (max_file_bytes is not None and p.stat().st_size > max_file_bytes)):
                    continue
                try:
                    new_text = "" if deleted else p.read_bytes().decode("utf-8")
                    new_lines = new_text.splitlines()
                except Exception:
                    continue
                old_text = ""
                old_lines: list[str] = []
                if rel in members:
                    ef = tf.extractfile(members[rel])
                    if ef is not None:
                        try:
                            old_text = ef.read().decode("utf-8")
                            old_lines = old_text.splitlines()
                        except Exception:
                            pass
                diff_lines = list(
                    difflib.unified_diff(
                        old_lines,
                        new_lines,
                        fromfile=f"a/{rel}",
                        tofile="/dev/null" if deleted else f"b/{rel}",
                        n=3,
                        lineterm="",
                    )
                )
                if diff_lines:
                    out.append("\n".join(diff_lines))
                elif old_text != new_text:
                    out.append(f"{rel}: line endings changed")
        return "\n\n".join(out)


def infer_inspected_files(tool_receipts: str, known_baseline_files: list[str]) -> list[str]:
    """Deterministically infer which baseline workspace files a worker inspected from command headers."""
    if not tool_receipts or not known_baseline_files:
        return []
    cmd_headers = "\n".join(
        ln for ln in tool_receipts.splitlines() if ln.startswith("[OK] ") or ln.startswith("[ERR] ")
    )
    return [
        rel
        for rel in known_baseline_files
        if rel in cmd_headers or (len(Path(rel).name) >= 5 and Path(rel).name in cmd_headers)
    ]


def parse_pi_session_jsonl(session_dir: Path, prev_line_counts: dict[str, int]) -> dict[str, Any]:
    """Parse FULL Pi JSONL session receipts without silent truncation, plus completion status."""
    files = sorted(
        session_dir.glob("*.jsonl"),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
    )
    new_counts = dict(prev_line_counts)
    assistant_texts: list[str] = []
    tool_events: list[str] = []
    tc_by_id: dict[str, str] = {}
    tool_calls = 0
    assistant_turns = 0
    last_asst_had_tools = False
    last_stop_reason = ""
    last_error_message = ""
    cost_usd = 0.0
    in_tok = 0
    cache_tok = 0
    out_tok = 0

    for sf in files:
        bn = sf.name
        lines = sf.read_text(encoding="utf-8", errors="replace").splitlines()
        start = int(prev_line_counts.get(bn, 0))
        new_counts[bn] = len(lines)
        for raw in lines[start:]:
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
            usage = msg.get("usage") or {}
            if isinstance(usage, dict):
                c = usage.get("cost")
                if isinstance(c, dict):
                    cost_usd += float(c.get("total") or 0.0)
                elif isinstance(c, (int, float)):
                    cost_usd += float(c)
                inp = int(usage.get("input") or 0)
                cr = int(usage.get("cacheRead") or 0)
                cw = int(usage.get("cacheWrite") or 0)
                in_tok += inp + cr + cw
                cache_tok += cr
                out_tok += int(usage.get("output") or 0)

            content = msg.get("content") or []
            if role == "assistant" and isinstance(content, list):
                assistant_turns += 1
                last_stop_reason = str(msg.get("stopReason") or "")
                last_error_message = str(msg.get("errorMessage") or "")
                this_had_tools = False
                turn_texts = []
                for blk in content:
                    if not isinstance(blk, dict):
                        continue
                    bt = blk.get("type")
                    if bt == "text" and blk.get("text"):
                        turn_texts.append(str(blk["text"]))
                    elif bt == "toolCall":
                        this_had_tools = True
                        tool_calls += 1
                        tid = str(blk.get("id") or "")
                        tname = str(blk.get("name") or "tool")
                        args = blk.get("arguments") or {}
                        brief = (
                            str(args.get("command") or args.get("path") or json.dumps(args))
                            if isinstance(args, dict)
                            else str(args)
                        )
                        if tid:
                            tc_by_id[tid] = f"{tname}({brief})"
                if turn_texts:
                    assistant_texts.append("\n".join(turn_texts))
                last_asst_had_tools = this_had_tools
            elif role == "toolResult":
                tid = str(msg.get("toolCallId") or "")
                tname = tc_by_id.get(tid, str(msg.get("toolName") or "tool"))
                is_err = bool(msg.get("isError"))
                if isinstance(content, list):
                    parts = [str(b["text"]) for b in content if isinstance(b, dict) and b.get("text")]
                elif isinstance(content, str):
                    parts = [content]
                else:
                    parts = []
                ex = "\n".join(parts).strip()
                tool_events.append(f"[{'ERR' if is_err else 'OK'}] {tname}\n{ex}")

    return {
        "final_text": assistant_texts[-1].strip() if assistant_texts else "(no assistant summary)",
        "tool_receipts": "\n\n".join(tool_events) if tool_events else "(no tool calls recorded)",
        "tool_calls": tool_calls,
        "assistant_turns": assistant_turns,
        "last_asst_had_tools": last_asst_had_tools,
        "last_stop_reason": last_stop_reason,
        "last_error_message": last_error_message,
        "cost_usd": round(cost_usd, 6),
        "input_tokens": in_tok,
        "cache_tokens": cache_tok,
        "output_tokens": out_tok,
        "new_line_counts": new_counts,
    }


class PiWorker:
    """Built-in `WorkerAdapter` spawning local `pi --print --mode json` workers via stdin (zero ARG_MAX, zero turn caps).

    When `system_prompt` is provided, it is kept strictly immutable across fresh and `--continue`
    invocations so resumed worker sessions never invalidate their KV-cache prefix.
    """

    def __init__(
        self,
        *,
        model: str | None = None,
        provider: str | None = None,
        sessions_root: Path | str | None = None,
        pi_bin: str = "pi",
        system_prompt: str | None = None,
        extra_args: list[str] | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        if model and "/" in model and not provider:
            provider, model = model.split("/", 1)
        self.provider = provider
        self.model = model
        self.sessions_root = Path(sessions_root).expanduser().resolve() if sessions_root else None
        self.pi_bin = pi_bin
        self.system_prompt = system_prompt
        self.extra_args = list(extra_args or [])
        self.env = dict(env or {})
        self._line_counts: dict[str, dict[str, int]] = {}

    def has_session(self, worker_id: str) -> bool:
        return worker_id in self._line_counts

    async def execute(
        self,
        *,
        action: dict[str, Any],
        worker_id: str,
        packet: str,
        packet_path: Path,
        workspace: Path,
        use_continue: bool,
        known_baseline_files: list[str],
    ) -> Receipt:
        exe = shutil.which(self.pi_bin)
        if not exe:
            raise RuntimeError(f"Pi executable '{self.pi_bin}' not found on PATH")

        sroot = self.sessions_root or (packet_path.parent.parent / "worker_sessions")
        session_dir = sroot / worker_id
        session_dir.mkdir(parents=True, exist_ok=True)

        thinking = str(action.get("thinking") or "low")
        proc_env = {**os.environ, **self.env}

        async def _invoke_pi(prompt_bytes: bytes, *, resume: bool) -> tuple[int, bytes, float]:
            cmd = [exe, "--print", "--mode", "json", "--session-dir", str(session_dir)]
            if resume:
                cmd.append("--continue")
            if self.provider:
                cmd.extend(["--provider", self.provider])
            if self.model:
                cmd.extend(["--model", self.model])
            cmd.extend(["--thinking", thinking])
            if self.system_prompt:
                cmd.extend(["--append-system-prompt", self.system_prompt])
            cmd.extend(self.extra_args)

            t0 = time.perf_counter()
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(workspace),
                env=proc_env,
            )
            out_b, _err_b = await proc.communicate(input=prompt_bytes)
            return int(proc.returncode or 0), out_b, time.perf_counter() - t0

        def _is_retryable_api_err(parsed_obj: dict[str, Any]) -> bool:
            if str(parsed_obj.get("last_stop_reason") or "").lower() != "error":
                return False
            emsg = str(parsed_obj.get("last_error_message") or "").lower()
            return any(tok in emsg for tok in ("429", "402", "in_flight_budget", "500", "502", "503", "504", "overloaded", "timeout", "rate"))

        rc_int, stdout_b, dur_s = await _invoke_pi(
            packet.encode("utf-8"),
            resume=bool(use_continue and self.has_session(worker_id)),
        )
        parsed = parse_pi_session_jsonl(session_dir, self._line_counts.get(worker_id, {}))
        self._line_counts[worker_id] = parsed["new_line_counts"]

        # Automatic backoff retry on transient Pi API errors (429 / transient 402 / 5xx)
        for retry_delay in (15.0, 35.0, 75.0):
            if not _is_retryable_api_err(parsed):
                break
            await asyncio.sleep(retry_delay)
            has_prior_work = int(parsed.get("tool_calls") or 0) > 0
            retry_prompt = (
                "Previous API call hit a transient rate/budget error. Continue cleanly from where you left off."
                if has_prior_work
                else packet
            )
            r_rc, r_out, r_dur = await _invoke_pi(retry_prompt.encode("utf-8"), resume=has_prior_work)
            rc_int = r_rc
            if r_out:
                stdout_b = r_out
            dur_s += r_dur
            r_parsed = parse_pi_session_jsonl(session_dir, self._line_counts.get(worker_id, {}))
            self._line_counts[worker_id] = r_parsed["new_line_counts"]
            if str(r_parsed.get("final_text") or "") != "(no assistant summary)":
                parsed["final_text"] = r_parsed["final_text"]
            parsed["last_asst_had_tools"] = r_parsed["last_asst_had_tools"]
            parsed["last_stop_reason"] = r_parsed["last_stop_reason"]
            parsed["last_error_message"] = r_parsed["last_error_message"]
            parsed["cost_usd"] = round(float(parsed["cost_usd"]) + float(r_parsed["cost_usd"]), 6)
            parsed["input_tokens"] = int(parsed["input_tokens"]) + int(r_parsed["input_tokens"])
            parsed["cache_tokens"] = int(parsed["cache_tokens"]) + int(r_parsed["cache_tokens"])
            parsed["output_tokens"] = int(parsed["output_tokens"]) + int(r_parsed["output_tokens"])
            parsed["tool_calls"] = int(parsed["tool_calls"]) + int(r_parsed["tool_calls"])
            if r_parsed.get("tool_receipts") and not str(r_parsed["tool_receipts"]).startswith("(no tool"):
                if str(parsed.get("tool_receipts") or "").startswith("(no tool"):
                    parsed["tool_receipts"] = str(r_parsed["tool_receipts"])
                else:
                    parsed["tool_receipts"] = str(parsed["tool_receipts"]) + "\n\n" + str(r_parsed["tool_receipts"])

        # Automatic 1-shot recovery when a worker ran tools cleanly (rc=0) but ended without emitting text
        if (
            rc_int == 0
            and str(parsed.get("last_stop_reason") or "").lower() != "error"
            and not bool(parsed.get("last_asst_had_tools"))
            and int(parsed.get("tool_calls") or 0) > 0
            and str(parsed.get("final_text") or "") == "(no assistant summary)"
        ):
            nudge = (
                "You completed your tool calls without emitting a final text summary. "
                "Write your complete, self-contained final summary now based on what you already inspected — "
                "do NOT run any additional tool calls."
            )
            n_rc, n_out, n_dur = await _invoke_pi(nudge.encode("utf-8"), resume=True)
            dur_s += n_dur
            n_parsed = parse_pi_session_jsonl(session_dir, self._line_counts.get(worker_id, {}))
            self._line_counts[worker_id] = n_parsed["new_line_counts"]
            if n_rc == 0 and str(n_parsed.get("final_text") or "") != "(no assistant summary)":
                parsed["final_text"] = n_parsed["final_text"]
                parsed["last_asst_had_tools"] = n_parsed["last_asst_had_tools"]
            parsed["last_stop_reason"] = n_parsed["last_stop_reason"]
            parsed["last_error_message"] = n_parsed["last_error_message"]
            if n_out and not stdout_b:
                stdout_b = n_out
            parsed["cost_usd"] = round(float(parsed["cost_usd"]) + float(n_parsed["cost_usd"]), 6)
            parsed["input_tokens"] = int(parsed["input_tokens"]) + int(n_parsed["input_tokens"])
            parsed["cache_tokens"] = int(parsed["cache_tokens"]) + int(n_parsed["cache_tokens"])
            parsed["output_tokens"] = int(parsed["output_tokens"]) + int(n_parsed["output_tokens"])
            parsed["tool_calls"] = int(parsed["tool_calls"]) + int(n_parsed["tool_calls"])
            if n_parsed.get("tool_receipts") and not str(n_parsed["tool_receipts"]).startswith("(no tool"):
                parsed["tool_receipts"] = str(parsed["tool_receipts"]) + "\n\n" + str(n_parsed["tool_receipts"])

        elapsed_s = round(dur_s, 2)
        raw_final_text = str(parsed["final_text"])
        has_assistant_summary = raw_final_text != "(no assistant summary)"
        api_failed = str(parsed.get("last_stop_reason") or "").lower() == "error"

        if rc_int == 124:
            complete, stop_reason, timed_out = False, "timed_out", True
        elif rc_int != 0:
            complete, stop_reason, timed_out = False, f"exit_{rc_int}", False
        elif api_failed:
            complete, stop_reason, timed_out = False, "api_error", False
        elif bool(parsed.get("last_asst_had_tools")):
            complete, stop_reason, timed_out = False, "stopped_mid_tool", False
        elif not has_assistant_summary:
            complete, stop_reason, timed_out = False, "empty_summary", False
        else:
            complete, stop_reason, timed_out = True, "completed", False

        final_text = raw_final_text
        if api_failed and not has_assistant_summary:
            err_detail = str(parsed.get("last_error_message") or "unknown provider error")[:500]
            final_text = f"(worker API error: {err_detail})"
        elif not has_assistant_summary and rc_int != 0 and stdout_b:
            final_text = stdout_b.decode("utf-8", "replace").strip()[-4000:] or final_text

        in_tok = int(parsed["input_tokens"])
        cache_tok = int(parsed["cache_tokens"])
        kv_pct = round(100.0 * cache_tok / in_tok, 1) if in_tok > 0 else 0.0
        tool_receipts = str(parsed["tool_receipts"])

        return Receipt(
            action_id=str(action["id"]),
            worker_id=worker_id,
            tool_scope=str(action.get("tool_scope") or "read_only"),
            thinking=thinking,
            use_continue=bool(use_continue),
            exit_code=rc_int,
            timed_out=timed_out,
            complete=complete,
            stop_reason=stop_reason,
            tool_calls=int(parsed["tool_calls"]),
            inspected_files=infer_inspected_files(tool_receipts, known_baseline_files),
            summary=final_text,
            tool_receipts=tool_receipts,
            cost_usd=float(parsed["cost_usd"]),
            input_tokens=in_tok,
            cache_tokens=cache_tok,
            output_tokens=int(parsed["output_tokens"]),
            kv_cache_pct=kv_pct,
            elapsed_s=elapsed_s,
        )
