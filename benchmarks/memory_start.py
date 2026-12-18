#!/usr/bin/env python3
"""Measure what idle stdio MCP servers really cost, with and without sleepy-mcp.

Linux only, Python 3 standard library only. See README.md in this directory.

For every server it launches the command the way a client config does (for
example `npx -y @modelcontextprotocol/server-memory`), speaks MCP over stdio
(initialize, notifications/initialized, tools/list) and records:

* the time from spawn to a complete tools/list response;
* the memory of the WHOLE process tree started by that command, ~3 s after
  the handshake (RSS, PSS, USS and swapped PSS, summed over every process);
* the latency of one tools/call and the tree memory ~3 s after it.

It then does the same through sleepy-mcp with a warm cache, where the
handshake and tools/list are answered from the cache and the server is only
started by the tools/call.

The harness makes itself a child subreaper (prctl PR_SET_CHILD_SUBREAPER), so
every process the launched command creates, including re-parented
grandchildren, stays a descendant of the harness and is counted and cleaned
up. Only PIDs that descend from the harness are ever signalled.

Usage:
    python3 memory_start.py --sleepy /path/to/sleepy-mcp --runs 5 \
        --out results.json --md results.md
    python3 memory_start.py --render results.json --md results.md
"""

import argparse
import ctypes
import http.server
import json
import os
import platform
import queue
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "memory-start-bench", "version": "1"}
MIB = 1024 * 1024
SCHEMA_VERSION = 1


# --------------------------------------------------------------------------
# Server definitions
# --------------------------------------------------------------------------

def server_specs(tmp, port):
    """Launch commands as they appear in typical client configs."""
    fs_root = os.path.join(tmp, "fs-root")
    os.makedirs(fs_root, exist_ok=True)
    with open(os.path.join(fs_root, "hello.txt"), "w") as f:
        f.write("hello\n")
    return [
        {
            "id": "everything",
            "label": "server-everything (npx)",
            "launcher": "npx",
            "argv": ["npx", "-y", "@modelcontextprotocol/server-everything"],
            "call": {"name": "echo", "arguments": {"message": "hi"}},
        },
        {
            "id": "filesystem",
            "label": "server-filesystem (npx)",
            "launcher": "npx",
            "argv": ["npx", "-y", "@modelcontextprotocol/server-filesystem", fs_root],
            "call": {"name": "list_allowed_directories", "arguments": {}},
        },
        {
            "id": "memory",
            "label": "server-memory (npx)",
            "launcher": "npx",
            "argv": ["npx", "-y", "@modelcontextprotocol/server-memory"],
            "call": {"name": "read_graph", "arguments": {}},
        },
        {
            "id": "playwright",
            "label": "@playwright/mcp (npx)",
            "launcher": "npx",
            "argv": ["npx", "-y", "@playwright/mcp@latest"],
            # browser_close with no browser open: a real, successful call that
            # does not launch a browser. Measures "server started on demand".
            "call": {"name": "browser_close", "arguments": {}},
            "call_note": "browser_close with no page open: starts the server, not a browser",
            # Direct runs only: then open the (headless, no DISPLAY) browser.
            "browser_call": {"name": "browser_tabs", "arguments": {"action": "list"}},
        },
        {
            "id": "chrome-devtools",
            "label": "chrome-devtools-mcp (npx)",
            "launcher": "npx",
            "argv": ["npx", "-y", "chrome-devtools-mcp@latest"],
            "call": {"name": "navigate_page", "arguments": {}},
            "call_note": "invalid arguments on purpose: starts the server, not Chrome",
        },
        {
            "id": "time-uvx",
            "label": "mcp-server-time (uvx)",
            "launcher": "uvx",
            "argv": ["uvx", "mcp-server-time"],
            "call": {"name": "get_current_time", "arguments": {"timezone": "UTC"}},
        },
        {
            "id": "mcp-remote",
            "label": "mcp-remote bridge (npx) to a local HTTP server",
            "launcher": "npx",
            "argv": ["npx", "-y", "mcp-remote", "http://127.0.0.1:%d/mcp" % port],
            "call": {"name": "echo", "arguments": {"message": "hi"}},
            "note": "fake Streamable-HTTP server runs inside the harness process and is not counted",
        },
    ]


# --------------------------------------------------------------------------
# Fake Streamable-HTTP MCP server (for mcp-remote)
# --------------------------------------------------------------------------

HTTP_LOG = []


