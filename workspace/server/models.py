"""Saina interface, planner & worker transports. Only public answers and tool events are retained here."""

from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import re
from dataclasses import dataclass, field

import aiohttp

from .catalog import AGY, CLAUDE, auth
from .common import NAMES, Problem, providers, require
from .isolation import invocation


def issue(name, reason):
    data = reason.get("data") if isinstance(reason, dict) else None
    if isinstance(data, dict) and data.get("input_error_code") == "input_too_large":
        actual, limit = data.get("actual_chars"), data.get("max_chars")
        if type(actual) is int and type(limit) is int:
            return Problem(f"{name} rejected {actual:,} characters. The input limit is {limit:,} characters.")
        return Problem(f"{name} rejected the input because it was too large.")
    text = str(reason).lower()
    for pattern, description in [
        (
            r"quota|usage.limit|rate.limit|429|resource.exhausted|capacity|credit.balance",
            "usage or rate limit reached",
        ),
        (r"login|logged.in|auth|401|sign.in|token.expired", "check login on the server"),
        (
            r"too.long|too.many.tokens|context.length|context.window|input_too_large|exceeds the maximum length",
            "the conversation exceeds the model context",
        ),
        (
            r"invalid.model|unsupported|unavailable|not.support|not.available|invalid.effort",
            "model or effort unavailable",
        ),
        (r"timed.out|network|connection|dns|disconnected", "connection failed"),
    ]:
        if re.search(pattern, text):
            return Problem(f"{name} · {description}.")
    return Problem(f"{name} could not finish. The provider did not return a recognized error.")


def image_parts(paths):
    for path in paths:
        mime = mimetypes.guess_type(path.name)[0]
        if mime in {"image/png", "image/jpeg", "image/gif", "image/webp"}:
            yield mime, base64.b64encode(path.read_bytes()).decode()


