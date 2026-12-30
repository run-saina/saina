"""Dedicated CLI homes and per-run scratch space, with a shared network for provider APIs."""

import shutil
from pathlib import Path

from .common import NAMES, Problem, require, save

HOME = Path.home()
TOKEN = {
    "codex": ".codex/auth.json",
    "claude": ".claude/.credentials.json",
    "agy": ".gemini/antigravity-cli/antigravity-oauth-token-unified",
}


def invocation(
    provider, args, home, scratch, files=None, *, write=False, baseline=None, terminal=False, monitor=None
):
    require(provider in NAMES, "Select a native provider.")
    bin_path = shutil.which(provider)
    if not bin_path:
        raise Problem(f"{NAMES[provider]} is not installed.")
    home.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    # New user/mount & PID namespaces. Neither the service secrets, other sessions,
    # nor the source project are mounted. Native tools still need their own login.
    cmd = [
        "bwrap",
        "--die-with-parent",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--hostname",
        "saina",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--ro-bind",
        "/usr",
        "/usr",
        "--ro-bind",
        "/etc",
        "/etc",
        "--tmpfs",
        "/run",
        "--bind",
        str(scratch),
        "/tmp",
        "--bind",
        str(home),
        str(HOME),
    ]
    for name in ("bin", "lib", "lib64", "sbin"):
        cmd += ["--symlink", f"usr/{name}", f"/{name}"]
    resolv = Path("/etc/resolv.conf").resolve()
    if str(resolv).startswith("/run/"):
        cmd += ["--ro-bind", str(resolv), str(resolv)]
    if not terminal:
        cmd += ["--new-session"]
    node = Path(shutil.which("node")).parent.parent
    packaged = node / "lib/node_modules/@openai/codex/node_modules/@openai"
    rg = shutil.which("rg") or next(packaged.glob("codex-*/vendor/*/codex-path/rg"), None)
    if rg:
        cmd += ["--ro-bind", str(Path(rg).resolve()), "/opt/bin/rg"]
    python = Path(shutil.which("python3.12")).resolve().parent.parent
    for base, target in ((node, "/opt/node"), (python, "/opt/python")):
        cmd += ["--ro-bind", str(base), target]
    if provider != "codex":
        cmd += ["--ro-bind", str(Path(bin_path).resolve()), "/opt/bin/" + provider]
    token = HOME / TOKEN[provider]
    if token.is_file():
        (home / TOKEN[provider]).parent.mkdir(parents=True, exist_ok=True)
        cmd += ["--ro-bind", str(token), str(token)]
    if provider == "claude" and not (home / ".claude.json").exists():
        save(home / ".claude.json", {"hasCompletedOnboarding": True, "theme": "dark"})
    if provider == "agy":
        # AGY uses a different unified-login marker for a fresh private CLI home.
        if (HOME / ".gemini/antigravity-unified-session").is_file():
            (home / TOKEN["agy"]).with_name("antigravity-oauth-token-unified-session").touch()
        for rel in (
            ".gemini/antigravity-unified-session",
            ".config/antigravity/credential-user-scope",
            ".gemini/config/.migrated",
        ):
            if (HOME / rel).is_file():
                cmd += ["--ro-bind", str(HOME / rel), str(HOME / rel)]
        inst = token.with_name("installation_id")
        if inst.is_file():
            cmd += ["--ro-bind", str(inst), str(inst)]
    cwd = str(files) if files else "/work"
    if files:
        cmd += ["--bind" if write else "--ro-bind", cwd, cwd]
    else:
        cmd += ["--dir", cwd]
    if monitor:
        cmd += ["--ro-bind", str(monitor.tool), "/opt/bin/escalate_to_graph"]
    if baseline and baseline.is_file():
        cmd += ["--ro-bind", str(baseline), str(baseline)]
    cmd += ["--chdir", cwd, "--clearenv"]
    env = {
        "HOME": str(HOME),
        "USER": HOME.name,
        "LOGNAME": HOME.name,
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
        "LANG": "C.UTF-8",
        "SHELL": "/bin/bash",
        "TMPDIR": "/tmp",
        "DISABLE_AUTOUPDATER": "1",
        "PATH": "/opt/bin:/opt/node/bin:/opt/python/bin:/usr/local/bin:/usr/bin:/bin",
    }
    for k, v in env.items():
        cmd.extend(["--setenv", k, v])
    return [*cmd, "--", provider, *args]