class FakeMCP(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body=None, headers=None):
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if body is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if data:
            self.wfile.write(data)

    def do_GET(self):
        HTTP_LOG.append(("GET", self.path, None))
        if self.path.startswith("/mcp"):
            self._send(405, headers={"Allow": "POST, DELETE"})
        else:
            self._send(404)

    def do_DELETE(self):
        HTTP_LOG.append(("DELETE", self.path, None))
        self._send(204)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        if not self.path.startswith("/mcp"):
            HTTP_LOG.append(("POST", self.path, None))
            self._send(404)
            return
        try:
            msg = json.loads(raw)
        except ValueError:
            self._send(400)
            return
        batch = msg if isinstance(msg, list) else [msg]
        out = []
        for m in batch:
            HTTP_LOG.append(("POST", self.path, m.get("method")))
            if "id" not in m or m.get("method") is None:
                continue
            method = m["method"]
            if method == "initialize":
                pv = (m.get("params") or {}).get("protocolVersion", PROTOCOL_VERSION)
                res = {
                    "protocolVersion": pv,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "fake-http-mcp", "version": "0.0.1"},
                }
            elif method == "tools/list":
                res = {"tools": [{
                    "name": "echo",
                    "description": "Echo a message",
                    "inputSchema": {"type": "object",
                                    "properties": {"message": {"type": "string"}},
                                    "required": ["message"]},
                }]}
            elif method == "tools/call":
                args = (m.get("params") or {}).get("arguments") or {}
                res = {"content": [{"type": "text", "text": str(args.get("message", ""))}]}
            elif method == "ping":
                res = {}
            else:
                out.append({"jsonrpc": "2.0", "id": m["id"],
                            "error": {"code": -32601, "message": "not found"}})
                continue
            out.append({"jsonrpc": "2.0", "id": m["id"], "result": res})
        if not out:
            self._send(202)
            return
        body = out if isinstance(msg, list) else out[0]
        self._send(200, body, {"Mcp-Session-Id": "bench-session"})


def start_fake_http():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeMCP)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


# --------------------------------------------------------------------------
# /proc helpers
# --------------------------------------------------------------------------

def set_subreaper():
    libc = ctypes.CDLL(None, use_errno=True)
    PR_SET_CHILD_SUBREAPER = 36
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_CHILD_SUBREAPER) failed")


def _stat(pid):
    with open("/proc/%d/stat" % pid) as f:
        s = f.read()
    rest = s.rsplit(")", 1)[1].split()
    return rest[0], int(rest[1])  # state, ppid


def descendants(root):
    """All live (non-zombie) descendants of root, not including root."""
    kids = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        pid = int(d)
        try:
            state, ppid = _stat(pid)
        except (OSError, IndexError, ValueError):
            continue
        if state in ("Z", "X"):
            continue
        kids.setdefault(ppid, []).append(pid)
    out, stack = [], [root]
    while stack:
        p = stack.pop()
        for c in kids.get(p, []):
            out.append(c)
            stack.append(c)
    return out


def proc_mem(pid):
    """kB values from smaps_rollup (fallback: status). Returns None if gone."""
    r = {"pid": pid}
    try:
        with open("/proc/%d/comm" % pid) as f:
            r["comm"] = f.read().strip()
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
        r["cmdline"] = cmd[:160]
    except OSError:
        return None
    try:
        with open("/proc/%d/smaps_rollup" % pid) as f:
            vals = {}
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[0].endswith(":") and parts[1].isdigit():
                    vals[parts[0][:-1]] = int(parts[1])
        r["rss_kb"] = vals.get("Rss", 0)
        r["pss_kb"] = vals.get("Pss", 0)
        r["uss_kb"] = vals.get("Private_Clean", 0) + vals.get("Private_Dirty", 0)
        r["swap_pss_kb"] = vals.get("SwapPss", 0)
        r["smaps"] = True
    except OSError:
        try:
            with open("/proc/%d/status" % pid) as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        r["rss_kb"] = int(line.split()[1])
        except OSError:
            return None
        r.update(pss_kb=None, uss_kb=None, swap_pss_kb=None, smaps=False)
    return r


def tree_mem(root):
    procs = [m for m in (proc_mem(p) for p in descendants(root)) if m]

    def tot(k):
        vals = [p[k] for p in procs]
        if any(v is None for v in vals):
            return None
        return round(sum(vals) / 1024.0, 2)

    return {
        "processes": len(procs),
        "rss_mib": tot("rss_kb"),
        "pss_mib": tot("pss_kb"),
        "uss_mib": tot("uss_kb"),
        "swap_pss_mib": tot("swap_pss_kb"),
        "tree": [{"comm": p["comm"], "cmdline": p["cmdline"],
                  "rss_mib": round(p["rss_kb"] / 1024.0, 2),
                  "pss_mib": None if p["pss_kb"] is None else round(p["pss_kb"] / 1024.0, 2)}
                 for p in procs],
    }