@dataclass
class Output:
    text: str = ""
    thread: str = ""
    cost: float | None = None
    tokens: int = 0
    cached: int = 0
    output: int = 0
    logs: list[str] = field(default_factory=list)
    commands: int = 0
    successes: int = 0
    complete: bool = False
    exit: int = 0
    starts: dict = field(default_factory=dict)
    tool_number: int = 0
    command_results: list = field(default_factory=list)
    monitor: object | None = None
    error: str = ""

    def start(self, key, tool, detail, executable, emit):
        label = f"{tool}({detail})"
        self.tool_number += 1
        self.starts[key] = (label, executable, self.tool_number)
        emit("command", label)

    def end(self, key, value, ok, emit):
        if key not in self.starts:
            return
        label, executable, number = self.starts.pop(key)
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        self.logs.append(f"[{'OK' if ok else 'ERR'}] {label}\n{text}")
        if executable:
            self.commands += 1
            self.successes += int(ok)
            # Use the invocation number, since parallel tool calls can finish out of order.
            self.command_results.append({"tool_call": number, "ok": bool(ok)})
        emit("output" if ok else "failure", text)
        if self.monitor:
            output = text
            if isinstance(value, list):
                output = "\n".join(x.get("text", "") for x in value if isinstance(x, dict))
            self.monitor.record(label, ok, executable, output)

    def parse(self, k, obj, emit):
        kind = obj.get("type")
        if k == "codex":
            if kind == "thread.started":
                self.thread = obj["thread_id"]
            elif kind in ("item.started", "item.completed"):
                item = obj["item"]
                tag, i = item["type"], item["id"]
                if tag == "agent_message" and kind == "item.completed":
                    if item.get("phase") != "commentary":
                        self.text = item["text"]
                    emit("message", item["text"])
                if tag in ("command_execution", "file_change", "mcp_tool_call"):
                    if i not in self.starts:
                        detail = item.get("command") or item.get("changes") or item.get("tool")
                        self.start(i, tag, detail, tag == "command_execution", emit)
                    if kind == "item.completed":
                        self.end(
                            i,
                            item.get("aggregated_output", item.get("changes", item.get("result", ""))),
                            item.get("exit_code", 0) == 0 and item.get("status") != "failed",
                            emit,
                        )
            elif kind == "turn.completed":
                u = obj.get("usage") or {}
                self.tokens, self.cached = u.get("input_tokens", 0), u.get("cached_input_tokens", 0)
                self.output = u.get("output_tokens", 0)
                self.complete = bool(self.text.strip())
            elif kind in ("turn.failed", "error"):
                self.error = str(obj.get("message") or obj.get("error"))
        elif k == "claude":
            if obj.get("session_id"):
                self.thread = obj["session_id"]
            if kind in ("assistant", "user"):
                for part in obj["message"]["content"]:
                    if not isinstance(part, dict):
                        continue
                    if part["type"] == "tool_use":
                        data = part.get("input") or {}
                        self.start(
                            part["id"],
                            part["name"],
                            data.get("command") or data.get("file_path") or data,
                            part["name"] == "Bash",
                            emit,
                        )
                    elif part["type"] == "tool_result":
                        self.end(part["tool_use_id"], part.get("content", ""), not part.get("is_error"), emit)
                    elif part["type"] == "text" and kind == "assistant":
                        self.text = part["text"]
                        emit("message", self.text)
            elif kind == "result":
                self.text = obj.get("result") or self.text
                self.complete = (
                    obj.get("subtype") == "success" and not obj.get("is_error") and bool(self.text)
                )
                if not self.complete:
                    self.error = str(obj.get("errors") or self.text)
                self.cost = obj.get("total_cost_usd")
                u = obj.get("usage") or {}
                self.cached = u.get("cache_read_input_tokens", 0)
                self.tokens = u.get("input_tokens", 0) + self.cached + u.get("cache_creation_input_tokens", 0)
                self.output = u.get("output_tokens", 0)
        else:
            step = obj.get("step_update") or {}
            if tool := step.get("tool_name"):
                i = step.get("step_index")
                info = step.get("tool_info") or {}
                params = info.get("parameters") or {}
                if i not in self.starts:
                    detail = params.get("CommandLine") or params.get("Command") or params
                    self.start(i, tool, detail, tool in ("run_command", "command", "execute_command"), emit)
                if step.get("state") in ("DONE", "ERROR", "FAILED", "CANCELED"):
                    self.end(
                        i,
                        info.get("output") or info.get("error") or "",
                        step["state"] == "DONE"
                        and not info.get("error")
                        and not re.search(r"Command exited with code (?!0\b)-?\d+", str(info.get("output"))),
                        emit,
                    )
            if obj.get("event") == "result":
                r = obj["result"]
                self.text = r.get("response") or ""
                self.thread = r.get("conversation_id") or ""
                self.complete = r.get("status") == "SUCCESS" and bool(self.text.strip())
                self.error = str(r.get("error", ""))
                u = r.get("usage") or {}
                self.cached, self.tokens = u.get("cache_read_tokens", 0), u.get("input_tokens", 0)
                self.output = u.get("output_tokens", 0)
                if self.complete:
                    emit("message", self.text)


