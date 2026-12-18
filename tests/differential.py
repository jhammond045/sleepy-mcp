"""Both launchers must reuse each other's cache and agree on the wire, and setup, status and
unwrap --all must say and do the same on the same synthetic HOME."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from test_protocol import HERE, LISTEN, PY, Session, cc_meta, client_init, fallback_session, pi_session, request

binary = os.environ.get("SLEEPY_MCP_BIN")
if not binary:
    print("SKIP set SLEEPY_MCP_BIN")
    raise SystemExit


def script(root, launch, hit):
    with Session(root, args=["hi ☃"], launch=launch, opts=["--env", "KEY=ä", "--cache-key-env", "SAMPLE"]) as s:
        count = lambda: len((Path(root) / "pids").read_text().splitlines())
        replies = [s.init(), s.call("tools/list"), s.call("ping")]
        assert count() == 1, "cache not shared"
        for i, method in enumerate(("tasks/get", "resources/read", "other")):
            s.send(request([0, "42", 10**90][i], method, {"_meta": {"key": "☃"}}))
            replies.append(s.recv())
        assert count() == 1 + int(hit)
        return replies


def modern(root, launch, env):
    """A 2026-era host session (Claude Code's recorded order, for a server with only tools) without
    a tool call."""
    with Session(root, launch=launch, env=env) as s:
        meta = cc_meta()
        replies = [s.rpc(request("server-discover-probe-1", "server/discover", meta))]
        s.send(request("listen:0", "subscriptions/listen", dict(meta, notifications=LISTEN)))
        replies.append(s.until("notifications/subscriptions/acknowledged"))
        replies.append(s.rpc(request(0, "server/discover", meta)))
        replies.append(s.rpc(request(3, "tools/list", meta)))
        return replies, len((Path(root) / "pids").read_text().splitlines())


def mixed(root, launch, legacy_first):
    """M3: a session that mixes eras (a dual-era server whose listing depends on what it was asked
    first) fills neither era's cache; the next session of the other era goes live."""
    meta = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                      "io.modelcontextprotocol/clientInfo": {"name": "host", "version": "1"}}}
    init = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "host", "version": "1"}}
    name = lambda r: r["result"]["tools"][0]["name"]
    with Session(root, "eras", launch=launch) as s:
        if legacy_first:
            s.call("initialize", init)
            seen = [name(s.call("tools/list")), name(s.call("tools/list", meta))]
        else:
            seen = [name(s.call("tools/list", meta))]
            s.call("initialize", init)
            seen.append(name(s.call("tools/list")))
    return seen