def reap():
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def kill_everything_we_started(grace=2.0):
    """Signal only descendants of this harness (all were spawned by us)."""
    me = os.getpid()
    for sig in (signal.SIGTERM, signal.SIGKILL):
        pids = descendants(me)
        if not pids:
            break
        for p in pids:
            try:
                os.kill(p, sig)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline and descendants(me):
            reap()
            time.sleep(0.05)
    reap()
    left = descendants(me)
    if left:
        raise RuntimeError("processes survived cleanup: %r" % left)


# --------------------------------------------------------------------------
# Minimal stdio MCP client
# --------------------------------------------------------------------------

class Session:
    def __init__(self, argv, env, cwd, stderr_path):
        self.err = open(stderr_path, "ab")
        self.t0 = time.perf_counter()
        self.proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err,
            env=env, cwd=cwd, start_new_session=True)
        self.q = queue.Queue()
        self.next_id = 0
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        for line in self.proc.stdout:
            self.q.put(line)
        self.q.put(None)

    def send(self, obj):
        self.proc.stdin.write((json.dumps(obj) + "\n").encode())
        self.proc.stdin.flush()

    def request(self, method, params, timeout):
        self.next_id += 1
        rid = self.next_id
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("%s: no response within %ss" % (method, timeout))
            try:
                line = self.q.get(timeout=left)
            except queue.Empty:
                continue
            if line is None:
                raise EOFError("%s: server closed stdout (exit %s)" % (method, self.proc.poll()))
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "method" in msg and "id" in msg:  # server -> client request
                self.send({"jsonrpc": "2.0", "id": msg["id"],
                           "error": {"code": -32601, "message": "not supported"}})
                continue
            if msg.get("id") == rid:
                if "error" in msg and method != "tools/call":
                    raise RuntimeError("%s error: %s" % (method, msg["error"]))
                return msg

    def handshake(self, timeout):
        init = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": CLIENT_INFO}, timeout)
        t_init = time.perf_counter() - self.t0
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools = self.request("tools/list", {}, timeout)
        t_list = time.perf_counter() - self.t0
        return init["result"], tools["result"].get("tools", []), t_init, t_list

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.proc.wait()
        kill_everything_we_started()
        self.err.close()


# --------------------------------------------------------------------------
# Runs
# --------------------------------------------------------------------------

def one_run(argv, env, cwd, logdir, tag, call, idle, timeout, want_call=True, browser_call=None):
    me = os.getpid()
    if descendants(me):
        kill_everything_we_started()
    s = Session(argv, env, cwd, os.path.join(logdir, tag + ".stderr"))
    r = {"ok": False}
    try:
        info, tools, t_init, t_list = s.handshake(timeout)
        si = info.get("serverInfo") or {}
        r.update(initialize_s=round(t_init, 4), handshake_s=round(t_list, 4),
                 server_info={k: si[k] for k in ("name", "title", "version") if k in si}, tool_count=len(tools),
                 tool_names=[t.get("name") for t in tools])
        procs_at_list = len(descendants(me))
        r["processes_at_tools_list"] = procs_at_list
        time.sleep(idle)
        r["idle"] = tree_mem(me)
        if want_call and call:
            t = time.perf_counter()
            resp = s.request("tools/call", {"name": call["name"],
                                            "arguments": call["arguments"]}, timeout)
            r["call_s"] = round(time.perf_counter() - t, 4)
            res = resp.get("result") or {}
            r["call_is_error"] = bool(resp.get("error") or res.get("isError"))
            time.sleep(idle)
            r["after_call"] = tree_mem(me)
        if browser_call:
            t = time.perf_counter()
            s.request("tools/call", {"name": browser_call["name"],
                                     "arguments": browser_call["arguments"]}, timeout)
            r["browser_call_s"] = round(time.perf_counter() - t, 4)
            time.sleep(idle)
            r["after_browser"] = tree_mem(me)
        r["ok"] = True
    except Exception as e:  # recorded, not fatal
        r["error"] = "%s: %s" % (type(e).__name__, e)
    finally:
        s.close()
    return r


def stats(values):
    v = [x for x in values if x is not None]
    if not v:
        return None
    return {"median": round(statistics.median(v), 4), "min": round(min(v), 4),
            "max": round(max(v), 4), "n": len(v), "values": v}