def cli_request(spec, prompt, *, worker, write, resume, images, read_receipt=False):
    target, effort, k = spec["target"], spec["effort"], spec["backend"]
    if k == "codex":
        args = [
            "exec",
            "--json",
            "--skip-git-repo-check",
            "--ignore-user-config",
            "--model",
            target,
            "--sandbox",
            "workspace-write" if write else "read-only",
            "-c",
            'approval_policy="never"',
            "-c",
            "features.multi_agent=false",
            "-c",
            "features.hooks=false",
        ]
        if effort:
            args += ["-c", "model_reasoning_effort=" + json.dumps(effort)]
        if not worker:
            args += ["--ephemeral"]
        for path in images:
            args += ["--image", str(path)]
        if resume:
            args += ["resume", resume]
        args.append("-")
        return args, prompt.encode()
    if k == "claude":
        tools = "Read,Glob,Grep,Bash" + (",Write,Edit" if write else "") if worker else ""
        if read_receipt:
            tools = "Read"
        args = [
            *CLAUDE,
            "--model",
            target,
            "--tools",
            tools,
            "--permission-mode",
            "dontAsk",
            "--settings",
            '{"disableAllHooks":true}',
        ]
        if tools:
            args += ["--allowedTools", tools]
        if not worker:
            args += ["--no-session-persistence"]
        if effort:
            args += ["--effort", effort]
        if resume:
            args += ["--resume", resume]
        content = [
            {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
            for mime, data in image_parts(images)
        ]
        content.append({"type": "text", "text": prompt})
        data = {"type": "user", "message": {"role": "user", "content": content}}
    else:
        allow = (["read_file(*)", "command(*)"] + (["write_file(*)"] if write else [])) if worker else []
        if read_receipt:
            allow = ["read_file(*)"]
        deny = ["mcp(*)"] + ([] if write else ["write_file(*)"]) + ([] if worker else ["command(*)"])
        settings = {"permissions": {"allow": allow, "deny": deny}, "allowNonWorkspaceAccess": worker}
        args = [*AGY, "--model", target, "--settings", json.dumps(settings)]
        if effort:
            args += ["--effort", effort]
        if resume:
            args += ["--conversation", resume]
        data = {"event": "user", "message": {"content": prompt}}
    return args, json.dumps(data, ensure_ascii=False).encode() + b"\n"


async def compatible(spec, system, prompt, images, emit):
    api = providers().get(spec["backend"])
    require(api and spec["id"] in api["models"], "Provider or model was removed.")
    parts = [
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}
        for mime, data in image_parts(images)
    ]
    content = [*parts, {"type": "text", "text": prompt}] if parts else prompt
    payload = {
        "model": spec["id"],
        "stream": api["stream"],
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
    }
    if spec["effort"]:
        payload["reasoning_effort"] = spec["effort"]
    result = Output()
    usage = {}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=30)) as http:
            async with http.post(
                api["url"] + "/chat/completions",
                json=payload,
                allow_redirects=False,
                headers=auth(api),
                read_bufsize=1024 * 1024,
            ) as response:
                require(
                    response.status == 200,
                    f"{api['name']} returned HTTP {response.status}. Check the endpoint, model ID and key.",
                )
                if response.content_type == "text/event-stream":
                    async for raw in response.content:
                        if not raw.startswith(b"data:"):
                            continue
                        line = raw[5:].strip()
                        if line == b"[DONE]":
                            break
                        if not line:
                            continue
                        event = json.loads(line)
                        require("error" not in event, "Provider reported an error during generation.")
                        usage = event.get("usage") or usage
                        for c in event.get("choices", []):
                            require(
                                c.get("finish_reason") not in ("length", "content_filter"),
                                "Provider ended the response before completion.",
                            )
                            delta = c.get("delta", {}).get("content")
                            if delta:
                                result.text += delta
                                emit("delta", delta)
                else:
                    data = await response.json(content_type=None)
                    choice = data["choices"][0]
                    require(
                        choice.get("finish_reason") not in ("length", "content_filter"),
                        "Provider ended the response before completion.",
                    )
                    result.text = choice["message"]["content"]
                    usage = data.get("usage") or {}
                require(
                    isinstance(result.text, str) and result.text.strip(), "Provider returned an empty reply."
                )
                result.tokens = usage.get("prompt_tokens", 0)
                result.output = usage.get("completion_tokens", 0)
                result.cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
                result.cost = usage.get("cost")
                result.complete = True
                return result
    except (ValueError, IndexError, TypeError, KeyError, AttributeError, aiohttp.ClientError, TimeoutError):
        raise Problem(
            "Could not read chat completions. Check the API base URL and streaming setting."
        ) from None


