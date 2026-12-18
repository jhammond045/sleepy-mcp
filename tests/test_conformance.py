#!/usr/bin/env python3
"""End-to-end tests for sleepy-mcp against fake_server.py. Run: python3 tests/test_conformance.py
Tests the Python implementation by default; SLEEPY_MCP_BIN=/path/to/sleepy-mcp tests the Rust binary instead."""
import json, os, subprocess, sys, tempfile, time, queue, threading

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.environ.get("SLEEPY_MCP_BIN")
LAUNCH = [BIN] if BIN else [sys.executable, "-S", os.path.join(HERE, "..", "python", "sleepy_mcp.py")]
workspace = tempfile.TemporaryDirectory(prefix="sleepymcp-test-")
tmp = workspace.name
startlog = os.path.join(tmp, "starts.log")
manifest = os.path.join(tmp, "servers.json")
json.dump({"servers": {
    "fake": {"run": [sys.executable, os.path.join(HERE, "fake_server.py")], "idle_stop_sec": 2, "start_timeout_sec": 10},
    "broken": {"run": [sys.executable, "-c", "import sys; sys.exit(1)"], "start_timeout_sec": 5},
    "missing": {"run": ["/nonexistent/binary"]},
}}, open(manifest, "w"))
ENV = dict(os.environ, SLEEPY_MCP_CONFIG=manifest, SLEEPY_MCP_CACHE=os.path.join(tmp, "cache"),
           FAKE_MCP_STARTLOG=startlog)
fails = []

def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what)
    if not cond: fails.append(what)

def starts():
    return len(open(startlog).read().splitlines()) if os.path.exists(startlog) else 0

class Client:
    def __init__(self, name, *extra):
        args = [name] + list(extra) if not isinstance(name, list) else name
        self.p = subprocess.Popen(LAUNCH + args, env=ENV,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.n = 0
        self.notes = []  # notifications seen while waiting for replies
        self.incoming = queue.Queue()
        def read():
            for line in self.p.stdout:
                self.incoming.put(line)
            self.incoming.put(None)
        self.reader = threading.Thread(target=read, daemon=True)
        self.reader.start()
    def send(self, m): self.p.stdin.write((json.dumps(m) + "\n").encode()); self.p.stdin.flush()
    def req(self, method, params=None, timeout=15, on_server_req=None):
        self.n += 1; rid = self.n
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        end = time.time() + timeout
        while time.time() < end:
            try: line = self.incoming.get(timeout=max(0, end-time.time()))
            except queue.Empty: return {"error": "timeout"}
            if not line: return {"error": "eof"}
            m = json.loads(line)
            if m.get("id") == rid and "method" not in m: return m
            if "method" in m and "id" not in m: self.notes.append(m)
            if "method" in m and "id" in m and on_server_req:
                self.send({"jsonrpc": "2.0", "id": m["id"], "result": on_server_req(m)})
        return {"error": "timeout"}
    def init(self, ver="2025-06-18"):
        r = self.req("initialize", {"protocolVersion": ver, "capabilities": {"roots": {}}, "clientInfo": {"name": "t", "version": "1"}})
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return r
    def close(self):
        self.p.stdin.close()
        try: self.p.wait(10)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
            raise
        self.reader.join(1)
        self.p.stdout.close()
    def rss_mb(self):
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(self.p.pid)], capture_output=True, text=True).stdout.strip()
        return int(out) / 1024.0 if out else 0.0

def fake_alive():
    if not os.path.exists(startlog):
        return 0
    count = 0
    with open(startlog) as log:
        for line in log:
            try:
                os.kill(int(line.split()[1]), 0)
                count += 1
            except ProcessLookupError:
                pass
    return count

# 1. cold cache: handshake needs the real server once
c = Client("fake")
r = c.init()
check(r["result"]["serverInfo"]["name"] == "fake" and r["result"]["instructions"] == "fake instructions", "cold: initialize relayed from real server")
check(starts() == 1, "cold: server started once")
t = c.req("tools/list")
check([x["name"] for x in t["result"]["tools"]] == ["echo", "ask_client", "die"], "cold: tools/list")
e = c.req("tools/call", {"name": "echo", "arguments": {"text": "hi"}})
check(e["result"]["content"][0]["text"] == "echo:hi", "cold: tools/call echo")
check(starts() == 1, "cold: no extra start for the call")
c.close(); time.sleep(0.5)
check(fake_alive() == 0, "cold: upstream gone when client closes (no orphan)")