def summarize(runs):
    ok = [r for r in runs if r.get("ok")]
    out = {"runs": len(runs), "ok_runs": len(ok),
           "errors": [r["error"] for r in runs if not r.get("ok")]}
    if not ok:
        return out
    out["initialize_s"] = stats([r["initialize_s"] for r in ok])
    out["handshake_s"] = stats([r["handshake_s"] for r in ok])
    out["processes_at_tools_list"] = stats([r["processes_at_tools_list"] for r in ok])
    for phase in ("idle", "after_call", "after_browser"):
        rs = [r[phase] for r in ok if phase in r]
        if not rs:
            continue
        out[phase] = {k: stats([x[k] for x in rs])
                      for k in ("processes", "rss_mib", "pss_mib", "uss_mib", "swap_pss_mib")}
        # the run closest to the median PSS (or RSS) as an example tree
        key = "pss_mib" if rs[0]["pss_mib"] is not None else "rss_mib"
        med = statistics.median([x[key] for x in rs])
        out[phase]["example_tree"] = min(rs, key=lambda x: abs(x[key] - med))["tree"]
    for k in ("call_s", "browser_call_s"):
        vals = [r[k] for r in ok if k in r]
        if vals:
            out[k] = stats(vals)
    flags = [r["call_is_error"] for r in ok if "call_is_error" in r]
    if flags:
        out["call_returned_error"] = any(flags)
    return out


def concurrent_copies(argv, env, cwd, logdir, tag, k, idle, timeout):
    """k independent copies at once (like k agent sessions): total tree memory."""
    me = os.getpid()
    sessions = []
    res = {"copies": k}
    try:
        for i in range(k):
            sessions.append(Session(argv, env, cwd, os.path.join(logdir, "%s-%d.stderr" % (tag, i))))
        for s in sessions:
            s.handshake(timeout)
        time.sleep(idle)
        m = tree_mem(me)
        res.update({key: m[key] for key in ("processes", "rss_mib", "pss_mib", "uss_mib", "swap_pss_mib")})
        if m["pss_mib"] is not None:
            res["pss_per_copy_mib"] = round(m["pss_mib"] / k, 2)
        res["rss_per_copy_mib"] = round(m["rss_mib"] / k, 2)
        res["ok"] = True
    except Exception as e:
        res["ok"] = False
        res["error"] = "%s: %s" % (type(e).__name__, e)
    finally:
        for s in sessions:
            try:
                s.close()
            except Exception:
                pass
        kill_everything_we_started()
    return res


# --------------------------------------------------------------------------
# Multi-agent arithmetic
# --------------------------------------------------------------------------

def multi_agent(results, n_servers=8, sessions=(1, 5, 10, 20), call_fracs=(0.0, 0.1, 0.25, 1.0)):
    servers = [s for s in results["servers"] if s["direct"].get("idle")]
    if not servers:
        return None
    per = {s["id"]: s["direct"]["idle"]["pss_mib"]["median"] for s in servers
           if s["direct"]["idle"].get("pss_mib")}
    per_rss = {s["id"]: s["direct"]["idle"]["rss_mib"]["median"] for s in servers}
    sl = [s["sleepy"]["idle"]["pss_mib"]["median"] for s in servers
          if s.get("sleepy", {}).get("idle", {}).get("pss_mib")]
    sl_rss = [s["sleepy"]["idle"]["rss_mib"]["median"] for s in servers
              if s.get("sleepy", {}).get("idle")]
    conc = [s["concurrent"]["direct"]["pss_per_copy_mib"] for s in servers
            if s.get("concurrent", {}).get("direct", {}).get("ok")]
    typical_conc = statistics.median(conc) if conc else None
    typical = statistics.median(per.values())
    typical_rss = statistics.median(per_rss.values())
    sleepy_idle = statistics.median(sl) if sl else None
    sleepy_idle_rss = statistics.median(sl_rss) if sl_rss else None
    rows = []
    for S in sessions:
        row = {"sessions": S, "servers": n_servers,
               "direct_pss_mib": round(n_servers * S * typical, 1),
               "direct_rss_sum_mib": round(n_servers * S * typical_rss, 1)}
        if typical_conc is not None:
            row["direct_pss_mib_shared"] = round(n_servers * S * (typical if S == 1 else typical_conc), 1)
        if sleepy_idle is not None:
            for f in call_fracs:
                row["sleepy_pss_mib_call_frac_%g" % f] = round(
                    n_servers * S * (sleepy_idle + f * typical), 1)
        rows.append(row)
    return {
        "formula": "direct = N x S x per_server_tree; sleepy = N x S x (sleepy_idle + f x per_server_tree)",
        "per_server_tree_pss_mib": round(typical, 2),
        "per_server_tree_rss_mib": round(typical_rss, 2),
        "per_server_tree_pss_mib_concurrent": typical_conc,
        "per_server_choice": "median over the measured servers of each server's median idle tree PSS (RSS for the rss column)",
        "per_server_by_id_pss_mib": per,
        "sleepy_idle_pss_mib": sleepy_idle,
        "sleepy_idle_rss_mib": sleepy_idle_rss,
        "call_fractions": list(call_fracs),
        "rows": rows,
        "assumptions": [
            "every session (main agent or subagent) launches its own copy of every configured stdio server",
            "f = fraction of (session, server) pairs where the session calls at least one tool on that server; that copy then costs a full server tree on top of the launcher",
            "direct_pss_mib assumes every copy costs a single copy's PSS; direct_pss_mib_shared uses the measured per-copy PSS of 5 concurrent copies (shared library and binary pages split between copies), which is the better estimate for S > 1",
            "per-server cost is the median measured server; a config with playwright/chrome-devtools-style servers costs more",
        ],
    }


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------

