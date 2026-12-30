"""Discover local CLI models using the same wire protocols as Saina Research."""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from .common import CONFIG, NAMES, Problem, providers, require, safe_line, save, uid
from .isolation import invocation

LEVELS = ["none", "low", "medium", "high", "xhigh", "max"]
CLAUDE = [
    "-p",
    "--input-format",
    "stream-json",
    "--output-format",
    "stream-json",
    "--verbose",
    "--strict-mcp-config",
    "--disable-slash-commands",
]
AGY = [
    "--no-server",
    "--input-format",
    "stream-json",
    "--output-format",
    "stream-json",
    "--disable-slash-commands",
]


def choice(backend, key, name, efforts=None, default="", selected=False, target=""):
    efforts = list(dict.fromkeys(efforts or []))
    return {
        "backend": backend,
        "id": key,
        "name": name,
        "target": target or key,
        "efforts": efforts,
        "selected": selected,
        "effort": default
        if default in efforts
        else ("medium" if "medium" in efforts else next(iter(efforts), "")),
    }


def agy_models(lines):
    groups = {}
    for line in lines.splitlines():
        key, sep, label = line.strip().partition("\t")
        if not sep or not label:
            continue
        base, _, level = key.rpartition("-")
        if base and level in LEVELS:
            name = re.sub(r"\s+\(" + level + r"\)$", "", label, flags=re.I)
            item = groups.setdefault(base, choice("agy", base, name))
            item.setdefault("variants", {})[level] = key
        else:
            groups[key] = choice("agy", key, label)
    for i, item in enumerate(groups.values()):
        item["selected"] = i == 0
        if "variants" in item:
            item["efforts"] = [e for e in LEVELS if e in item["variants"]]
            item["effort"] = "medium" if "medium" in item["efforts"] else item["efforts"][0]
    return list(groups.values())


async def discover(k):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        args = {
            "agy": ["models"],
            "codex": ["app-server", "--stdio"],
            "claude": [*CLAUDE, "--no-session-persistence", "--tools", ""],
        }[k]
        p = await asyncio.create_subprocess_exec(
            *invocation(k, args, root / "home", root / "scratch"),
            stdin=-1,
            stdout=-1,
            stderr=asyncio.subprocess.DEVNULL,
            limit=16 * 1024 * 1024,
        )

        async def send(data):
            p.stdin.write(json.dumps(data).encode() + b"\n")
            await p.stdin.drain()

        async def rpc(i, method, **params):
            await send({"id": i, "method": method, "params": params})
            async for raw in p.stdout:
                event = json.loads(raw)
                if event.get("id") == i:
                    return event["result"]
            raise Problem("Could not read Codex models.")

        try:
            if k == "agy":
                data, _ = await p.communicate()
                return agy_models(data.decode())
            if k == "claude":
                await send(
                    {
                        "type": "control_request",
                        "request_id": "models",
                        "request": {"subtype": "initialize", "hooks": {}},
                    }
                )
                async for raw in p.stdout:
                    evt = json.loads(raw)
                    if evt.get("type") == "control_response":
                        models = evt["response"]["response"]["models"]
                        return [
                            choice(
                                k,
                                m["value"],
                                m["displayName"],
                                m.get("supportedEffortLevels") if m.get("supportsEffort") else [],
                                selected=m["value"] == "default",
                                target=m.get("resolvedModel"),
                            )
                            for m in models
                        ]
                raise Problem("Could not read Claude models.")
            await rpc(
                1, "initialize", clientInfo={"name": "saina_workspace", "title": "Saina", "version": "1"}
            )
            await send({"method": "initialized", "params": {}})
            result = []
            cursor = None
            while True:
                res = await rpc(2 + len(result), "model/list", limit=100, cursor=cursor)
                for m in res["data"]:
                    if not m.get("hidden"):
                        result.append(
                            choice(
                                k,
                                m["model"],
                                m["displayName"],
                                [e["reasoningEffort"] for e in m["supportedReasoningEfforts"]],
                                m.get("defaultReasoningEffort"),
                                m.get("isDefault"),
                            )
                        )
                cursor = res.get("nextCursor")
                if not cursor:
                    return result
        finally:
            if p.returncode is None:
                p.kill()
            await p.wait()