# 2. warm cache: handshake and listings need NO server
base = starts()
c = Client("fake")
r = c.init()
check(r["result"]["serverInfo"]["name"] == "fake", "warm: initialize from cache")
t = c.req("tools/list")
check(len(t["result"]["tools"]) == 3, "warm: tools/list from cache")
pg = c.req("ping")
check(pg["result"] == {}, "warm: ping answered locally")
check(starts() == base and fake_alive() == 0, "warm: server NOT started by handshake/list/ping")
print("     [%s] idle shim RSS: %.1f MB" % ("rust" if BIN else "python", c.rss_mb()))
e = c.req("tools/call", {"name": "echo", "arguments": {"text": "lazy"}})
check(e["result"]["content"][0]["text"] == "echo:lazy", "warm: first call starts server and works")
check(starts() == base + 1 and fake_alive() == 1, "warm: started exactly once, on demand")

# 3. server -> client request round trip
a = c.req("tools/call", {"name": "ask_client"}, on_server_req=lambda m: {"roots": [{"uri": "file:///x"}]})
check("file:///x" in a["result"]["content"][0]["text"], "server-initiated request relayed both ways")

# 4. upstream dies mid-call: error surfaced, next call restarts it
d = c.req("tools/call", {"name": "die"})
check(d["result"].get("isError") is True and "exited" in d["result"]["content"][0]["text"], "upstream crash -> tool error (isError)")
time.sleep(0.3)
e = c.req("tools/call", {"name": "echo", "arguments": {"text": "again"}})
check(e["result"]["content"][0]["text"] == "echo:again", "restart on demand after crash")

# 5. idle stop (idle_stop_sec=2), then transparent restart
time.sleep(4.5)
check(fake_alive() == 0, "idle: upstream stopped after idle_stop_sec")
n = starts()
e = c.req("tools/call", {"name": "echo", "arguments": {"text": "post-idle"}})
check(e["result"]["content"][0]["text"] == "echo:post-idle" and starts() == n + 1, "idle: next call restarts it")
check(len(e["result"]["content"]) == 2 and "was reset" in e["result"]["content"][-1]["text"] and "idle" in e["result"]["content"][-1]["text"],
      "idle: stateful server -> restart note appended after the tool's own content")
e = c.req("tools/call", {"name": "echo", "arguments": {"text": "next"}})
check(len(e["result"]["content"]) == 1, "idle: the restart note is shown once")
c.close(); time.sleep(0.5)
check(fake_alive() == 0, "no orphans after close")

# 6. different client protocol version: cache miss falls back to real handshake
n = starts()
c = Client("fake"); r = c.init("2024-11-05")
check(r["result"]["protocolVersion"] == "2024-11-05" and starts() == n + 1, "other protocol version -> real handshake, then cached")
c.close()

# 6b. Claude Code sends a `server/discover` probe BEFORE initialize: must not start the server
n = starts(); c = Client("fake")
pr = c.req("server/discover", {"_meta": {}})
check(pr.get("error", {}).get("code") == -32601 and starts() == n and fake_alive() == 0, "probe before initialize: -32601, server NOT started")
r = c.init("2025-11-25")
check("result" in r and starts() == n + 1, "probe then new-version initialize: real handshake works (no 'no initialize result' race)")
c.close()

# 7. failure reporting
c = Client("broken"); r = c.init()
check(isinstance(r.get("error"), dict) and r["error"]["message"].startswith("MCP server ") and "broken" not in r["error"]["message"],
      "broken server: fixed initialize error (no configured name reaches the model)")
c.close()
c = Client("missing"); r = c.init()
check(isinstance(r.get("error"), dict) and "not installed" in r["error"]["message"], "missing binary: clear 'not installed' error")
c.close()

FAKE = [sys.executable, os.path.join(HERE, "fake_server.py")]

# 8. generic mode: sleepy_mcp.py [opts] -- COMMAND...   (no config file at all)
n = starts(); c = Client(["--name", "gen"] + ["--"] + FAKE)
r = c.init()
check(r["result"]["serverInfo"]["name"] == "fake", "generic: handshake")
tl = c.req("tools/list"); check(len(tl["result"]["tools"]) == 3, "generic: tools/list")
c.close(); time.sleep(0.5)
n = starts(); c = Client(["--name", "gen", "--"] + FAKE)
r = c.init(); c.req("tools/list"); c.req("ping")
check(starts() == n, "generic: second session answers handshake/list/ping from cache, server not started")
e = c.req("tools/call", {"name": "echo", "arguments": {"text": "g"}})
check(e["result"]["content"][0]["text"] == "echo:g" and starts() == n + 1, "generic: starts on first call")
check(len(e["result"]["content"]) == 1, "generic: first start carries no restart note")
time.sleep(3.5)
check(fake_alive() == 1, "generic: default is NO idle stop")
c.close(); time.sleep(0.5)

