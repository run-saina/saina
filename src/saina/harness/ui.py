"""Live desktop/mobile Visualizer server + single-file offline HTML trace exporter (stdlib only).

Reads directly from disk — works with zero running daemon during or after any `saina.harness` run.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

UI_TEMPLATE = Path(__file__).with_name("ui_template.html")
_STATIC_MARKER = "<!--SAINA_STATIC_INJECT-->"


def _load_telemetry(gdir: Path) -> dict[str, Any] | None:
    for cand in (gdir / "harness_telemetry.json", gdir.parent / "harness_telemetry.json"):
        if cand.is_file():
            try:
                return json.loads(cand.read_text(encoding="utf-8"))
            except Exception:
                pass
    return None


def _session_summary(gdir: Path, st: dict[str, Any], st_path: Path) -> dict[str, Any]:
    parts = gdir.parts
    if gdir.name == "graphd" and len(parts) >= 4:
        sid = "__".join(parts[-4:-1]).replace("/", "_")
        label = gdir.parent.parent.name if gdir.parent.name == "agent" else gdir.parent.name
        run_group = gdir.parent.parent.parent.parent.name if len(parts) >= 6 else ""
        trial_dir = gdir.parent.parent
    else:
        sid = "__".join(parts[-2:]).replace("/", "_") if len(parts) >= 2 else gdir.name
        label = gdir.name
        run_group = gdir.parent.name if gdir.parent != gdir else ""
        trial_dir = gdir.parent

    reward = None
    res_f = trial_dir / "result.json"
    if res_f.is_file():
        try:
            rd = json.loads(res_f.read_text(encoding="utf-8"))
            reward = ((rd.get("verifier_result") or {}).get("rewards") or {}).get("reward")
        except Exception:
            pass

    telem = _load_telemetry(gdir)
    conds = st.get("conditions") or {}
    sat = sum(1 for c in conds.values() if c.get("status") == "satisfied")
    recs = st.get("receipt_index") or []
    tot_cost = None
    if telem:
        tot_cost = telem.get("total_cost_usd", telem.get("total_cost_usd_estimated"))
    if tot_cost is None:
        rsum = 0.0
        for rf in (gdir / "receipts").glob("*.json"):
            try:
                rsum += float(json.loads(rf.read_text(encoding="utf-8")).get("cost_usd") or 0.0)
            except Exception:
                pass
        tot_cost = round(rsum, 4)

    return {
        "id": sid,
        "path": str(gdir),
        "label": label,
        "run_group": run_group,
        "turn": st.get("turn", 0),
        "goal_status": st.get("goal_status", "open"),
        "goal_preview": str(st.get("goal_statement") or "")[:140],
        "conditions_verified": sat,
        "conditions_total": len(conds),
        "facts_total": len(st.get("facts") or {}),
        "actions_total": len(st.get("actions") or {}),
        "receipts_total": len(recs),
        "verifier_reward": reward,
        "total_cost_usd": tot_cost,
        "updated_ts": st_path.stat().st_mtime,
    }


def discover_sessions(roots: list[Path | str]) -> list[dict[str, Any]]:
    """Discover all harness run directories under `roots` (supports both `<run>/state.json` and `.../graphd/state.json`)."""
    sessions: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for raw_root in roots:
        root = Path(raw_root).expanduser().resolve()
        if not root.exists():
            continue
        candidates: list[Path] = []
        if (root / "state.json").is_file():
            candidates.append(root / "state.json")
        for st_path in root.rglob("state.json"):
            if "phase_snapshots" in st_path.parts:
                continue
            candidates.append(st_path)
        for st_path in candidates:
            gdir = st_path.parent.resolve()
            if gdir in seen:
                continue
            try:
                st = json.loads(st_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(st, dict) or "goal_statement" not in st or "conditions" not in st:
                continue
            seen.add(gdir)
            sessions.append(_session_summary(gdir, st, st_path))
    sessions.sort(key=lambda s: s["updated_ts"], reverse=True)
    return sessions


def append_steer(session_dir: Path | str, payload: dict[str, Any]) -> Path:
    """Append a steering JSON command to `<session_dir>/steer.jsonl`."""
    gdir = Path(session_dir).expanduser().resolve()
    if (gdir / "graphd" / "state.json").is_file() and not (gdir / "state.json").is_file():
        gdir = gdir / "graphd"
    inbox = gdir / "steer.jsonl"
    inbox.parent.mkdir(parents=True, exist_ok=True)
    with inbox.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(payload) + "\n")
    return inbox


def load_session_bundle(
    session_dir: Path | str,
    *,
    turn: str = "latest",
    include_all_turns: bool = False,
) -> dict[str, Any]:
    """Load full visualizer payload for one harness run directory."""
    gdir = Path(session_dir).expanduser().resolve()
    if (gdir / "graphd" / "state.json").is_file() and not (gdir / "state.json").is_file():
        gdir = gdir / "graphd"
    st_path = gdir / "state.json"
    if not st_path.is_file():
        raise FileNotFoundError(f"No state.json found in {gdir}")

    latest_graph = json.loads(st_path.read_text(encoding="utf-8"))
    sess = _session_summary(gdir, latest_graph, st_path)
    snaps = sorted((gdir / "phase_snapshots").glob("turn_*.json"))
    snap_names = [p.stem for p in snaps]

    if turn != "latest" and (gdir / "phase_snapshots" / f"{turn}.json").is_file():
        selected_graph = json.loads((gdir / "phase_snapshots" / f"{turn}.json").read_text(encoding="utf-8"))
    else:
        selected_graph = latest_graph

    receipts: dict[str, Any] = {}
    if (gdir / "receipts").is_dir():
        for rf in sorted((gdir / "receipts").glob("*.json")):
            try:
                receipts[rf.stem] = json.loads(rf.read_text(encoding="utf-8"))
            except Exception:
                pass

    events: list[dict[str, Any]] = []
    ev_f = gdir / "events.jsonl"
    if ev_f.is_file():
        for line in ev_f.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                try:
                    events.append(json.loads(line))
                except ValueError:
                    pass

    packets = sorted(p.name for p in (gdir / "packets").glob("*.md")) if (gdir / "packets").is_dir() else []
    telem = _load_telemetry(gdir)

    verifier_out = ""
    for cand in (gdir / "verifier" / "test-stdout.txt", gdir.parent.parent / "verifier" / "test-stdout.txt"):
        if cand.is_file():
            verifier_out = cand.read_text(encoding="utf-8", errors="replace")[-6000:]
            break

    bundle: dict[str, Any] = {
        "session": sess,
        "turns": snap_names + ["latest"],
        "selected_turn": turn,
        "graph": selected_graph,
        "receipts": receipts,
        "events": events,
        "packets": packets,
        "telemetry": telem,
        "verifier_stdout": verifier_out,
    }
    if include_all_turns:
        graphs_by_turn: dict[str, Any] = {"latest": latest_graph}
        for p in snaps:
            try:
                graphs_by_turn[p.stem] = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                pass
        packet_contents: dict[str, str] = {}
        if (gdir / "packets").is_dir():
            for pname in packets:
                try:
                    packet_contents[pname] = (gdir / "packets" / pname).read_text(encoding="utf-8", errors="replace")
                except Exception:
                    pass
        bundle["graphs_by_turn"] = graphs_by_turn
        bundle["packet_contents"] = packet_contents
    return bundle


def export_html(session_dir: Path | str, output_path: Path | str) -> Path:
    """Export a single-file self-contained interactive offline HTML trace for `session_dir`."""
    bundle = load_session_bundle(session_dir, turn="latest", include_all_turns=True)
    template = UI_TEMPLATE.read_text(encoding="utf-8")
    # Escape closing script tags safely for inline HTML embedding
    safe_json = json.dumps(bundle).replace("</", "<\\/")
    injection = f"<script>window.__SAINA_STATIC_DATA__ = {safe_json};</script>"
    if _STATIC_MARKER in template:
        html = template.replace(_STATIC_MARKER, injection, 1)
    else:
        html = template.replace("<script>", injection + "\n<script>", 1)
    out = Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out


def make_ui_handler(roots: list[Path | str]):
    def find_session(sid: str) -> dict[str, Any] | None:
        for s in discover_sessions(roots):
            if s["id"] == sid:
                return s
        return None

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: Any) -> None:
            self._send(code, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                html = UI_TEMPLATE.read_bytes() if UI_TEMPLATE.is_file() else b"<h1>ui_template.html missing</h1>"
                self._send(200, html, "text/html; charset=utf-8")
                return

            if path == "/api/sessions":
                self._json(200, {"sessions": discover_sessions(roots)})
                return

            parts = [unquote(p) for p in path.strip("/").split("/")]
            if len(parts) >= 3 and parts[0] == "api" and parts[1] == "sessions":
                sid = parts[2]
                sess = find_session(sid)
                if not sess:
                    self._json(404, {"error": f"session {sid} not found"})
                    return
                gdir = Path(sess["path"])

                if len(parts) == 4 and parts[3] == "state":
                    turn_req = (qs.get("turn") or ["latest"])[0]
                    try:
                        self._json(200, load_session_bundle(gdir, turn=turn_req, include_all_turns=False))
                    except Exception as exc:
                        self._json(500, {"error": str(exc)})
                    return

                if len(parts) == 5 and parts[3] == "packet":
                    fname = Path(parts[4]).name
                    pf = gdir / "packets" / fname
                    if not pf.is_file():
                        self._json(404, {"error": "packet not found"})
                        return
                    self._json(200, {"name": fname, "content": pf.read_text(encoding="utf-8", errors="replace")})
                    return

            self._json(404, {"error": f"unknown endpoint {path}"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            parts = [unquote(p) for p in parsed.path.strip("/").split("/")]
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "sessions" and parts[3] == "steer":
                sess = find_session(parts[2])
                if not sess:
                    self._json(404, {"error": "session not found"})
                    return
                n = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(n) if n > 0 else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except ValueError:
                    self._json(400, {"error": "invalid json"})
                    return
                if not isinstance(payload, dict):
                    self._json(400, {"error": "expected json object"})
                    return
                append_steer(sess["path"], payload)
                self._json(200, {"ok": True})
                return
            self._json(404, {"error": f"unknown endpoint {parsed.path}"})

    return Handler


def serve_ui(
    roots: list[Path | str] | Path | str,
    *,
    host: str = "127.0.0.1",
    port: int = 8878,
    block: bool = True,
) -> ThreadingHTTPServer:
    """Start the live desktop + mobile Saina Harness Visualizer server."""
    root_list = [roots] if isinstance(roots, (str, Path)) else list(roots)
    srv = ThreadingHTTPServer((host, port), make_ui_handler(root_list))
    if block:
        print(
            f"Saina Harness UI listening on http://{host}:{srv.server_address[1]} "
            f"(scanning {[str(Path(r).expanduser().resolve()) for r in root_list]})",
            flush=True,
        )
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            srv.server_close()
    return srv
