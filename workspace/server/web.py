"""Owner-only Tailscale Serve application. The only listener is a private Unix socket."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
from collections import defaultdict
from urllib.parse import urlsplit

from aiohttp import web
from saina.harness import append_steer

from . import files, stream
from .catalog import Catalog, list_models, update_provider
from .common import (
    APP,
    CONFIG,
    NAMES,
    ROLES,
    SESSIONS,
    Problem,
    contained,
    identifier,
    now,
    read,
    records,
    require,
    run_dir,
    runs,
    safe_line,
    save,
    session,
    uid,
    workspace,
)
from .terminals import Terminal

SECURITY = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "font-src 'self'; connect-src 'self'; img-src 'self' blob: data:; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'",
}
routes = web.RouteTableDef()


def out(data):
    return web.json_response(data)


def graph_info(run):
    state = run / "graph/state.json"
    return state.stat().st_mtime_ns // 1000 if state.is_file() else 0


def result(run):
    request = read(run / "request.json")
    status = read(run / "status.json", {"state": "running", "phase": "Starting", "streaming": True})
    return {
        "id": run.name,
        "text": request["text"],
        "attachments": request["attachments"],
        "created": request.get("created", 0),
        "selection": request["model"],
        "graph": graph_info(run),
        "steers": list(records(run / "graph/steer.jsonl")),
        **status,
    }


def interrupt(run, status, **fields):
    ended = now()
    for worker in status.get("workers", []):
        if worker["state"] == "running":
            worker.update(state="interrupted", ended=ended)
    save(run / "status.json", {**status, **fields, "ended": ended})


class Service:
    def __init__(self, access):
        self.origin = access["origin"]
        self.login = access["login"]
        require(self.login and self.origin.startswith("https://"))
        self.catalog = Catalog()
        self.jobs = {}
        self.watchers = set()
        self.terms = defaultdict(dict)
        self.locks = defaultdict(asyncio.Lock)
        self.importing = set()

    def info(self, folder):
        meta = read(folder / "session.json")
        job = self.jobs.get(folder.name)
        phase = read(job[0] / "status.json", {}).get("phase", "Starting") if job else None
        return {
            **meta,
            "busy": bool(job) or folder.name in self.importing,
            "phase": "Copying files" if folder.name in self.importing else phase,
            "terminals": [t.info() for t in self.terms.get(folder.name, {}).values()],
        }

    def changed(self, folder, **fields):
        meta = read(folder / "session.json")
        save(folder / "session.json", {**meta, "updated": now(), **fields})

    async def watch(self, folder, run, proc):
        await proc.wait()
        status = read(run / "status.json", {})
        if status.get("state", "running") == "running":
            interrupt(
                run, status, state="error", phase="Interrupted", error="The local process exited early."
            )
            status["state"] = "error"
        self.jobs.pop(folder.name, None)
        self.changed(folder, last=status["state"])

    def idle(self, folder, *, edit=False):
        require(
            folder.name not in self.jobs and folder.name not in self.importing,
            "Wait for this session to finish or press Stop.",
        )
        if edit:
            require(
                not any(t.exit is None and not t.readonly for t in self.terms[folder.name].values()),
                "End the writable terminal before running the harness. This protects your changes during rollback.",
            )

    async def launch(self, folder, data):
        self.idle(folder, edit=True)
        text = data["text"].strip()
        require(0 < len(text) <= 200000, "Enter a message of up to 200,000 characters.")
        attachments = data.get("attachments", [])
        for name in attachments:
            contained(workspace(folder), name, file=True)
        model = await self.catalog.resolve(data["model"])
        planner = await self.catalog.resolve(data["planner"]) if data.get("planner") else model
        defaults = {}
        for g in await self.catalog.items():
            if g["id"] in NAMES and g["models"]:
                defaults[g["id"]] = await self.catalog.resolve(
                    next((x for x in g["models"] if x["selected"]), g["models"][0])
                )
        workers, pinned = {}, {}
        for role, default in zip(ROLES, ("claude", "codex", "agy")):
            spec = data.get("workers", {}).get(role)
            pinned[role] = bool(spec)
            if spec:
                require(spec["backend"] in NAMES, "Choose a native worker.")
                workers[role] = await self.catalog.resolve(spec)
            elif default in defaults:
                workers[role] = defaults[default]
            else:
                # The interface can still answer conversational requests. No silent worker substitution.
                workers[role] = {"backend": default, "unavailable": True}
        run = folder / "runs" / uid()
        save(
            run / "request.json",
            {
                "text": text,
                "created": now(),
                "attachments": attachments,
                "model": model,
                "planner": planner,
                "workers": workers,
                "pinned": pinned,
                "defaults": defaults,
            },
        )
        meta = read(folder / "session.json")
        title = meta["title"]
        if title == "New session":
            title = " ".join(text.split())[:54].strip()
        self.changed(folder, title=title, model=model)
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-B",
                "-m",
                "server.job",
                folder.name,
                run.name,
                cwd=APP,
                env={**os.environ, "PYTHONPATH": str(APP.parent / "src")},
                stdin=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            save(
                run / "status.json",
                {"state": "error", "phase": "Start failed", "error": "Could not start the harness."},
            )
            raise Problem("Could not start the harness.") from None
        self.jobs[folder.name] = (run, proc)
        watch = asyncio.create_task(self.watch(folder, run, proc))
        self.watchers.add(watch)
        watch.add_done_callback(self.watchers.discard)
        return run.name

    async def cleanup(self, app):
        for _, proc in list(self.jobs.values()):
            if proc.returncode is None:
                proc.terminate()
        await asyncio.gather(
            *(t.stop() for terms in self.terms.values() for t in terms.values()),
            *list(self.watchers),
            return_exceptions=True,
        )

    @web.middleware
    async def security(self, req, handler):
        h = req.headers
        origin = h.getall("Origin", [])
        mutating = req.method not in ("GET", "HEAD") or h.get("Upgrade", "").lower() == "websocket"
        try:
            if h.getall("Tailscale-User-Login", []) != [self.login]:
                raise web.HTTPForbidden(text="Use the owner's Tailscale account.")
            # Tailscale Serve targets a private Unix socket with Host: localhost.
            if h.get("Host") not in ("localhost", urlsplit(self.origin).netloc):
                raise web.HTTPForbidden(text="Unexpected host.")
            if (origin or mutating) and origin != [self.origin]:
                raise web.HTTPForbidden(text="Unexpected origin.")
            if h.get("Sec-Fetch-Site", "none") not in ("same-origin", "none") and req.path.startswith(
                "/api/"
            ):
                raise web.HTTPForbidden(text="Open the workspace directly.")
            if req.method == "POST" and h.get("X-Saina") != "workspace":
                raise web.HTTPForbidden(text="Use the workspace client.")
            req[SERVICE] = self
            response = await handler(req)
        except web.HTTPException as exc:
            response = web.json_response({"error": exc.text}, status=exc.status)
        except Problem as exc:
            response = web.json_response({"error": str(exc)}, status=422)
        except (
            KeyError,
            ValueError,
            TypeError,
            IndexError,
            AttributeError,
            FileExistsError,
            FileNotFoundError,
        ):
            response = web.json_response({"error": "Invalid request or missing file."}, status=400)
        except Exception:
            logging.exception("Workspace handler failed")
            response = web.json_response({"error": "Unexpected server error."}, status=500)
        for key, value in SECURITY.items():
            response.headers.setdefault(key, value)
        return response

    def create(self):
        SESSIONS.mkdir(parents=True, exist_ok=True, mode=0o700)
        for meta in SESSIONS.glob("*/session.json"):
            for run in runs(meta.parent):
                status = read(run / "status.json", {})
                if status.get("state", "running") == "running":
                    interrupt(run, status, state="stopped", phase="Interrupted by restart")
                    self.changed(meta.parent, last="stopped")
        app = web.Application(middlewares=[self.security], client_max_size=files.MAX_UPLOAD + 1)
        app.add_routes(routes)
        app.on_cleanup.append(self.cleanup)
        return app


SERVICE = web.RequestKey("service", Service)


@routes.get("/api/models")
async def models(req):
    return out(await req[SERVICE].catalog.items("refresh" in req.query))


@routes.post("/api/providers")
async def provider(req):
    data = await req.json()
    if data.get("discover"):
        return out(await list_models(data))
    return out({"id": update_provider(data)})


@routes.get("/api/folders")
async def browse(req):
    return out(files.browse(req.query.get("path", "")))


@routes.get("/api/sessions")
async def listing(req):
    service = req[SERVICE]
    items = [service.info(m.parent) for m in SESSIONS.glob("*/session.json")]
    return out(sorted(items, key=lambda x: -x["updated"]))


@routes.post("/api/sessions")
async def create(req):
    data = await req.json()
    key = uid()
    folder = SESSIONS / key
    workspace(folder).mkdir(parents=True)
    meta = {
        "id": key,
        "title": safe_line(data.get("title", "New session")),
        "created": now(),
        "updated": now(),
        "archived": False,
    }
    save(folder / "session.json", meta)
    return out(meta)


@routes.get("/api/s/{sid}")
async def view(req):
    folder = session(req.match_info["sid"])
    return out(
        {
            "session": req[SERVICE].info(folder),
            "path": str(workspace(folder)),
            "runs": [result(run) for run in runs(folder)],
        }
    )


@routes.post("/api/s/{sid}/{action}")
async def action(req):
    service = req[SERVICE]
    folder = session(req.match_info["sid"])
    kind = req.match_info["action"]
    async with service.locks[folder.name]:
        if kind == "upload":
            service.idle(folder, edit=True)
            return out(await files.upload(folder, req))
        data = await req.json()
        if kind == "message":
            return out({"id": await service.launch(folder, data)})
        if kind == "settings":
            updates = {}
            if "title" in data:
                updates["title"] = safe_line(data["title"])
            if "archived" in data:
                service.idle(folder, edit=True)
                updates["archived"] = bool(data["archived"])
            if "model" in data:
                updates["model"] = await service.catalog.resolve(data["model"])
            if "routing" in data:
                routing = {}
                for key in [*ROLES, "planner"]:
                    spec = data["routing"].get(key)
                    if spec:
                        require(key == "planner" or spec["backend"] in NAMES)
                        routing[key] = await service.catalog.resolve(spec)
                updates["routing"] = routing
            service.changed(folder, **updates)
            return out(service.info(folder))
        if kind == "import":
            service.idle(folder, edit=True)
            require(not runs(folder), "Import into a new session.")
            service.importing.add(folder.name)
            try:
                copied = await asyncio.to_thread(files.import_copy, workspace(folder), data["path"])
                service.changed(folder, source=copied["source"])
                return out(copied)
            finally:
                service.importing.discard(folder.name)
        if kind in ("stop", "steer"):
            current = service.jobs.get(folder.name)
            require(current and current[0].name == data["run"], "This run has already finished.")
            run, proc = current
            if kind == "stop":
                if proc.returncode is None:
                    proc.terminate()
                return out({"stopping": True})
            graph = read(run / "graph/state.json")
            status = read(run / "status.json")
            require(
                graph and graph["goal_status"] == "open" and status["state"] == "running",
                "Steering is available while planning and executing.",
            )
            op = data["op"]
            if op == "add_condition":
                parent = data.get("parent_id") or "g1"
                require(
                    parent == "g1"
                    or any(
                        parent in graph[t]
                        for t in ("conditions", "facts", "questions", "actions", "conflicts")
                    )
                )
                text = data["text"].strip()
                require(text and len(text) <= 32000, "Enter a constraint.")
                payload = {"op": op, "text": text, "parent_id": parent}
            else:
                group = {"challenge_fact": "facts", "mark_conflict_advisory": "conflicts"}.get(op)
                require(group and data["id"] in graph[group], "Invalid steering target.")
                payload = {"op": op, "id": data["id"]}
            append_steer(run / "graph", payload)
            return out({"queued": True})
        if kind == "terminal":
            require(folder.name not in service.importing)
            term = Terminal(
                folder, data["backend"], folder.name in service.jobs or data.get("readonly") is True
            )
            if not term.readonly:
                require(not read(folder / "session.json")["archived"], "Restore this session first.")
            await term.start(data)
            service.terms[folder.name][term.id] = term
            return out(term.info())
        if kind == "end":
            term = service.terms[folder.name][identifier(data["id"])]
            await term.stop()
            service.terms[folder.name].pop(term.id)
            return out({"stopped": True})
        raise web.HTTPNotFound()


@routes.get("/api/s/{sid}/term/{tid}")
async def terminal(req):
    folder = session(req.match_info["sid"])
    term = req[SERVICE].terms[folder.name].get(identifier(req.match_info["tid"]))
    require(term, "Terminal not found.")
    return await term.connect(req)


@routes.get("/api/s/{sid}/files")
async def files_view(req):
    folder = session(req.match_info["sid"])
    return out(files.files(folder, req.query.get("path", "")))


@routes.get("/api/s/{sid}/file")
async def file_view(req):
    return files.open_file(session(req.match_info["sid"]), req)


@routes.get("/api/s/{sid}/r/{rid}/{part}")
async def evidence(req):
    folder = session(req.match_info["sid"])
    run = run_dir(folder, req.match_info["rid"])
    part = req.match_info["part"]
    graph = run / "graph"
    if part == "events":
        return await stream.events(req, run)
    if part == "single":
        return out(require(read(graph / "single.json"), "Worker evidence not found."))
    if part == "graph":
        snaps = graph / "phase_snapshots"
        turns = sorted(
            int(f.stem.split("_")[-1]) for f in snaps.glob("turn_*.json") if re.fullmatch(r"turn_\d+", f.stem)
        )
        turn = req.query.get("turn", "live")
        if turn == "live":
            state = read(graph / "state.json")
        else:
            require(int(turn) in turns)
            state = read(snaps / f"turn_{int(turn):02d}.json")
        require(state, "The graph is still initializing.")
        return out(
            {
                "graph": state,
                "turns": turns,
                "events": [
                    x for x in records(graph / "events.jsonl") if turn == "live" or x["turn"] <= int(turn)
                ],
                "telemetry": read(graph / "harness_telemetry.json") if turn == "live" else None,
            }
        )
    if part == "receipt":
        key = req.query["id"]
        require(re.fullmatch("r[0-9]+", key))
        return out(require(read(graph / "receipts" / (key + ".json")), "Receipt not found."))
    if part == "trace":
        index = int(req.query["n"])
        worker = read(run / "status.json")["workers"][index]
        packet = contained(graph / "packets", worker["packet"], file=True)
        return out(
            {
                "worker": worker,
                "packet": packet.read_text(),
                "events": list(records(run / f"trace-{index}.jsonl")),
            }
        )
    raise web.HTTPNotFound()


@routes.get("/")
async def index(req):
    return web.FileResponse(APP / "dist/index.html")


@routes.get("/{name}")
async def asset(req):
    name = req.match_info["name"]
    if not re.fullmatch(r"[a-zA-Z0-9._-]+\.(js|css|svg|woff2|webmanifest|png)", name):
        raise web.HTTPNotFound()
    return web.FileResponse(APP / "dist" / name)


if __name__ == "__main__":
    os.umask(0o077)
    access = read(CONFIG / "access.json")
    service = Service(access)
    web.run_app(
        service.create(),
        path=os.environ["WORKSPACE_SOCKET"],
        access_log=None,
        shutdown_timeout=8,
        handler_cancellation=False,
    )