def api_base(value):
    base = safe_line(value, 1024).rstrip("/").removesuffix("/chat/completions").rstrip("/")
    try:
        url = urlsplit(base)
        require(
            url.hostname
            and url.scheme in ("https", "http")
            and not url.query
            and not url.fragment
            and not url.username
            and not url.password
            and not any(c in base for c in " \\")
            and url.hostname not in {"169.254.169.254", "metadata.google.internal"}
            and url.port != 0,
            "Use an HTTP(S) API base URL, without credentials or query parameters.",
        )
    except ValueError:
        raise Problem("Invalid API base URL.") from None
    return base


def auth(api):
    return {"Authorization": "Bearer " + api["key"]} if api.get("key") else {}


async def list_models(data):
    api = validate_api(data)
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as http:
            async with http.get(api["url"] + "/models", headers=auth(api), allow_redirects=False) as res:
                require(
                    res.status == 200,
                    f"Model discovery returned HTTP {res.status}. Enter a model ID manually.",
                )
                return [m["id"] for m in (await res.json(content_type=None))["data"] if m.get("id")]
    except (TimeoutError, aiohttp.ClientError, ValueError, KeyError, TypeError):
        raise Problem(
            "Could not load models. Check the URL and key, or enter the model ID manually."
        ) from None


def validate_api(data):
    url = api_base(data["url"])
    key = data.get("key") or ""
    if not key and data.get("id") and not data.get("clear"):
        old = providers().get(data["id"], {})
        if old.get("key"):
            require(url == old["url"], "Re-enter the key for the new URL, or choose no key.")
            key = old["key"]
    if key:
        key = safe_line(key, 8192)
    return {"url": url, "key": key}


def update_provider(data):
    all_providers = providers()
    key = data.get("id") or uid()
    if data.get("id"):
        require(key in all_providers, "Unknown provider.")
    if data.get("delete"):
        all_providers.pop(key)
    else:
        models = [safe_line(m, 320) for m in data["models"]]
        require(models, "Enter at least one model ID.")
        all_providers[key] = {
            **validate_api(data),
            "name": safe_line(data["name"], 60),
            "models": list(dict.fromkeys(models)),
            "effort": bool(data.get("effort")),
            "stream": bool(data.get("stream", True)),
        }
    save(CONFIG / "providers.json", all_providers)
    return key


class Catalog:
    def __init__(self):
        self.cached = []
        self.lock = asyncio.Lock()
        self.updated = 0

    async def items(self, refresh=False):
        async with self.lock:
            if not self.cached or time.monotonic() - self.updated > (4 if refresh else 900):

                async def load(k):
                    item = {"id": k, "name": NAMES[k], "models": []}
                    try:
                        item["models"] = await asyncio.wait_for(discover(k), 25)
                        require(item["models"], "No models returned.")
                    except Exception:
                        item["error"] = "Check CLI login and refresh."
                    return item

                self.cached = await asyncio.gather(*(load(k) for k in NAMES))
                self.updated = time.monotonic()
            endpoints = []
            for k, a in providers().items():
                options = [
                    choice(k, model, model, ["low", "medium", "high"] if a["effort"] else [], selected=i == 0)
                    for i, model in enumerate(a["models"])
                ]
                endpoints.append(
                    {
                        "id": k,
                        "name": a["name"],
                        "url": a["url"],
                        "models": options,
                        "hasKey": bool(a["key"]),
                        "effort": a["effort"],
                        "stream": a["stream"],
                    }
                )
            return self.cached + endpoints

    async def resolve(self, spec):
        for provider in await self.items():
            if spec.get("backend") == provider["id"]:
                for option in provider["models"]:
                    if option["id"] == spec["id"]:
                        level = spec.get("effort", option["effort"])
                        require(level in (option["efforts"] or [""]), "Choose a supported reasoning effort.")
                        return {
                            **option,
                            "effort": level,
                            "target": option.get("variants", {}).get(level, option["target"]),
                        }
        raise Problem("Model unavailable. Refresh models and choose another.")