async def generate(
    spec,
    system,
    prompt,
    home,
    scratch,
    files=None,
    *,
    worker=False,
    write=False,
    resume="",
    baseline=None,
    images=(),
    emit=lambda *_: None,
    stream_reply=False,
    monitor=None,
    trusted=False,
    receipt=None,
    browser=None,
):
    k = spec["backend"]
    if k not in NAMES:
        return await compatible(spec, system, prompt, images, emit)
    text = f"{system}\n\n{prompt}" if system else prompt
    if stream_reply and k == "codex":
        return await codex_reply(spec, text, home, scratch, files, images, emit, receipt)
    args, data = cli_request(
        spec, text, worker=worker, write=write, resume=resume, images=images, read_receipt=receipt is not None
    )
    if stream_reply and k == "claude":
        args += ["--include-partial-messages"]
    command = invocation(
        k, args, home, scratch, files, write=write, baseline=baseline,
        monitor=monitor if monitor and monitor.policy.auto_escalate else None, trusted=trusted,
        receipt=receipt, browser=browser if worker else None,
    )
    result = Output(monitor=monitor)
    p = await asyncio.create_subprocess_exec(*command, stdin=-1, stdout=-1, stderr=-1, limit=64 * 1024 * 1024)
    errors = asyncio.create_task(p.stderr.read())
    try:
        p.stdin.write(data)
        try:
            await p.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        p.stdin.close()
        async for line in p.stdout:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                if stream_reply and k == "claude" and obj.get("type") == "stream_event":
                    delta = obj.get("event", {}).get("delta") or {}
                    if delta.get("type") == "text_delta":
                        emit("delta", delta["text"])
                elif stream_reply and k == "agy":
                    step = obj.get("step_update") or {}
                    if step.get("step_type") == "agent_response" and step.get("text_delta"):
                        emit("delta", step["text_delta"])
                result.parse(k, obj, emit)
                # Stop at the completed tool boundary. Never hand off a workspace
                # while another command in this batch is still writing.
                if monitor and monitor.should_escalate and not result.starts:
                    result.text = (
                        monitor.escalation.get("findings") or result.text or monitor.escalation["reason"]
                    )
                    result.complete = False
                    return result
        result.exit = await p.wait()
        stderr = await errors
        if result.exit or not result.complete or result.starts:
            message = issue(NAMES[k], result.error or stderr.decode(errors="replace"))
            if worker and result.logs:
                result.complete = False
                result.text = str(message)
            else:
                raise message
        return result
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()
        if not errors.done():
            errors.cancel()


async def codex_reply(spec, text, home, scratch, files, images, emit, receipt=None):
    """Codex exec exposes completed items. App Server also emits public text deltas."""
    cmd = invocation(
        "codex",
        ["app-server", "--stdio", "-c", "features.hooks=false", "-c", "features.multi_agent=false"],
        home,
        scratch,
        files,
        receipt=receipt,
    )
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=-1, stdout=-1, stderr=asyncio.subprocess.DEVNULL, limit=64 * 1024 * 1024
    )
    output = Output()

    async def send(obj):
        proc.stdin.write(json.dumps(obj, ensure_ascii=False).encode() + b"\n")
        await proc.stdin.drain()

    async def receive():
        async for raw in proc.stdout:
            msg = json.loads(raw)
            if "method" in msg and "id" in msg:
                await send({"id": msg["id"], "error": {"code": -32601, "message": "No interactive requests"}})
            else:
                yield msg

    async def call(i, method, **params):
        await send({"id": i, "method": method, "params": params})
        async for msg in receive():
            if msg.get("id") == i:
                if "error" in msg:
                    raise issue("Codex", msg["error"])
                return msg["result"]
        raise issue("Codex", "")

    try:
        await call(1, "initialize", clientInfo={"name": "saina_workspace", "title": "Saina", "version": "1"})
        await send({"method": "initialized", "params": {}})
        thread = await call(
            2,
            "thread/start",
            cwd=str(files or "/work"),
            model=spec["target"],
            ephemeral=True,
            approvalPolicy="never",
            sandbox="read-only",
        )
        output.thread = tid = thread["thread"]["id"]
        content = [{"type": "localImage", "path": str(f)} for f in images]
        content.append({"type": "text", "text": text})
        await call(
            3, "turn/start", threadId=tid, model=spec["target"], effort=spec["effort"] or None, input=content
        )
        phases, parts = {}, {}
        async for msg in receive():
            method, data = msg.get("method"), msg.get("params") or {}
            if data.get("threadId", tid) != tid:
                continue
            item = data.get("item", {})
            if method in ("item/started", "item/completed") and item.get("type") == "agentMessage":
                key = item["id"]
                phases[key] = item.get("phase")
                if method == "item/completed" and phases[key] != "commentary":
                    output.text = item["text"]
                    if output.text.startswith(parts.get(key, "")):
                        emit("delta", output.text[len(parts.get(key, "")) :])
            elif method == "item/agentMessage/delta" and phases.get(data["itemId"]) != "commentary":
                key = data["itemId"]
                parts[key] = parts.get(key, "") + data["delta"]
                emit("delta", data["delta"])
            elif method == "turn/completed":
                if data["turn"]["status"] != "completed" or not output.text.strip():
                    raise issue("Codex", data["turn"].get("error"))
                output.complete = True
                return output
            elif method == "error" and not data.get("willRetry"):
                raise issue("Codex", data.get("error"))
        raise issue("Codex", "")
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
