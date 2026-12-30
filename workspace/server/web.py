"""Owner-only Tailscale Serve application. The only listener is a private Unix socket."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web
from saina.harness import append_steer

from . import files, stream
from .auth import SignIn
from .browser import BrowserProfile, ChatBrowser, WorkerBridge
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
    host_policy,
    project_path,
    project_roots,
    trusted,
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


def inbox(run):
    commands = list(records(run / "graph/steer.jsonl"))
    messages = [m for m in commands if m["op"] == "user_message"]
    if messages:
        graph = read(run / "graph/state.json", {})
        steps = {m["id"]: m["step"] for m in graph.get("steer_log", []) if m["op"] == "user_message"}
        for message in messages:
            message["step"] = steps.get(message["id"])
    return [m for m in commands if m["op"] != "user_message"], messages


@lru_cache(maxsize=512)
def change_index(path, mtime_ns):
    # Polling needs only revision IDs. Fetch the saved patch when the user opens it.
    data = read(path, {})
    if path.name == "single.json":
        return [{"id": "single", "revision": 1}] if data.get("diff_summary") or data.get("code_diff") else []
    return [
        {"id": r["id"], "revision": r["write_revision"]}
        for r in data.get("receipt_index", [])
        if r.get("tool_scope") == "read_write" and r.get("diff_summary")
    ]


def result(run):
    request = read(run / "request.json")
    steers, messages = inbox(run)
    status = read(run / "status.json", {"state": "running", "phase": "Starting", "streaming": True})
    index = run / "graph" / ("single.json" if status.get("single") else "state.json")
    changes = change_index(index, index.stat().st_mtime_ns) if index.is_file() else []
    return {
        "id": run.name,
        "changes": changes,
        "text": request["text"],
        "attachments": request["attachments"],
        "created": request.get("created", 0),
        "selection": request["model"],
        "deepWork": request.get("deepWork", False),
        "graph": graph_info(run),
        "steers": steers,
        "messages": messages,
        "followupOf": request.get("followupOf"),
        **status,
    }


def interrupt(run, status, **fields):
    ended = now()
    for worker in status.get("workers", []):
        if worker["state"] == "running":
            worker.update(state="interrupted", ended=ended)
    save(run / "status.json", {**status, **fields, "ended": ended})


class Service:
    def __init__(self, access, password):
        self.origin = access["origin"]
        self.login = access["login"]
        require(self.login and self.origin.startswith("https://"))
        self.sign_in = SignIn(password)
        self.catalog = Catalog()
        self.profile = BrowserProfile(SESSIONS.parent / "browser-profile")
        self.browsers = {}
        self.jobs = {}
        self.watchers = set()
        self.terms = defaultdict(dict)
        self.locks = defaultdict(asyncio.Lock)
        self.importing = set()
        self.claims = {}
        self.closing = False

    def browser(self, folder):
        if folder.name not in self.browsers:
            self.browsers[folder.name] = ChatBrowser(folder, self.profile)
        return self.browsers[folder.name]

    def info(self, folder):
        meta = read(folder / "session.json")
        job = self.jobs.get(folder.name)
        phase = read(job[0] / "status.json", {}).get("phase", "Starting") if job else None
        return {
            **meta,
            "trusted": trusted(folder),
            "canTrust": bool(host_policy()),
            "busy": bool(job) or folder.name in self.importing,
            "phase": "Copying files" if folder.name in self.importing else phase,
            "browser": self.browsers[folder.name].info() if folder.name in self.browsers else None,
            "writableTerminal": self.writable_terminal(Path(meta.get("project") or folder / "files")),
            "terminals": [t.info() for t in self.terms.get(folder.name, {}).values()],
        }

    def changed(self, folder, **fields):
        meta = read(folder / "session.json")
        save(folder / "session.json", {**meta, "updated": now(), **fields})

    async def watch(self, folder, run, proc, bridge):
        await proc.wait()
        await bridge.close()
        # Serialize the last enqueue and the handoff. A late message must
        # belong to either the finishing run or its successor, never both.
        async with self.locks[folder.name]:
            status = read(run / "status.json", {})
            if status.get("state", "running") == "running":
                interrupt(run, status, state="error", phase="Interrupted", error="The local process exited early.")
                status["state"] = "error"
            self.jobs.pop(folder.name, None)
            try:
                self.changed(folder, last=status["state"])
                if self.closing or status["state"] in ("error", "stopped"):
                    return
                _, messages = inbox(run)
                pending = [m["text"] for m in messages if m["step"] is None]
                if pending:
                    # No further planner step (e.g. a single worker or a message
                    # during the final answer). Continue with the same routing.
                    spec = read(run / "request.json")
                    await self.spawn(folder, {
                        **spec, "created": now(), "text": "\n\n".join(pending),
                        "attachments": [], "followupOf": run.name,
                    })
            except Exception:
                logging.exception("Could not continue the queued conversation")
            finally:
                if folder.name not in self.jobs:
                    self.claims.pop(folder.name, None)

    def check_project(self, folder):
        path = workspace(folder)
        for other, reserved in self.claims.items():
            if other != folder.name and (path.is_relative_to(reserved) or reserved.is_relative_to(path)):
                raise Problem("Another chat is editing this project. Wait for it to finish.")

    def writable_terminal(self, path):
        return any(
            term.exit is None and not term.readonly
            and (path.is_relative_to(term.cwd) or term.cwd.is_relative_to(path))
            for terms in self.terms.values() for term in terms.values()
        )

    def idle(self, folder):
        require(
            folder.name not in self.jobs and folder.name not in self.importing,
            "Wait for this session to finish or press Stop.",
        )

    async def launch(self, folder, data):
        require(not self.profile.clearing, "Wait for the browser data reset to finish.")
        self.idle(folder)
        self.check_project(folder)
        self.claims[folder.name] = workspace(folder)
        try:
            return await self.start_job(folder, data)
        finally:
            if folder.name not in self.jobs:
                self.claims.pop(folder.name, None)

    def attachments(self, folder, data):
        names = data.get("attachments", [])
        require(isinstance(names, list), "Invalid attachments.")
        root = workspace(folder)
        for name in names:
            contained(root, name, file=True)
        return names

    async def start_job(self, folder, data):
        deep_work = read(folder / "session.json").get("deepWork") is True
        require(data.get("deepWork", deep_work) is deep_work, "Chat mode changed. Check the mode and send again.")
        text = data["text"].strip()
        require(0 < len(text) <= 200000, "Enter a message of up to 200,000 characters.")
        attachments = self.attachments(folder, data)
        model = await self.catalog.resolve(data["model"])
        planner = await self.catalog.resolve(data["planner"]) if deep_work and data.get("planner") else model
        defaults = {}
        for g in await self.catalog.items():
            if g["id"] in NAMES and g["models"]:
                defaults[g["id"]] = await self.catalog.resolve(
                    next((x for x in g["models"] if x["selected"]), g["models"][0])
                )
        workers, pinned = {}, {}
        for role, default in zip(ROLES, ("claude", "codex", "agy")):
            if role == "blind_verify" and not deep_work:
                continue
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
        return await self.spawn(folder, {
            "text": text,
            "deepWork": deep_work,
            "created": now(),
            "trusted": trusted(folder),
            "cwd": str(workspace(folder)),
            "attachments": attachments,
            "model": model,
            "planner": planner,
            "workers": workers,
            "pinned": pinned,
            "defaults": defaults,
        })

    async def spawn(self, folder, spec):
        run = folder / "runs" / uid()
        spec["writableTerminal"] = self.writable_terminal(Path(spec["cwd"]))
        save(run / "request.json", spec)
        text, model = spec["text"], spec["model"]
        meta = read(folder / "session.json")
        title = meta["title"]
        if title == "New session":
            title = " ".join(text.split())[:54].strip()
        self.changed(folder, title=title, model=model)
        bridge = WorkerBridge(self.browser(folder), run)
        try:
            await bridge.start()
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
            await bridge.close()
            save(
                run / "status.json",
                {"state": "error", "phase": "Start failed", "error": "Could not start the harness."},
            )
            raise Problem("Could not start the harness.") from None
        self.jobs[folder.name] = (run, proc)
        watch = asyncio.create_task(self.watch(folder, run, proc, bridge))
        self.watchers.add(watch)
        watch.add_done_callback(self.watchers.discard)
        return run.name

    async def cleanup(self, app):
        self.closing = True
        for _, proc in list(self.jobs.values()):
            if proc.returncode is None:
                proc.terminate()
        await asyncio.gather(
            *(t.stop() for terms in self.terms.values() for t in terms.values()),
            *list(self.watchers),
            return_exceptions=True,
        )

        await asyncio.gather(*(b.close() for b in self.browsers.values()), return_exceptions=True)
        await self.profile.close()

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
            if h.get("Sec-Fetch-Site", "none") not in ("same-origin", "none") and handler not in (
                index,
                asset,
            ):
                raise web.HTTPForbidden(text="Open the workspace directly.")
            if req.method == "POST" and h.get("X-Saina") != "workspace":
                raise web.HTTPForbidden(text="Use the workspace client.")
            req[SERVICE] = self
            if handler in (index, asset, sign_in):
                response = await handler(req)
            else:
                session = self.sign_in.authorize(req)
                stream = h.get("Upgrade", "").lower() == "websocket" or req.match_info.get("part") == "events"
                transport = req.transport
                if stream and transport:
                    session.streams.add(transport)
                try:
                    response = await handler(req)
                finally:
                    if stream:
                        session.streams.discard(transport)
        except web.HTTPException as exc:
            response = web.json_response({"error": exc.text}, status=exc.status)
            if "Retry-After" in exc.headers:
                response.headers["Retry-After"] = exc.headers["Retry-After"]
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
API = "/access/{scope}/api"


@routes.post("/auth/login")
async def sign_in(req):
    if not req.content_length or req.content_length > 4096:
        raise web.HTTPBadRequest(text="Invalid sign-in request.")
    return await req[SERVICE].sign_in.verify(await req.json())


@routes.get(API + "/auth")
async def auth_status(req):
    return out({"authenticated": True})


@routes.post(API + "/logout")
async def logout(req):
    return req[SERVICE].sign_in.logout(req.match_info["scope"])


@routes.get(API + "/models")
async def models(req):
    return out(await req[SERVICE].catalog.items("refresh" in req.query))


@routes.post(API + "/providers")
async def provider(req):
    data = await req.json()
    if data.get("discover"):
        return out(await list_models(data))
    return out({"id": update_provider(data)})


@routes.get(API + "/folders")
async def browse(req):
    if req.query.get("host") == "1":
        require(host_policy(), "Trusted host access is disabled.")
        path = req.query.get("path", "")
        if not path:
            return out({"dirs": [str(p) for p in project_roots() if p.is_dir()], "parent": "", "selectable": False})
        root = project_path(path, browsing=True)
        dirs = []
        for child in root.iterdir():
            if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
                continue
            try:
                dirs.append(str(project_path(str(child), browsing=True)))
            except Problem:
                continue
        return out({"dirs": sorted(dirs, key=str.lower),
                    "parent": "" if root in project_roots() else str(root.parent),
                    "selectable": root not in project_roots()})
    return out(files.browse(req.query.get("path", "")))


@routes.get(API + "/sessions")
async def listing(req):
    service = req[SERVICE]
    items = [service.info(m.parent) for m in SESSIONS.glob("*/session.json")]
    return out(sorted(items, key=lambda x: -x["updated"]))


@routes.post(API + "/sessions")
async def create(req):
    data = await req.json()
    key = uid()
    folder = SESSIONS / key
    workspace(folder).mkdir(parents=True)
    meta = {
        "id": key,
        "title": safe_line(data.get("title", "New session")),
        "deepWork": False,
        "created": now(),
        "updated": now(),
        "archived": False,
        "trusted": host_policy().get("default") is True,
    }
    save(folder / "session.json", meta)
    return out(req[SERVICE].info(folder))


@routes.get(API + "/s/{sid}")
async def view(req):
    folder = session(req.match_info["sid"])
    meta = req[SERVICE].info(folder)
    history = [result(run) for run in runs(folder)]
    forwarded = {item["followupOf"] for item in history if item["followupOf"]}
    for item in history:
        if item["id"] in forwarded:
            item["messages"] = [m for m in item["messages"] if m["step"] is not None]
    try:
        root = workspace(folder)
        empty, error = not any(root.iterdir()), ""
    except (OSError, Problem) as exc:
        root = meta.get("project") or folder / "files"
        empty, error = False, str(exc)
    return out(
        {
            "session": meta,
            "path": str(root),
            "folderError": error,
            "empty": empty,
            "runs": history,
        }
    )


@routes.post(API + "/s/{sid}/{action}")
async def action(req):
    service = req[SERVICE]
    folder = session(req.match_info["sid"])
    kind = req.match_info["action"]
    async with service.locks[folder.name]:
        if kind == "upload":
            service.idle(folder)
            service.check_project(folder)
            service.claims[folder.name] = workspace(folder)
            try:
                return out(await files.upload(folder, req))
            finally:
                service.claims.pop(folder.name, None)
        data = await req.json()
        if kind == "message":
            current = service.jobs.get(folder.name)
            if current:
                run, _ = current
                text = data["text"].strip()
                require(0 < len(text) <= 200000, "Enter a message of up to 200,000 characters.")
                references = service.attachments(folder, data)
                if references:
                    text += "\n\nReferenced workspace files: " + json.dumps(references, ensure_ascii=False)
                    require(len(text) <= 200000, "Message and file references exceed 200,000 characters.")
                message = {"op": "user_message", "id": uid(), "text": text, "created": now()}
                append_steer(run / "graph", message)
                return out({"id": run.name, "queued": message["id"]})
            return out({"id": await service.launch(folder, data)})
        if kind == "settings":
            updates = {}
            if "title" in data:
                updates["title"] = safe_line(data["title"])
            if "archived" in data:
                service.idle(folder)
                if data["archived"]:
                    require(not any(t.exit is None and not t.readonly for t in service.terms.get(folder.name, {}).values()),
                            "End this chat's writable terminals before archiving.")
                updates["archived"] = bool(data["archived"])
            if "model" in data:
                updates["model"] = await service.catalog.resolve(data["model"])
            if "deepWork" in data:
                service.idle(folder)
                require(isinstance(data["deepWork"], bool), "Invalid Deep work setting.")
                updates["deepWork"] = data["deepWork"]
            if "routing" in data:
                routing = {}
                for key in [*ROLES, "planner"]:
                    spec = data["routing"].get(key)
                    if spec:
                        require(key == "planner" or spec["backend"] in NAMES)
                        routing[key] = await service.catalog.resolve(spec)
                updates["routing"] = routing
            if updates.get("archived") and folder.name in service.browsers:
                await service.browsers.pop(folder.name).close()
            service.changed(folder, **updates)
            return out(service.info(folder))
        if kind == "workspace":
            service.idle(folder)
            require(not any(t.exit is None for t in service.terms.get(folder.name, {}).values()),
                    "End this chat's terminals before switching folders.")
            enabled = data.get("trusted") is True
            require(not enabled or host_policy(), "Trusted host access is disabled.")
            path = data.get("project") or None
            if path:
                require(enabled, "Choose trusted host to use a real project.")
                path = str(project_path(path))
            service.changed(folder, trusted=enabled, project=path)
            return out(service.info(folder))
        if kind == "import":
            require(not read(folder / "session.json").get("project"), "Switch to session files before importing.")
            service.idle(folder)
            require(not read(folder / "session.json").get("source"), "A project is already attached.")
            require(
                not any(t.exit is None for t in service.terms.get(folder.name, {}).values()),
                "End this session's terminals before importing.",
            )
            service.importing.add(folder.name)
            try:
                copied = await asyncio.to_thread(files.import_copy, workspace(folder), data["path"])
                service.changed(folder, source=copied["source"], trusted=False)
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
        if kind == "forget-browser":
            require(data.get("scope") == "all-chats", "Confirm clearing all shared site data.")
            require(not service.jobs and not service.claims and not service.profile.clearing,
                    "Wait for all chats to finish before clearing shared site data.")
            service.profile.clearing = True
            try:
                await asyncio.gather(*(b.close() for b in service.browsers.values()))
                await service.profile.close(forget=True)
            finally:
                service.profile.clearing = False
            return out({"cleared": True})
        if kind == "end-browser":
            service.idle(folder)
            await service.browser(folder).close()
            return out({"stopped": True})
        if kind == "terminal":
            require(folder.name not in service.importing)
            term = Terminal(
                folder, data["backend"], folder.name in service.jobs or data.get("readonly") is True
            )
            if not term.readonly:
                require(not read(folder / "session.json")["archived"], "Restore this session first.")
            if not term.readonly:
                service.check_project(folder)
            service.terms[folder.name][term.id] = term
            try:
                await term.start(data)
            except BaseException:
                service.terms[folder.name].pop(term.id, None)
                raise
            return out(term.info())
        if kind == "end":
            term = service.terms[folder.name][identifier(data["id"])]
            await term.stop()
            service.terms[folder.name].pop(term.id)
            return out({"stopped": True})
        raise web.HTTPNotFound()


@routes.get(API + "/s/{sid}/browser")
async def browser(req):
    folder = session(req.match_info["sid"])
    require(not read(folder / "session.json")["archived"], "Restore this session first.")
    require(web.WebSocketResponse().can_prepare(req).ok, "WebSocket required.")
    return await req[SERVICE].browser(folder).connect(req)


@routes.get(API + "/s/{sid}/term/{tid}")
async def terminal(req):
    folder = session(req.match_info["sid"])
    term = req[SERVICE].terms[folder.name].get(identifier(req.match_info["tid"]))
    require(term, "Terminal not found.")
    return await term.connect(req)


@routes.get(API + "/s/{sid}/files")
async def files_view(req):
    folder = session(req.match_info["sid"])
    return out(files.files(folder, req.query.get("path", "")))


@routes.get(API + "/s/{sid}/file")
async def file_view(req):
    return files.open_file(session(req.match_info["sid"]), req)


@routes.get(API + "/s/{sid}/r/{rid}/{part}")
async def evidence(req):
    folder = session(req.match_info["sid"])
    run = run_dir(folder, req.match_info["rid"])
    part = req.match_info["part"]
    graph = run / "graph"
    if part == "events":
        return await stream.events(req, run)
    if part == "diff":
        key = req.query["id"]
        require(key == "single" or re.fullmatch("r[0-9]+", key))
        path = graph / "single.json" if key == "single" else graph / "receipts" / (key + ".json")
        receipt = require(read(path), "Changes not found.")
        return out({k: receipt[k] for k in (
            "diff_summary", "code_diff", "modified_files", "added_files", "deleted_files"
        ) if k in receipt})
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
    service = Service(access, read(CONFIG / "password.json"))
    web.run_app(
        service.create(),
        path=os.environ["WORKSPACE_SOCKET"],
        access_log=None,
        shutdown_timeout=8,
        handler_cancellation=False,
    )
