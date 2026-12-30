"""Native terminal sessions with PTY replay across panel moves and browser reconnects."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
from itertools import count
import json
import os
import pty
import re
import struct
import termios
from collections import deque

from aiohttp import WSMsgType, web

from .common import NAMES, now, read, require, run_dir, trusted, uid, workspace
from .isolation import invocation


class Terminal:
    shell_numbers = count(1)

    def __init__(self, folder, provider, readonly):
        self.folder, self.provider = folder, provider
        self.cwd = workspace(folder)
        self.id, self.started, self.readonly = uid(), now(), readonly
        self.number = next(self.shell_numbers) if provider == "shell" else None
        self.exit = self.proc = self.fd = None
        self.buffer = deque()
        self.size = 0
        self.peers = set()

    def info(self):
        return {
            "id": self.id,
            "backend": self.provider,
            "number": self.number,
            "started": self.started,
            "readonly": self.readonly,
            "exit": self.exit,
        }

    async def start(self, data):
        k = self.provider
        require(k in NAMES or k == "shell", "Unknown terminal type.")
        if k == "shell":
            require("run" not in data and "worker" not in data, "A shell cannot resume a worker.")
        base = self.folder / "terminals" / self.id
        home = base / "home"
        args = {
            "shell": [],
            "codex": ["--sandbox", "read-only" if self.readonly else "workspace-write"],
            "claude": ["--strict-mcp-config"],
            "agy": ["--no-server"],
        }[k]
        if data.get("run"):
            run = run_dir(self.folder, data["run"])
            request = read(run / "request.json")
            require(request.get("trusted", False) == trusted(self.folder)
                    and request.get("cwd", str(self.folder / "files")) == str(self.cwd),
                    "Return to the original working directory and access mode to resume this worker.")
            worker = read(run / "status.json")["workers"][int(data["worker"])]
            require(
                worker["backend"] == k
                and worker.get("thread")
                and re.fullmatch("[a-zA-Z0-9_-]+", worker["thread"]),
                "No native thread for this worker.",
            )
            require(not self.readonly, "Wait for this run to finish before resuming it.")
            require(re.fullmatch(r"worker_[0-9]+_[A-Za-z0-9_.-]+", worker["worker"]))
            home = run / "homes" / worker["worker"]
            args += [{"codex": "resume", "claude": "--resume", "agy": "--conversation"}[k], worker["thread"]]
        cmd = invocation(
            k, args, home, base / "scratch", self.cwd, write=not self.readonly,
            terminal=True, trusted=trusted(self.folder)
        )
        self.fd, slave = pty.openpty()
        try:
            self.resize(data)
            self.proc = await asyncio.create_subprocess_exec(
                "setsid", "--ctty", "--wait", *cmd, stdin=slave, stdout=slave, stderr=slave
            )
        except (Exception, asyncio.CancelledError):
            os.close(self.fd)
            self.fd = None
            raise
        finally:
            os.close(slave)
        os.set_blocking(self.fd, False)
        asyncio.get_running_loop().add_reader(self.fd, self.receive)
        self.done = asyncio.create_task(self.finish())

    def resize(self, data):
        cols = min(600, max(20, int(data.get("cols", 100))))
        rows = min(300, max(5, int(data.get("rows", 30))))
        if self.fd is not None:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def receive(self):
        if self.fd is None:
            return
        try:
            chunk = os.read(self.fd, 65536)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        if not chunk:
            asyncio.get_running_loop().remove_reader(self.fd)
            return
        self.buffer.append(chunk)
        self.size += len(chunk)
        while self.size > 2 * 1024 * 1024:
            self.size -= len(self.buffer.popleft())
        for peer in self.peers:
            if not peer.full():
                peer.put_nowait(chunk)
            else:
                # A lagging viewer reconnects to the replay buffer.
                peer.get_nowait()
                peer.put_nowait(None)

    async def finish(self):
        self.exit = await self.proc.wait()
        self.receive()
        asyncio.get_running_loop().remove_reader(self.fd)
        os.close(self.fd)
        self.fd = None
        for peer in self.peers:
            if peer.full():
                peer.get_nowait()
            peer.put_nowait(None)

    async def stop(self):
        if self.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.proc.terminate()
            try:
                await asyncio.wait_for(asyncio.shield(self.done), 3)
            except TimeoutError:
                self.proc.kill()
                await self.done

    async def connect(self, request):
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=1024 * 1024)
        await ws.prepare(request)
        queue = asyncio.Queue(maxsize=512)
        self.peers.add(queue)
        replay = b"".join(self.buffer)

        async def output():
            await ws.send_bytes(replay)
            if self.exit is None:
                while (chunk := await queue.get()) is not None:
                    await ws.send_bytes(chunk)
            if self.exit is not None:
                await ws.send_json({"exit": self.exit})
            await ws.close()

        sender = asyncio.create_task(output())
        try:
            async for event in ws:
                if event.type == WSMsgType.TEXT:
                    self.resize(json.loads(event.data))
                elif event.type == WSMsgType.BINARY:
                    data = memoryview(event.data)
                    while data and self.fd is not None:
                        try:
                            data = data[os.write(self.fd, data) :]
                        except BlockingIOError:
                            await asyncio.sleep(0.01)
        except (OSError, ConnectionError, ValueError, TypeError):
            pass
        finally:
            self.peers.discard(queue)
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        return ws
