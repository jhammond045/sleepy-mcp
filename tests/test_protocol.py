"""Shared regression suite, also used by stress.py and differential.py."""
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = Path(__file__).resolve().parent
PY = [sys.executable, "-S", str(HERE.parent / "python/sleepy_mcp.py")]
LAUNCH = [os.environ["SLEEPY_MCP_BIN"]] if os.environ.get("SLEEPY_MCP_BIN") else PY
META = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}
INIT = {"protocolVersion": "2099-01-01", "clientInfo": {"name": "a", "version": "1"}, "capabilities": {}}


def probe_meta(version):
    """The versioned pre-initialize probe that Claude Code 2.1.x and Codex 0.177 really send."""
    return {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                      "io.modelcontextprotocol/clientInfo": {"name": "claude-code", "title": "Claude Code",
                                                             "version": version},
                      "io.modelcontextprotocol/clientCapabilities": {"roots": {"listChanged": True}}}}


SUB_ID = "io.modelcontextprotocol/subscriptionId"
SERVED_TTL = 300000  # the freshness sleepy-mcp gives a host for a listing served while the server is stopped
LISTEN = {"toolsListChanged": True, "promptsListChanged": True, "resourcesListChanged": True}


def cc_meta(version="2.1.348"):
    """Claude Code 2.1.348's per-request metadata, as recorded against server-everything 2.4.1."""
    return {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                      "io.modelcontextprotocol/clientInfo": {
                          "name": "claude-code", "title": "Claude Code", "version": version,
                          "description": "Anthropic's agentic coding tool", "websiteUrl": "https://claude.com/claude-code"},
                      "io.modelcontextprotocol/clientCapabilities": {
                          "roots": {"listChanged": True}, "elicitation": {"form": {}, "url": {}},
                          "extensions": {"io.modelcontextprotocol/tasks": {}}}}}


def codex_meta(version="0.177.4"):
    """Codex 0.177.4's per-request metadata, as recorded against server-everything 2.4.1."""
    return {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                      "io.modelcontextprotocol/clientInfo": {"name": "codex-mcp-client", "title": "Codex",
                                                             "version": version},
                      "io.modelcontextprotocol/clientCapabilities": {
                          "experimental": {"codex/auth-change": {}}, "extensions": {"codex/connection-lease": {}},
                          "elicitation": {"form": {}, "url": {}}}}}


def without_freshness(reply):
    return {k: v for k, v in reply["result"].items() if k != "ttlMs"}


def client_init(version):
    return {"protocolVersion": "2025-11-25", "capabilities": {"roots": {"listChanged": True}},
            "clientInfo": {"name": "claude-code", "title": "Claude Code", "version": version}}


PI_INIT = {"protocolVersion": "2025-11-25", "clientInfo": {"name": "pi", "version": "1.10.0"},
           "capabilities": {"roots": {}}}
PI_META = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                     "io.modelcontextprotocol/clientInfo": PI_INIT["clientInfo"],
                     "io.modelcontextprotocol/clientCapabilities": PI_INIT["capabilities"],
                     "io.modelcontextprotocol/logLevel": "info"}}


def pi_session(s, call=False):
    """Built-in pi 1.10.0 against a modern-only server, including its legacy-first attempt."""
    rejection = s.rpc(request("init", "initialize", PI_INIT))["error"]
    assert rejection["code"] == -32022
    assert "supportedVersions" in s.call("server/discover", PI_META)["result"]
    tools = s.call("tools/list", PI_META)["result"]["tools"]
    s.send(request(4, "subscriptions/listen", dict(PI_META, notifications={"toolsListChanged": True})))
    assert s.until("notifications/subscriptions/acknowledged")["params"]["_meta"][SUB_ID] == 4
    answer = s.rpc(request(5, "tools/call", dict(PI_META, name="echo", arguments={"text": "pi"}))) if call else None
    s.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 4}})
    return rejection, tools, answer


def cc_init(version="2.1.348"):
    """Claude Code drops the tasks extension when falling back to 2025-11-25."""
    meta = cc_meta(version)["_meta"]
    caps = meta["io.modelcontextprotocol/clientCapabilities"]
    del caps["extensions"]
    return dict(client_init(version), clientInfo=meta["io.modelcontextprotocol/clientInfo"], capabilities=caps)


def fallback_session(s, cold=False, version="2.1.348"):
    """Model the timeout by ordering messages, without a clock or a sleep."""
    probe = request("server-discover-probe-1", "server/discover", cc_meta(version))
    if cold:
        s.send(probe)
    else:
        reply = s.rpc(probe)
        if "result" in reply:
            s.send(request("listen:0", "subscriptions/listen", dict(cc_meta(version), notifications=LISTEN)))
            s.until("notifications/subscriptions/acknowledged")
            s.rpc(request(0, "server/discover", cc_meta(version)))
            return reply, s.rpc(request(3, "tools/list", cc_meta(version)))
        assert reply["error"]["code"] == -32601, reply
    init = s.rpc(request(0, "initialize", cc_init(version)))
    s.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    return init, s.rpc(request(1, "tools/list"))


def age_cache(root, seconds):
    for path in (Path(root) / "cache").glob("*.json"):
        record = json.loads(path.read_bytes())
        record["saved"] -= seconds
        for times in ("fetched", "invalid"):
            for k in record.get(times, {}):
                record[times][k] -= seconds * 1000
        path.write_text(json.dumps(record))
        path.chmod(0o600)


