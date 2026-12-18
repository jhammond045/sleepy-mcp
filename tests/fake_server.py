#!/usr/bin/env python3
"""A minimal MCP server for testing sleepy_mcp: echo/slow/ask_client tools, a listChanged notification, exit-on-demand.

--era legacy (default) speaks only the initialize handshake (2025-11-25 and earlier).
--era modern speaks only 2026-07-28: per-request _meta, server/discover, subscriptions/listen, and an
  UnsupportedProtocolVersion error for initialize. Every result says ttlMs 0 and cacheScope private, the
  least cacheable answer a server can give.
--era dual speaks both, like the TypeScript SDK 2.x reference servers: a legacy initialize is accepted only
  before any 2026-era traffic other than server/discover.
"""
import json, os, sys, time
open(os.environ["FAKE_MCP_STARTLOG"], "a").write("start %d\n" % os.getpid()) if os.environ.get("FAKE_MCP_STARTLOG") else None
ERA = sys.argv[sys.argv.index("--era") + 1] if "--era" in sys.argv else "legacy"
VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
SUB_ID = "io.modelcontextprotocol/subscriptionId"
TOOLS = [{"name": "echo", "description": "echo", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
         {"name": "ask_client", "description": "asks client for roots", "inputSchema": {"type": "object"}},
         {"name": "die", "description": "exit now", "inputSchema": {"type": "object"}}]
def send(m): sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()
pending_ask = None
subs = {}  # open subscriptions/listen streams: request id -> honored filter
legacy_open = ERA != "modern"  # dual era: closed by the first 2026 request other than server/discover

def modern(m):
    meta = (m.get("params") or {}).get("_meta")
    return isinstance(meta, dict) and isinstance(meta.get(VERSION_KEY), str)

def modern_reply(mid, result):
    send({"jsonrpc": "2.0", "id": mid, "result": dict(result, resultType="complete",
                                                       _meta={"io.modelcontextprotocol/serverInfo": {"name": "fake", "version": "1"}})})

for line in sys.stdin:
    m = json.loads(line)
    meth, mid = m.get("method"), m.get("id")
    if ERA != "legacy" and modern(m):
        if meth != "server/discover":
            legacy_open = False
        p = m["params"]
        if meth == "server/discover":
            modern_reply(mid, {"supportedVersions": ["2026-07-28"], "capabilities": {"tools": {"listChanged": True}},
                               "instructions": "fake instructions", "ttlMs": 0, "cacheScope": "private"})
        elif meth == "tools/list":
            modern_reply(mid, {"tools": TOOLS, "ttlMs": 0, "cacheScope": "private"})
        elif meth == "subscriptions/listen":
            want = p.get("notifications") if isinstance(p.get("notifications"), dict) else {}
            subs[mid] = {"toolsListChanged": True} if want.get("toolsListChanged") is True else {}
            send({"jsonrpc": "2.0", "method": "notifications/subscriptions/acknowledged",
                  "params": {"notifications": subs[mid], "_meta": {SUB_ID: mid}}})
        elif meth == "tools/call" and p.get("name") == "echo":
            modern_reply(mid, {"content": [{"type": "text", "text": "echo:" + str(p.get("arguments", {}).get("text"))}]})
        elif meth == "tools/call" and p.get("name") == "die":
            sys.stderr.write("fake: dying on request\n"); sys.exit(3)
        elif mid is not None:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "no " + str(meth)}})
        continue
    if meth == "notifications/cancelled":
        subs.pop((m.get("params") or {}).get("requestId"), None)
    elif meth == "initialize":
        if not legacy_open:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32022, "message": "Unsupported protocol version",
                                                         "data": {"supported": ["2026-07-28"],
                                                                  "requested": m["params"].get("protocolVersion")}}})
            continue
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": m["params"]["protocolVersion"],
              "capabilities": {"tools": {"listChanged": True}}, "serverInfo": {"name": "fake", "version": "1"},
              "instructions": "fake instructions"}})
    elif meth == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
    elif meth in ("resources/subscribe", "resources/unsubscribe"):
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif meth == "tools/call":
        n = m["params"]["name"]
        if n == "echo":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "echo:" + str(m["params"].get("arguments", {}).get("text"))}]}})
        elif n == "ask_client":
            pending_ask = mid
            send({"jsonrpc": "2.0", "id": 77, "method": "roots/list"})
        elif n == "die":
            sys.stderr.write("fake: dying on request\n"); sys.exit(3)
    elif mid == 77 and "result" in m:
        send({"jsonrpc": "2.0", "id": pending_ask, "result": {"content": [{"type": "text", "text": "roots:" + json.dumps(m["result"])}]}})
    elif mid is not None and meth:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "no " + meth}})
