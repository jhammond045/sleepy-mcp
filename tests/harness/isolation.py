"""Outer runner. Never run a host (including --version) without bubblewrap."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import time

HERE = Path(__file__).resolve().parent
HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
ROOT = HOME / ".cache/sleepy-mcp-harness"
PINS = json.loads((HERE / "versions.json").read_text())
WORK = "/mnt/work"
ENV = dict(HOME=WORK + "/home", TMPDIR=WORK + "/tmp", LANG="C.UTF-8", TERM="dumb",
           PATH="/usr/bin:/bin", XDG_CONFIG_HOME=WORK + "/home/.config",
           XDG_DATA_HOME=WORK + "/home/.local/share", XDG_STATE_HOME=WORK + "/home/.local/state",
           XDG_CACHE_HOME=WORK + "/home/.cache")


@contextmanager
def locked():
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (ROOT / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def installed(host):
    """Expose only the package, never its enclosing directory or a mise shim."""
    # agy is a native binary from Google's installer, never part of an npm prefix.
    prefix = os.getenv("SLEEPY_HARNESS_TOOLS") if host != "agy" else None
    if prefix:
        binary = (Path(prefix).resolve() / "node_modules/.bin" / host).resolve(strict=True)
    else:
        path = shutil.which(host)
        if not path:
            raise FileNotFoundError(host)
        binary = Path(path).resolve(strict=True)
    if host == "pi" and binary == Path("/usr/bin/pi"):
        return [], [str(binary)]
    if host in ("codex", "gemini", "pi") or binary.suffix in (".js", ".mjs"):
        package = binary.parent
        while package.parent != package and not (package / "package.json").is_file():
            package = package.parent
        if package.parent == package:
            raise FileNotFoundError(f"No package root for {host}")
        # npm --prefix can hoist dependencies, unlike a global installation.
        if prefix:
            package = Path(prefix).resolve() / "node_modules"
        mount = "/mnt/node_modules" if prefix else "/mnt/package"
        script = mount + "/" + str(binary.relative_to(package))
        return ["--ro-bind", str(package), mount], ["/usr/bin/node", script]
    return ["--ro-bind", str(binary), "/mnt/host"], ["/mnt/host"]


def sandbox(case, phase, command, mounts, timeout):
    paused = os.getenv("SLEEPY_HARNESS_PAUSE_FILE")
    if paused and Path(paused).exists():
        raise RuntimeError(f"paused by {paused}")
    log = case / phase
    log.mkdir()
    for name in ("home", "tmp", "project", "cache"):
        (case / name).mkdir(exist_ok=True)
    argv = ["nice", "-n", "10", "bwrap", "--ro-bind", "/", "/", "--tmpfs", str(HOME),
            "--tmpfs", "/tmp", "--tmpfs", "/run", "--remount-ro", "/run", "--tmpfs", "/mnt",
            "--dev", "/dev", "--proc", "/proc", "--unshare-pid", "--unshare-net",
            "--die-with-parent", "--new-session", "--unshare-ipc",
            "--ro-bind", str(HERE), "/mnt/harness",
            "--ro-bind", str(HERE.parent / "fake_server.py"), "/mnt/fake_server.py",
            "--ro-bind", str(case.parent / "bin"), "/mnt/bin", *mounts,
            "--bind", str(case), WORK, "--remount-ro", "/mnt", "--chdir", WORK + "/project"]
    for path in ("/etc/claude-code", "/etc/codex", "/etc/gemini-cli"):
        if Path(path).is_dir():
            argv += ["--tmpfs", path, "--remount-ro", path]
    # A different PID namespace and a different network namespace are mandatory.
    ns = {k: os.stat("/proc/self/ns/" + k).st_ino for k in ("pid", "net")}
    argv += ["/usr/bin/python3", "-IB", "/mnt/harness/inner.py", phase,
             json.dumps(command), json.dumps(ns)]
    start = time.monotonic()
    with (log / "sandbox.log").open("w") as out:
        try:
            proc = subprocess.run(argv, env=ENV, stdin=subprocess.DEVNULL, stdout=out,
                                  stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"error": "sandbox timeout", "elapsed": time.monotonic() - start}
    if proc.returncode or not (log / "status.json").is_file():
        return {"error": "sandbox failed: " + (log / "sandbox.log").read_text()[-500:]}
    return json.loads((log / "status.json").read_text())
