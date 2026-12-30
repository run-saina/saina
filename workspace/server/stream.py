"""Project only public answer deltas and persist them for gapless reconnection."""

from __future__ import annotations

import asyncio
import json
import re
import time

from aiohttp import web

from .common import append, read

HEADER = re.compile(
    r'^\s*(?:```(?:json)?\s*)?\{\s*"kind"\s*:\s*"(?:answer|chat|work|single_worker|harness)"\s*,\s*"message"\s*:\s*"', re.I
)


class PublicText:
    """Incremental decoder for the string field of the interface envelope.

    The envelope (including task context and routing) never reaches the browser.
    For reordered fields, send the complete parsed message at the end.
    """

    def __init__(self, run, channel):
        self.run = run
        self.channel = channel
        self.text = ""
        self.buffer = ""
        self.inside = channel == "answer"
        self.finished = False

    def publish(self, chunk):
        if chunk:
            append(self.run / "public.jsonl", {"channel": self.channel, "op": "append", "text": chunk})
            self.text += chunk

    def complete(self, text):
        if text.startswith(self.text):
            self.publish(text[len(self.text) :])
        elif text != self.text:
            append(self.run / "public.jsonl", {"channel": self.channel, "op": "replace", "text": text})
            self.text = text
        self.finished = True

    def __call__(self, kind, chunk):
        if kind != "delta" or self.finished or not chunk:
            return
        if self.channel == "answer":
            self.publish(chunk)
            return
        self.buffer += chunk
        if not self.inside:
            header = HEADER.match(self.buffer)
            if not header:
                return
            self.inside = True
            self.buffer = self.buffer[header.end() :]
        data = self.buffer
        i = 0
        parts = []
        while i < len(data):
            if data[i] == '"':
                self.finished = True
                break
            if data[i] != "\\":
                parts.append(data[i])
                i += 1
                continue
            if len(data) <= i + 1:
                break
            end = i + (6 if data[i + 1] == "u" else 2)
            if end > len(data):
                break
            if data[i + 1] == "u" and re.fullmatch(r"[dD][89aAbB][a-fA-F0-9]{2}", data[i + 2 : end]):
                if len(data) < end + 6:
                    break
                end += 6
            try:
                value = json.loads('"' + data[i:end] + '"')
                value.encode("utf8")
            except (UnicodeError, ValueError):
                self.finished = True
                break
            parts.append(value)
            i = end
        self.buffer = data[i:]
        self.publish("".join(parts))


async def events(req, run):
    """Use byte offsets as SSE event IDs. A fresh panel starts at zero."""
    file = run / "public.jsonl"
    try:
        offset = max(0, int(req.headers.get("Last-Event-ID", "0")))
    except ValueError:
        offset = 0
    if offset:
        if not file.exists() or offset > file.stat().st_size:
            offset = 0
        else:
            with file.open("rb") as fp:
                fp.seek(offset - 1)
                if fp.read(1) != b"\n":
                    offset = 0
    response = web.StreamResponse(
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-store, no-transform",
            "X-Accel-Buffering": "no",
            "X-Content-Type-Options": "nosniff",
            "Cross-Origin-Resource-Policy": "same-origin",
        }
    )
    await response.prepare(req)
    try:
        await response.write(b"retry: 900\n\n")
        last = 0
        while req.transport is not None and not req.transport.is_closing():
            done = read(run / "status.json", {}).get("state", "running") != "running"
            if file.exists() and file.stat().st_size > offset:
                with file.open("rb") as fp:
                    fp.seek(offset)
                    data = fp.read()
                frames = []
                for line in data.splitlines(keepends=True):
                    if not line.endswith(b"\n"):
                        break
                    offset += len(line)
                    frames.append(b"id: " + str(offset).encode() + b"\ndata: " + line + b"\n")
                if frames:
                    await response.write(b"".join(frames))
                    last = time.monotonic()
            if done:
                await response.write(b"event: complete\ndata: {}\n\n")
                break
            if time.monotonic() - last > 10:
                await response.write(b": heartbeat\n\n")
                last = time.monotonic()
            await asyncio.sleep(0.045)
    except (ConnectionError, BrokenPipeError):
        pass
    return response