def other_era(root, launch, legacy_first):
    with Session(root, "eras", launch=launch) as s:
        if legacy_first:
            reply = s.call("tools/list", {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                                                    "io.modelcontextprotocol/clientInfo": {"name": "host", "version": "1"}}})
        else:
            s.call("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                  "clientInfo": {"name": "host", "version": "1"}})
            reply = s.call("tools/list")
    return reply["result"]["tools"][0]["name"], len((Path(root) / "pids").read_text().splitlines())


RESERVED = "$serde_json::private::Number"
# L4: the same bytes are accepted or refused alike, at every depth and numeric extreme.
FRAMES = [b'{"jsonrpc":"2.0","id":5,"method":"ping","params":%s}\n' % p.encode() for p in (
    '{"x":{"%s":"1"}}' % RESERVED, '{"a":1,"%s":"1"}' % RESERVED, '{"%s\\u0072":"1"}' % RESERVED[:-1],
    '{"n":%s}' % ("9" * 5000), '{"n":%s}' % ("9" * 1025), '{"n":%s}' % ("9" * 1024), '{"n":-0.%s}' % ("1" * 1000),
    '{"n":1e400}', '{"n":1e99999}', '{"n":1e100000}', '{"n":1e1000000000000000000}', '{"n":-9.9E-0000100000}',
    '{"s":"e1000000","e1000000":1}', '{"n":%s1e100000}' % ("9" * 1017), '{"n":%s1e100000%s}' % ("9" * 1010, "9" * 20),
    '{"n":-0}', '{"s":"\\ud800"}', '{"s":"\\ud83d\\ude00"}', '{"a":1,"a":2}',
    '[' * 119 + ']' * 119, '[' * 121 + ']' * 121)] + [
    b'{"jsonrpc":"2.0","id":"\\udc00","method":"ping"}\n',
    b'\xef\xbb\xbf{"jsonrpc":"2.0","id":7,"method":"ping"}\n',
    b'{"jsonrpc":"2.0","id":"' + b"x" * 1025 + b'","method":"ping",}\n',
    b'{"jsonrpc":"2.0","id":' + b"9" * 1024 + b',"method":"ping",}\n',
    b'{"id":1,"id":"two","x":tru\n', b'{"id":"\\"\\"\\"\n']
DOCS = ['{"command":"x","%s":"2"}' % RESERVED, '{"mcpServers":{"a":{"command":"x","env":{"%s\\u0072":"1"}}}}' % RESERVED[:-1],
        '{"command":"x","n":%s}' % ("9" * 1025), '{"command":"x","n":%s}' % ("9" * 1024),
        '{"command":"x","n":1e99999}', '{"command":"x","n":1e100000}', '{"command":"x","t":{"a":[0.5,{},[]],"b":{}}}', '{"command":"x","a":1,"a":2}',
        '\ufeff{"command":"x"}', '{"command":"x","s":"\\ud800"}', '{"command":"x","deep":%s}' % ("[" * 119 + "]" * 119)]


def parity(root, launch):
    replies = []
    with Session(root, launch=launch) as s:
        for frame in FRAMES:
            s.send(frame)
            s.send(request(99, "ping"))
            replies.append((s.recv(), s.recv()))
    edits = [subprocess.run(launch + ["wrap", "-", "--launcher", "/x/sleepy-mcp"], input=doc.encode(),
                            capture_output=True, timeout=20) for doc in DOCS]
    return replies, [(e.returncode, e.stdout) for e in edits]


def failed_start(root, launch, tail):
    """A server that exits before answering, on a cold cache: the probe and the handshake."""
    with Session(root, launch=launch, env={"PEER_MODE": "stderr"}, opts=["--stderr-tail"] if tail else []) as s:
        return [s.rpc(request("server-discover-probe-1", "server/discover", cc_meta())),
                s.rpc(request(0, "initialize", client_init("1")))]


def freshness(reply):
    result = reply.get("result", {})
    return result.get("ttlMs"), result.get("cacheScope")


for cold, warm in ((PY, [binary]), ([binary], PY)):
    with tempfile.TemporaryDirectory() as tmp:
        env = {"PEER_MODERN_ONLY": "1"}
        with Session(tmp, launch=cold, env=env) as s:
            live = pi_session(s)
        pids = Path(tmp) / "pids"
        before = pids.read_bytes()
        with Session(tmp, launch=warm, env=env) as s:
            replay = pi_session(s)
            # The rejection is rebuilt locally from the marker, without the server's text.
            assert replay[1:] == live[1:] and replay[0]["data"]["requested"] == "2025-11-25", (replay, live)
        assert pids.read_bytes() == before, "modern-only rejection not shared"
    with tempfile.TemporaryDirectory() as tmp:
        assert script(tmp, cold, False) == script(tmp, warm, True)
    with tempfile.TemporaryDirectory() as tmp:
        with Session(tmp, "overlap", launch=cold) as s:
            live = fallback_session(s, cold=True)
        with Session(tmp, "overlap", launch=warm, env={"PEER_MODE": "ok"}) as s:
            cached = fallback_session(s)
        assert len((Path(tmp) / "pids").read_text().splitlines()) == 1, "fallback not shared"
        assert cached == live
    for legacy_first, seen, clean in ((True, ["legacy", "after-legacy"], "modern"),
                                      (False, ["modern", "after-modern"], "legacy")):
        with tempfile.TemporaryDirectory() as tmp:
            assert mixed(tmp, cold, legacy_first) == seen
            assert other_era(tmp, warm, legacy_first) == (clean, 2), "a mixed session filled the other era's cache"
    for env in ({}, {"PEER_MODERN_ONLY": "1", "PEER_MODE": "private"}):
        with tempfile.TemporaryDirectory() as tmp:
            live, starts = modern(tmp, cold, env)
            assert starts == 1
            cached, starts = modern(tmp, warm, env)
            assert starts == 1, "a warm 2026-era session started the server"
            # Served results carry sleepy-mcp's freshness; everything else is the server's.
            assert [freshness(r)[1] for r in live] == [freshness(r)[1] for r in cached]
            strip = lambda r: dict(r, result={k: v for k, v in r["result"].items() if k != "ttlMs"}) if "result" in r else r
            assert [strip(r) for r in live] == [strip(r) for r in cached], (live, cached)
            # And the other launcher serves the same cache the same way.
            again, starts = modern(tmp, cold, env)
            assert starts == 1 and again == cached
for tail in (False, True):
    with tempfile.TemporaryDirectory() as tmp:
        a, b = failed_start(tmp, PY, tail), failed_start(tmp, [binary], tail)
        assert a == b, ("failed start differs", a, b)
        assert a[0]["error"]["code"] == -32601 and a[1]["error"]["code"] == -32000, a
        assert ("check your setup" in a[1]["error"]["message"]) == tail, a
with tempfile.TemporaryDirectory() as tmp:
    a, b = parity(tmp, PY), parity(tmp, [binary])
    for frame, x, y in zip(FRAMES, a[0], b[0]):
        assert x == y, (frame[:80], x, y)
    for doc, x, y in zip(DOCS, a[1], b[1]):
        assert x == y, (doc[:80], x, y)
# Numbers are written back as spelled, so what either launcher writes, both read back: wrap with
# one, unwrap with the other, in every combination, with the same bytes from each.
TRIPS = ['{"command":"placeholder","n":%s}' % n for n in (
    "10e99999", "0.1e-99999", "-9.9E-0000099999", "1E-05", "0.0000001", "1e007", "-0.0E-0", "1.50")]
for doc in TRIPS:
    seen = set()
    for first in (PY, [binary]):
        wrapped = subprocess.run(first + ["wrap", "-", "--launcher", "sleepy-mcp"], input=doc.encode(),
                                 capture_output=True, timeout=20)
        assert wrapped.returncode == 0, (doc, first, wrapped.stderr)
        for second in (PY, [binary]):
            back = subprocess.run(second + ["unwrap", "-"], input=wrapped.stdout, capture_output=True, timeout=20)
            assert back.returncode == 0, (doc, first, second, back.stderr)
            seen.add((wrapped.stdout, back.stdout))
    assert len(seen) == 1, (doc, seen)
# setup, status and unwrap --all: the same synthetic HOME (a fresh copy for each launcher), the
# same commands, the same output and the same files, once the launchers' own paths and the
# temporary directory are written as placeholders. Check lines finish in any order, with timings.
FAKE = str(HERE / "fake_server.py")
# The Python launcher prints its interpreter as the resolved path (a Homebrew python is a symlink).
SELVES = {tuple(PY): [" ".join(PY[:2] + [os.path.realpath(PY[2])]),
                      " ".join([os.path.realpath(PY[0]), PY[1], os.path.realpath(PY[2])]), os.path.realpath(PY[2])],
          (binary,): [os.path.realpath(binary)]}


def admin_home(root, checks=False):
    home, proj = root / "home", root / "proj"
    def put(rel, data, base=home):
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data, indent=1))
        return path
    server = lambda log: {"command": sys.executable, "args": ["-S", FAKE], "env": {"FAKE_MCP_STARTLOG": str(root / log)}}
    if checks:
        put(".claude.json", {"mcpServers": {"good": server("starts"), "broken": {
            "command": sys.executable, "args": ["-S", "-c", "import sys; sys.stderr.write('need a token\\n'); sys.exit(3)"]}}})
        put(".gemini/settings.json", {"mcpServers": {"good2": dict(server("starts"), args=["-S", FAKE, "--era", "dual"])}})
        put(".mcp.json", {"mcpServers": {"proj": server("starts-project")}}, proj)
        put(".agents/mcp_config.json", {"mcpServers": {"proj2": server("starts-project")}}, proj)
        put(".gemini/config/mcp_config.json", "")  # as Antigravity CLI first creates it: no servers
        return home, proj
    put(".claude.json", {"numStartups": 2, "mcpServers": {
        "fake": server("starts"), "docs": {"type": "http", "url": "https://example.invalid/mcp"},
        "keyed": {"command": "x", "envFile": ".env"}, "odd": {"command": ["x"]},
        "snow \u2603": dict(server("starts"), env={"TOKEN": "x"})},
        "projects": {"/work/p": {"mcpServers": {"nested": server("starts")}}}})
    put(".codex/config.toml", 'model = "o3"\n\n[mcp_servers.cx]\ncommand = "%s"\nargs = ["-S", "%s"]\n\n'
        '[mcp_servers.cx.env]\nTOKEN = "x"\n\n[mcp_servers.remote]\nurl = "https://example.invalid/mcp"\n'
        % (sys.executable, FAKE))
    put(".gemini/settings.json", {"theme": "dark", "mcpServers": {"gem": server("starts")}})
    put(".gemini/config/mcp_config.json", {"mcpServers": {"agy": dict(server("starts"), disabled=False),
                                                          "web": {"serverUrl": "https://example.invalid/mcp"}}})
    put(".config/zed/settings.json", "// comments\n{}\n")
    put(("Library/Application Support" if sys.platform == "darwin" else ".config") + "/Code/User/mcp.json",
        {"servers": {"vs": dict(server("starts"), type="stdio")}})
    cursor = put(".cursor/mcp.json", {"mcpServers": {"cur": server("starts")}})
    os.link(str(cursor), str(root / "second-name.json"))
    put(".continue/config.yaml", "name: x\n")
    put(".mcp.json", {"mcpServers": {"projsrv": server("starts-project")}}, proj)
    put(".agents/mcp_config.json", {"mcpServers": {"agyproj": server("starts-project")}}, proj)
    return home, proj


