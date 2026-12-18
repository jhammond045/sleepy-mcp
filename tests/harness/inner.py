"""Inside bwrap only. Refuse to import an adapter until isolation is checked."""
import ctypes
import importlib
import json
import os
from pathlib import Path
import pwd
import socket
import subprocess
import sys
import time
from types import SimpleNamespace


def others():
    found = {}
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or int(proc.name) in (1, os.getpid()):
            continue
        try:
            found[proc.name] = (proc / "cmdline").read_bytes().replace(b"\0", b" ").decode(
                errors="replace")[:400]
        except FileNotFoundError:
            pass
    return found


def isolation(namespaces):
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    if (os.getuid() == 0 or any(os.stat("/proc/self/ns/" + k).st_ino == namespaces[k]
                               for k in ("pid", "net"))
            or [i[1] for i in socket.if_nameindex()] != ["lo"]
            or not os.statvfs("/").f_flag & os.ST_RDONLY or others()
            or not os.path.ismount(home) or any(home.iterdir())
            or Path.home() != Path("/mnt/work/home")):
        raise RuntimeError("unsafe sandbox")
    # Catch even a short-lived file created via getpwuid() instead of HOME.
    libc = ctypes.CDLL(None)
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0 or libc.inotify_add_watch(fd, os.fsencode(home), 0x100 | 0x80 | 0x4) < 0:
        raise RuntimeError("cannot watch home canary")

    def clean():
        try:
            os.read(fd, 4096)
            return False
        except BlockingIOError:
            return not any(home.iterdir())

    return clean


def main():
    phase, command, namespaces = sys.argv[1:]
    clean = isolation(json.loads(namespaces))
    sys.path.insert(0, "/mnt/harness")
    from servers import WORK, entry
    from mockmodel import start_mock

    cfg = json.loads((WORK / "case.json").read_text())
    adapter = importlib.import_module("adapters." + cfg["host"]).Adapter()
    log = WORK / phase
    case = SimpleNamespace(home=Path.home(), cmd=json.loads(command), **cfg)
    mock = None
    if phase == "version":
        argv = adapter.version(case)
    else:
        mock = start_mock(log / "mock.jsonl")
        case.url = "http://127.0.0.1:%d" % mock.server_port
        adapter.write_config(case, entry(case.server, phase), case.variant)
        if case.tier == "connect":
            argv = adapter.connect_cmd(case)
        else:
            prompt = "SLEEPY-HARNESS:%s:%s" % (case.id, "call Use the ev echo tool."
                                            if phase == "call" else "text Reply OK.")
            argv = adapter.session_cmd(case, prompt)
    start = time.monotonic()
    with (log / "stdout").open("w") as out, (log / "stderr").open("w") as err:
        proc = subprocess.Popen(argv, env={**os.environ, **adapter.env(case)},
                                start_new_session=True, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=err)
        try:
            code = proc.wait(timeout=case.timeout)
        except subprocess.TimeoutExpired:
            code = None  # exit this namespace, including detached process groups
    deadline = time.monotonic() + (6 if code is not None else 0)
    while (strays := others()) and time.monotonic() < deadline:
        time.sleep(.05)
    if mock:
        mock.shutdown()
        mock.server_close()
    status = dict(host_exit=code, canary_ok=clean(), strays=strays,
                  elapsed=round(time.monotonic() - start, 3))
    (log / "status.json").write_text(json.dumps(status))


if __name__ == "__main__":
    main()
