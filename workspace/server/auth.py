"""Owner password and server-side sessions for the private workspace."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import hashlib
import hmac
import secrets
import time

from aiohttp import web

from .common import CONFIG, save

COOKIE = "__Secure-saina-session"
SESSION_SECONDS = 12 * 3600
MAX_FAILURES = 5
WINDOW = 300


def derive(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**17, r=8, p=1, dklen=32, maxmem=256 * 1024 * 1024)


def password_record(password: str) -> dict[str, str]:
    if not 14 <= len(password) <= 256:
        raise ValueError("Choose a password of 14–256 characters.")
    salt = secrets.token_bytes(16)
    return {"salt": salt.hex(), "scrypt": derive(password, salt).hex()}


@dataclass
class Session:
    digest: bytes
    expires: float
    streams: set = field(default_factory=set)


class SignIn:
    def __init__(self, record):
        self.salt = bytes.fromhex(record["salt"])
        self.verifier = bytes.fromhex(record["scrypt"])
        if len(self.salt) != 16 or len(self.verifier) != 32:
            raise ValueError("Invalid password configuration.")
        self.sessions: dict[str, Session] = {}
        self.failures = deque()
        self.checking = asyncio.Lock()

    @staticmethod
    def digest(value: str) -> bytes:
        return hashlib.sha256(value.encode()).digest()

    async def verify(self, data):
        if self.checking.locked():
            raise web.HTTPTooManyRequests(
                text="A sign-in is already in progress.", headers={"Retry-After": "2"}
            )
        async with self.checking:
            now = time.monotonic()
            while self.failures and now - self.failures[0] >= WINDOW:
                self.failures.popleft()
            if len(self.failures) >= MAX_FAILURES:
                wait = int(self.failures[0] + WINDOW - now) + 1
                raise web.HTTPTooManyRequests(
                    text=f"Too many attempts. Try again in {wait} seconds.",
                    headers={"Retry-After": str(wait)},
                )
            password = data.get("password")
            if not isinstance(password, str) or not 1 <= len(password) <= 256:
                raise web.HTTPBadRequest(text="Enter your workspace password.")
            candidate = await asyncio.to_thread(derive, password, self.salt)
            if not hmac.compare_digest(candidate, self.verifier):
                self.failures.append(now)
                raise web.HTTPUnauthorized(text="Incorrect password. Try again.")
            self.failures.clear()
        scope, secret = secrets.token_urlsafe(20), secrets.token_urlsafe(32)
        self.sessions[scope] = Session(self.digest(secret), time.monotonic() + SESSION_SECONDS)
        asyncio.get_running_loop().call_later(SESSION_SECONDS, self.revoke, scope)
        response = web.json_response({"scope": scope})
        # This host serves several independent HTTPS ports. Constrain browser cookie
        # delivery to a unique path belonging only to this grant.
        response.set_cookie(
            COOKIE,
            secret,
            path=f"/access/{scope}/",
            secure=True,
            httponly=True,
            samesite="Strict",
            max_age=SESSION_SECONDS,
        )
        return response

    def authorize(self, req):
        scope = req.match_info.get("scope", "")
        session = self.sessions.get(scope)
        cookie = req.cookies.get(COOKIE, "")
        if (
            not session
            or session.expires <= time.monotonic()
            or not cookie
            or not hmac.compare_digest(session.digest, self.digest(cookie))
        ):
            raise web.HTTPUnauthorized(text="Please sign in to Saina Harness.")
        return session

    def revoke(self, scope):
        session = self.sessions.pop(scope, None)
        if session:
            for transport in list(session.streams):
                transport.close()

    def logout(self, scope):
        self.revoke(scope)
        response = web.json_response({"signedOut": True})
        response.set_cookie(
            COOKIE, "", path=f"/access/{scope}/", secure=True, httponly=True, samesite="Strict", max_age=0
        )
        return response


if __name__ == "__main__":
    import getpass
    import os

    os.umask(0o077)
    password = getpass.getpass("New workspace password: ")
    if password != getpass.getpass("Confirm password: "):
        raise SystemExit("Passwords did not match.")
    save(CONFIG / "password.json", password_record(password))
    print("Password saved. Restart saina-workspace.service to activate it and expire existing sessions.")