def admin_env(root):
    fakebin = root / "fakebin"
    fakebin.mkdir()
    (fakebin / "ps").write_text('#!/bin/sh\necho "  7 /usr/bin/claude"\necho "  8 node /x/gemini"\n'
                                'echo "  9 /x/.local/bin/agy -p hi"\n')
    (fakebin / "ps").chmod(0o755)
    (root / "tmp").mkdir()
    return {"HOME": str(root / "home"), "LANG": "C.UTF-8", "SLEEPY_MCP_CACHE": str(root / "cache"),
            "XDG_CACHE_HOME": str(root / "xdg"), "TMPDIR": str(root / "tmp"),
            "PATH": os.pathsep.join([str(fakebin), os.path.dirname(sys.executable), "/usr/bin", "/bin"])}


def admin_run(launch, root, args):
    p = subprocess.run(launch + args, stdin=subprocess.DEVNULL, capture_output=True, env=admin_env_of[root],
                       cwd=str(root / "proj"), timeout=300, start_new_session=True)
    return [p.returncode, normal(launch, root, p.stdout.decode()), normal(launch, root, p.stderr.decode())]


def normal(launch, root, text):
    for self_path in SELVES[tuple(launch)]:
        text = text.replace(self_path, "<SELF>")
    # Whatever spelling of its interpreter the Python launcher prints (Homebrew's versioned Cellar path
    # is neither sys.executable nor its realpath), it is the same command as the binary's.
    text = re.sub(r"(?<=\s)\S*python[0-9.]* -S <SELF>", "<SELF>", text)
    text = text.replace(str(root), "<ROOT>")
    # Check results arrive as they finish: sort them, with any "last output" line kept with its own.
    text = re.sub(r"started in [0-9.]+m?s", "started in <T>", text)
    lines, out, checks = text.split("\n"), [], []
    for line in lines:
        if re.match(r"  \[\d+/\d+\] ", line):
            checks.append([re.sub(r"\[\d+/", "[_/", line)])
        elif line.startswith("          last output: ") and checks:
            checks[-1].append(line)
        else:
            if checks:
                out.extend(l for c in sorted(checks) for l in c)
                checks = []
            out.append(line)
    return "\n".join(out)