# 9. idle stop opt-in: --stateless restarts silently; subscribed servers are never stopped
c = Client(["--name", "gen", "--idle-stop", "2", "--stateless", "--"] + FAKE); c.init()
c.req("tools/call", {"name": "echo", "arguments": {"text": "a"}}); time.sleep(4.5)
check(fake_alive() == 0, "idle-stop 2: stopped")
e = c.req("tools/call", {"name": "echo", "arguments": {"text": "b"}})
check(e["result"]["content"][0]["text"] == "echo:b" and len(e["result"]["content"]) == 1, "--stateless: restart is silent")
c.close(); time.sleep(0.5)
c = Client(["--name", "gen", "--idle-stop", "2", "--"] + FAKE); c.init()
c.req("tools/call", {"name": "echo", "arguments": {"text": "a"}}); c.req("resources/subscribe", {"uri": "x://y"}); time.sleep(4.5)
check(fake_alive() == 1, "a client with a resource subscription is never idle-stopped")
c.close(); time.sleep(0.5)
check(fake_alive() == 0, "no orphans after generic runs")

# 10. mcpServers-format config (command/args/env), as any client writes it
mc = os.path.join(tmp, "mcp.json")
json.dump({"mcpServers": {"m": {"command": sys.executable, "args": [os.path.join(HERE, "fake_server.py")], "env": {"X": "1"}}}}, open(mc, "w"))
c = Client(["--config", mc, "m"]); r = c.init()
check(r["result"]["serverInfo"]["name"] == "fake", "config: mcpServers {command,args,env} form works")
c.close()

# 11. wrap / unwrap round trip, including a host's stored-secret env reference
src = {"mcpServers": {"a": {"command": "npx", "args": ["-y", "pkg"], "env": {"K": {"stored": True}}},
                      "b": {"url": "https://example.com/mcp"}, "c": {"command": "uvx", "args": ["x"]}}}
def run(args, data):
    return subprocess.run(LAUNCH + args, input=json.dumps(data), capture_output=True, text=True)
w = run(["wrap", "-", "--launcher", "/x/sleepy-mcp", "--idle-stop", "600", "--skip", "c"], src)
wj = json.loads(w.stdout)["mcpServers"]
check(wj["a"]["command"] == "/x/sleepy-mcp" and wj["a"]["args"] == ["--name", "a", "--idle-stop", "600", "--cache-key-env", "K",
                                                                  "--", "npx", "-y", "pkg"]
      and wj["a"]["env"] == {"K": {"stored": True}}, "wrap: command rewritten, env keys join the cache key, env untouched")
check(wj["b"] == src["mcpServers"]["b"] and wj["c"] == src["mcpServers"]["c"], "wrap: url servers and --skip entries untouched")
w2 = json.loads(run(["wrap", "-", "--launcher", "/x/sleepy-mcp"], json.loads(w.stdout)).stdout)["mcpServers"]
check(w2["a"] == wj["a"], "wrap: idempotent")
u = json.loads(run(["unwrap", "-"], json.loads(w.stdout)).stdout)["mcpServers"]
check(u == src["mcpServers"], "unwrap restores the original")
one = json.loads(run(["wrap", "-", "--launcher", "/x/sleepy-mcp", "--name", "solo"], {"command": "node", "args": ["s.js"]}).stdout)
check(one["args"][:2] == ["--name", "solo"] and one["args"][-2:] == ["node", "s.js"][-2:], "wrap: a single server definition works")

# 12. 2026-07-28 hosts keep the era they chose and stay lazy, with modern-only and dual-era servers.
#     The sequences are what Claude Code 2.1.348 and Codex 0.177.4 sent to server-everything 2.4.1.
def meta(name, version):
    return {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                      "io.modelcontextprotocol/clientInfo": {"name": name, "version": version},
                      "io.modelcontextprotocol/clientCapabilities": {"roots": {"listChanged": True}}}}
