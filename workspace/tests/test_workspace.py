"""Fast transport and storage tests. No credentials, model requests, or live session changes."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from saina.harness import GraphStore, Receipt, append_steer, compile_worker_packet
from saina.harness.planner import format_planner_input

from server import auth, catalog, common, files, web
from server.isolation import REPORT_RECEIPT, invocation
from server.job import WorkspacePolicy, single_report, workspace_access
from server.models import Output, cli_request, issue
from server.stream import PublicText


class StorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_provider_input_limit(self):
        error = {"code": -32602, "data": {
            "input_error_code": "input_too_large", "actual_chars": 5576508, "max_chars": 1048576,
        }}
        message = str(issue("Codex", error))
        self.assertIn("5,576,508", message)
        self.assertIn("1,048,576", message)
        self.assertNotIn("login", message)
        self.assertNotIn("login", str(issue("Codex", "")))
        self.assertIn("login", str(issue("Codex", "401 Unauthorized")))

    def test_single_report_keeps_full_summary_and_change_lists_outside_raw_evidence(self):
        raw = "evidence" * 200_000
        receipt = Receipt(
            "initial", "worker_01_initial", summary="findings" * 2500 + " end",
            inspected_files=["a.py", "b.py"], modified_files=["a.py"], deleted_files=["b.py"],
            added_files=["c.py"], diff_summary="3 files", tool_receipts=raw,
            code_diff=raw, trajectory=[{"type": "output", "text": raw}],
        )
        checks = {"successful": 1, "commands": 2, "command_results": [{"tool_call": 3, "ok": False}]}
        report = single_report("inspect", receipt, checks, local=True)
        evidence = report["single_worker"]
        for key in ("summary", "inspected_files", "modified_files", "added_files", "deleted_files", "diff_summary"):
            self.assertEqual(evidence[key], getattr(receipt, key))
        self.assertEqual(evidence["checks"], checks)
        self.assertEqual(evidence["receipt_path"], REPORT_RECEIPT)
        self.assertIn("without independent verification", report["status"])
        self.assertNotIn("evidence", json.dumps(report))
        self.assertFalse({"tool_receipts", "code_diff", "trajectory"} & evidence.keys())
        self.assertEqual(receipt.tool_receipts, raw)
        remote = single_report("inspect", receipt, checks, local=False)["single_worker"]
        self.assertIn("unavailable", remote["receipt_access"])
        self.assertEqual(remote["receipt_path"], "graph/single.json")

    def test_report_receipt_cannot_be_combined_with_workspace_or_writes(self):
        receipt = self.root / "single.json"
        receipt.write_text("{}")
        args = ("codex", [], self.root / "home", self.root / "scratch")
        for options in ({"trusted": True}, {"write": True}, {"files": self.root}, {"terminal": True}):
            with self.assertRaises(common.Problem):
                invocation(*args, receipt=receipt, **options)

    def test_report_read_tool_only_for_receipt(self):
        for backend in ("claude", "agy"):
            spec = {"backend": backend, "target": "model", "effort": ""}
            for access in (False, True):
                args, _ = cli_request(spec, "", worker=False, write=False, resume="", images=(), read_receipt=access)
                if backend == "claude":
                    self.assertEqual(args[args.index("--tools") + 1], "Read" if access else "")
                else:
                    perms = json.loads(args[args.index("--settings") + 1])["permissions"]
                    self.assertEqual(perms["allow"], ["read_file(*)"] if access else [])
                    self.assertIn("command(*)", perms["deny"])
                    self.assertIn("write_file(*)", perms["deny"])

    def test_command_outcomes_follow_parallel_tool_ids(self):
        reply = Output()
        def emit(*_):
            pass

        reply.start("a", "Read", "test.py", False, emit)
        reply.start("b", "Bash", "pytest", True, emit)
        reply.start("c", "Bash", "ruff", True, emit)
        reply.end("c", "", True, emit)
        reply.end("a", "", True, emit)
        reply.end("b", "", False, emit)
        self.assertEqual(reply.command_results, [{"tool_call": 3, "ok": True}, {"tool_call": 2, "ok": False}])

    def test_regular_chat_keeps_graph_opt_in(self):
        policy = WorkspacePolicy()
        self.assertEqual(policy.route("hello", {"kind": "answer"}), "chat")
        for kind in ("single_worker", "work", "harness"):
            self.assertEqual(policy.route("inspect", {"kind": kind, "multi_step": True}), "single_worker")
        from saina.harness import Harness, SingleWorkerMonitor
        folder = self.root / "project"
        folder.mkdir()
        harness = Harness(model=None, worker=None, workspace=folder, state_dir=self.root / "state", routing_policy=policy)
        baseline = harness.prepare_baseline()
        monitor = SingleWorkerMonitor(policy, baseline, baseline.workspace_graph, False)
        self.assertNotIn("escalate_to_graph", monitor.packet("inspect"))
        for _ in range(2):
            monitor.record("check", False)
        receipt = Receipt("initial", "worker_01_initial")
        monitor.finish(receipt, set())
        self.assertEqual(receipt.escalation["trigger"], "retry_loop")
        self.assertFalse(monitor.should_escalate)

    def test_deep_work_routes_every_task_to_the_graph(self):
        policy = WorkspacePolicy(deep_work=True)
        for kind in ("chat", "answer"):
            self.assertEqual(policy.route("hello", {"kind": kind}), "chat")
        for kind in ("single_worker", "work", "harness"):
            self.assertEqual(policy.route("inspect", {"kind": kind}), "harness")

    def test_links_and_parent_components(self):
        root = self.root / "workspace"
        nested = root / "subdir"
        nested.mkdir(parents=True)
        (nested / "file").write_text("ok")
        (self.root / "outside").write_text("private")
        (root / "link").symlink_to(self.root / "outside")
        (root / "inside").symlink_to(nested)
        self.assertEqual(common.contained(root, "subdir/file", file=True), nested / "file")
        for path in ("subdir/../link", "link", "../outside", "/etc", "inside/file", "bad\x00"):
            with self.subTest(path=path), self.assertRaises(common.Problem):
                common.contained(root, path)
        with self.assertRaises(common.Problem):
            files.check_scan_paths(root)
        (root / "link").unlink()
        os.mkfifo(root / "bad.py")
        with self.assertRaises(common.Problem):
            files.check_scan_paths(root)

    def test_project_rollback_preserves_external_files(self):
        from server.snapshots import ProjectSnapshots
        project = self.root / "project"
        project.mkdir()
        (project / "existing").write_text("before")
        (project / "old").write_text("old")
        other = self.root / "outside"
        other.write_text("private")
        (project / "link").symlink_to(other)
        snap = ProjectSnapshots(project, self.root / "snapshots", readonly=False)
        snap.snapshot("snap_001")
        (project / "existing").write_text("after")
        (project / "old").unlink()
        (project / "added").write_text("added")
        snap.snapshot("snap_002")
        snap.rollback("snap_001")
        self.assertEqual((project / "existing").read_text(), "before")
        self.assertEqual((project / "old").read_text(), "old")
        self.assertFalse((project / "added").exists())
        self.assertEqual(other.read_text(), "private")
        (project / "existing").write_text("editor")
        with self.assertRaises(common.Problem):
            snap.rollback("snap_001")
        self.assertEqual((project / "existing").read_text(), "editor")
        snap.readonly = True
        snap.snapshot("snap_003")
        with self.assertRaises(common.Problem):
            snap.rollback("snap_001")
        self.assertEqual((project / "existing").read_text(), "editor")

    def test_import_is_a_copy(self):
        project = self.root / "project"
        target = self.root / "session"
        target.mkdir()
        project.mkdir()
        for name in ("main.py", "auth.json", ".env.local", "local.env", "openrouter.env", "kaggle.json", "key.pem", ".npmrc"):
            (project / name).write_text(name)
        (project / "other.py").symlink_to(project / "main.py")
        (project / "node_modules").mkdir()
        with patch.object(files, "PROJECTS", self.root):
            self.assertEqual(files.import_copy(target, "project")["count"], 1)
        self.assertEqual(list(target.iterdir()), [target / "main.py"])
        (target / "main.py").write_text("changed")
        self.assertEqual((project / "main.py").read_text(), "main.py")

    def test_followups_wait_for_step_and_reach_each_worker_in_order(self):
        graph = self.root / "graph"
        first = {"op": "user_message", "id": "first", "text": "Keep the old names."}
        second = {"op": "user_message", "id": "second", "text": "Also include the files."}
        append_steer(graph, first)
        store = GraphStore(graph, "Review the change")
        self.assertNotIn(first["text"], format_planner_input(store.get_state_payload()))
        self.assertEqual(store.consume_steer_inbox(), 1)
        start = format_planner_input(store.get_state_payload())
        self.assertIn(first["text"], start)
        append_steer(graph, second)
        self.assertNotIn(second["text"], format_planner_input(store.get_state_payload()))
        store.apply_patch({"outcome": "run_frontier"})
        self.assertEqual(store.consume_steer_inbox(), 1)
        self.assertEqual(store.consume_steer_inbox(), 0)
        self.assertEqual([x["step"] for x in web.inbox(self.root)[1]], [1, 2])
        self.assertFalse(store.conditions)
        state = store.get_state_payload()
        prompts = [format_planner_input(state)]
        for role in ("read_only", "read_write", "blind_verify"):
            action = dict(id="a1", title="Review", instruction="Check files", tool_scope=role)
            for resume in (False, True):
                prompts.append(compile_worker_packet(action, state["graph"], [], is_continue=resume))
        for text in prompts:
            self.assertEqual(text.count(first["text"]), 1)
            self.assertEqual(text.count(second["text"]), 1)
            self.assertLess(text.index(first["text"]), text.index(second["text"]))

    def test_partial_followup_is_not_skipped(self):
        graph = self.root / "graph"
        store = GraphStore(graph, "Review files")
        inbox = graph / "steer.jsonl"
        inbox.write_text('{"op":"user_message","id":"m","text":"part')
        self.assertEqual(store.consume_steer_inbox(), 0)
        with inbox.open("a") as f:
            f.write(' two"}\n')
        self.assertEqual(store.consume_steer_inbox(), 1)
        self.assertEqual(store.steer_log[0]["text"], "part two")

    def test_message_stream_arbitrary_fragmentation(self):
        message = 'First line\nQuoted "text" and \\ and a non-BMP character 🌱'
        wire = json.dumps({"kind": "answer", "message": message, "context": "unpublished", "routes": {}})
        public = PublicText(self.root, "message")
        for char in "```json\n" + wire + "\n```":
            public("delta", char)
        self.assertEqual(public.text, message)
        public.complete(message)
        packets = list(common.records(self.root / "public.jsonl"))
        self.assertGreater(len(packets), 2)
        self.assertEqual("".join(p["text"] for p in packets), message)
        self.assertNotIn("unpublished", str(packets))

    def test_only_public_message_or_final_answer_is_emitted(self):
        public = PublicText(self.root, "message")
        public("delta", '{"context":"private","kind":"answer","message":"visible"}')
        self.assertFalse((self.root / "public.jsonl").exists())
        public.complete("visible")
        report = PublicText(self.root, "answer")
        report("command", "internal")
        report("delta", "partial")
        report.complete("edited")
        self.assertEqual(
            [(x["op"], x["text"]) for x in common.records(self.root / "public.jsonl")],
            [("append", "visible"), ("append", "partial"), ("replace", "edited")],
        )

    def test_tool_status_is_recorded_separately_from_prose(self):
        def emit(*_args):
            pass

        reply = Output()
        reply.parse(
            "codex",
            {"type": "item.completed", "item": {"type": "agent_message", "id": "note", "text": "passed"}},
            emit,
        )
        self.assertEqual(reply.successes, 0)
        for i, code in enumerate((1, 0)):
            item = {
                "type": "command_execution",
                "id": str(i),
                "command": "python -m unittest",
                "exit_code": code,
            }
            reply.parse("codex", {"type": "item.completed", "item": item}, emit)
        self.assertEqual((reply.commands, reply.successes), (2, 1))

    def test_provider_cannot_send_a_saved_key_to_another_endpoint(self):
        data = {
            "url": "http://localhost:2001/v1/chat/completions",
            "name": "Local",
            "models": ["m"],
            "key": "test-key",
        }
        with patch.object(catalog, "CONFIG", self.root), patch.object(common, "CONFIG", self.root):
            key = catalog.update_provider(data)
            self.assertEqual(common.providers()[key]["url"], "http://localhost:2001/v1")
            self.assertTrue(common.providers()[key]["stream"])
            with self.assertRaises(common.Problem):
                catalog.validate_api({"id": key, "url": "https://other.invalid/v1"})
            reset = catalog.validate_api({"id": key, "url": "https://other.invalid/v1", "clear": True})
            self.assertFalse(reset["key"])


class WorkspaceApiTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = os.urandom(16).hex()
        cls.record = auth.password_record(cls.password)

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "sessions"
        for module in (web, common):
            self.enterContext(patch.object(module, "SESSIONS", self.root))
        self.enterContext(patch.object(common, "CONFIG", self.root.parent / "settings"))
        self.origin = "https://workspace.invalid"
        self.headers = {
            "Host": "localhost",
            "Origin": self.origin,
            "Tailscale-User-Login": "owner",
            "X-Saina": "workspace",
        }
        self.service = web.Service({"login": "owner", "origin": self.origin}, self.record)
        self.client = TestClient(TestServer(self.service.create()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.api = await self.unlock()

    async def unlock(self):
        result = await self.client.post("/auth/login", headers=self.headers, json={"password": self.password})
        self.assertEqual(result.status, 200)
        cookie = result.headers["Set-Cookie"]
        self.assertIn("Secure", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.headers["Cookie"] = cookie.split(";")[0]
        return "/access/" + (await result.json())["scope"] + "/api"

    async def test_grant_required_for_all_data(self):
        anonymous = {k: v for k, v in self.headers.items() if k != "Cookie"}
        for suffix in [
            "/sessions",
            "/models",
            "/folders",
            "/s/test/file",
            "/s/test/r/x/events",
            "/s/test/term/y",
            "/s/test/browser",
        ]:
            result = await self.client.get(self.api + suffix, headers=anonymous)
            self.assertEqual(result.status, 401)
        result = await self.client.get("/api/sessions", headers=self.headers)
        self.assertEqual(result.status, 401)
        result = await self.client.post(self.api + "/logout", headers=self.headers, json={})
        self.assertEqual(result.status, 200)
        result = await self.client.get(self.api + "/sessions", headers=self.headers)
        self.assertEqual(result.status, 401)

    async def test_login_checks_origin_identity_and_throttle(self):
        for diff in [
            {"Tailscale-User-Login": "someone else"},
            {"Origin": "https://other.invalid"},
            {"X-Saina": ""},
        ]:
            result = await self.client.post(
                "/auth/login", headers={**self.headers, **diff}, json={"password": self.password}
            )
            self.assertEqual(result.status, 403)
        for i in range(auth.MAX_FAILURES + 1):
            result = await self.client.post("/auth/login", headers=self.headers, json={"password": "wrong"})
            self.assertEqual(result.status, 401 if i < auth.MAX_FAILURES else 429)
            self.assertNotIn("Set-Cookie", result.headers)
        self.assertIn("Retry-After", result.headers)

    async def test_session_expires(self):
        scope = self.api.split("/")[2]
        self.service.sign_in.sessions[scope].expires = 0
        response = await self.client.get(self.api + "/sessions", headers=self.headers)
        self.assertEqual(response.status, 401)

    async def create(self):
        res = await self.client.post(self.api + "/sessions", headers=self.headers, json={})
        self.assertEqual(res.status, 200)
        return (await res.json())["id"]

    async def test_shell_terminal_direct_pty_and_project_locks(self):
        sid = await self.create()
        folder = common.session(sid)
        url = f"{self.api}/s/{sid}"
        invalid = await self.client.post(
            url + "/terminal", headers=self.headers, json={"backend": "shell", "run": "x", "worker": 0}
        )
        self.assertEqual(invalid.status, 422)
        self.assertNotIn("shell", common.NAMES)
        for readonly in (False, True):
            response = await self.client.post(
                url + "/terminal", headers=self.headers, json={"backend": "shell", "readonly": readonly}
            )
            self.assertEqual(response.status, 200)
            term = await response.json()
            self.assertEqual(term["backend"], "shell")
            self.assertEqual(term["readonly"], readonly)
            path = common.workspace(folder) / ("blocked" if readonly else "result")
            self.assertEqual(self.service.info(folder)["writableTerminal"], not readonly)
            for deep in (False, True):
                self.service.changed(folder, deepWork=deep)
                with self.assertRaisesRegex(common.Problem, "Enter a message"):
                    await self.service.launch(folder, {"text": "", "deepWork": deep})
            if not readonly:
                upload = await self.client.post(url + "/upload?name=note.md", headers=self.headers, data=b"note")
                self.assertEqual(upload.status, 200)
            ws = await self.client.ws_connect(url + "/term/" + term["id"], headers=self.headers)
            async with asyncio.timeout(8):
                await ws.send_json({"cols": 80, "rows": 24})
                await ws.send_bytes(f"test -t 0 && pwd > {path.name}; exit $?\n".encode())
                async for msg in ws:
                    if isinstance(msg.data, str):
                        code = json.loads(msg.data)["exit"]
                        break
                else:
                    self.fail("Shell closed without an exit code")
            await ws.close()
            if readonly:
                self.assertNotEqual(code, 0)
                self.assertFalse(path.exists())
            else:
                self.assertEqual(code, 0)
                self.assertEqual(path.read_text().strip(), str(common.workspace(folder)))
            self.assertEqual(
                (await self.client.post(url + "/end", headers=self.headers, json={"id": term["id"]})).status, 200
            )
            self.assertFalse(self.service.info(folder)["writableTerminal"])
        self.assertFalse(common.runs(folder))
        self.assertFalse(self.service.jobs)

    async def test_deep_work_is_persistent_and_local_to_one_session(self):
        first, second = await self.create(), await self.create()
        url = f"{self.api}/s/{first}"
        self.assertFalse(self.service.info(common.session(first))["deepWork"])
        for value in (True, False):
            response = await self.client.post(url + "/settings", headers=self.headers, json={"deepWork": value})
            self.assertEqual(response.status, 200)
            self.assertIs(self.service.info(common.session(first))["deepWork"], value)
            self.assertFalse(self.service.info(common.session(second))["deepWork"])
            stale = await self.client.post(url + "/message", headers=self.headers, json={"deepWork": not value})
            self.assertEqual(stale.status, 422)
        invalid = await self.client.post(url + "/settings", headers=self.headers, json={"deepWork": "false"})
        self.assertEqual(invalid.status, 422)

    async def test_owner_origin_and_method_guards(self):
        for diff in (
            {"Host": "wrong"},
            {"Tailscale-User-Login": "visitor"},
            {"Origin": "https://wrong.invalid"},
            {"X-Saina": "no"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            with self.subTest(diff=diff):
                res = await self.client.post(
                    self.api + "/sessions", headers={**self.headers, **diff}, json={}
                )
                self.assertEqual(res.status, 403)
        self.assertFalse(list(self.root.iterdir()))
        sid = await self.create()
        res = await self.client.get(self.api + "/s/" + sid, headers=self.headers)
        self.assertEqual(res.status, 200)
        self.assertIn("no-store", res.headers["Cache-Control"])
        self.assertIn("frame-ancestors 'none'", res.headers["Content-Security-Policy"])

    async def test_import_after_empty_turn_preserves_history(self):
        sid = await self.create()
        folder = common.session(sid)
        run = folder / "runs" / common.uid()
        common.save(run / "request.json", {"text": "inspect", "model": {}, "attachments": [], "created": 1})
        common.save(run / "status.json", {"state": "answered", "answer": "Attach a project"})
        url = f"{self.api}/s/{sid}"
        self.assertTrue(workspace_access(folder)["empty"])
        project = self.root.parent / "project"
        project.mkdir()
        (project / "local.env").write_text("excluded")
        with patch.object(files, "PROJECTS", self.root.parent):
            async def copy():
                return await self.client.post(url + "/import", headers=self.headers, json={"path": "project"})

            self.assertEqual((await copy()).status, 422)
            (project / "example.py").write_text("original")
            self.assertEqual((await copy()).status, 200)
            (project / "example.py").write_text("new")
            self.assertEqual((await copy()).status, 422)
        view = await (await self.client.get(url, headers=self.headers)).json()
        self.assertFalse(view["empty"])
        self.assertEqual(view["runs"][0]["answer"], "Attach a project")
        self.assertEqual(workspace_access(folder)["copied_from"], "project")
        self.assertFalse(workspace_access(folder)["empty"])
        self.assertEqual((common.workspace(folder) / "example.py").read_text(), "original")
        self.assertFalse((common.workspace(folder) / "local.env").exists())

    async def test_select_live_folder_and_restore_private_files(self):
        roots = self.root.parent / "Projects"
        project = roots / "selected"
        project.mkdir(parents=True)
        (project / "data.txt").write_text("live")
        (roots / "escape").symlink_to(self.root.parent)
        sid = await self.create()
        folder = common.session(sid)
        private = common.workspace(folder)
        (private / "draft").write_text("still here")
        url = self.api + "/s/" + sid
        async def switch(path, enabled=True):
            return await self.client.post(url + "/workspace", headers=self.headers,
                                          json={"trusted": enabled, "project": str(path)})
        self.assertEqual((await switch(project)).status, 422)
        common.save(common.CONFIG / "host.json", {"enabled": True, "default": True, "roots": [str(roots)]})
        for invalid in (roots, roots / "escape", self.root.parent, roots / "../Projects"):
            self.assertEqual((await switch(invalid)).status, 422)
        self.assertEqual((await switch(project, False)).status, 422)
        self.assertEqual((await switch(project)).status, 200)
        self.assertEqual(common.workspace(folder), project)
        self.assertEqual(workspace_access(folder)["mode"], "trusted host")
        self.assertTrue(workspace_access(folder)["live_project"])
        (project / "data.txt").write_text("new")
        file = await self.client.get(url + "/file?path=data.txt", headers=self.headers)
        self.assertEqual((await file.json())["text"], "new")
        other = common.session(await self.create())
        self.assertTrue(common.trusted(other))
        self.assertFalse(workspace_access(other)["live_project"])
        (project / "subdir").mkdir()
        self.service.changed(other, project=str(project / "subdir"))
        term_url = self.api + "/s/" + other.name
        shell = await self.client.post(term_url + "/terminal", headers=self.headers, json={"backend": "shell"})
        self.assertEqual(shell.status, 200)
        self.assertTrue(self.service.info(folder)["writableTerminal"])
        self.assertFalse(self.service.info(common.session(await self.create()))["writableTerminal"])
        self.service.check_project(folder)
        await self.client.post(term_url + "/end", headers=self.headers, json={"id": (await shell.json())["id"]})
        self.assertFalse(self.service.info(folder)["writableTerminal"])
        self.service.claims[other.name] = project / "subdir"
        with self.assertRaises(common.Problem):
            self.service.check_project(folder)
        self.assertEqual((await switch("", False)).status, 200)
        self.assertFalse(common.trusted(folder))
        self.assertEqual((common.workspace(folder) / "draft").read_text(), "still here")

    async def test_upload_is_not_shared(self):
        first, second = await self.create(), await self.create()
        post = f"{self.api}/s/{first}/upload?name="
        for bad in (".env.local", "../another", "credentials.json"):
            res = await self.client.post(post + bad, headers=self.headers, data=b"x")
            self.assertEqual(res.status, 422)
        res = await self.client.post(post + "readme.md", headers=self.headers, data=b"content")
        self.assertEqual(res.status, 200)
        res = await self.client.post(post + "readme.md", headers=self.headers, data=b"overwrite")
        self.assertEqual(res.status, 422)
        self.assertEqual((common.workspace(common.session(first)) / "readme.md").read_text(), "content")
        res = await self.client.get(f"{self.api}/s/{second}/file?path=readme.md", headers=self.headers)
        self.assertEqual(res.status, 422)

    async def test_pending_and_forwarded_messages_stay_with_their_chat(self):
        sid, other = await self.create(), await self.create()
        folder = common.session(sid)
        run = folder / "runs" / common.uid()
        spec = {"text": "Review", "model": {}, "attachments": [], "created": 1}
        common.save(run / "request.json", spec)
        common.save(run / "status.json", {"state": "completed", "phase": "Completed"})
        message = {"op": "user_message", "id": "first", "text": "Show sources"}
        append_steer(run / "graph", message)
        async def get_runs(key):
            res = await self.client.get(f"{self.api}/s/{key}", headers=self.headers)
            return (await res.json())["runs"]

        self.assertFalse(await get_runs(other))
        first = (await get_runs(sid))[0]
        self.assertIsNone(first["messages"][0]["step"])
        self.assertFalse(first["steers"])
        following = folder / "runs" / common.uid()
        common.save(following / "request.json", {**spec, "followupOf": run.name, "text": message["text"]})
        history = await get_runs(sid)
        self.assertFalse(any(r["messages"] for r in history))
        self.assertEqual(sum(r["text"] == message["text"] for r in history), 1)

    async def test_nested_references_and_queued_messages(self):
        from server.job import attachment_text
        sid = await self.create()
        folder = common.session(sid)
        root = common.workspace(folder)
        path = root / "docs/guide.md"
        path.parent.mkdir()
        path.write_text("Project guide")
        info, images = attachment_text([path], root)
        self.assertEqual(info[0]["path"], "docs/guide.md")
        self.assertEqual(info[0]["text"], "Project guide")
        self.assertFalse(images)
        run = folder / "runs" / common.uid()
        self.service.jobs[sid] = (run, None)
        try:
            for name, expected in [("../session.json", 422), ("missing.md", 422), ("docs/guide.md", 200)]:
                res = await self.client.post(f"{self.api}/s/{sid}/message", headers=self.headers,
                                             json={"text": "Check this", "attachments": [name]})
                self.assertEqual(res.status, expected)
            _, messages = web.inbox(run)
            self.assertEqual(len(messages), 1)
            self.assertIn("docs/guide.md", messages[0]["text"])
        finally:
            self.service.jobs.pop(sid)

    async def test_saved_diffs_are_scoped_to_run_and_revision(self):
        from saina.harness import LocalSnapshotManager
        sid = await self.create()
        folder = common.session(sid)
        root = common.workspace(folder)
        path = root / "notes.md"
        path.write_text("before\n")
        for single in (True, False):
            run = folder / "runs" / common.uid()
            graph = run / "graph"
            common.save(run / "request.json", {"text": "Edit", "model": {}, "attachments": []})
            common.save(run / "status.json", {"state": "completed", "single": single})
            store = None if single else GraphStore(graph, "Edit notes")
            snapshots = LocalSnapshotManager(root, graph / "snapshots")
            snapshots.snapshot("snap_001")
            self.assertFalse(web.result(run)["changes"])
            expected = {}
            for i in range(1, 2 if single else 3):
                path.write_text(f"revision {i} of {run.name}\n")
                snapshots.snapshot(f"snap_{i+1:03d}")
                diff = snapshots.diff("snap_001", f"snap_{i+1:03d}")
                patch = snapshots.code_diff("snap_001", diff.modified)
                receipt = dict(tool_scope="read_write", workspace_mutated=True, code_diff=patch,
                               diff_summary=diff.summary(), modified_files=diff.modified, tool_receipts="private raw output")
                if single:
                    common.save(graph / "single.json", receipt)
                    expected["single"] = patch
                else:
                    expected[store.add_receipt(receipt)["id"]] = patch
            path.write_text("later unrelated edit\n")
            view = web.result(run)
            self.assertEqual([r["id"] for r in view["changes"]], list(expected))
            self.assertNotIn("code_diff", view)
            url = f"{self.api}/s/{sid}/r/{run.name}/diff?id="
            for rid, patch in expected.items():
                res = await self.client.get(url + rid, headers=self.headers)
                data = await res.json()
                self.assertEqual(data["code_diff"], patch)
                self.assertEqual(data["diff_summary"], diff.summary())
                self.assertEqual(data["modified_files"], ["notes.md"])
                self.assertNotIn("tool_receipts", data)
            self.assertEqual((await self.client.get(url + "../request", headers=self.headers)).status, 422)

    async def test_graph_belongs_to_its_chat_and_run(self):
        first, second = await self.create(), await self.create()
        rid = common.uid()
        run = common.session(first) / "runs" / rid
        common.save(run / "request.json", {"text": "inspect", "model": {}, "attachments": []})
        store = GraphStore(run / "graph", "Inspect session files")
        store.apply_steer({"op": "add_condition", "text": "Examine the files.", "parent_id": "g1"})
        url = f"{self.api}/s/{first}/r/{rid}/graph"
        res = await self.client.get(url, headers=self.headers)
        self.assertEqual(res.status, 200)
        graph = (await res.json())["graph"]
        self.assertEqual(graph["goal_statement"], "Inspect session files")
        self.assertTrue(graph["conditions"])
        res = await self.client.get(url.replace(first, second), headers=self.headers)
        self.assertEqual(res.status, 422)

    async def test_stream_resumes_at_whole_record_byte_offsets(self):
        sid = await self.create()
        rid = common.uid()
        run = common.session(sid) / "runs" / rid
        common.save(run / "request.json", {})
        common.save(run / "status.json", {"state": "answered"})
        stream = PublicText(run, "answer")
        stream("delta", "café 🌱")
        cursor = str((run / "public.jsonl").stat().st_size)
        stream.complete("café 🌱 done")
        for offset, expected in (("0", "café 🌱 done"), (cursor, " done"), ("2", "café 🌱 done")):
            res = await self.client.get(
                f"{self.api}/s/{sid}/r/{rid}/events", headers={**self.headers, "Last-Event-ID": offset}
            )
            self.assertEqual(res.content_type, "text/event-stream")
            wire = await res.text()
            self.assertIn("event: complete", wire)
            records = [json.loads(line[6:]) for line in wire.splitlines() if line.startswith("data: ")]
            self.assertEqual("".join(x.get("text", "") for x in records), expected)

    async def test_interruption_finishes_live_workers(self):
        sid = await self.create()
        run = common.session(sid) / "runs" / common.uid()
        common.save(run / "request.json", {})
        common.save(
            run / "status.json",
            {"state": "running", "workers": [{"state": "running"}, {"state": "completed"}]},
        )
        self.service.create()
        state = common.read(run / "status.json")
        self.assertEqual(state["state"], "stopped")
        self.assertEqual([x["state"] for x in state["workers"]], ["interrupted", "completed"])


if __name__ == "__main__":
    unittest.main()