def request(i, method, params=None):
    return {"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class Session:
    def __init__(self, root, mode="ok", opts=(), args=(), env=None, launch=None, command=None):
        self.root = Path(root)
        self.log = self.root / "pids"
        self.env = dict(os.environ, SLEEPY_MCP_CACHE=str(self.root / "cache"), STARTS=str(self.log))
        self.env.update(env or {})
        self.args = (launch or LAUNCH) + list(opts) + ["--"] + (
            command or [sys.executable, str(HERE / "peer.py"), mode] + list(args))
        self.p = subprocess.Popen(self.args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=self.env)
        self.q = queue.Queue()
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()
        self.seq = 0
        self.notes = []  # notifications and other messages that arrived before a reply
        self.grace = 3  # seconds the launcher may take to exit once its input is closed

    def rpc(self, msg, timeout=4):
        """Send a request and return its reply. Messages that arrive first are kept in notes."""
        self.send(msg)
        while True:
            m = self.recv(timeout)
            if isinstance(m, dict) and m.get("id") == msg["id"] and "method" not in m:
                return m
            self.notes.append(m)

    def until(self, method, count=1, timeout=4):
        """Wait until `count` messages with this method arrived (all kept in notes); return the last."""
        while len(self.seen(method)) < count:
            self.notes.append(self.recv(timeout))
        return self.seen(method)[count - 1]

    def seen(self, method):
        return [m for m in self.notes if isinstance(m, dict) and m.get("method") == method]

    def read(self):
        for line in self.p.stdout:
            self.q.put(line)
        self.q.put(None)

    def send(self, msg):
        self.p.stdin.write(msg if isinstance(msg, bytes) else json.dumps(msg).encode() + b"\n")
        self.p.stdin.flush()

    def recv(self, timeout=4):
        line = self.q.get(timeout=timeout)
        if line is None:
            raise AssertionError("unexpected EOF")
        return json.loads(line)

    def call(self, method, params=None):
        self.seq += 1
        self.send(request(self.seq, method, params))
        return self.recv()

    def init(self, params=INIT):
        return self.call("initialize", params)["result"]

    def close(self):
        if self.p.stdin and not self.p.stdin.closed:
            try:
                self.p.stdin.close()
            except BrokenPipeError:
                pass
        try:
            self.p.wait(timeout=self.grace)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
            raise AssertionError("launcher stuck during shutdown")
        finally:
            self.reader.join(1)
            self.p.stdout.close()
            self.err = self.p.stderr.read()
            self.p.stderr.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class Cases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def session(self, *a, **kw):
        return Session(self.root, *a, **kw)

    def pids(self):
        log = self.root / "pids"
        return list(map(int, log.read_text().split())) if log.exists() else []

    def prime(self, **kwargs):
        with self.session(**kwargs) as s:
            s.init()
            s.call("tools/list")

    def test_warm_extension_and_cache(self):
        self.prime()
        with self.session() as s:
            self.assertEqual(s.init()["protocolVersion"], "2025-11-25")
            page = s.call("tools/list")["result"]
            self.assertEqual(len(self.pids()), 1)
            for method in ["tasks/get", "tasks/list", "tasks/result", "tasks/cancel", "vendor/custom",
                           "elicitation/create", "completion/complete", "server/discover"]:
                self.assertEqual(s.call(method, META)["result"]["echo"] if method != "server/discover"
                                 else s.call(method)["result"]["resultType"], method if method != "server/discover" else "complete")
            self.assertEqual(page["_meta"]["page"], 2)

    def test_modern(self):
        modern_only = {"PEER_MODERN_ONLY": "1"}
        for i in range(2):
            with self.session(env=modern_only) as s:
                self.assertEqual(s.call("server/discover")["error"]["code"], -32601)
                self.assertEqual(s.call("server/discover", META)["result"]["resultType"], "complete")
                self.assertEqual(len(self.pids()), 1)
        with self.session(env=modern_only) as s:
            self.assertEqual(s.call("custom", META)["result"]["params"], META)
            self.assertNotIn("notifications/initialized", s.call("state", META)["result"])

    def test_early_reverse(self):
        with self.session("ask", ["--start-timeout", "1"]) as s:
            s.send(request(1, "initialize", INIT))
            m = s.recv()
            s.send({"jsonrpc": "2.0", "id": m["id"], "result": {"roots": []}})
            self.assertIn("result", s.recv())

    def test_handshake_error(self):
        with self.session("reject") as s:
            self.assertEqual(s.call("initialize", INIT)["error"], {"code": -32042, "message": "unsupported", "data": [1, 2]})

    def test_client_and_environment(self):
        opts = ["--cache-key-env", "PROFILE"]
        for count, (name, cap, val) in enumerate([("a", {}, ""), ("b", {}, ""), ("b", {"roots": {}}, ""),
                                                   ("b", {"roots": {}}, "sensitive")], 1):
            with self.session(opts=opts, env={"PROFILE": val}) as s:
                p = dict(INIT, capabilities=cap, clientInfo=dict(INIT["clientInfo"], name=name))
                self.assertEqual(s.init(p)["instructions"], name + ":" + val)
                self.assertEqual(len(self.pids()), count)
        with self.session(opts=opts, env={"PROFILE": ""}) as s:
            s.init()
            self.assertEqual(len(self.pids()), 4)

    def test_no_cache_refresh_ttl(self):
        self.prime()
        for n, args in [(1, []), (2, ["--refresh"]), (3, ["--no-cache"]), (4, ["--cache-ttl", "0"])]:
            with self.session(opts=args) as s:
                s.init()
                self.assertEqual(len(self.pids()), n)

    def test_invalid_cache(self):
        self.prime()
        for f in (self.root / "cache").glob("*.json"):
            f.write_text("[]")
        self.prime()
        with self.session(env={"SLEEPY_MCP_CACHE": str(self.root / "pids")}) as s:
            s.init()
        self.assertEqual(len(self.pids()), 3)

    def test_live_invalidation_pagination(self):
        with self.session("pages") as s:
            s.init()
            self.assertEqual(s.call("tools/list")["result"]["nextCursor"], "next")
            self.assertEqual(s.call("tools/list", {"cursor": "next"})["result"]["_meta"]["page"], 2)
        with self.session() as s:
            s.init()
            s.call("tools/list")
            self.assertEqual(s.call("change")["method"], "notifications/tools/list_changed")
            s.recv()
            self.assertEqual(s.call("tools/list")["result"]["tools"][0]["name"], "new")

    def test_notification_and_replay(self):
        self.prime()
        with self.session() as s:
            s.init()
            s.call("state")  # start it: a stopped server needs no roots change (it asks fresh)
            s.send({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"})
            self.assertIn("notifications/roots/list_changed", s.call("state")["result"])
            for method in ("logging/setLevel", "resources/subscribe"):
                s.call(method, {"level": "info"} if "logging" in method else {"uri": "a"})
            self.assertIn("error", s.call("die"))
            state = s.call("state")["result"]
            self.assertEqual(state["logging/setLevel"]["level"], "info")
            self.assertEqual(state["resources/subscribe"]["uri"], "a")

    def test_cancel_and_duplicate(self):
        with self.session() as s:
            s.init()
            s.send(request("a", "hang"))
            self.assertEqual(s.recv()["params"]["progressToken"], "p")
            s.send(request("a", "ping"))
            self.assertEqual(s.recv()["error"]["code"], -32600)
            s.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "a"}})
            self.assertTrue(s.call("state")["result"]["cancelled"])
            reverse = s.call("ask")
            self.assertEqual(s.recv()["params"]["requestId"], reverse["id"])
            self.assertIn("result", s.recv())

    def test_batch_and_ids(self):
        with self.session() as s:
            s.init()
            s.send([request(0, "ping"), request(10**80, "ext"), request(.25, "ext"),
                    {"jsonrpc": "2.0", "method": "notice"}])
            self.assertEqual({v["id"] for v in s.recv()}, {0, 10**80, .25})

    def test_malformed_input(self):
        with self.session() as s:
            for v in [None, 3, [], {"method": 1}, request([], "bad"), b"\xff\n", b"["*500+b"]"*500+b"\n"]:
                s.send(v)
                s.send(request(0, "ping"))
                self.assertIn(s.recv()["error"]["code"], [-32600, -32700])
                self.assertEqual(s.recv()["id"], 0)

    def test_framing_and_secrets(self):
        with self.session("noise", ["--start-timeout", "5"], ["--token", "super-secret"]) as s:
            s.send(b"\r\n\xef\xbb\xbf" + json.dumps(request(0, "initialize", INIT)).encode() + b"\r\n")
            self.assertIn("result", s.recv(7))
        self.assertNotIn(b"super-secret", s.err)
        # The server's own stderr is relayed as-is (as if the client ran it directly); this
        # client never reads stderr until exit, which must not stall the session. sleepy-mcp's
        # own lines never echo argv or server stderr unless --stderr-tail is given.
        own = [line for line in s.err.splitlines() if line.startswith(b"sleepy-mcp")]
        self.assertFalse([line for line in own if b"hidden" in line or b"super-secret" in line])
        self.assertEqual((self.root / "cache").stat().st_mode & 0o777, 0o700)
        for path in (self.root / "cache").glob("*.json"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(b"super-secret", path.read_bytes())

    def test_deadlines(self):
        for mode in ("close", "stall"):
            with self.session(mode, ["--start-timeout", "1"]) as s:
                self.assertIn("error", s.call("initialize", INIT))
        with self.session(opts=["--call-timeout", "1"]) as s:
            s.init()
            s.call("hang")
            self.assertIn("error", s.recv(3))
            self.assertTrue(s.call("state")["result"]["cancelled"])

    def test_cwd_and_env(self):
        with self.session(opts=["--cwd", str(self.root), "--env", "X=☃", "--env", "EMPTY="], args=["a b", "☃"]) as s:
            s.init()
            self.assertEqual(s.call("env")["result"], {"cwd": str(self.root.resolve()), "v": "☃",
                                                    "empty": "", "args": ["a b", "☃"]})

    def test_config(self):
        path = self.root / "client.json"
        entry = {"command": "a", "env": {"K": "v"}, "disabled": True}
        data = {"projects": {"p": {"mcpServers": {"a": entry}}}, "context_servers": {"z": {
                "command": {"path": "node", "args": ["a"]}}}, "servers": {"http": {"command": "a", "type": "sse"}}}
        path.write_text(json.dumps(data))
        path.chmod(0o640)
        link = self.root / "link.json"
        link.symlink_to(path)
        def run(cmd):
            return subprocess.run(LAUNCH + [cmd, str(link), "--in-place", "--launcher", "/x/custom"],
                                  capture_output=True, timeout=4)
        self.assertEqual(run("wrap").returncode, 0)
        self.assertTrue(link.is_symlink())
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        out = json.loads(path.read_text())
        self.assertEqual(out["servers"], data["servers"])
        self.assertEqual(out["projects"]["p"]["mcpServers"]["a"]["command"], "/x/custom")
        self.assertEqual(out["context_servers"]["z"]["command"]["path"], "/x/custom")
        run("wrap")
        self.assertEqual(out, json.loads(path.read_text()))
        run("unwrap")
        self.assertEqual(data, json.loads(path.read_text()))
        for raw in ['{"command":"a",}', '{"command":"a","command":"b"}', '{/*keep*/"command":"a"}']:
            path.write_text(raw)
            self.assertNotEqual(run("wrap").returncode, 0)
            self.assertEqual(path.read_text(), raw)


    def test_host_config_round_trips(self):
        # Synthetic, comment-free configs only. These checks never launch a desktop app.
        entry = {"command": "node", "args": ["echo.js"], "env": {"REGION": "test"}}
        for label, key, server in [
                ("Claude Desktop", "mcpServers", entry),
                ("Windsurf", "mcpServers", dict(entry, disabledTools=["write"])),
                ("Roo", "mcpServers", dict(entry, disabled=False, alwaysAllow=["echo"])),
                ("Kilo", "mcpServers", dict(entry, type="stdio", timeout=20)),
                ("Zed", "context_servers", dict(entry, enabled=True)),
                ("pi", "mcpServers", dict(entry, exposure="direct", protocol="2026-07-28"))]:
            with self.subTest(host=label):
                data = {key: {"ev": server}}
                def edit(action, obj):
                    return json.loads(subprocess.run(
                        LAUNCH + [action, "-", "--launcher", "/x/custom"], input=json.dumps(obj),
                        text=True, capture_output=True, check=True, timeout=5).stdout)
                wrapped = edit("wrap", data)
                self.assertEqual(wrapped[key]["ev"]["command"], "/x/custom")
                self.assertEqual(edit("unwrap", wrapped), data)

    def test_modern_policy(self):
        # A zero TTL or a private scope does not defeat the per-user cache. The host gets sleepy-mcp's
        # own freshness and the server's scope: private stays private, so a host that shares its
        # cache never shares this one.
        for mode, scope in (("private", "private"), ("zero", "public")):
            n = len(self.pids())
            replies = []
            for _ in range(2):
                with self.session(mode, env={"PEER_MODERN_ONLY": "1"}) as s:
                    replies.append(s.call("server/discover", META))
            self.assertEqual(len(self.pids()), n + 1, mode)
            live, served = replies
            self.assertEqual(without_freshness(live), without_freshness(served))
            self.assertEqual((served["result"]["ttlMs"], served["result"]["cacheScope"]), (SERVED_TTL, scope))

    def test_toml(self):
        path = self.root / "config.toml"
        config = ('# header\n[other]\ncommand = "do not touch"\n[mcp_servers.a]\ncommand = "npx" # keep\n'
                  'args = ["-y", "example"]\nstartup_timeout_sec = 20\n[mcp_servers.a.env]\n'
                  'TOKEN = "abc"\n[mcp_servers.b]\nurl = "https://example.org"\n[mcp_servers.c]\ncommand = "foo"\n'
                  '[mcp_servers."d.e"]\ncommand = "uvx"\nenv = { TZ = "UTC", "X" = \'a,b\' }\n')
        path.write_text(config)
        def run(cmd):
            return subprocess.run(LAUNCH + [cmd, str(path), "--in-place", "--launcher", "/x/custom"],
                                  capture_output=True, timeout=4)
        self.assertEqual(run("wrap").returncode, 0)
        wrapped = path.read_text()
        self.assertEqual(wrapped.count('command = "/x/custom"'), 3)
        # env keys join the cache key: editing a value there must not serve a stale listing
        self.assertIn('"--name", "a", "--cache-key-env", "TOKEN", "--", "npx", "-y", "example"', wrapped)
        self.assertIn('"--cache-key-env", "TZ", "--cache-key-env", "X", "--", "uvx"', wrapped)
        self.assertIn('# keep', wrapped)
        self.assertIn('TOKEN = "abc"', wrapped)
        self.assertEqual(run("wrap").returncode, 0)
        self.assertEqual(path.read_text(), wrapped)
        self.assertEqual(run("unwrap").returncode, 0)
        self.assertEqual(path.read_text(), config)

    def test_warm_doctor_list_forget(self):
        cfg, profile = self.root / "config.json", self.root / "init.json"
        profile.write_text(json.dumps(INIT))
        cfg.write_text(json.dumps({"servers": {"peer": {"run": [sys.executable, str(HERE / "peer.py"), "ok"]}}}))
        env = dict(os.environ, STARTS=str(self.root / "pids"), SLEEPY_MCP_CACHE=str(self.root / "cache"))
        def command(*args):
            return subprocess.run(LAUNCH + ["--client-init", str(profile), "--config", str(cfg), *args],
                                  check=True, capture_output=True, env=env, timeout=4).stdout
        self.assertIn(b"0.3.0", command("--version"))
        for sub in ("warm", "doctor"):
            self.assertIn(b"cache=saved", command(sub))
        self.assertTrue(json.loads(command("list", "--json"))[0]["cached"])
        with self.session(opts=["--name", "peer"]) as s:
            s.init()
            self.assertEqual(len(self.pids()), 2)
        keep = self.root / "cache" / "unrelated.json"
        keep.write_text("{}")
        command("forget")
        self.assertTrue(keep.exists())
        self.assertFalse(json.loads(command("list", "--json"))[0]["cached"])

    def test_abort_backup_and_unsupported(self):
        file = self.root / "test.json"
        raw = '{"command":"foo", "args":[]}'
        file.write_text(raw)
        (self.root / "test.json.bak").mkdir()
        # A taken backup name is never replaced: the next free version is used.
        r = subprocess.run(LAUNCH + ["wrap", str(file), "--in-place"], capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.root / "test.json.bak").is_dir())
        self.assertEqual((self.root / "test.json.bak.1").read_text(), raw)
        if os.name == "posix":
            self.assertEqual((self.root / "test.json.bak.1").stat().st_mode & 0o777, 0o600)
        # Unsupported input aborts with the file unchanged.
        file.write_text('"not a config"')
        r = subprocess.run(LAUNCH + ["wrap", str(file), "--in-place"], capture_output=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(file.read_text(), '"not a config"')

    def test_cancel_startup(self):
        self.prime(mode="slow")
        with self.session("slow") as s:
            s.init()
            s.send(request(10, "hang"))
            s.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 10}})
            self.assertIn("result", s.call("state"))

    def test_timeouts_and_paths(self):
        for arg in ("-1", "1.2", "9223372036854775808"):
            self.assertEqual(subprocess.run(LAUNCH + ["--idle-stop", arg, "--", "a"], capture_output=True).returncode, 2)
        (self.root / "peer").symlink_to(sys.executable)
        with self.session(opts=["--env", "PATH=" + str(self.root)], command=["peer", str(HERE / "peer.py"), "ok"]) as s:
            s.init()

    def test_precision(self):
        with self.session() as s:
            value = b"0.12345678912345678912345678"
            s.send(b'{"jsonrpc":"2.0","id":' + value + b',"method":"ping"}\n')
            self.assertIn(value, s.q.get(timeout=2))

    @unittest.skipUnless(os.name == "posix", "uses flock")
    def test_cold_race(self):
        from concurrent.futures import ThreadPoolExecutor
        def start(_):
            with self.session("slow") as s:
                s.init()
                s.call("tools/list")
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(start, range(4)))
        self.assertEqual(len(self.pids()), 1)

    def test_discover_fallback(self):
        with self.session("ignore_discover") as s:
            s.send(request("probe", "server/discover", META))
            s.send(request("init", "initialize", INIT))
            for _ in range(2):
                msg = s.recv()
                if msg["id"] == "init":
                    self.assertIn("result", msg)
                    break
            else:
                self.fail("missing handshake")

    def test_stderr_opt_in(self):
        with self.session("stderr", ["--stderr-tail"]) as s:
            error = s.call("initialize", INIT)["error"]
            self.assertIn("check your setup", error["message"])

    def test_multiline_toml_refused(self):
        path = self.root / "config.toml"
        raw = '[mcp_servers.example]\ncommand = "node"\nargs = [\n "example.js",\n]\n'
        path.write_text(raw)
        result = subprocess.run(LAUNCH + ["wrap", str(path), "--in-place"], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_text(), raw)

    def test_modern_subscriptions(self):
        with self.session() as s:  # nothing cached: the listen needs the server
            s.send(request("sub", "subscriptions/listen", dict(META, finish=True, notifications={"toolsListChanged": True})))
            for key in ("params", "params", "result"):
                self.assertEqual(s.recv()[key]["_meta"]["io.modelcontextprotocol/subscriptionId"], "sub")

    def test_server_ends_subscription(self):
        with self.session(opts=["--idle-stop", "1"]) as s:
            s.send(request("sub", "subscriptions/listen", dict(META, end=True, notifications={"toolsListChanged": True})))
            self.assertEqual(s.recv()["params"]["_meta"]["io.modelcontextprotocol/subscriptionId"], "sub")
            ended = s.recv()
            self.assertEqual((ended["method"], ended["params"]["requestId"]), ("notifications/cancelled", "sub"))
            time.sleep(1.5)  # the ended stream no longer holds the server up
            self.assertFalse(alive(self.pids()[-1]))
        with self.session() as s:  # a stream never completes, so it cannot hold up a batch
            s.send([request("sub", "subscriptions/listen", dict(META, end=True)), request("e", "ext", META)])
            batch = s.recv()
            self.assertEqual({(v["id"], "error" in v) for v in batch}, {("sub", True), ("e", False)})

    def test_dual_client_legacy_server(self):
        for _ in range(2):
            with self.session("legacy") as s:
                self.assertEqual(s.call("server/discover", META)["error"]["code"], -32601)
                s.init()
                self.assertIn("tools", s.call("tools/list")["result"])
        self.assertEqual(len(self.pids()), 1)

    def test_modern_list_ignores_server_ttl(self):
        for _ in range(2):
            with self.session() as s:
                self.assertEqual(s.call("tools/list", META)["result"]["tools"][0]["name"], "old")
        self.assertEqual(len(self.pids()), 1)
        age_cache(self.root, 120)  # far past the server's 60 s: sleepy-mcp's own --cache-ttl governs
        with self.session() as s:
            self.assertEqual(s.call("tools/list", META)["result"]["ttlMs"], SERVED_TTL)
        self.assertEqual(len(self.pids()), 1)
        age_cache(self.root, 604800)
        with self.session() as s:
            self.assertEqual(s.call("tools/list", META)["result"]["ttlMs"], 60000)  # live again
        self.assertEqual(len(self.pids()), 2)

    def test_reverse_batch(self):
        with self.session("reverse_batch") as s:
            s.init()
            s.send(request(4, "ask_batch"))
            ids = [s.recv()["id"], s.recv()["id"]]
            for i in reversed(ids):
                s.send({"jsonrpc": "2.0", "id": i, "result": {"roots": []}})
            self.assertEqual(s.recv()["result"], {"ids": [7, 8]})

    def test_profiles_and_future_clock(self):
        for version in ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"]:
            with self.session() as s:
                p = dict(INIT, protocolVersion=version)
                self.assertEqual(s.init(p)["protocolVersion"], "2025-11-25")
                s.call("tools/list")
        with self.session() as s:
            s.init(dict(INIT, protocolVersion="2025-03-26"))
            s.call("tools/list", {"_meta": {}})
        self.assertEqual(len(self.pids()), 4)
        for path in (self.root / "cache").glob("*.json"):
            record = json.loads(path.read_bytes())
            record["saved"] += 90000
            path.write_text(json.dumps(record))
        with self.session() as s:
            s.init(p)
        self.assertEqual(len(self.pids()), 5)

    def test_no_home_env_and_path_stamp(self):
        command = self.root / "peer"
        command.write_text("#!" + sys.executable + "\n" + (HERE / "peer.py").read_text())
        command.chmod(0o700)
        def start():
            with self.session(command=["peer", "ok"], env={"HOME": "", "PATH": str(self.root) + os.pathsep + os.environ["PATH"]}) as s:
                return s.init()
        self.assertEqual(start(), start())
        self.assertEqual(len(self.pids()), 1)
        with command.open("a") as f:
            f.write("\n# upgraded\n")
        start()
        self.assertEqual(len(self.pids()), 2)

    def test_failed_subscribe_and_unsubscribe(self):
        with self.session(opts=["--idle-stop", "1"]) as s:
            s.init()
            self.assertIn("error", s.call("resources/subscribe", {"uri": "bad"}))
            time.sleep(1.5)
            self.assertFalse(alive(self.pids()[-1]))
            s.call("resources/subscribe", {"uri": "x"})
            s.call("resources/unsubscribe", {"uri": "x"})
            time.sleep(1.5)
            self.assertFalse(alive(self.pids()[-1]))

    # ---- second review (opus-5-5): regressions found by driving real harnesses ----

    def harness_session(self, mode, version, lists=("tools/list",)):
        """Claude Code / Codex order: versioned probe, wait, initialize, initialized, lists."""
        with self.session(mode) as s:
            err = s.call("server/discover", probe_meta(version))["error"]
            s.init(client_init(version))
            s.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            listed = [s.call(m)["result"] for m in lists]
            return err, listed

    def test_probe_legacy_marker_is_durable(self):
        for mode in ("legacy", "legacy32602"):
            with self.subTest(mode=mode):
                cache = self.root / "cache"
                shutil.rmtree(cache, ignore_errors=True)
                before = len(self.pids())
                first = self.harness_session(mode, "2.1.1")
                self.assertEqual(len(self.pids()), before + 1)
                age_cache(self.root, 3600)  # an hour later, with an auto-updated client
                second = self.harness_session(mode, "2.1.2")
                # Answered locally as a legacy server would, without the server's own error text.
                self.assertEqual(second, ({"code": -32601, "message": "Method not found"},) + first[1:])
                self.assertEqual(len(self.pids()), before + 1, "probe or new client version started the server")

    def test_codex_list_with_progress_token(self):
        self.prime()
        with self.session() as s:
            s.init()
            tools = s.call("tools/list", {"_meta": {"progressToken": 0}})["result"]["tools"]
            self.assertEqual(tools[0]["name"], "old")
            self.assertEqual(len(self.pids()), 1, "a progressToken in _meta defeated the cache")

    def test_wire_fidelity(self):
        with self.session() as s:
            s.init()
            self.assertEqual(len(s.call("commas")["result"]["content"][0]["text"]), 2999999)
            self.assertEqual(s.call("dupkey")["result"], {"k": 2})
            self.assertEqual(s.call("floatid")["result"], {"float": True})
            s.send(b'{"jsonrpc":"2.0","id":9,"method":"x","params":{"a":"' + b"," * 1100000 + b'","a":"y"}}\n')
            self.assertEqual(s.recv(10)["result"]["params"], {"a": "y"})

    def test_launcher_replaced_mid_session(self):
        launch = list(LAUNCH)
        copy = self.root / ("launcher.py" if len(launch) > 1 else "launcher")
        shutil.copy2(launch[-1], copy)
        launch[-1] = str(copy)
        self.prime(launch=launch)
        with self.session(launch=launch) as s:
            s.init()
            if len(launch) > 1:
                copy.unlink()  # e.g. a git pull or reinstall removed the script
            else:
                shutil.copy2(LAUNCH[-1], str(copy) + ".new")
                os.replace(str(copy) + ".new", copy)  # e.g. cargo install / package upgrade
            reply = s.call("state")
            self.assertIn("result", reply, reply)
            self.assertEqual(len(self.pids()), 2)

    def test_graceful_stop_lets_server_flush(self):
        with self.session("slowexit") as s:
            s.init()
        deadline = time.monotonic() + 4
        flushed = Path(str(self.root / "pids") + ".flushed")
        while not flushed.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue(flushed.exists(), "server was killed before it could finish its shutdown")

    def test_backpressure_slow_client(self):
        env = dict(os.environ, SLEEPY_MCP_CACHE=str(self.root / "cache"), STARTS=str(self.root / "pids"))
        p = subprocess.Popen(LAUNCH + ["--no-cache", "--", sys.executable, str(HERE / "peer.py"), "ok"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
        try:
            for msg in (request(1, "initialize", INIT), request(2, "flood", {"n": 20000})):
                p.stdin.write(json.dumps(msg).encode() + b"\n")
            p.stdin.flush()
            time.sleep(2.5)  # a busy client that is not reading
            seen, reply = 0, None
            for line in p.stdout:
                m = json.loads(line)
                if m.get("method") == "notifications/message":
                    seen += 1
                elif m.get("id") == 2:
                    reply = m
                    break
            self.assertEqual((seen, reply and reply["result"]), (20000, {"flooded": 20000}))
        finally:
            p.stdin.close()
            p.wait(5)
            p.stdout.close()

    def test_client_notifications_do_not_start(self):
        self.prime()
        with self.session() as s:
            s.init()
            s.send({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"})
            s.send({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progressToken": 1, "progress": 1}})
            s.call("ping")
            time.sleep(1)  # a wrongly started peer needs time to record its PID
            self.assertEqual(len(self.pids()), 1)

    def test_stderr_reaches_client_log(self):
        with self.session("hello", opts=["--no-cache"]) as s:
            s.init()
        self.assertIn(b"hello-from-server-stderr", s.err)

    def test_warm_does_not_answer_host_probes(self):
        """Negotiation outcomes belong to one client profile: warm's own run decides nothing for a
        host. The host's first probe asks the server; once its legacy handshake works, later probes
        from that host are answered locally."""
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps({"servers": {"peer": {"run": [sys.executable, str(HERE / "peer.py"), "legacy"]}}}))
        env = dict(os.environ, STARTS=str(self.root / "pids"), SLEEPY_MCP_CACHE=str(self.root / "cache"))
        out = subprocess.run(LAUNCH + ["--config", str(cfg), "warm"], capture_output=True, env=env, timeout=10)
        self.assertEqual(out.returncode, 0, out)
        n = len(self.pids())
        with self.session("legacy", opts=["--name", "peer"]) as s:
            self.assertEqual(s.call("server/discover", probe_meta("9"))["error"]["message"], "no discover")
            self.assertEqual(len(self.pids()), n + 1)
            s.init(client_init("9"))
        with self.session("legacy", opts=["--name", "peer"]) as s:
            self.assertEqual(s.call("server/discover", probe_meta("9"))["error"]["message"], "Method not found")
        self.assertEqual(len(self.pids()), n + 1)

    def modern_session(self, mode="ok", env=None):
        """A dual-era host whose probe was answered: it stays in the 2026 era, no initialize."""
        with self.session(mode, env=env) as s:
            reply = s.call("server/discover", probe_meta("1"))
            if "result" in reply:
                self.assertIn("tools", s.call("tools/list", probe_meta("1"))["result"])
            return reply

    def test_codex_legacy_server(self):
        # Codex 0.177.4 probes, gets the legacy server's error, then initializes with 2025-06-18.
        def codex():
            with self.session("legacy") as s:
                self.assertEqual(s.call("server/discover", codex_meta())["error"]["code"], -32601)
                s.init(dict(client_init("1"), protocolVersion="2025-06-18"))
                self.assertEqual(s.call("tools/list", {"_meta": {"progressToken": 0}})["result"]["tools"][0]["name"], "old")
        codex()
        self.assertEqual(len(self.pids()), 1)
        codex()
        self.assertEqual(len(self.pids()), 1)

    def test_refresh_after_startup_list_changed(self):
        # server-everything 2.4.1 sends four tools/list_changed right after initialize, so every
        # listing in flight is stale. Re-list once that settles, or Codex (which lists at once and
        # never again) starts the server in every session.
        for _ in range(2):
            with self.session("burst") as s:
                s.init()
                s.send(request("codex", "tools/list", {"_meta": {"progressToken": 0}}))
                while "id" not in s.recv():  # skip the relayed notifications
                    pass
                time.sleep(.8)
        self.assertEqual(len(self.pids()), 1)
        with self.session("burst") as s:
            s.init()
            self.assertEqual(s.call("tools/list")["result"]["tools"][0]["name"], "new")

    def test_tool_change_does_not_discard_inflight_prompts(self):
        for meta in (None, cc_meta()):
            with self.subTest(modern=bool(meta)):
                before = len(self.pids())
                for _ in range(2):
                    with self.session("unrelated_change") as s:
                        if not meta:
                            s.init()
                        reply = s.rpc(request(7, "prompts/list", meta))
                        self.assertEqual(reply["result"]["prompts"][0]["name"], "still-valid")
                self.assertEqual(len(self.pids()), before + 1)

    def test_no_speculation_mid_session(self):
        # Only a probe that opens the process may be turned into a legacy handshake: a host already
        # in the 2026 era must never be told -32601 halfway through and lose the server's state.
        with self.session() as s:
            self.assertIn("tools", s.call("tools/list", probe_meta("1"))["result"])
            self.assertIn("result", s.call("server/discover", probe_meta("1")))
            self.assertIn("tools", s.call("tools/list", probe_meta("1"))["result"])
        self.assertEqual(len(self.pids()), 1)

    def test_pipelined_probe_and_initialize(self):
        with self.session() as s:
            s.send(request("probe", "server/discover", probe_meta("1")))
            s.send(request("init", "initialize", client_init("1")))
            replies = {m["id"]: m for m in (s.recv(), s.recv())}
            self.assertIn("result", replies["init"])
            self.assertIn("probe", replies)
        self.assertEqual(len(self.pids()), 1)

    def test_modern_only_server_stays_transparent(self):
        for _ in range(2):  # "reject" answers the probe but refuses initialize
            self.assertIn("result", self.modern_session("reject"))
        self.assertEqual(len(self.pids()), 1)

    def test_pi_modern_only_replay(self):
        env = {"PEER_MODERN_ONLY": "1"}
        with self.session(env=env) as s:
            live = pi_session(s)
        count = len(self.pids())
        replayed = {"code": -32022, "message": "Unsupported protocol version",
                    "data": {"supported": ["2026-07-28"], "requested": PI_INIT["protocolVersion"]}}
        with self.session(env=env) as s:
            self.assertEqual(pi_session(s), (replayed,) + live[1:])
            self.assertEqual(len(self.pids()), count, "warm initialize started a modern-only server")
        with self.session(env=env) as s:
            rejection, tools, call = pi_session(s, call=True)
            self.assertEqual((rejection, tools), (replayed, live[1]))
            self.assertEqual(call["result"]["streams"], 1)
            self.assertEqual(len(self.pids()), count + 1)

    def test_pi_rejection_scope_and_clear(self):
        with self.session(env={"PEER_MODERN_ONLY": "1"}) as s:
            live = s.call("initialize", PI_INIT)["error"]
        self.assertEqual(live["code"], -32022)
        other = dict(PI_INIT, clientInfo={"name": "another", "version": "2"})
        with self.session() as s:  # the marker belongs to pi's profile: another client asks the server
            self.assertIn("result", s.rpc(request("new-id", "initialize", other)))
        self.assertEqual(len(self.pids()), 2)
        with self.session() as s:  # pi itself is answered locally, without the server's text
            self.assertEqual(s.call("initialize", PI_INIT)["error"]["data"],
                             {"supported": ["2026-07-28"], "requested": PI_INIT["protocolVersion"]})
        self.assertEqual(len(self.pids()), 2)
        with self.session(opts=["--refresh"]) as s:
            s.init(PI_INIT)  # a successful live handshake clears the marker
        with self.session() as s:
            s.init(PI_INIT)
        self.assertEqual(len(self.pids()), 3)

    def test_pi_rejection_bypass_and_expiry(self):
        env = {"PEER_MODERN_ONLY": "1"}
        with self.session(env=env) as s:
            s.call("initialize", PI_INIT)
        with self.session(opts=["--no-cache"]) as s:
            s.init(PI_INIT)
        with self.session(env=env) as s:
            self.assertIn("error", s.call("initialize", PI_INIT))
        self.assertEqual(len(self.pids()), 2)
        age_cache(self.root, 60)
        with self.session(opts=["--cache-ttl", "30"], env=env) as s:
            s.call("initialize", PI_INIT)
        self.assertEqual(len(self.pids()), 3)
        with self.session(opts=["--refresh"]) as s:
            s.init(PI_INIT)
        with self.session() as s:
            s.init(dict(PI_INIT, capabilities={}))
        self.assertEqual(len(self.pids()), 5)

    def test_pi_ambiguous_rejection_is_live(self):
        for supported in ([], ["2026-07-28", "2025-06-18"], "2026-07-28", None):
            env = {"PEER_MODERN_ONLY": "1", "PEER_SUPPORTED": json.dumps(supported)}
            with self.session(env=env) as s:
                self.assertEqual(s.call("initialize", PI_INIT)["error"]["data"]["supported"], supported)
        self.assertEqual(len(self.pids()), 4)

    def test_pi_success_with_short_ttl_clears_rejection(self):
        with self.session(env={"PEER_MODERN_ONLY": "1"}) as s:
            self.assertIn("error", s.call("initialize", PI_INIT))
        age_cache(self.root, 60)
        with self.session(opts=["--cache-ttl", "30"]) as s:
            s.init(PI_INIT)
        # A later session with the default TTL must not resurrect that rejection.
        with self.session() as s:
            self.assertIn("result", s.call("initialize", PI_INIT))
        self.assertEqual(len(self.pids()), 2)

    def test_pi_dual_rejection_after_modern_use(self):
        # A dual-era server may close legacy negotiation for this process only.
        with self.session(env={"PEER_MODERN_ONLY": "1"}) as s:
            s.call("tools/list", PI_META)
            self.assertIn("error", s.call("initialize", PI_INIT))
        with self.session() as s:
            s.init(PI_INIT)
        self.assertEqual(len(self.pids()), 2)

    def test_warm_keeps_dual_era_modern(self):
        # warm's legacy handshake proves nothing about the 2026 era: a later probe still reaches
        # the dual-era server, and the host keeps the era it chooses.
        init = self.root / "init.json"
        init.write_text(json.dumps(client_init("1")))
        env = dict(os.environ, STARTS=str(self.root / "pids"), SLEEPY_MCP_CACHE=str(self.root / "cache"))
        out = subprocess.run(LAUNCH + ["--client-init", str(init), "warm", "--", sys.executable,
                                       str(HERE / "peer.py"), "ok"], capture_output=True, env=env, timeout=10)
        self.assertEqual(out.returncode, 0, out)
        self.assertIn("supportedVersions", self.modern_session()["result"])

    def test_failed_initialize_forgets_era(self):
        with self.session(env={"PEER_MODE": "legacy"}) as s:  # a legacy-only server: probes now get its error
            self.assertEqual(s.call("server/discover", probe_meta("1"))["error"]["code"], -32601)
            s.init()
        upgraded = {"PEER_MODE": "reject"}  # same identity, now modern-only
        with self.session(env=upgraded) as s:
            self.assertEqual(s.call("server/discover", probe_meta("1"))["error"]["code"], -32601)
            self.assertIn("error", s.call("initialize", client_init("1")))
        self.assertIn("result", self.modern_session(env=upgraded))

    def test_failed_start_steers_opening_probe(self):
        """A server that exits before answering (an expired login, say) on a cold cache. The host's
        opening probe gets the legacy code, so Codex, Claude Code and agy send initialize and report
        its failure with the message. Codex reports only "discover and legacy initialize both failed"
        when both fail otherwise. Nothing about the era is remembered."""
        failing = {"PEER_MODE": "stderr"}  # the same identity as the working server below
        for probe in (codex_meta(), cc_meta(), probe_meta("1")):
            with self.session(env=failing, opts=["--stderr-tail"]) as s:
                err = s.call("server/discover", probe)["error"]
                self.assertEqual(err, {"code": -32601, "message": "MCP server did not start (initialize reports why)"})
                err = s.call("initialize", client_init("1"))["error"]
                self.assertEqual(err["code"], -32000)
                self.assertIn("check your setup", err["message"])
        self.assertEqual(len(self.pids()), 6)  # each session tried to start it twice
        with self.session(env=failing) as s:  # without --stderr-tail: fixed text
            self.assertEqual(s.call("server/discover", codex_meta())["error"]["code"], -32601)
            err = s.call("initialize", client_init("1"))["error"]
            self.assertTrue(err["message"].startswith("MCP server exited before answering ("), err)
        self.assertEqual(list((self.root / "cache").glob("*.json")), [])
        # No legacy marker was left: once the server works, the probe reaches it and it answers.
        self.assertIn("supportedVersions", self.modern_session()["result"])

    def test_failed_start_without_command_steers_opening_probe(self):
        missing = [str(self.root / "no-such-server")]
        with self.session(command=missing) as s:
            self.assertEqual(s.call("server/discover", codex_meta())["error"]["code"], -32601)
            err = s.call("initialize", client_init("1"))["error"]
            self.assertEqual(err["code"], -32000)
            self.assertIn("MCP server ", err["message"])

    def test_failed_start_after_modern_traffic_keeps_error(self):
        """Once the host is in the 2026 era (here from a warm cache), a probe the failed start leaves
        unanswered gets the failure itself, never the legacy code."""
        self.modern_session()
        failing = {"PEER_MODE": "stderr"}
        with self.session(env=failing) as s:
            self.assertIn("result", s.call("server/discover", probe_meta("1")))  # served from the cache
            self.assertIn("tools", s.call("tools/list", probe_meta("1"))["result"])
            other = probe_meta("2")  # a context with nothing cached: forwarded, and the start fails
            other["_meta"]["io.modelcontextprotocol/clientInfo"]["name"] = "other-host"
            err = s.call("server/discover", other)["error"]
            self.assertEqual(err["code"], -32000)
            self.assertTrue(err["message"].startswith("MCP server "), err)

    def test_unanswered_probe_does_not_restart(self):
        for _ in range(2):
            with self.session("ignore_discover") as s:
                s.send(request("probe", "server/discover", probe_meta("1")))
                time.sleep(.3)  # the client gives up on the probe
                s.send(request("init", "initialize", INIT))
                # Every request is answered: the abandoned probe with the legacy error (the
                # second session gets it at once, from the durable era marker).
                replies = {m["id"]: m for m in (s.recv(), s.recv())}
                self.assertEqual(replies["probe"]["error"]["code"], -32601)
                self.assertIn("result", replies["init"])
        self.assertEqual(len(self.pids()), 1)

    def test_abandoned_probe_on_warm_cache(self):
        self.prime(mode="ignore_discover")
        for path in (self.root / "cache").glob("*.json"):
            if json.loads(path.read_bytes()).get("era"):
                path.unlink()  # era unknown: the probe has to start the server
        with self.session("ignore_discover") as s:
            s.send(request("probe", "server/discover", probe_meta("1")))
            time.sleep(.5)
            s.send(request("init", "initialize", INIT))
            replies = {m["id"]: m for m in (s.recv(), s.recv())}
            self.assertEqual(replies["probe"]["error"]["code"], -32601)
            self.assertIn("result", replies["init"])  # from cache; the probe's process stops
            self.assertIn("tools", s.call("tools/list")["result"])
        self.assertEqual(len(self.pids()), 2)

    # ---- third review: the 2026-07-28 era stays lazy, so hosts keep the era they chose ----

    def claude(self, s, version="2.1.348", listen=LISTEN, extra=None):
        """Claude Code 2.1.348 when its probe is answered (recorded): probe, listen, discover, lists."""
        meta = cc_meta(version)
        out = {"probe": s.rpc(request("server-discover-probe-1", "server/discover", meta))}
        s.send(request("listen:0", "subscriptions/listen", dict(meta, notifications=listen, **(extra or {}))))
        out["ack"] = s.until("notifications/subscriptions/acknowledged")
        out["discover"] = s.rpc(request(0, "server/discover", meta))
        out["tools"] = s.rpc(request(3, "tools/list", meta))
        return out

    def claude_session(self, mode="ok", env=None, call=False, **kw):
        with self.session(mode, env=env) as s:
            out = self.claude(s, **kw)
            if call:
                out["call"] = s.rpc(request(4, "tools/call", dict(cc_meta(), name="echo", arguments={"message": "z"})))
                s.rpc(request(5, "state", cc_meta()))  # anything the start sent the host has arrived
            out["acks"] = len(s.seen("notifications/subscriptions/acknowledged"))
            return out

    def check_modern_laziness(self, mode="ok", env=None, scope="public"):
        cold = self.claude_session(mode, env)
        self.assertIn("supportedVersions", cold["probe"]["result"], "the host was steered away from its era")
        self.assertEqual(cold["ack"]["params"], {"notifications": {"toolsListChanged": True}, "_meta": {SUB_ID: "listen:0"}})
        self.assertEqual(len(self.pids()), 1)
        warm = self.claude_session(mode, env, version="2.1.349")  # a host update keeps the cache
        self.assertEqual(len(self.pids()), 1, "a warm session without a tool call started the server")
        self.assertEqual(warm["ack"], cold["ack"])
        for key in ("probe", "discover", "tools"):
            self.assertEqual(without_freshness(warm[key]), without_freshness(cold[key]), key)
            self.assertEqual((warm[key]["result"]["ttlMs"], warm[key]["result"]["cacheScope"]), (SERVED_TTL, scope))
        called = self.claude_session(mode, env, call=True)
        self.assertEqual(len(self.pids()), 2)
        self.assertEqual(called["call"]["result"]["echo"], "tools/call")
        self.assertEqual(called["acks"], 1, "the real listen's acknowledgement reached the host a second time")

    def test_modern_host_dual_era_server(self):
        self.check_modern_laziness()

    def test_modern_host_modern_only_server(self):
        for mode, scope in (("zero", "public"), ("private", "private")):
            with self.subTest(mode=mode):
                shutil.rmtree(self.root / "cache", ignore_errors=True)
                (self.root / "pids").unlink(missing_ok=True)
                self.check_modern_laziness(mode, {"PEER_MODERN_ONLY": "1"}, scope)

    def test_codex_modern_session(self):
        def codex(version, call=False):
            with self.session() as s:
                meta = codex_meta(version)
                self.assertIn("supportedVersions", s.rpc(request(0, "server/discover", meta))["result"])
                lists = dict(meta, _meta=dict(meta["_meta"], progressToken=0))
                tools = s.rpc(request(1, "tools/list", lists))["result"]["tools"]
                if call:
                    s.rpc(request(2, "tools/call", dict(meta, name="echo", _meta=dict(meta["_meta"], callId="x"))))
                return tools
        self.assertEqual(codex("0.177.4"), codex("0.177.5"))
        self.assertEqual(len(self.pids()), 1)
        codex("0.177.5", call=True)
        self.assertEqual(len(self.pids()), 2)

    def test_parked_listen_bridges_and_replays(self):
        self.claude_session()
        meta = cc_meta()
        with self.session(opts=["--idle-stop", "1"]) as s:
            self.claude(s)
            self.assertEqual(len(self.pids()), 1, "a parked listen started the server")
            called = s.rpc(request(5, "tools/call", dict(meta, name="echo")))
            self.assertEqual(called["result"]["streams"], 1, "the call reached the server before the host's listen")
            self.assertEqual(len(self.pids()), 2)
            state = s.rpc(request(6, "state", meta))["result"]
            self.assertEqual((state["listens"], len(state["subs"])), (1, 1), "the host's listen was not opened upstream")
            s.rpc(request(7, "change", meta))
            self.assertEqual(s.until("notifications/tools/list_changed")["params"]["_meta"][SUB_ID], "listen:0")
            time.sleep(1.8)  # an open listen is not an open request: idle stop still happens
            self.assertFalse(alive(self.pids()[-1]))
            self.assertEqual(s.rpc(request(8, "tools/call", dict(meta, name="echo")))["result"]["streams"], 1)
            self.assertEqual(len(self.pids()), 3)
            self.assertEqual(s.rpc(request(9, "state", meta))["result"]["listens"], 1, "listen not replayed")
            self.assertEqual(s.seen("notifications/subscriptions/acknowledged")[1:], [], "second acknowledgement")
            self.assertEqual(s.seen("notifications/cancelled"), [])
            self.assertEqual({m["params"]["_meta"][SUB_ID] for m in s.seen("notifications/tools/list_changed")},
                             {"listen:0"})

    def test_host_cancels_parked_listen(self):
        self.claude_session()
        meta = cc_meta()
        with self.session() as s:
            self.claude(s)
            s.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "listen:0"}})
            s.call("ping")
            self.assertEqual(len(self.pids()), 1)
            s.rpc(request(5, "tools/call", dict(meta, name="echo")))
            self.assertEqual(s.rpc(request(6, "state", meta))["result"]["listens"], 0)
        self.assertEqual(len(self.pids()), 2)

    def test_server_ends_bridged_listen(self):
        self.claude_session()
        meta = cc_meta()
        with self.session() as s:
            self.claude(s, extra={"end": True})  # no acknowledgement cached for this filter: derived
            self.assertEqual(len(self.pids()), 1)
            s.rpc(request(5, "tools/call", dict(meta, name="echo")))
            ended = s.until("notifications/cancelled")
            self.assertEqual(ended["params"]["requestId"], "listen:0")
            self.assertIn("error", s.rpc(request(6, "die", meta)))
            self.assertEqual(s.rpc(request(7, "state", meta))["result"]["listens"], 0, "an ended listen was replayed")
            self.assertEqual(len(s.seen("notifications/subscriptions/acknowledged")), 1)

    def test_modern_results_never_cached(self):
        for mode in ("pages", "list_error"):
            with self.subTest(mode=mode):
                n = len(self.pids())
                for _ in range(2):
                    with self.session(mode) as s:
                        self.claude(s)
                self.assertEqual(len(self.pids()), n + 2, "a cursor page or an error was cached")
        with self.session() as s:  # an unknown listen filter on a cold cache needs the real server
            s.send(request("l", "subscriptions/listen", dict(META, notifications={"toolsListChanged": True})))
            s.until("notifications/subscriptions/acknowledged")
        self.assertEqual(len(self.pids()), 5)

    def test_modern_refresh_after_start(self):
        self.claude_session()
        meta = cc_meta()
        with self.session(env={"PEER_CHANGED": "1"}) as s:  # upgraded in place: same identity, new tools
            self.assertEqual(self.claude(s)["tools"]["result"]["tools"][0]["name"], "old")
            s.rpc(request(5, "tools/call", dict(meta, name="echo")))
            # The start re-lists what this session was served, and the host hears about the difference.
            changed = s.until("notifications/tools/list_changed")
            self.assertEqual(changed["params"]["_meta"][SUB_ID], "listen:0")
        with self.session(env={"PEER_CHANGED": "1"}) as s:
            self.assertEqual(self.claude(s)["tools"]["result"]["tools"][0]["name"], "new")
        self.assertEqual(len(self.pids()), 2)

    def test_announced_change_refreshes_modern_cache(self):
        with self.session() as s:
            self.claude(s)
            s.rpc(request(5, "change", cc_meta()))
            s.until("notifications/tools/list_changed")
            time.sleep(.8)  # the listing is fetched again once the change settles
        with self.session() as s:
            self.assertEqual(self.claude(s)["tools"]["result"]["tools"][0]["name"], "new")
        self.assertEqual(len(self.pids()), 1)

    def test_late_probe_answer_keeps_modern_era(self):
        with self.session("slow_discover") as s:
            s.send(request("probe", "server/discover", cc_meta()))
            time.sleep(.2)  # the host gives up on its probe and falls back to the legacy handshake
            s.send(request("init", "initialize", client_init("1")))
            replies = {m["id"]: m for m in (s.recv(), s.recv())}
            self.assertIn("result", replies["init"])
        with self.session("slow_discover") as s:  # the server did answer: it is not a legacy server
            self.assertIn("supportedVersions", s.rpc(request("p", "server/discover", cc_meta()))["result"])
        self.assertEqual(len(self.pids()), 1)

    def test_cold_probe_timeout_keeps_next_session_lazy(self):
        for mode in ("overlap", "after_list"):
            with self.subTest(mode=mode):
                n = len(self.pids())
                with self.session(mode) as s:
                    cold = fallback_session(s, cold=True)
                    self.assertIn("serverInfo", cold[0]["result"])
                    self.assertIn("tools", cold[1]["result"])
                    s.rpc(request(2, "state"))  # release even a probe that outlived the listing
                self.assertEqual(len(self.pids()), n + 1)
                for call in (False, True):
                    with self.session(mode, env={"PEER_MODE": "ok"}) as s:
                        warm = fallback_session(s, version="2.1.349")
                        self.assertEqual(len(self.pids()), n + 1, "late discovery left the host with a cold catalog")
                        self.assertEqual(warm, cold)
                        if call:
                            self.assertEqual(s.rpc(request(4, "tools/call", {"name": "echo"}))["result"]["echo"],
                                             "tools/call")
                self.assertEqual(len(self.pids()), n + 2)

    def test_fallback_is_scoped_and_refreshable(self):
        with self.session("overlap") as s:
            fallback_session(s, cold=True)
        for meta in (codex_meta(), cc_meta()):
            meta["_meta"]["io.modelcontextprotocol/clientCapabilities"]["extra"] = {}
            with self.session("overlap", env={"PEER_MODE": "ok"}) as s:
                self.assertIn("supportedVersions", s.call("server/discover", meta)["result"])
        with self.session("overlap") as s:
            self.assertEqual(s.call("server/discover", cc_meta())["error"]["code"], -32601)
            self.assertIn("result", s.call("initialize", dict(cc_init(), extra=True)))
        self.assertEqual(len(self.pids()), 4, "changed initialize params must still miss")
        with self.session("overlap", opts=["--refresh"], env={"PEER_MODE": "ok"}) as s:
            self.claude(s)
        self.claude_session("overlap", {"PEER_MODE": "ok"})
        self.assertEqual(len(self.pids()), 5)

    def test_rejected_fallback_does_not_hide_modern_support(self):
        with self.session("overlap") as s:
            fallback_session(s, cold=True)
        upgraded = {"PEER_MODE": "ok", "PEER_MODERN_ONLY": "1"}
        with self.session("overlap", env=upgraded) as s:
            self.assertEqual(s.call("server/discover", cc_meta())["error"]["code"], -32601)
            s.init(cc_init())  # the old handshake is still cached
            self.assertTrue(s.call("tools/call", {"name": "echo"})["result"]["isError"])
        self.assertIn("result", self.claude_session("overlap", upgraded)["probe"])
        self.assertEqual(len(self.pids()), 3)

    def test_fallback_obeys_ttl_and_no_cache(self):
        with self.session("overlap") as s:
            fallback_session(s, cold=True)
        live = {"PEER_MODE": "ok"}
        with self.session("overlap", env=live, opts=["--no-cache"]) as s:
            self.assertIn("result", s.call("server/discover", cc_meta()))
        with self.session("overlap") as s:
            self.assertIn("error", s.call("server/discover", cc_meta()))
        age_cache(self.root, 20)
        with self.session("overlap", env=live, opts=["--cache-ttl", "10"]) as s:
            self.assertIn("result", s.call("server/discover", cc_meta()))
        self.assertEqual(len(self.pids()), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
