"""Exercise real Chromium and the worker transport against a local site only."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer

from server.browser import BrowserProfile, ChatBrowser, WorkerBridge, address
from server.common import Problem
from server.isolation import invocation


class BrowserTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "sessions" / "first"
        self.folder.mkdir(parents=True)
        self.profile = BrowserProfile(self.root / "browser-profile")
        self.addAsyncCleanup(self.profile.close)
        self.browser = ChatBrowser(self.folder, self.profile)
        self.addAsyncCleanup(self.browser.close)

        async def page(req):
            return web.Response(content_type="text/html", text="""
              <h1>Account</h1><input placeholder="Name"><input type="password" placeholder="Password">
              <button onclick="document.querySelector('h1').textContent=document.querySelector('input').value">
                Apply
              </button>
            """)

        app = web.Application()
        app.router.add_get("/", page)
        self.site = TestServer(app)
        await self.site.start_server()
        self.addAsyncCleanup(self.site.close)
        self.url = str(self.site.make_url("/"))

    async def test_profile_restore_and_clear(self):
        first = await self.browser.start(human=True)
        await first.goto(self.url)
        await first.evaluate("""() => {
          localStorage.user = 'first';
          sessionStorage.tab = 'present';
          document.cookie = 'session=active';
          document.cookie = 'persistent=active; Max-Age=1200';
        }""")
        self.assertEqual(self.profile.path.stat().st_mode & 0o777, 0o700)
        other = ChatBrowser(self.root / "sessions" / "second", self.profile)
        self.addAsyncCleanup(other.close)
        second = await other.start(human=False)
        await second.goto(self.url)
        self.assertEqual(await second.evaluate("localStorage.user"), "first")
        self.assertIsNone(await second.evaluate("sessionStorage.tab"))
        self.assertEqual({c["name"] for c in await second.context.cookies()}, {"persistent", "session"})
        self.assertTrue(self.browser.manual)
        self.assertFalse(other.manual)
        await self.browser.human({"op": "new"})
        self.assertEqual(len(self.browser.pages), 2)
        self.assertEqual((await other.command("test", ["tabs"]))["tabs"], [self.url])
        await self.browser.close()
        self.assertFalse(second.is_closed())
        await other.close()
        await self.profile.close()

        # Simulate the workspace restarting and a third chat visiting the site.
        new_profile = BrowserProfile(self.profile.path)
        self.addAsyncCleanup(new_profile.close)
        restored = ChatBrowser(self.root / "sessions" / "third", new_profile)
        self.addAsyncCleanup(restored.close)
        page = await restored.start(human=True)
        self.assertEqual(page.url, "about:blank")
        await page.goto(self.url)
        self.assertEqual(await page.evaluate("localStorage.user"), "first")
        self.assertEqual({c["name"] for c in await restored.context.cookies()}, {"persistent", "session"})
        await restored.close()
        await new_profile.close(forget=True)
        self.assertFalse(new_profile.path.exists())
        page = await restored.start(human=True)
        await page.goto(self.url)
        self.assertFalse(await page.evaluate("document.cookie || localStorage.user || sessionStorage.tab"))

    async def test_popup_attaches_to_its_opener(self):
        first = await self.browser.start(human=True)
        await first.goto(self.url)
        other = ChatBrowser(self.root / "sessions" / "second", self.profile)
        self.addAsyncCleanup(other.close)
        second = await other.start(human=True)
        async with first.expect_popup() as opened:
            await first.evaluate("window.open('/?popup', '_blank')")
        popup = await opened.value
        self.assertIs(self.browser.page, popup)
        self.assertEqual(self.browser.pages, [first, popup])
        self.assertEqual(other.pages, [second])
        await popup.close()
        self.assertIs(self.browser.page, first)

    async def test_worker_channel_and_manual_pause(self):
        run = self.folder / "runs" / "one"
        run.mkdir(parents=True)
        files = self.folder / "files"
        files.mkdir()
        bridge = WorkerBridge(self.browser, run)
        await bridge.start()
        self.addAsyncCleanup(bridge.close)
        sandbox = invocation("codex", [], run / "home", run / "tmp", files, browser=bridge.path)

        async def cli(*args):
            process = await asyncio.create_subprocess_exec(
                *sandbox[:sandbox.index("--") + 1], "/run/saina/bin/saina-browser", *args,
                stdout=-1, stderr=-1,
            )
            try:
                async with asyncio.timeout(15):
                    out, err = await process.communicate()
                self.assertEqual(process.returncode, 0, err)
                return json.loads(out)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()

        async def waiting():
            async with asyncio.timeout(5):
                while not self.browser.waiters:
                    await asyncio.sleep(.02)

        self.assertIn("Account", (await cli("open", self.url))["text"])
        await cli("fill", "Name", "Automation")
        self.assertIn("Automation", (await cli("click", "Apply"))["text"])
        handoff = asyncio.create_task(cli("handoff", "Complete the manual step."))
        await waiting()
        self.assertTrue(self.browser.manual)
        self.assertFalse(handoff.done())
        await self.browser.page.get_by_placeholder("Name").fill("Manual")
        await self.browser.human({"op": "control", "manual": False})
        self.assertIn("page", await handoff)
        await self.browser.human({"op": "control", "manual": True})
        blocked = asyncio.create_task(cli("click", "Apply"))
        await waiting()
        await self.browser.human({"op": "control", "manual": False})
        await blocked
        self.assertEqual(await self.browser.page.locator("h1").inner_text(), "Automation")
        self.assertIn("Manual", (await cli("click", "Apply"))["text"])
        with self.assertRaises(Problem):
            await self.browser.command("one", ["fill", "Password", "refused"])

    def test_browser_only_accepts_web_addresses(self):
        self.assertEqual(address(self.url), self.url)
        for raw in ("file:///tmp/test", "data:text/html,test", "javascript:void(0)", "https://a:b@site.test"):
            with self.assertRaises(Problem):
                address(raw)