def claude_code(args, version, call=False):
    c = Client(args); m = meta("claude-code", version)
    probe = c.req("server/discover", m)
    c.send({"jsonrpc": "2.0", "id": "listen:0", "method": "subscriptions/listen",
            "params": dict(m, notifications={"toolsListChanged": True, "promptsListChanged": True})})
    c.req("server/discover", m); tools = c.req("tools/list", m)
    out = {"probe": probe, "tools": tools,
           "call": c.req("tools/call", dict(m, name="echo", arguments={"text": "modern"})) if call else None}
    c.req("tools/list", m)  # anything sent before this reply has arrived
    out["acks"] = [n for n in c.notes if n["method"] == "notifications/subscriptions/acknowledged"]
    c.close(); time.sleep(0.3)
    return out
def codex(args, version, call=False):
    c = Client(args); m = meta("codex-mcp-client", version)
    probe = c.req("server/discover", m)
    tools = c.req("tools/list", dict(m, _meta=dict(m["_meta"], progressToken=0)))
    called = c.req("tools/call", dict(m, name="echo", arguments={"text": "modern"})) if call else None
    c.close(); time.sleep(0.3)
    return {"probe": probe, "tools": tools, "call": called}
for era in ("modern", "dual"):
    for host, run in (("claude", claude_code), ("codex", codex)):
        args = ["--name", "%s-%s" % (host, era), "--"] + FAKE + ["--era", era]
        label = "%s era, %s:" % (era, host)
        n = starts(); cold = run(args, "1.0.0")
        check("supportedVersions" in cold["probe"].get("result", {}) and len(cold["tools"]["result"]["tools"]) == 3
              and starts() == n + 1, label + " cold session keeps its era with 1 start")
        warm = run(args, "1.0.1")
        check(starts() == n + 1 and fake_alive() == 0, label + " warm session without a tool call: 0 starts")
        check(warm["tools"]["result"]["ttlMs"] == 300000 and warm["tools"]["result"]["cacheScope"] == "private"
              and warm["tools"]["result"]["tools"] == cold["tools"]["result"]["tools"],
              label + " served listing: sleepy-mcp freshness, the server's private scope kept")
        called = run(args, "1.0.1", call=True)
        check(starts() == n + 2 and called["call"]["result"]["content"][0]["text"] == "echo:modern",
              label + " warm session with a tool call: 1 start that works")
        if host == "claude":
            check(len(called["acks"]) == 1 and called["acks"][0]["params"]["_meta"]["io.modelcontextprotocol/subscriptionId"] == "listen:0",
                  label + " listen acknowledged once, locally, under the host's id")
check(fake_alive() == 0, "no orphans after modern sessions")

# 13. A probe that is still in flight when the host falls back to initialize.
from test_protocol import Session, fallback_session
args = FAKE + ["--era", "dual"]
n = starts()
with Session(tmp, command=args, env=ENV) as s:
    cold = fallback_session(s, cold=True)
with Session(tmp, command=args, env=ENV) as s:
    warm = fallback_session(s)
    check(starts() == n + 1 and cold == warm and "serverInfo" in warm[0]["result"],
          "timed-out cold probe: next session reuses the completed legacy handshake and listing")
    echoed = s.rpc({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "echo", "arguments": {"text": "fallback"}}})
    check(starts() == n + 2 and "result" in echoed and echoed["result"]["content"][0]["text"] == "echo:fallback",
          "timed-out cold probe: the first call starts the server once")

# 14. A legacy-first host retries discovery on a modern-only server.
from test_protocol import pi_session
args = FAKE + ["--era", "modern"]
with Session(tmp, command=args, env=ENV) as s:
    live = pi_session(s)
n = starts()
with Session(tmp, command=args, env=ENV) as s:
    replay = pi_session(s)
    check(replay[1:] == live[1:] and replay[0]["code"] == -32022 and starts() == n,
          "pi: replay modern-only rejection (rebuilt locally) and listing without a start")
with Session(tmp, command=args, env=ENV) as s:
    answer = pi_session(s, call=True)[2]
    check(answer["result"]["content"][0]["text"] == "echo:pi" and starts() == n + 1,
          "pi: exactly one warm start for a working echo")

workspace.cleanup()
sys.stdout.flush()
protocol = subprocess.run([sys.executable, os.path.join(HERE, "test_protocol.py")])
check(protocol.returncode == 0, "protocol, transport, cache and config regressions")
print("\n%s" % ("ALL PASSED" if not fails else "FAILED: %d" % len(fails)))
sys.exit(1 if fails else 0)
