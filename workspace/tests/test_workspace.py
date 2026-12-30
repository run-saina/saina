"""Fast transport and storage tests. No credentials, model requests, or live session changes."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from saina.harness import GraphStore

from server import catalog, common, files, web
from server.models import Output
from server.stream import PublicText


class StorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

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

    def test_import_is_a_copy(self):
        project = self.root / "project"
        target = self.root / "session"
        target.mkdir()
        project.mkdir()
        for name in ("main.py", "auth.json", ".env.local", "key.pem", ".npmrc"):
            (project / name).write_text(name)
        (project / "other.py").symlink_to(project / "main.py")
        (project / "node_modules").mkdir()
        with patch.object(files, "PROJECTS", self.root):
            self.assertEqual(files.import_copy(target, "project")["count"], 1)
        self.assertEqual(list(target.iterdir()), [target / "main.py"])
        (target / "main.py").write_text("changed")
        self.assertEqual((project / "main.py").read_text(), "main.py")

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
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "sessions"
        for module in (web, common):
            self.enterContext(patch.object(module, "SESSIONS", self.root))
        self.origin = "https://workspace.invalid"
        self.headers = {
            "Host": "localhost",
            "Origin": self.origin,
            "Tailscale-User-Login": "owner",
            "X-Saina": "workspace",
        }
        self.service = web.Service({"login": "owner", "origin": self.origin})
        self.client = TestClient(TestServer(self.service.create()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def create(self):
        res = await self.client.post("/api/sessions", headers=self.headers, json={})
        self.assertEqual(res.status, 200)
        return (await res.json())["id"]

    async def test_owner_origin_and_method_guards(self):
        for diff in (
            {"Host": "wrong"},
            {"Tailscale-User-Login": "visitor"},
            {"Origin": "https://wrong.invalid"},
            {"X-Saina": "no"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            with self.subTest(diff=diff):
                res = await self.client.post("/api/sessions", headers={**self.headers, **diff}, json={})
                self.assertEqual(res.status, 403)
        self.assertFalse(list(self.root.iterdir()))
        sid = await self.create()
        res = await self.client.get("/api/s/" + sid, headers=self.headers)
        self.assertEqual(res.status, 200)
        self.assertIn("no-store", res.headers["Cache-Control"])
        self.assertIn("frame-ancestors 'none'", res.headers["Content-Security-Policy"])

    async def test_upload_is_not_shared(self):
        first, second = await self.create(), await self.create()
        post = f"/api/s/{first}/upload?name="
        for bad in (".env.local", "../another", "credentials.json"):
            res = await self.client.post(post + bad, headers=self.headers, data=b"x")
            self.assertEqual(res.status, 422)
        res = await self.client.post(post + "readme.md", headers=self.headers, data=b"content")
        self.assertEqual(res.status, 200)
        res = await self.client.post(post + "readme.md", headers=self.headers, data=b"overwrite")
        self.assertEqual(res.status, 422)
        self.assertEqual((common.workspace(common.session(first)) / "readme.md").read_text(), "content")
        res = await self.client.get(f"/api/s/{second}/file?path=readme.md", headers=self.headers)
        self.assertEqual(res.status, 422)

    async def test_graph_belongs_to_its_chat_and_run(self):
        first, second = await self.create(), await self.create()
        rid = common.uid()
        run = common.session(first) / "runs" / rid
        common.save(run / "request.json", {"text": "inspect", "model": {}, "attachments": []})
        store = GraphStore(run / "graph", "Inspect session files")
        store.apply_steer({"op": "add_condition", "text": "Examine the files.", "parent_id": "g1"})
        url = f"/api/s/{first}/r/{rid}/graph"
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
                f"/api/s/{sid}/r/{rid}/events", headers={**self.headers, "Last-Event-ID": offset}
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
