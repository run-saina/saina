from __future__ import annotations

import json
import os
import re
import secrets
import time
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
DATA = Path(os.getenv("WORKSPACE_DATA", Path.home() / ".local/share/saina-workspace")).resolve()
CONFIG = Path(os.getenv("WORKSPACE_CONFIG", Path.home() / ".config/saina-workspace")).resolve()
SESSIONS = DATA / "sessions"
PROJECTS = (Path.home() / "Projects").resolve()
NAMES = {"codex": "Codex", "claude": "Claude Code", "agy": "Antigravity"}
ROLES = {"read_only": "Investigation", "read_write": "Implementation", "blind_verify": "Verification"}


class Problem(Exception):
    """A public, actionable error. Do not pass through untrusted CLI or HTTP output."""


def require(value, message="Invalid request."):
    if not value:
        raise Problem(message)
    return value


def now():
    return round(time.time(), 3)


def uid():
    return secrets.token_hex(10)


def identifier(key):
    require(isinstance(key, str) and re.fullmatch("[a-f0-9]{20}", key), "Invalid identifier.")
    return key


def read(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(f".{path.name}.{uid()}")
    temp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False))
    temp.replace(path)


def append(path, value):
    with path.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n")


def records(path):
    if path.is_file():
        with path.open() as f:
            for line in f:
                if line.endswith("\n"):
                    yield json.loads(line)


def session(key):
    path = SESSIONS / identifier(key)
    require((path / "session.json").is_file(), "Session not found.")
    return path


def run_dir(folder, key):
    path = folder / "runs" / identifier(key)
    require((path / "request.json").is_file(), "Run not found.")
    return path


def runs(folder):
    return sorted(
        (f.parent for f in (folder / "runs").glob("*/request.json")),
        key=lambda d: (d / "request.json").stat().st_mtime_ns,
    )


def providers():
    return read(CONFIG / "providers.json", {})


def contained(root, relative, *, file=False):
    require(isinstance(relative, str) and not relative.startswith("/") and "\0" not in relative)
    path = root
    for part in Path(relative).parts:
        require(part != "..", "Outside the workspace.")
        path /= part
        require(not path.is_symlink(), "Symbolic links cannot be opened.")
    require(path.resolve().is_relative_to(root.resolve()), "Outside the workspace.")
    if file:
        require(path.is_file(), "File not found.")
    return path


def workspace(folder):
    project = read(folder / "session.json", {}).get("project")
    if project:
        require(trusted(folder), "Trusted host access is disabled. Choose session files.")
        return project_path(project)
    return folder / "files"


def safe_line(value, limit=128):
    require(
        isinstance(value, str)
        and 0 < len(value.strip()) <= limit
        and not re.search(r"[\x00-\x1f\x7f]", value),
        "Please enter a valid name.",
    )
    return value.strip()


def host_policy():
    """Opt-in on the server. A browser cannot grant host access by itself."""
    config = read(CONFIG / "host.json", {})
    return config if config.get("enabled") is True else {}


def trusted(folder):
    return bool(host_policy() and read(folder / "session.json", {}).get("trusted") is True)


def project_roots():
    return [Path(p).expanduser().resolve() for p in host_policy().get("roots", ["~/Projects"])]


def project_path(name, *, browsing=False):
    require(isinstance(name, str) and name.startswith("/") and "\0" not in name, "Select a project folder.")
    path = Path(name)
    roots = project_roots()
    require(path.resolve() == path and path.is_dir(), "Project is missing or moved. Choose a folder again.")
    require(any(path.is_relative_to(root) for root in roots), "Outside the configured project roots.")
    require(browsing or path not in roots, "Select a project within a root.")
    for private in (DATA, CONFIG, Path.home() / ".config/saina-workspace"):
        require(not path.is_relative_to(private) and (browsing or not private.is_relative_to(path)),
                "Workspace service directories are private.")
    require(os.access(path, os.R_OK | os.X_OK), "Cannot read this project.")
    return path
