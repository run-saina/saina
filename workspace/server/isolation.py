"""Dedicated CLI homes and per-run scratch space, with a shared network for provider APIs."""

import os
import shutil
from pathlib import Path

from .common import CONFIG, DATA, NAMES, Problem, host_policy, require, save

REPORT_RECEIPT = "/work/single.json"
HOME = Path.home()
TOKEN = {
    "codex": ".codex/auth.json",
    "claude": ".claude/.credentials.json",
    "agy": ".gemini/antigravity-cli/antigravity-oauth-token-unified",
}


def mount_login(cmd, provider, home):
    token = HOME / TOKEN[provider]
    (home / TOKEN[provider]).parent.mkdir(parents=True, exist_ok=True)
    if token.is_file():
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


def mount_browser(cmd, channel):
    if channel is not None:
        require((channel / "commands").is_fifo(), "Browser connection unavailable.")
        cmd += ["--ro-bind", str(channel), "/run/saina/browser",
                "--ro-bind", str(Path(__file__).with_name("browser_cli.py")), "/run/saina/bin/saina-browser"]


def invocation(
    provider, args, home, scratch, files=None, *, write=False, baseline=None, terminal=False, monitor=None, trusted=False,
    receipt=None, browser=None,
):
    if browser is not None:
        require(files and not terminal and not receipt, "Browser access is only for chat workers.")
    if provider == "shell":
        require(terminal and files and not (args or baseline or monitor or receipt), "Invalid shell invocation.")
        args = ["--noprofile", "--norc", "-i"]
    else:
        require(provider in NAMES, "Select a native provider.")
        bin_path = shutil.which(provider)
        if not bin_path:
            raise Problem(f"{NAMES[provider]} is not installed.")
    home.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    if receipt is not None:
        require(not (files or trusted or terminal or write or monitor or baseline), "Invalid report workspace.")
        require(receipt.is_file() and not receipt.is_symlink(), "Worker receipt unavailable.")
    if trusted:
        require(host_policy() and files, "Trusted host access is disabled.")
        return host_command(provider, args, home, scratch, files, write, baseline, terminal, monitor, browser)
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
    if provider != "shell":
        if provider != "codex":
            cmd += ["--ro-bind", str(Path(bin_path).resolve()), "/opt/bin/" + provider]
        mount_login(cmd, provider, home)
    cwd = str(files) if files else "/work"
    if files:
        cmd += ["--bind" if write else "--ro-bind", cwd, cwd]
    else:
        cmd += ["--dir", cwd]
    if receipt is not None:
        # Expose just this run's receipt. The graph and session directories stay outside.
        cmd += ["--ro-bind", str(receipt), REPORT_RECEIPT]
    if monitor:
        cmd += ["--ro-bind", str(monitor.tool), "/opt/bin/escalate_to_graph"]
    if baseline and baseline.is_file():
        cmd += ["--ro-bind", str(baseline), str(baseline)]
    mount_browser(cmd, browser)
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
        "PATH": "/run/saina/bin:/opt/bin:/opt/node/bin:/opt/python/bin:/usr/local/bin:/usr/bin:/bin",
    }
    for k, v in env.items():
        cmd.extend(["--setenv", k, v])
    return [*cmd, "--", "/bin/bash" if provider == "shell" else provider, *args]


def host_command(provider, args, home, scratch, files, write, baseline, terminal, monitor, browser=None):
    """Use real host paths and credentials. Only the selected project can be edited."""
    cmd = [
        "bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
        "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
        "--tmpfs", "/run", "--bind", str(scratch), "/tmp",
    ]
    if not terminal:
        cmd += ["--new-session"]
    resolv = Path("/etc/resolv.conf").resolve()
    if resolv.is_relative_to("/run"):
        cmd += ["--ro-bind", str(resolv), str(resolv)]
    # Hide other sessions, service credentials and sockets. Child mounts below
    # the data directory are reopened individually for this worker.
    for path in dict.fromkeys((DATA, CONFIG, HOME / ".config/saina-workspace")):
        if path.is_dir() and (path == DATA or not path.is_relative_to(DATA)):
            cmd += ["--tmpfs", str(path)]
    if provider == "codex":
        # Codex builds a second mount namespace for shell commands, using
        # the canonical backing path of /tmp for its private daemon socket.
        cmd += ["--bind", str(scratch), str(scratch)]
        if "--sandbox" in args:
            i = args.index("--sandbox")
            if write:
                args = [*args[:i], "-c", "sandbox_workspace_write.network_access=true", *args[i:]]
            else:
                args = [
                    *args[:i], "-c", 'default_permissions="host_read"',
                    "-c", 'permissions.host_read.filesystem={ ":root" = "read", ":tmpdir" = "write" }',
                    "-c", "permissions.host_read.network.enabled=true", *args[i + 2:],
                ]
    if provider == "shell":
        cmd += ["--setenv", "SHELL", "/bin/bash", "--setenv", "HISTFILE", "/tmp/.bash_history"]
    else:
        mount_agent_state(cmd, provider, home)
    cmd += ["--bind" if write else "--ro-bind", str(files), str(files)]
    if monitor:
        cmd += ["--ro-bind", str(monitor.tool), "/run/saina/bin/escalate_to_graph"]
    if baseline and baseline.is_file():
        cmd += ["--ro-bind", str(baseline), str(baseline)]
    mount_browser(cmd, browser)
    for key in ("WORKSPACE_CONFIG", "WORKSPACE_DATA", "WORKSPACE_SOCKET", "PYTHONPATH", "RUNTIME_DIRECTORY",
                "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "JOURNAL_STREAM"):
        cmd += ["--unsetenv", key]
    path = os.environ["PATH"] + ":" + ":".join(
        [str(HOME / d) for d in ("bin", ".local/bin", ".local/go/bin", "go/bin")] +
        ["/usr/local/sbin", "/usr/sbin", "/sbin", "/snap/bin"]
    )
    rg = Path(shutil.which("node")).parent.parent / "lib/node_modules/@openai/codex/node_modules/@openai"
    if binary := next(rg.glob("codex-*/vendor/*/codex-path/rg"), None):
        path += ":" + str(binary.parent)
    for key, value in {
        "PATH": "/run/saina/bin:" + path, "HOME": str(HOME), "PWD": str(files),
        "TMPDIR": "/tmp", "TERM": "xterm-256color", "COLORTERM": "truecolor",
        "DISABLE_AUTOUPDATER": "1", "XDG_CACHE_HOME": "/tmp/cache", "UV_CACHE_DIR": "/tmp/cache/uv",
    }.items():
        cmd += ["--setenv", key, value]
    return [*cmd, "--chdir", str(files), "--", "/bin/bash" if provider == "shell" else provider, *args]


def mount_agent_state(cmd, provider, home):
    """Keep writable native CLI history and caches private, with only login files overlaid."""
    state = {"claude": ".claude", "codex": ".codex", "agy": ".gemini"}[provider]
    (home / state).mkdir(exist_ok=True)
    cmd += ["--bind", str(home / state), str(HOME / state)]
    if provider == "agy":
        (home / ".config/antigravity").mkdir(parents=True, exist_ok=True)
        cmd += ["--bind", str(home / ".config/antigravity"), str(HOME / ".config/antigravity")]
    mount_login(cmd, provider, home)
    if provider == "claude":
        cmd += ["--bind", str(home / ".claude.json"), str(HOME / ".claude.json")]
