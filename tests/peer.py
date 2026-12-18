"""Controllable stdio peer. Never signals or inspects unrelated processes."""
import json
import os
import subprocess
import sys
import time

mode = os.environ.get("PEER_MODE") or sys.argv[1]  # PEER_MODE: same cache identity, new behavior
with open(os.environ["STARTS"], "a") as f:
    print(os.getpid(), file=f)
if mode == "tree":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    with open(os.environ["STARTS"], "a") as f:
        print(child.pid, file=f)
if mode == "orphan":  # a grandchild whose parent exits at once: adopted by the nearest subreaper
    subprocess.Popen(["/bin/sh", "-c", "sleep 0.3 & exit 0"]).wait()
if mode == "noise":
    sys.stderr.write("x" * 300000 + "password=hidden\n")
    sys.stdout.buffer.write(b"banner\n42\n\xff\n\r\n")
if mode == "close":
    os.close(1)
    time.sleep(15)
if mode == "stderr":
    sys.stderr.write("check your setup\n")
    sys.exit(1)
if mode == "stall":
    time.sleep(15)
if mode == "hello":
    sys.stderr.write("hello-from-server-stderr\n")
    sys.stderr.flush()
state = {}
changed = bool(os.environ.get("PEER_CHANGED"))  # an upgraded server: same identity, new tools
pending = None
probe = None
subs = {}  # open subscriptions/listen streams: request id -> honored filter
listens = 0
SUB = "io.modelcontextprotocol/subscriptionId"
CAPS = {"tools": {"listChanged": True}}
TTL = {"ttlMs": 0 if mode == "zero" else 60000, "cacheScope": "private" if mode == "private" else "public"}
DISCOVERY = dict(TTL, resultType="complete", supportedVersions=["2026-07-28"], capabilities=CAPS)


def modern(params):
    return isinstance(params.get("_meta"), dict) and "io.modelcontextprotocol/protocolVersion" in params["_meta"]


def send(**msg):
    line = json.dumps(dict(msg, jsonrpc="2.0"), ensure_ascii=False)
    sys.stdout.buffer.write(("\ufeff" if mode == "noise" else "").encode() + line.encode() + b"\r\n")
    sys.stdout.buffer.flush()




def account_mode(method, mid, p):
    """A server whose answers depend on an account selected by `_meta` or its environment."""
    meta = p.get("_meta") if isinstance(p.get("_meta"), dict) else {}
    account = meta.get("example.org/account", os.environ.get("ACCOUNT", "-"))
    with open(os.environ["STARTS"] + ".events", "a") as f:
        print(method, account, file=f)
    if mid is None:
        return
    extra = {"ttlMs": int(os.getenv("PEER_TTL", "0")), "cacheScope": os.getenv("PEER_SCOPE", "private"),
             "resultType": "complete"} if modern(p) else {}
    caps = {"tools": {"listChanged": True}, "prompts": {}, "resources": {"listChanged": True}}
    if method == "initialize" and os.getenv("PEER_INIT_ERROR"):
        send(id=mid, error={"code": int(os.environ["PEER_INIT_ERROR"]), "message": "handshake refused"})
        return
    if method == "initialize":
        result = {"protocolVersion": "2025-11-25", "capabilities": caps, "serverInfo": {"name": "peer", "version": "1"},
                  "instructions": "account:" + account}
    elif method == "server/discover":
        if os.getenv("PEER_DISCOVER_ERROR"):
            client = meta.get("io.modelcontextprotocol/clientInfo", {}).get("name", "-")
            send(id=mid, error={"code": int(os.environ["PEER_DISCOVER_ERROR"]), "message": "profile unavailable",
                                "data": {"client": client}})
            return
        result = dict(extra, supportedVersions=["2026-07-28"], capabilities=caps)
    elif method == "tools/list":
        if os.getenv("PEER_LIST_HANG"):
            return
        time.sleep(float(os.getenv("PEER_LIST_DELAY", "0")))
        if os.getenv("PEER_LIST_ERROR"):
            send(id=mid, error={"code": int(os.environ["PEER_LIST_ERROR"]), "message": "listing refused"})
            return
        result = dict(extra, tools=[{"name": "item", "description": account, "inputSchema": {"type": "object"}}])
    elif method == "prompts/list":
        result = dict(extra, prompts=[{"name": account}])
    elif method == "resources/list":
        result = dict(extra, resources=[{"uri": "acct://" + account, "name": account}])
    elif method == "resources/templates/list":
        result = dict(extra, resourceTemplates=[{"uriTemplate": "acct://" + account + "/{x}", "name": account}])
    elif method == "tools/call":
        result = dict(extra, content=[{"type": "text", "text": "called:" + account}])
    else:
        result = dict(extra)
    send(id=mid, result=result)


ERAS = {"legacy": False, "modern": False}