def fmt(st, unit="", nd=1):
    if not st:
        return "n/a"
    return "%.*f%s (%.*f-%.*f)" % (nd, st["median"], unit, nd, st["min"], nd, st["max"])


def render_md(res):
    L = []
    h = res["host"]
    L.append("# Idle cost of stdio MCP servers, with and without sleepy-mcp\n")
    L.append("Generated %s by `memory_start.py` on %s, %s CPUs, %.1f GiB RAM, kernel %s; "
             "node %s, npm %s, %s, %s. %d runs per cell; values are "
             "**median (min-max)**. Memory in MiB, time in seconds.\n" % (
                 res["generated_at"], h["machine"], h["cpus"], h["mem_total_gib"], h["kernel"],
                 h["node"], h["npm"], h["uv"], h["sleepy_version"], res["method"]["runs"]))
    if h.get("at_start"):
        L.append("The machine was not idle: load average %s at start and %s at end, %d MiB available, "
                 "%d MiB of swap in use by other processes.\n" % (
                     h["at_start"]["loadavg"], h["at_end"]["loadavg"], h["at_start"]["mem_available_mib"],
                     h["at_start"]["swap_used_mib"]))
    L.append("Tree = the launched command and every descendant (for `npx -y pkg` with npm 12: the `npm exec` "
             "process plus the node server; other npm versions may add an `sh`). "
             "PSS splits shared pages between the processes that map them, so it adds up; "
             "RSS counts shared pages in full in every process. Measured %.0f s after the handshake.\n"
             % res["method"]["idle_wait_s"])
    L.append("## Started directly (as the client config launches it)\n")
    L.append("| Server | version | procs | tree PSS | tree RSS (sum) | tree USS | spawn to tools/list (s) |")
    L.append("| --- | --- | --- | --- | --- | --- | --- |")
    for s in res["servers"]:
        d = s["direct"]
        if not d.get("idle"):
            L.append("| %s | - | failed: %s | | | | |" % (s["label"], "; ".join(d.get("errors", []))[:120]))
            continue
        si = s.get("server_info") or {}
        L.append("| %s | %s %s | %d | %s | %s | %s | %s |" % (
            s["label"], si.get("name", ""), si.get("version", ""),
            d["idle"]["processes"]["median"], fmt(d["idle"]["pss_mib"]), fmt(d["idle"]["rss_mib"]),
            fmt(d["idle"]["uss_mib"]), fmt(d["handshake_s"], nd=2)))
    L.append("\n### Where the tree's memory goes (the run nearest the median)\n")
    L.append("| Server | process | RSS | PSS |")
    L.append("| --- | --- | --- | --- |")
    for s in res["servers"]:
        for p in (s["direct"].get("idle") or {}).get("example_tree", []):
            L.append("| %s | `%s` | %.1f | %.1f |" % (s["label"], p["comm"], p["rss_mib"], p["pss_mib"] or 0))
    L.append("\n## Through sleepy-mcp, warm cache\n")
    L.append("| Server | idle procs | idle PSS | idle RSS | spawn to tools/list (s) | first tools/call (s, starts server) | tree PSS after call | tree RSS after call |")
    L.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for s in res["servers"]:
        z = s.get("sleepy") or {}
        if not z.get("idle"):
            L.append("| %s | failed: %s | | | | | | |" % (s["label"], "; ".join(z.get("errors", []))[:120]))
            continue
        ac = z.get("after_call") or {}
        L.append("| %s | %d | %s | %s | %s | %s | %s | %s |" % (
            s["label"], z["idle"]["processes"]["median"], fmt(z["idle"]["pss_mib"], nd=2),
            fmt(z["idle"]["rss_mib"], nd=2), fmt(z["handshake_s"], nd=3), fmt(z.get("call_s"), nd=2),
            fmt(ac.get("pss_mib")), fmt(ac.get("rss_mib"))))
    br = [s for s in res["servers"] if s["direct"].get("after_browser")]
    if br:
        L.append("\n## After a browser is opened (direct runs, headless, one blank tab)\n")
        L.append("| Server | tool | procs | tree PSS | tree RSS (sum) | call time (s) |")
        L.append("| --- | --- | --- | --- | --- | --- |")
        for s in br:
            b = s["direct"]["after_browser"]
            L.append("| %s | %s | %d | %s | %s | %s |" % (
                s["label"], s["browser_call"]["name"], b["processes"]["median"], fmt(b["pss_mib"]),
                fmt(b["rss_mib"]), fmt(s["direct"].get("browser_call_s"), nd=2)))
    L.append("\n## Native URL entries (reasoned, not measured)\n")
    L.append("A `type: http` / `url` entry starts no local process, so it adds nothing to the process "
             "trees above. The client still connects at session start: it sends initialize and "
             "tools/list over HTTP (and runs OAuth discovery when the server asks for it), keeps the "
             "tool schemas in its own heap, and does this once per session, so S sessions open S "
             "connections to the remote server. That costs network round-trips at startup, not "
             "resident server memory on this machine.\n")
    cc = [s for s in res["servers"] if s.get("concurrent")]
    if cc:
        L.append("\n## Several copies at once (one per agent session)\n")
        L.append("| Launch | copies | total PSS | PSS per copy | total RSS (sum) | single-copy PSS (median) |")
        L.append("| --- | --- | --- | --- | --- | --- |")
        for s in cc:
            for kind in ("direct", "sleepy"):
                c = s["concurrent"].get(kind)
                if not c:
                    continue
                if not c.get("ok"):
                    L.append("| %s, %s | %d | failed: %s | | | |" % (s["label"], kind, c["copies"], c.get("error", "")[:100]))
                    continue
                single = (s.get(kind) or {}).get("idle", {}).get("pss_mib")
                L.append("| %s, %s | %d | %.1f | %.1f | %.1f | %s |" % (
                    s["label"], kind, c["copies"], c["pss_mib"], c["pss_per_copy_mib"], c["rss_mib"],
                    "%.1f" % single["median"] if single else "n/a"))
    ma = res.get("multi_agent")
    if ma:
        L.append("\n## Multi-agent arithmetic (computed, not measured)\n")
        L.append("Per-server tree: %.1f MiB PSS (%.1f MiB RSS sum), the median over the servers above. "
                 "sleepy-mcp idle: %.2f MiB PSS. %s.\n" % (
                     ma["per_server_tree_pss_mib"], ma["per_server_tree_rss_mib"],
                     ma["sleepy_idle_pss_mib"] or 0, ma["formula"]))
        fr = ma["call_fractions"]
        L.append("Shared-page column: S > 1 uses the measured per-copy PSS of 5 concurrent copies "
                 "(%.1f MiB).\n" % (ma.get("per_server_tree_pss_mib_concurrent") or 0))
        L.append("| servers x sessions | direct (PSS) | direct (PSS, shared pages) | direct (RSS sum) | " +
                 " | ".join("sleepy, f=%g" % f for f in fr) + " |")
        L.append("| --- | --- | --- | --- | " + " | ".join("---" for _ in fr) + " |")
        for r in ma["rows"]:
            L.append("| %d x %d | %s | %s | %s | %s |" % (
                r["servers"], r["sessions"], gib(r["direct_pss_mib"]), gib(r.get("direct_pss_mib_shared")),
                gib(r["direct_rss_sum_mib"]),
                " | ".join(gib(r.get("sleepy_pss_mib_call_frac_%g" % f)) for f in fr)))
        L.append("\nAssumptions: " + "; ".join(ma["assumptions"]) + ".\n")
    if res.get("mcp_remote_http_log"):
        L.append("\nRequests the fake HTTP server saw from mcp-remote (method, path, JSON-RPC method, count): " +
                 ", ".join("%s %s %s x%d" % tuple(x) for x in res["mcp_remote_http_log"]) + "\n")
    return "\n".join(L) + "\n"