def files(root):
    found = {}
    for dirpath, _, names in os.walk(str(root / "home")):
        for n in names:
            p = Path(dirpath) / n
            found[str(p.relative_to(root))] = (p.read_bytes().replace(str(root).encode(), b"<ROOT>"), p.stat().st_mode & 0o777)
    for rel in (".mcp.json", ".agents/mcp_config.json"):
        p = root / "proj" / rel
        found["proj/" + rel] = (p.read_bytes().replace(str(root).encode(), b"<ROOT>"), p.stat().st_mode & 0o777)
    return found


admin_env_of = {}


def admin_flow(launch):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(os.path.realpath(tmp))
        admin_home(root)
        admin_env_of[root] = admin_env(root)
        x = ["--launcher", "/x/sleepy-mcp"]
        seen = [admin_run(launch, root, a) for a in (["setup", "--dry-run"] + x, ["setup"] + x, ["status"],
                                                      ["status", "--json"], ["unwrap", "--all", "--dry-run"])]
        seen.append(admin_run(launch, root, ["setup", "--yes", "--no-warm"] + x))
        seen.append(files(root))
        seen += [admin_run(launch, root, a) for a in (["setup", "--yes"] + x, ["status"], ["status", "--json"],
                                                       ["unwrap", "--all", "--dry-run"], ["unwrap", "--all"])]
        seen.append(files(root))
        seen.append(admin_run(launch, root, ["unwrap", "--all"]))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(os.path.realpath(tmp))
        admin_home(root, checks=True)
        admin_env_of[root] = admin_env(root)
        seen.append(admin_run(launch, root, ["setup", "--yes", "--launcher", "/x/sleepy-mcp"]))
        seen.append(files(root))
        starts = lambda log: len((root / log).read_text().splitlines()) if (root / log).exists() else 0
        seen.append((starts("starts"), starts("starts-project")))
        seen.append(sorted(p.name for p in (root / "cache").iterdir()) if (root / "cache").exists() else [])
    return seen


