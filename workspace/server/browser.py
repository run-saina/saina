"""One shared Chromium login profile with per-chat tab sets and input ownership. The browser never exposes a debugging port."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
from urllib.parse import urlsplit

from aiohttp import web, WSMsgType
from playwright.async_api import async_playwright, Error as BrowserError

from .common import Problem, read, require, save, uid


def address(raw):
    url = raw.strip()
    parsed = urlsplit(url)
    require(parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None,
            "Enter an HTTP or HTTPS address without credentials.")
    return url


class BrowserProfile:
    """One persistent context for the workspace owner, never exposed directly to workers."""

    def __init__(self, path):
        self.path = path
        self.driver = self.context = None
        self.lock = asyncio.Lock()
        self.clearing = False

    async def acquire(self):
        async with self.lock:
            require(not self.clearing, "Browser data is being cleared.")
            if self.context is None:
                if not self.driver:
                    self.driver = await async_playwright().start()
                self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
                # Full Chromium restores session cookies as well as persistent site data.
                ctx = await self.driver.chromium.launch_persistent_context(
                    str(self.path), channel="chromium", chromium_sandbox=True, headless=True,
                    args=["--restore-last-session"], accept_downloads=False,
                    env={k: os.environ[k] for k in ("PATH", "LANG", "HOME") if k in os.environ},
                )
                ctx.set_default_timeout(3500)
                self.context = ctx
                ctx.on("close", self.disconnected)
                # A neutral page keeps the context alive when the last chat tab closes.
                # Never assign an unowned, restored page to a different chat.
                neutral = await ctx.new_page()
                for old in ctx.pages:
                    if old is not neutral:
                        with contextlib.suppress(BrowserError):
                            await old.close()
            return self.context

    def disconnected(self, ctx):
        if self.context is ctx:
            self.context = None

    async def close(self, *, forget=False):
        async with self.lock:
            if self.context:
                with contextlib.suppress(BrowserError):
                    await self.context.close()
            if self.driver:
                await self.driver.stop()
            self.driver = self.context = None
            if forget and self.path.exists():
                await asyncio.to_thread(shutil.rmtree, self.path)


class ChatBrowser:
    def __init__(self, folder, profile):
        self.folder = folder
        self.profile = profile
        self.control = folder / "browser-control.json"
        self.manual = read(self.control, {}).get("manual")
        self.context = self.page = None
        self.pages = []
        self.start_lock = asyncio.Lock()
        self.agent_lock = asyncio.Lock()
        self.resume = asyncio.Event()
        self.action = None
        self.notice = self.reason = self.run = ""
        self.waiters = 0
        self.viewers = set()
        self.size = {"width": 1024, "height": 740}

    def info(self):
        return {"manual": bool(self.manual), "open": self.context is not None, "notice": self.notice,
                "waiting": bool(self.waiters)}

    def set_control(self, manual, reason=""):
        if manual and self.action:
            self.action.cancel()
        self.manual = manual
        self.reason = reason
        if manual:
            self.resume.clear()
        else:
            self.resume.set()
        save(self.control, {"manual": manual})

    def select(self, page):
        if self.context is not page.context or page.is_closed():
            return
        if page not in self.pages:
            self.pages.append(page)
            page.on("popup", self.select)
            page.on("close", self.drop)
        self.page = page

    def drop(self, page):
        if page in self.pages:
            self.pages.remove(page)
        if self.page is page:
            self.page = self.pages[-1] if self.pages else None

    async def new_tab(self):
        page = await self.context.new_page()
        self.select(page)
        await page.set_viewport_size(self.size)
        return page

    async def start(self, *, human):
        async with self.start_lock:
            if self.manual is None:
                self.set_control(human)
            elif not self.manual:
                self.resume.set()
            if self.context is None:
                self.context = await self.profile.acquire()
                self.context.on("close", self.disconnected)
            return await self.active()

    def disconnected(self, context):
        if self.context is context:
            self.context = self.page = None
            self.pages.clear()

    async def active(self):
        require(self.context is not None, "Browser has stopped.")
        if not self.page or self.page.is_closed():
            return await self.new_tab()
        return self.page

    async def close(self):
        async with self.start_lock:
            for ws in tuple(self.viewers):
                await ws.close(code=1000)
            if self.context:
                self.context.remove_listener("close", self.disconnected)
                self.context = None
                for page in tuple(self.pages):
                    with contextlib.suppress(BrowserError):
                        await page.close()
            self.pages.clear()
            self.page = None
            self.notice = self.run = ""

    async def navigate(self, page, op, args):
        if op == "open":
            await page.goto(address(args[0]), wait_until="commit", timeout=15000)
        elif op in ("back", "forward", "reload"):
            method = {"back": page.go_back, "forward": page.go_forward, "reload": page.reload}[op]
            await method(wait_until="commit", timeout=15000)
        elif op == "tab":
            pages = self.pages
            n = int(args[0])
            require(1 <= n <= len(pages), "Unknown tab.")
            self.page = pages[n - 1]
            await self.page.bring_to_front()
        else:
            raise Problem("Unknown browser command.")

    async def snapshot(self, page, offset=0):
        # Return visible content in pages. Never serialize cookies, HTML or input values.
        require(page.url.startswith(("http://", "https://", "about:blank")), "Unsupported page.")
        return await page.evaluate("""start => {
          const body = document.body?.innerText || '';
          const controls = Array.from(document.querySelectorAll(
            'input, textarea, select, button, a[href], [role=button], [contenteditable=true]'
          )).filter(el => el.getClientRects().length).map(el => [
            el.tagName.toLowerCase(), el.getAttribute('type'), el.getAttribute('aria-label'),
            el.labels?.[0]?.innerText, el.placeholder, el.innerText, el.name
          ].filter(Boolean).join(' ')).join('\\n');
          const text = body + '\\nControls\\n' + controls;
          const chars = Array.from(text);
          const part = chars.slice(start, start+12000).join('');
          return {url:location.href, title:document.title, offset:start, text:part,
                  next: chars.length > start+12000 ? start+12000 : null};
        }""", offset)

    async def automate(self, args):
        page = await self.active()
        op, *values = args
        if op == "tabs":
            return {"tabs": [p.url for p in self.pages], "active": self.pages.index(page) + 1}
        if op in ("click", "fill"):
            target = values[0]
            if target.startswith("css="):
                item = page.locator("css=" + target[4:])
            elif op == "click":
                item = page.get_by_text(target, exact=True)
            else:
                item = page.get_by_label(target, exact=True).or_(page.get_by_placeholder(target, exact=True))
            if op == "click":
                # Keep Playwright's auto-wait phase free of side effects during a takeover.
                await item.click(trial=True)
                require(not self.manual, "User has control.")
                await item.click(timeout=500)
            else:
                await item.wait_for(state="visible")
                require((await item.get_attribute("type") or "").lower() != "password", "Use handoff for passwords.")
                require(not self.manual, "User has control.")
                await item.fill(values[1], timeout=500)
        elif op == "press":
            await page.keyboard.press(values[0])
        elif op == "scroll":
            await page.mouse.wheel(0, int(values[0]))
        elif op != "snapshot":
            await self.navigate(page, op, values)
        if op != "snapshot":
            await asyncio.sleep(.15)
            page = await self.active()
            with contextlib.suppress(BrowserError):
                await page.wait_for_load_state("domcontentloaded", timeout=2500)
        return await self.snapshot(page, max(0, int(values[0])) if op == "snapshot" and values else 0)

    async def command(self, run, args):
        require(isinstance(args, list) and args and all(isinstance(a, str) for a in args))
        async with self.agent_lock:
            await self.start(human=False)
            if run != self.run:
                self.run, self.notice = run, uid()
            if args[0] == "handoff":
                self.set_control(True, " ".join(args[1:]) or "Complete the manual step, then return control.")
            if self.manual:
                self.notice = uid()
                self.waiters += 1
                try:
                    await self.resume.wait()
                finally:
                    self.waiters -= 1
                # A human may have changed tabs or submitted a form. Never replay a stale click.
                require(not self.manual, "User has taken control again.")
                return {"message": "Control returned. Inspect the current page before proceeding.",
                        "page": await self.run_action(["snapshot"])}
            return await self.run_action(args)

    async def run_action(self, args):
        require(not self.manual, "User has control.")
        task = self.action = asyncio.create_task(self.automate(args))
        try:
            return await task
        except asyncio.CancelledError:
            if self.manual and not asyncio.current_task().cancelling():
                raise Problem("User took control. Wait for handoff before continuing.") from None
            raise
        finally:
            self.action = None

    async def human(self, data):
        op = data["op"]
        if op == "control":
            require(isinstance(data["manual"], bool))
            self.set_control(data["manual"])
            return
        page = await self.active()
        if op == "resize":
            width = min(1920, max(320, int(data["width"])))
            height = min(1440, max(180, int(data["height"])))
            self.size = {"width": width, "height": height}
            if page.viewport_size != self.size:
                await page.set_viewport_size(self.size)
            return
        require(self.manual, "Take control before interacting with the page.")
        if op == "mouse":
            await page.mouse.move(float(data["x"]), float(data["y"]))
            if data["state"] == "down":
                await page.mouse.down()
            elif data["state"] == "up":
                await page.mouse.up()
        elif op == "scroll":
            await page.mouse.wheel(float(data["x"]), float(data["y"]))
        elif op == "key":
            await page.keyboard.press(data["key"])
        elif op == "text":
            await page.keyboard.insert_text(data["text"])
        elif op == "new":
            await self.new_tab()
        elif op == "close":
            await page.close()
            await self.active()
        else:
            await self.navigate(page, op, [data.get("value")])

    async def stream(self, ws):
        previous = frame = None
        while self.context and not ws.closed:
            try:
                page = await self.active()
                if page.viewport_size != self.size:
                    await page.set_viewport_size(self.size)
                pages = self.pages
                state = {**self.info(), "url": page.url, "tabs": [p.url for p in pages],
                         "tab": pages.index(page) + 1, "reason": self.reason}
                if state != previous:
                    await ws.send_json(state)
                    previous = state
                shot = await page.screenshot(type="jpeg", quality=80, timeout=2500)
                if shot != frame:
                    await ws.send_bytes(shot)
                    frame = shot
            except (BrowserError, ValueError):
                pass
            await asyncio.sleep(.15)
        if not ws.closed:
            await ws.close(code=1011)

    async def connect(self, request):
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=128 * 1024, compress=False)
        await ws.prepare(request)
        self.viewers.add(ws)
        sender = None
        try:
            await self.start(human=True)
            sender = asyncio.create_task(self.stream(ws))
            async for event in ws:
                if event.type != WSMsgType.TEXT:
                    break
                try:
                    async with asyncio.timeout(16):
                        await self.human(event.json())
                except Problem as exc:
                    await ws.send_json({"error": str(exc)})
                except (BrowserError, TimeoutError, KeyError, ValueError, TypeError, AttributeError):
                    await ws.send_json({"error": "Browser action failed. Check the address or try again."})
        except BrowserError:
            await ws.send_json({"error": "Chromium could not start. Check the browser installation."})
        except ConnectionError:
            pass
        finally:
            self.viewers.discard(ws)
            if sender:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)
        return ws


def bridge_path(run):
    return run / "browser-channel"


class WorkerBridge:
    """One command pipe per run. Workers see a read-only mount, never the browser profile."""

    def __init__(self, browser, run):
        self.browser = browser
        self.run = run
        self.path = bridge_path(run)
        self.task = self.transport = None

    async def start(self):
        self.path.mkdir(mode=0o700)
        pipe = self.path / "commands"
        os.mkfifo(pipe, 0o600)
        reader = asyncio.StreamReader()
        self.transport, _ = await asyncio.get_running_loop().connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(os.open(pipe, os.O_RDWR), "rb", buffering=0)
        )
        self.task = asyncio.create_task(self.serve(reader))

    async def serve(self, reader):
        while True:
            try:
                line = await reader.readline()
                if not line:
                    return
                key, args = json.loads(line)
                if not isinstance(key, str):
                    continue
            except (ValueError, TypeError):
                continue
            try:
                result = await self.browser.command(self.run.name, args)
            except Problem as exc:
                result = {"error": str(exc)}
            except (BrowserError, ValueError, TypeError, IndexError, KeyError, OSError, OverflowError):
                result = {"error": "Browser command failed. Check arguments, or inspect a fresh snapshot."}
            save(self.path / "reply.json", [key, result])

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.transport:
            self.transport.close()
        if self.path.is_dir():
            (self.path / "commands").unlink(missing_ok=True)
            (self.path / "reply.json").unlink(missing_ok=True)
            self.path.rmdir()