def gib(mib):
    if mib is None:
        return "n/a"
    return "%.2f GiB" % (mib / 1024.0) if mib >= 1024 else "%.0f MiB" % mib


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def scrub(res, tmp=None, sleepy=None):
    """Replace the sleepy-mcp path, temp dir and home directory in recorded paths."""
    text = json.dumps(res)
    if sleepy:
        text = text.replace(sleepy, "sleepy-mcp")
    if tmp:
        text = text.replace(tmp, "$BENCH_TMP")
    home = os.path.expanduser("~")
    if home and home != "/":
        text = text.replace(home, "~")
    return json.loads(text)


def load_snapshot():
    """Background load: other processes kept running during the benchmark."""
    with open("/proc/loadavg") as f:
        la = [float(x) for x in f.read().split()[:3]]
    mi = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":")
            mi[k] = int(v.split()[0])
    return {"loadavg": la, "mem_available_mib": mi["MemAvailable"] // 1024,
            "swap_used_mib": (mi["SwapTotal"] - mi["SwapFree"]) // 1024}


def cmd_version(argv, env):
    try:
        return subprocess.run(argv, env=env, capture_output=True, text=True,
                              timeout=30).stdout.strip().splitlines()[-1]
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--sleepy", help="path to the sleepy-mcp binary")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--idle", type=float, default=3.0, help="seconds to wait before sampling memory")
    ap.add_argument("--timeout", type=float, default=180.0)
    ap.add_argument("--only", help="comma-separated server ids")
    ap.add_argument("--concurrent", type=int, default=5, help="copies for the concurrency test (0 = skip)")
    ap.add_argument("--cache-dir", default=os.path.expanduser("~/.cache/sleepy-release/bench-cache"),
                    help="persistent HOME/npm/uv caches for the launched servers")
    ap.add_argument("--path", default="/usr/bin:/bin", help="PATH for launched servers")
    ap.add_argument("--out", default="results.json")
    ap.add_argument("--md", default=None)
    ap.add_argument("--render", help="recompute multi_agent from an existing results JSON, write it to --out "
                    "(if different) and render --md; runs nothing")
    a = ap.parse_args()

    if a.render:
        with open(a.render) as f:
            res = json.load(f)
        res["multi_agent"] = multi_agent(res)
        res = scrub(res)
        if a.out and os.path.abspath(a.out) != os.path.abspath(a.render):
            with open(a.out, "w") as f:
                json.dump(res, f, indent=1)
        with open(a.md or "results.md", "w") as f:
            f.write(render_md(res))
        return

    if not a.sleepy:
        ap.error("--sleepy is required")
    set_subreaper()
    tmp = tempfile.mkdtemp(prefix="mcp-bench-")
    srv = start_fake_http()
    port = srv.server_address[1]
    cache = a.cache_dir
    home = os.path.join(cache, "home")
    for d in ("home", "npm", "uv", "xdg-cache", "xdg-config", "xdg-data", "mcp-auth"):
        os.makedirs(os.path.join(cache, d), exist_ok=True)
    env = {
        "PATH": a.path,
        "HOME": home,
        "USER": os.environ.get("USER", "bench"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "TMPDIR": tmp,
        "npm_config_cache": os.path.join(cache, "npm"),
        "UV_CACHE_DIR": os.path.join(cache, "uv"),
        "UV_TOOL_DIR": os.path.join(cache, "uv-tools"),
        "XDG_CACHE_HOME": os.path.join(cache, "xdg-cache"),
        "XDG_CONFIG_HOME": os.path.join(cache, "xdg-config"),
        "XDG_DATA_HOME": os.path.join(cache, "xdg-data"),
        "MCP_REMOTE_CONFIG_DIR": os.path.join(cache, "mcp-auth"),
        "SLEEPY_MCP_CACHE": os.path.join(tmp, "sleepy-cache"),
    }
    logdir = os.path.join(tmp, "logs")
    os.makedirs(logdir)
    cwd = os.path.join(tmp, "cwd")
    os.makedirs(cwd)

    with open("/proc/meminfo") as f:
        memtotal = int(f.readline().split()[1])
    res = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "host": {
            "machine": platform.machine(), "kernel": platform.release(),
            "cpus": os.cpu_count(), "mem_total_gib": round(memtotal / 1024.0 / 1024.0, 1),
            "node": cmd_version(["node", "--version"], env),
            "npm": cmd_version(["npm", "--version"], env),
            "uv": cmd_version(["uv", "--version"], env),
            "sleepy_version": cmd_version([a.sleepy, "--version"], env),
            "python": platform.python_version(),
            "at_start": load_snapshot(),
        },
        "method": {
            "runs": a.runs, "idle_wait_s": a.idle, "protocol_version": PROTOCOL_VERSION,
            "memory_units": "MiB (2^20 bytes)", "time_units": "seconds",
            "memory_source": "/proc/<pid>/smaps_rollup summed over the launched process tree",
            "warmup": "one untimed run per server (direct, then through sleepy-mcp) fills npx/uvx caches and the sleepy-mcp cache",
        },
        "servers": [],
    }

    specs = server_specs(tmp, port)
    if a.only:
        keep = set(a.only.split(","))
        specs = [s for s in specs if s["id"] in keep]
    try:
        for spec in specs:
            sid = spec["id"]
            entry = {k: spec[k] for k in ("id", "label", "launcher", "argv", "call") if k in spec}
            for k in ("call_note", "note", "browser_call"):
                if k in spec:
                    entry[k] = spec[k]
            print("== %s" % sid, file=sys.stderr, flush=True)
            # warm-up: package caches
            w = one_run(spec["argv"], env, cwd, logdir, sid + "-warm", spec["call"], 0.5, 600, want_call=False)
            entry["warmup_direct"] = {k: w.get(k) for k in ("ok", "error", "handshake_s")}
            if not w.get("ok"):
                print("   warm-up failed: %s" % w.get("error"), file=sys.stderr, flush=True)
                entry["direct"] = summarize([w])
                res["servers"].append(entry)
                continue
            entry["server_info"] = w.get("server_info")
            entry["tool_count"] = w.get("tool_count")
            entry["tool_names"] = w.get("tool_names")
            runs = []
            for i in range(a.runs):
                r = one_run(spec["argv"], env, cwd, logdir, "%s-direct-%d" % (sid, i),
                            spec["call"], a.idle, a.timeout, browser_call=spec.get("browser_call"))
                print("   direct %d: %s" % (i, short(r)), file=sys.stderr, flush=True)
                runs.append(r)
            entry["direct"] = summarize(runs)

            sargv = [a.sleepy, "--name", "bench-" + sid, "--"] + spec["argv"]
            w = one_run(sargv, env, cwd, logdir, sid + "-sleepy-warm", spec["call"], 0.5, 600, want_call=False)
            entry["warmup_sleepy"] = {k: w.get(k) for k in ("ok", "error", "handshake_s")}
            runs = []
            for i in range(a.runs):
                r = one_run(sargv, env, cwd, logdir, "%s-sleepy-%d" % (sid, i),
                            spec["call"], a.idle, a.timeout)
                print("   sleepy %d: %s" % (i, short(r)), file=sys.stderr, flush=True)
                runs.append(r)
            entry["sleepy"] = summarize(runs)
            entry["sleepy"]["argv"] = ["sleepy-mcp", "--name", "bench-" + sid, "--"] + spec["argv"]
            entry["sleepy"]["served_from_cache_all_runs"] = all(
                r.get("processes_at_tools_list") == 1 for r in runs if r.get("ok"))

            if a.concurrent > 1:
                entry["concurrent"] = {
                    "direct": concurrent_copies(spec["argv"], env, cwd, logdir, sid + "-conc",
                                                a.concurrent, a.idle, a.timeout),
                    "sleepy": concurrent_copies(sargv, env, cwd, logdir, sid + "-sconc",
                                                a.concurrent, a.idle, a.timeout),
                }
                print("   concurrent: %s" % json.dumps(
                    {k: v.get("pss_mib") for k, v in entry["concurrent"].items()}), file=sys.stderr, flush=True)
            res["servers"].append(entry)
            if sid == "mcp-remote":
                counts = {}
                for x in HTTP_LOG:
                    counts[x] = counts.get(x, 0) + 1
                res["mcp_remote_http_log"] = [list(k) + [v] for k, v in counts.items()]
            # keep partial results on disk as we go
            with open(a.out, "w") as f:
                json.dump(scrub(res, tmp, a.sleepy), f, indent=1)
        res["host"]["at_end"] = load_snapshot()
        res["multi_agent"] = multi_agent(res)
        res = scrub(res, tmp, a.sleepy)
        with open(a.out, "w") as f:
            json.dump(res, f, indent=1)
        if a.md:
            with open(a.md, "w") as f:
                f.write(render_md(res))
    finally:
        try:
            kill_everything_we_started()
        finally:
            srv.shutdown()
            keep_logs = os.environ.get("BENCH_KEEP_LOGS")
            if keep_logs:
                shutil.copytree(logdir, keep_logs, dirs_exist_ok=True)
            shutil.rmtree(tmp, ignore_errors=True)


def short(r):
    if not r.get("ok"):
        return "ERROR " + r.get("error", "")
    i = r["idle"]
    s = "list %.3fs idle %dp pss %.1f rss %.1f" % (r["handshake_s"], i["processes"], i["pss_mib"] or -1, i["rss_mib"])
    if "after_call" in r:
        c = r["after_call"]
        s += " | call %.3fs%s -> %dp pss %.1f rss %.1f" % (
            r["call_s"], " (err)" if r["call_is_error"] else "", c["processes"], c["pss_mib"] or -1, c["rss_mib"])
    return s


if __name__ == "__main__":
    main()
