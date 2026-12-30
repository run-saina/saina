"""File operations are scoped to session copies. Never expose or write a source tree directly."""

from __future__ import annotations

import fnmatch
import mimetypes
import os
import shutil
import stat
import tempfile
from pathlib import Path
from urllib.parse import quote

from aiohttp import web
from saina.harness.scanner import IGNORE_DIRS, IGNORE_EXTS

from .common import PROJECTS, Problem, contained, require, safe_line, workspace

EXCLUDED = [
    ".git",
    ".svn",
    ".hg",
    "node_modules",
    ".venv*",
    ".env",
    ".env.*",
    "*.env",
    "*.env.*",
    ".*-venv",
    ".kaggle",
    "kaggle.json",
    "*.key",
    "*.pem",
    "*.p12",
    "*.pfx",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".ssh",
    ".aws",
    ".gnupg",
    ".secrets*",
    "credentials.json",
    "auth.json",
    ".cache",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".next",
    "target",
    "dist",
    "build",
]
MAX_COPY = 512 * 1024 * 1024
MAX_UPLOAD = 32 * 1024 * 1024


def check_scan_paths(root):
    """Reject unsafe inputs before the host-side SDK reads workspace files.

    Workers can create links and FIFOs from inside their own mount namespace.
    A scan is performed only when writers have exited.
    """
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".git")]
        for name in names:
            path = Path(folder) / name
            if path.suffix.lower() in IGNORE_EXTS:
                continue
            if not stat.S_ISREG(path.lstat().st_mode):
                raise Problem(f"Remove the link or special file {path.relative_to(root)} before scanning.")


def excluded(name):
    return any(fnmatch.fnmatch(name.lower(), pattern) for pattern in EXCLUDED)


def browse(path):
    folder = contained(PROJECTS, path)
    require(folder.is_dir(), "Select a project folder.")
    dirs = [
        p.name
        for p in folder.iterdir()
        if not p.name.startswith(".")
        and not excluded(p.name)
        and not p.is_symlink()
        and p.is_dir()
        and os.access(p, os.R_OK | os.X_OK)
    ]
    return {"dirs": sorted(dirs, key=str.lower), "root": str(PROJECTS), "path": path, "excludes": EXCLUDED}


def import_copy(target, source):
    require(source and not any(excluded(p) for p in Path(source).parts), "Select a project or subfolder.")
    root = contained(PROJECTS, source)
    require(root != PROJECTS and root.is_dir(), "Select a project or subfolder.")
    require(not any(target.iterdir()), "Choose a new empty workspace for this import.")
    total = count = 0
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        dest = Path(tmp) / "import"
        dest.mkdir()

        def fail(exc):
            raise Problem("This folder contains unreadable files. Select a smaller folder.")

        for parent, dirs, files in os.walk(root, onerror=fail):
            parent = Path(parent)
            dirs[:] = [name for name in dirs if not excluded(name) and not (parent / name).is_symlink()]
            sub = dest / parent.relative_to(root)
            sub.mkdir(exist_ok=True)
            for name in files:
                path = parent / name
                if excluded(name) or not stat.S_ISREG(path.lstat().st_mode):
                    continue
                total += path.stat().st_size
                require(total <= MAX_COPY, "This copy exceeds 512 MiB. Choose a smaller folder.")
                shutil.copy2(path, sub / name, follow_symlinks=False)
                count += 1
        require(count, "No importable files here. Choose a different folder.")
        dest.replace(target)
    return {"source": source, "count": count, "size": total}


async def upload(folder, req):
    name = safe_line(req.query["name"], 220)
    require(
        "/" not in name and "\\" not in name and name not in (".", "..") and not excluded(name),
        "Choose a regular file without credentials.",
    )
    root = workspace(folder)
    path = contained(root, name)
    require(
        not path.exists(), "A file with this name already exists. Rename it or attach the workspace file."
    )
    data = await req.read()
    require(len(data) <= MAX_UPLOAD, "Files must be 32 MiB or smaller.")
    with path.open("xb") as f:
        f.write(data)
    return {"name": name, "size": len(data)}


def files(folder, relative):
    root = workspace(folder)
    base = contained(root, relative)
    require(base.is_dir(), "Folder not found.")
    items = []
    for f in base.iterdir():
        if f.is_symlink() or f.name in (".git", "__pycache__", "node_modules", ".venv"):
            continue
        try:
            if f.is_file() or f.is_dir():
                items.append(
                    {
                        "path": f.relative_to(root).as_posix(),
                        "name": f.name,
                        "dir": f.is_dir(),
                        "size": f.stat().st_size,
                        "mtime": f.stat().st_mtime,
                    }
                )
        except FileNotFoundError:
            pass
    return sorted(items, key=lambda f: (not f["dir"], f["name"].lower()))


def open_file(folder, req):
    path = contained(workspace(folder), req.query["path"], file=True)
    mime = mimetypes.guess_type(path.name)[0]
    if "download" in req.query:
        return web.FileResponse(
            path,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(path.name),
                "Content-Security-Policy": "sandbox; default-src 'none'",
            },
        )
    require(path.stat().st_size <= MAX_UPLOAD, "Too large to preview. Download this file to open it.")
    if mime in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
        return web.Response(body=path.read_bytes(), content_type=mime)
    with path.open("rb") as fp:
        data = fp.read(512 * 1024 + 1)
    require(b"\0" not in data, "Binary file. Download to view its contents.")
    return web.json_response(
        {"text": data[: 512 * 1024].decode("utf-8", "replace"), "truncated": len(data) > 512 * 1024}
    )
