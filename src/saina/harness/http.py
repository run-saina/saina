"""Optional thin HTTP server exposing an in-process `GraphStore` for multi-process or cross-language workers."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any
from urllib.parse import urlparse

from .store import GraphStore


def make_store_handler(store: GraphStore):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(n) if n > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self._send(200, {"ok": True, "turn": store.turn, "goal_status": store.goal_status})
            elif path == "/state":
                self._send(200, store.get_state_payload())
            elif path == "/frontier":
                self._send(200, store.get_frontier())
            elif path.startswith("/receipt/"):
                rid = path.split("/receipt/", 1)[1]
                rec = store.get_receipt(rid)
                if rec is None:
                    self._send(404, {"error": f"receipt {rid} not found"})
                else:
                    self._send(200, rec)
            else:
                self._send(404, {"error": f"unknown GET {path}"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json()
            except Exception as exc:
                self._send(400, {"error": f"invalid json: {exc}"})
                return
            if path == "/patch":
                self._send(200, store.apply_patch(body))
            elif path == "/receipt":
                self._send(200, store.add_receipt(body))
            elif path == "/steer":
                self._send(200, store.apply_steer(body))
            else:
                self._send(404, {"error": f"unknown POST {path}"})

    return Handler


def serve_store(
    store: GraphStore,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    background: bool = True,
) -> tuple[ThreadingHTTPServer, str]:
    """Expose `store` over HTTP on `(host, port)`. Returns `(server, base_url)`."""
    srv = ThreadingHTTPServer((host, port), make_store_handler(store))
    bound_port = int(srv.server_address[1])
    url = f"http://{host}:{bound_port}"
    if background:
        t = threading.Thread(target=srv.serve_forever, daemon=True, name=f"saina-harness-http-{bound_port}")
        t.start()
    else:
        srv.serve_forever()
    return srv, url