py_flow, rs_flow = admin_flow(PY), admin_flow([binary])
for i, (x, y) in enumerate(zip(py_flow, rs_flow)):
    assert x == y, ("setup/status/unwrap step %d differs" % i, x, y)
assert len(py_flow) == len(rs_flow) == 18
assert py_flow[1][0] == 1 and "<SELF> setup --yes" in py_flow[1][1], py_flow[1]
assert py_flow[-2] == (2, 0) and py_flow[-1] == [], py_flow[-2:]
# Antigravity CLI's files and running process are found; Gemini CLI keeps its row, marked deprecated.
assert re.search(r"Antigravity CLI +~/\.gemini/config/mcp_config\.json +1 +0 +1 +1 remote\n", py_flow[0][1]), py_flow[0]
assert re.search(r"Gemini CLI \(deprecated\) +~/\.gemini/settings\.json +1 ", py_flow[0][1]), py_flow[0]
assert "Running now (best effort): Claude Code, Antigravity CLI, Gemini CLI." in py_flow[1][1], py_flow[1]
assert ("Not started: 2 servers from ./.mcp.json and ./.agents/mcp_config.json, project files"
        in py_flow[14][1]), py_flow[14]
assert re.search(r"Antigravity CLI +~/\.gemini/config/mcp_config\.json +0 +0 +0 +-\n", py_flow[14][1]), py_flow[14]

