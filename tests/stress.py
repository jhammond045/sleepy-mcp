"""Linux/POSIX stress and process lifetime checks. Only signal PIDs these tests create."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import tempfile
import time

from test_protocol import INIT, LAUNCH, Session, alive, request

rng = random.Random(418)


def gone(pids):
    deadline = time.monotonic() + 4
    while any(alive(i) for i in pids) and time.monotonic() < deadline:
        time.sleep(.05)
    assert not [i for i in pids if alive(i)], pids


def metrics(pid):
    proc = Path("/proc") / str(pid)
    if not proc.exists():
        return None
    status = (proc / "status").read_text().splitlines()
    rss = int(next(line.split()[1] for line in status if line.startswith("VmRSS:")))
    return len(list((proc / "fd").iterdir())), len(list((proc / "task").iterdir())), rss


def settled(pid, cache):
    """Metrics once a cache write in flight is done: its lock and temporary file are open while it
    syncs, which takes longer on some file systems (btrfs) than the requests do."""
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        fd = Path("/proc") / str(pid) / "fd"
        try:
            if not any(os.readlink(f).startswith(str(cache)) for f in fd.iterdir()):
                break
        except OSError:
            break
        time.sleep(.05)
    return metrics(pid)


with tempfile.TemporaryDirectory() as tmp:
    def pids():
        return list(map(int, (Path(tmp) / "pids").read_text().split()))

    with Session(tmp, "slow") as s:
        s.send(request(0, "initialize", INIT))
        for i in range(1, 301):
            s.send(request(i, "echo", {"number": i}))
        assert s.recv()["id"] == 0
        for i in range(1, 301):
            assert s.recv()["result"]["params"]["number"] == i
        assert len(pids()) == 1
        a = settled(s.p.pid, Path(tmp) / "cache")
        for _ in range(30):
            for i in range(100):
                s.send(request(i, "echo"))
            assert {s.recv()["id"] for _ in range(100)} == set(range(100))
        b = settled(s.p.pid, Path(tmp) / "cache")
        if a:
            # Growth is the leak; a drop means the first sample caught a short-lived descriptor.
            assert b[0] <= a[0] and b[1] <= a[1] and b[2] < a[2] + 8192, (a, b)
            print("PASS 300 startup requests, 3000 calls (fds, threads, RSS KiB)", a, b)
        else:
            print("PASS 300 startup requests, 3000 calls")
            print("SKIP fd/thread/RSS drift check: no /proc on this platform")
        value = "a" * (20 * 1024 * 1024)
        s.send(request(900, "echo", {"payload": value}))
        assert s.recv(20)["result"]["params"]["payload"] == value
        print("PASS 20 MiB round trip")
        for _ in range(75):
            buf = bytes(rng.randrange(128, 256) for _ in range(20))
            s.send(buf + b"\n")
            assert s.recv()["error"]["code"] == -32700
        assert s.call("ping")["result"] == {}
        print("PASS malformed byte stream")
    gone(pids())

    def race(i):
        with Session(tmp, opts=["--refresh"] if i % 2 else []) as s:
            s.init()
            assert s.call("tools/list")["result"]["tools"]
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(race, range(18)))
    for path in (Path(tmp) / "cache").glob("*.json"):
        assert json.loads(path.read_bytes())["format"] == 6
    gone(pids())
    print("PASS concurrent cache writers/readers")

    for sig in [signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGKILL] * 2:
        with Session(tmp, "tree", opts=["--no-cache"]) as s:
            s.init()
            time.sleep(rng.random() / 10)
            s.p.send_signal(sig)
            s.p.wait(4)
        gone(pids()[-2:])
    print("PASS TERM/HUP/INT/KILL with grandchildren")

    with Session(tmp, "ok", opts=["--idle-stop", "1"]) as s:
        s.init()
        for _ in range(3):
            s.call("state")
            gone([pids()[-1]])
        for _ in range(5):
            s.call("state")
            s.send(request("crash", "hang"))
            assert "method" in s.recv()
            time.sleep(rng.random() / 20)
            os.kill(pids()[-1], signal.SIGKILL)
            assert s.recv()["id"] == "crash"
    gone(pids())
    print("PASS repeated idle, crash and restart")

    # No stdout reader. Close stdin while a response is stuck in a full pipe.
    log = Path(tmp) / "pids"
    p = subprocess.Popen(LAUNCH + ["--no-cache", "--", sys.executable, str(Path(__file__).with_name("peer.py")), "ok"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         env=dict(os.environ, STARTS=str(log)))
    try:
        for msg in (request(1, "initialize", INIT), request(2, "echo", {"v": "a" * (2*1024*1024)})):
            p.stdin.write(json.dumps(msg).encode() + b"\n")
            p.stdin.flush()
        time.sleep(.4)
        p.stdin.close()
        p.wait(4)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
        p.stdout.close()
    gone(pids())
    with Session(tmp, opts=["--call-timeout", "1"]) as s:
        s.init()
        s.send(request(10, "block"))
        s.send(request(11, "echo", {"x": "a"*500000}))
        assert {s.recv()["id"], s.recv()["id"]} == {10, 11}
    gone(pids())
    print("PASS blocked pipes and deadlines")
