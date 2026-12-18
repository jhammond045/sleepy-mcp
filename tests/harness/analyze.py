"""Score from both wire logs and real host output, never from the mock decision alone."""
from collections import Counter
import json
import re


def result_lines(result):
    """Host wrappers differ. Require an exact line of text from an actual tool result."""
    if isinstance(result, list):
        for block in result:
            yield from result_lines(block)
    elif isinstance(result, dict):
        yield from result_lines(result.get("output", result.get("text")))
    elif isinstance(result, str):
        yield from result.splitlines()


def lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def profile(msg):
    p = msg["params"].copy()
    if msg["method"] == "server/discover":
        meta = p.get("_meta", {})
        p = {k: meta.get("io.modelcontextprotocol/" + k)
             for k in ("protocolVersion", "clientInfo", "clientCapabilities")}
    if isinstance(p.get("clientInfo"), dict):
        p["clientInfo"] = {k: v for k, v in p["clientInfo"].items() if k != "version"}
    return p


def session(log, cfg, status, adapter):
    phase = log.name
    wire = lines(log / "host.jsonl")
    server = lines(log / "upstream.jsonl")
    mock = lines(log / "mock.jsonl")
    stdout = (log / "stdout").read_text(errors="replace")
    sent = [f for f in wire if f.get("direction") == "in" and f.get("method")]
    received = [f for f in wire if f.get("direction") == "out"]
    methods = [f["method"] for f in sent]
    starts = [f["pid"] for f in server if f.get("event") == "start"]
    exits = [f for f in server if f.get("event") == "exit"]
    calls = [f for f in server if f.get("direction") == "in" and f.get("method") == "tools/call"]
    listens = [m["id"] for m in sent if m["method"] == "subscriptions/listen"]
    acks = [m.get("ack") for m in received if m.get("method") == "notifications/subscriptions/acknowledged"]
    listings = [m for m in received if "tools" in m]
    everything = cfg["server"] == "everything"
    expected = "Echo: sleepy-check-42" if everything else "echo:sleepy-check-42"
    echo = any(expected in result_lines(json.loads(line)) for m in mock
               for line in m.get("result", "").splitlines())
    offered = sorted({name for m in mock for name in m.get("tools", [])
                      if re.search(r"(^|[^a-z0-9])echo$", name.lower())})
    errors = []
    if not status["canary_ok"]:
        errors.append("real-home bypass")
    if any(f.get("invalid") for f in wire + server):
        errors.append("invalid frame")
    if status["host_exit"] is None:
        errors.append("host timeout")
    elif status["host_exit"] != 0:
        errors.append(f"host exit {status['host_exit']}")
    if status["strays"] or Counter(starts) != Counter(f["pid"] for f in exits if f["code"] == 0):
        errors.append("unclean shutdown")
    if cfg["server"] != "everything":
        path = log / "fake.log"
        pids = [int(s.split()[1]) for s in path.read_text().splitlines()
                if s.startswith("start ")] if path.exists() else []
        if Counter(starts) != Counter(pids):
            errors.append("recorder mismatch")
    wanted = int(phase != "warm")
    if len(starts) != wanted:
        errors.append(f"starts {len(starts)} (expected {wanted})")
    if len(calls) != int(phase == "call") or methods.count("tools/call") != len(calls):
        errors.append("call count")
    for frame in calls:
        p = frame["params"]
        arguments = {"message" if everything else "text": "sleepy-check-42"}
        if p.get("name") != "echo" or p.get("arguments") != arguments:
            errors.append("unexpected upstream tool or arguments")
    if not listings or "echo" not in listings[-1]["tools"]:
        errors.append("missing echo listing")
    if cfg["tier"] == "session" and cfg["host"] in ("claude", "pi", "agy") and any(
            m["method"] == "tools/list" and m["version"] == "2026-07-28" for m in sent) and not listens:
        errors.append("missing listen")
    if listens != acks or len(listens) > 1:
        errors.append("listen acknowledgement")
    if cfg["tier"] == "connect":
        if "echo" not in stdout:
            errors.append("no echo in host listing")
    elif phase == "call":
        if not echo or "SLEEPY-DONE" not in adapter.final_text(stdout):
            errors.append("missing echo result or final answer")
    elif not mock or "OK" not in adapter.final_text(stdout):
        errors.append("missing mock answer")
    versions = {m["version"] for m in sent if m["method"] == "tools/list"}
    era = ("2026" if "2026-07-28" in versions else "legacy") if versions else "none"
    if cfg["tier"] == "session" and not offered:
        errors.append("echo not offered to model")
    handshake = [m for m in sent if m["method"] in ("initialize", "server/discover")]
    probe = [m["method"] for m in handshake]
    first = wire[0]["t"] if wire else 0
    return dict(status, starts=len(starts), server_exits=[e["code"] for e in exits],
                methods=methods, era=era, listens=len(listens), acks=len(acks),
                profiles=[profile(m) for m in handshake], probe=probe, offered=offered,
                lists=[(m["method"], round(m["t"] - first, 4)) for m in sent if m["method"].endswith("/list")],
                pings=[m["version"] for m in sent if m["method"] == "ping"],
                upstream_methods=[m["method"] for m in server if m.get("direction") == "in" and m.get("method")],
                tools=sorted({m["digest"] for m in listings}), upstream_calls=len(calls),
                tool_result_ok=echo, errors=errors)


def compare(cfg, sessions):
    errors = [f"{k}: {error}" for k, s in sessions.items() for error in s["errors"]]
    cold, warm = sessions["cold"], sessions["warm"]
    if cold["tools"] != warm["tools"]:
        errors.append("tools differ")
    if cold["offered"] != warm["offered"]:
        errors.append("model echo names differ")
    return dict(cfg, sessions=sessions, profile_churn=cold["profiles"] != warm["profiles"],
                errors=errors)


def reanalyze(root):
    """Recompute scores from immutable run logs, without launching anything."""
    import hashlib
    import importlib
    report = json.loads((root / "summary.json").read_text())
    if report["launcher"] != hashlib.sha256((root / "bin/sleepy-mcp").read_bytes()).hexdigest():
        raise ValueError("launcher differs from run")
    for index, row in enumerate(report["cases"]):
        case = root / row["id"]
        cfg = json.loads((case / "case.json").read_text())
        if cfg["host"] not in ("claude", "codex", "pi", "gemini", "agy"):
            raise ValueError("unknown host")
        adapter = importlib.import_module("adapters." + cfg["host"]).Adapter()
        sessions = {}
        for phase in row["sessions"]:
            log = case / phase
            sessions[phase] = session(log, cfg, json.loads((log / "status.json").read_text()), adapter)
        report["cases"][index] = compare(cfg, sessions)
    return report


if __name__ == "__main__":
    from pathlib import Path
    import sys
    print(json.dumps(reanalyze(Path(sys.argv[1])), indent=2))