def eras_mode(method, mid, p):
    """A dual-era server whose listing depends on what this process has already been asked: the
    legacy handshake, or a 2026-era request other than discovery."""
    if mid is None:
        return
    versioned = modern(p)
    if method == "initialize":
        ERAS["legacy"] = True
        result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}, "serverInfo": {"name": "eras", "version": "1"}}
    elif method == "server/discover":
        result = {"supportedVersions": ["2026-07-28"], "capabilities": {"tools": {}}, "ttlMs": 60000,
                  "cacheScope": "public", "resultType": "complete"}
    elif method == "tools/list" and versioned:
        name = "after-legacy" if ERAS["legacy"] else "modern"
        ERAS["modern"] = True
        result = {"tools": [{"name": name, "inputSchema": {"type": "object"}}], "ttlMs": 60000,
                  "cacheScope": "public", "resultType": "complete"}
    elif method == "tools/list":
        name = "after-modern" if ERAS["modern"] else "legacy"
        result = {"tools": [{"name": name, "inputSchema": {"type": "object"}}]}
    else:
        ERAS["modern"] = ERAS["modern"] or versioned
        result = {}
    send(id=mid, result=result)


answers = []  # in "reverse" mode: what the client answered to this peer's own requests
for line in sys.stdin.buffer:
    m = json.loads(line)
    if mode == "reverse" and (isinstance(m, list) or ("method" not in m and "id" in m)):
        answers += m if isinstance(m, list) else [m]
        continue
    method = m.get("method")
    mid = m.get("id")
    p = m.get("params", {})
    if mode in ("account", "eras"):
        if method:
            (account_mode if mode == "account" else eras_mode)(method, mid, p if isinstance(p, dict) else {})
        continue
    if method == "initialize":
        if mode == "overlap" and probe is not None:
            send(id=probe, result=DISCOVERY)
            probe = None
        if os.environ.get("PEER_MODERN_ONLY"):  # what server-everything says after 2026 traffic
            send(id=mid, error={"code": -32022, "message": "Unsupported protocol version: " + p.get("protocolVersion", ""),
                                "data": {"supported": json.loads(os.getenv("PEER_SUPPORTED", '["2026-07-28"]'))}})
            continue
        if mode == "reject":
            send(id=mid, error={"code": -32042, "message": "unsupported", "data": [1, 2]})
            continue
        if mode == "ask":
            send(id=0, method="roots/list")
            assert json.loads(sys.stdin.buffer.readline())["result"]["roots"] == []
        if mode == "slow":
            time.sleep(.25)
        send(id=mid, result={"protocolVersion": "2025-11-25", "capabilities": {"tools": {"listChanged": True}},
                             "serverInfo": {"name": "peer", "version": "1"},
                             "instructions": p["clientInfo"]["name"] + ":" + os.getenv("PROFILE", "")})
    elif method == "server/discover":
        if mode in ("overlap", "after_list"):  # hold the reply until a specific legacy request
            probe = mid
            continue
        if mode in ("legacy", "slowexit"):
            send(id=mid, error={"code": -32601, "message": "no discover"})
            continue
        if mode == "legacy32602":
            send(id=mid, error={"code": -32602, "message": "Invalid request parameters", "data": "before init"})
            continue
        if mode == "ignore_discover":
            continue
        if mode == "slow_discover":  # answers after the client gave up on its probe
            time.sleep(.6)
        send(id=mid, result=DISCOVERY)
    elif method == "fds":  # descriptors this server inherited
        send(id=mid, result={"fds": sorted(int(f) for f in os.listdir("/proc/self/fd") if int(f) > 2)})
    elif method == "emit":  # write the given messages (as one batch if asked), then answer
        if p.get("batch"):
            print(json.dumps(p["messages"]), flush=True)
        else:
            for msg in p["messages"]:
                print(json.dumps(msg), flush=True)
        send(id=mid, result={})
    elif method == "answers":
        send(id=mid, result={"answers": answers})
    elif method == "nearid":  # an echo that is close to, but not exactly, the request's integer id
        sys.stdout.buffer.write(('{"jsonrpc":"2.0","id":%s.0000000000000001,"result":{}}\n' % json.dumps(mid)).encode())
        sys.stdout.buffer.flush()
    elif method == "subscriptions/listen" and os.environ.get("PEER_NOACK"):
        subs[mid] = {}  # never acknowledged
    elif method == "subscriptions/listen":
        listens += 1
        meta = {SUB: mid}
        # Like the TypeScript SDK: acknowledge the requested types the capabilities can deliver.
        want = p.get("notifications") if isinstance(p.get("notifications"), dict) else {}
        honored = {"toolsListChanged": True} if want.get("toolsListChanged") is True else {}
        if os.environ.get("PEER_ACK_PAD"):  # an acknowledged filter of this many extra bytes
            honored["pad"] = "x" * int(os.environ["PEER_ACK_PAD"])
        send(method="notifications/subscriptions/acknowledged", params={"notifications": honored, "_meta": meta})
        if p.get("end"):  # stdio: the server ends the stream by cancelling the listen request
            send(method="notifications/cancelled", params={"requestId": mid, "reason": "shutting down"})
            continue
        if p.get("finish"):  # a graceful end: one event, then the listen result
            send(method="notifications/tools/list_changed", params={"_meta": meta})
            send(id=mid, result={"_meta": meta, "resultType": "complete"})
            continue
        subs[mid] = honored  # a real stream stays open until either side ends it
    elif method == "tools/list":
        if mode == "burst" and not changed:  # like server-everything 2.4.1 registering its tools
            changed = True
            for _ in range(4):
                send(method="notifications/tools/list_changed")
        extra = dict(TTL, resultType="complete") if modern(p) else {}
        if mode == "list_error":
            send(id=mid, error={"code": -32603, "message": "listing failed"})
        elif mode == "pages" and "cursor" not in p:
            send(id=mid, result=dict(extra, tools=[], nextCursor="next", _meta={"page": 1}))
        else:
            send(id=mid, result=dict(extra, tools=[{"name": "new" if changed else "old",
                                                    "inputSchema": {"type": "object"}}], _meta={"page": 2}))
    elif method == "prompts/list" and mode == "unrelated_change":
        send(method="notifications/tools/list_changed")
        send(id=mid, result={"prompts": [{"name": "still-valid"}]})
    elif method == "change":
        changed = True
        if modern(p):  # 2026-07-28: only on the streams that asked for it
            for sid, honored in subs.items():
                if honored.get("toolsListChanged"):
                    send(method="notifications/tools/list_changed", params={"_meta": {SUB: sid}})
        else:
            send(method="notifications/tools/list_changed")
        send(id=mid, result={})
    elif method == "ask_batch":
        print(json.dumps([{"jsonrpc": "2.0", "id": i, "method": "roots/list"} for i in (7, 8)]), flush=True)
        replies = json.loads(sys.stdin.buffer.readline())
        send(id=mid, result={"ids": sorted(item["id"] for item in replies)})
    elif method == "bigids":  # requests to the client with long string ids
        for i in range(p["n"]):
            send(id="r%d-%s" % (i, "x" * p["size"]), method="roots/list")
        send(id=mid, result={})
    elif method == "ask":
        send(id="orig", method="sampling/createMessage", params={})
        send(method="notifications/cancelled", params={"requestId": "orig"})
        send(id=mid, result={})
    elif method == "hang":
        pending = mid
        send(method="notifications/progress", params={"progressToken": "p", "progress": 1})
    elif method == "notifications/cancelled":
        state["cancelled"] = p.get("requestId") == pending
        if subs.pop(p.get("requestId"), None) is not None:
            state["listen_cancelled"] = p.get("requestId")
    elif method == "resources/subscribe" and p.get("uri") == "bad":
        send(id=mid, error={"code": -32602, "message": "bad subscription"})
    elif method in ("logging/setLevel", "resources/subscribe", "resources/unsubscribe"):
        state[method] = p
        if method == "resources/subscribe" and os.environ.get("PEER_SUBSCRIBE_LOG"):
            with open(os.environ["PEER_SUBSCRIBE_LOG"], "a") as f:
                f.write("%s %d\n" % (p.get("uri"), len(json.dumps(p))))
        send(id=mid, result={})
    elif method == "state":
        if mode == "after_list" and probe is not None:
            send(id=probe, result=DISCOVERY)
            probe = None
        send(id=mid, result=dict(state, listens=listens, subs=list(subs)))
    elif method == "die":
        sys.exit(0)
    elif method == "commas":
        send(id=mid, result={"content": [{"type": "text", "text": ",".join(["a"] * 1500000)}]})
    elif method == "dupkey":
        sys.stdout.buffer.write(('{"jsonrpc":"2.0","id":%s,"result":{"k":1,"k":2}}\n' % json.dumps(mid)).encode())
        sys.stdout.buffer.flush()
    elif method == "floatid":
        sys.stdout.buffer.write(('{"jsonrpc":"2.0","id":%s.0,"result":{"float":true}}\n' % json.dumps(mid)).encode())
        sys.stdout.buffer.flush()
    elif method == "flood":
        for i in range(p.get("n", 20000)):
            sys.stdout.buffer.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/message",
                                                "params": {"level": "info", "data": i}}).encode() + b"\n")
        send(id=mid, result={"flooded": p.get("n", 20000)})
    elif method == "block":
        time.sleep(30)
    elif method == "big":  # a response much larger than its request
        send(id=mid, result={"blob": "x" * p.get("n", 1024)})
    elif method == "env":
        send(id=mid, result={"cwd": os.getcwd(), "v": os.getenv("X"), "empty": os.getenv("EMPTY"),
                             "args": sys.argv[2:]})
    elif method == "tools/call" and p.get("name") in ("text", "failing"):
        result = dict({"content": [{"type": "text", "text": "hi"}]}, **({"isError": True} if p["name"] == "failing" else {}))
        send(id=mid, result=dict(result, resultType="complete") if modern(p) else result)
    elif mid is not None and method:
        extra = {"streams": len(subs)} if method == "tools/call" and modern(p) else {}  # open when called
        send(id=mid, result=dict(extra, echo=method, params=p))
    elif method:
        state[method] = p

if mode == "slowexit":
    time.sleep(1.0)
    with open(os.environ["STARTS"] + ".flushed", "w") as f:
        f.write("flushed")
if os.environ.get("PEER_LINGER"):  # ignores stdin EOF for a while
    time.sleep(float(os.environ["PEER_LINGER"]))