# Each launcher reads what the other wrote: status sees the other launcher's file as the same
# version (by its marker or VERSION line, without running it), and unwrap --all undoes it.
for first, second in ((PY, [binary]), ([binary], PY)):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(os.path.realpath(tmp))
        admin_home(root)
        admin_env_of[root] = admin_env(root)
        original = files(root)
        assert admin_run(first, root, ["setup", "--yes", "--no-warm"])[0] == 0
        doc = json.loads(admin_run(second, root, ["status", "--json"])[1])
        states = {s["name"]: (s["state"], s["launcher"] and s["launcher"]["state"])
                  for c in doc["configs"] for s in c["servers"]}
        assert {k: v for k, v in states.items() if v[0] == "wrapped"} == {
            k: ("wrapped", "same") for k in ("fake", "snow \u2603", "nested", "cx", "agy", "gem", "vs", "projsrv",
                                             "agyproj")}, states
        rc, out, _ = admin_run(second, root, ["unwrap", "--all"])
        assert rc == 0 and "Unwrapped 9 servers in 7 files." in out, out
        back = files(root)
        for rel, (data, mode) in original.items():
            if rel.endswith(".toml") or rel.endswith(".yaml") or "zed" in rel or "cursor" in rel:
                assert back[rel] == (data, mode), rel
            else:
                assert json.loads(back[rel][0]) == json.loads(data), rel

# Help, option errors and the cat: the same bytes from both launchers. Help carries the still cat
# on any output; status on a terminal shows it moving (TERM=xterm) or still (TERM=dumb).
from term import FRAMES, STATIC, animation, run_term  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    root = Path(os.path.realpath(tmp))
    (root / "home").mkdir()
    env = {"HOME": str(root / "home"), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TERM": "xterm",
           "SLEEPY_MCP_CACHE": str(root / "cache"), "XDG_CACHE_HOME": str(root / "xdg")}
    errors = [["--help"], ["-h"], [], ["setup", "--yes=1"], ["status", "--json=yes"], ["--bogus"], ["--no_cache"],
              ["--name"], ["--"], ["--", ""], ["--idle-stop", "soon"], ["--start-timeout", "0"], ["--env", "x"],
              ["--cache-key-env", "a=b"], ["status", "--yes"], ["setup", "extra"]]
    said = {}
    for launch in (PY, [binary]):
        said[launch[0]] = []
        for a in errors:
            p = subprocess.run(launch + a, capture_output=True, env=env, stdin=subprocess.DEVNULL, timeout=30)
            said[launch[0]].append((p.returncode, p.stdout, p.stderr))
    for a, x, y in zip(errors, said[PY[0]], said[binary]):
        assert x == y, ("help or option error differs", a, x, y)
    assert said[binary][0][2].startswith(STATIC + b"sleepy-mcp [options]"), said[binary][0]
    assert said[binary][3] == (2, b"", b"sleepy-mcp: unexpected value\n"), said[binary][3]
    shown = {}
    for launch in (PY, [binary]):
        for term in ("xterm", "dumb"):
            r = run_term(launch + ["status"], dict(env, TERM=term), cwd=str(root))
            assert r.status == 0, r.out
            text = r.out
            for self_path in SELVES[tuple(launch)]:
                text = text.replace(self_path.encode(), b"<SELF>")
            shown[(launch[0], term)] = text
    for term, top in (("xterm", animation() + b"\n"), ("dumb", STATIC)):
        assert shown[(PY[0], term)] == shown[(binary, term)], (term, shown[(PY[0], term)], shown[(binary, term)])
        assert shown[(binary, term)].startswith(top + b"sleepy-mcp "), shown[(binary, term)][:400]
    assert len(FRAMES) == 8

print("PASS differential wire and shared cache in both directions (legacy, 2026-07-28, pi rejection, timed-out probe,"
      " mixed-era sessions in both orders, reserved keys, numeric extremes and wrap/unwrap round trips;"
      " setup, status and unwrap --all output and edits, and each launcher's status and unwrap --all of the other's wrap;"
      " help, option errors and the still and moving cat)")
