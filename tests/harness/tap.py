"""Transparent stdio tap. The inner tap also records server PID and wait status."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

PREFIX = "io.modelcontextprotocol/"


def describe(msg):
    method = msg.get("method")
    frame = {"id": msg.get("id"), "method": method}
    params = msg.get("params") or {}
    meta = params.get("_meta") or {}
    frame["version"] = meta.get(PREFIX + "protocolVersion", params.get("protocolVersion"))
    if method in ("initialize", "server/discover", "subscriptions/listen", "tools/call"):
        frame["params"] = params
    if method == "notifications/subscriptions/acknowledged":
        frame["ack"] = meta.get(PREFIX + "subscriptionId")
    if "error" in msg:
        frame["error"] = msg["error"]
    result = msg.get("result") or {}
    if isinstance(result, dict) and "tools" in result:
        tools = sorted(result["tools"], key=lambda t: t["name"])
        frame["tools"] = [t["name"] for t in tools]
        frame["digest"] = hashlib.sha256(json.dumps(tools, sort_keys=True).encode()).hexdigest()
    return frame


def main():
    side, *argv = sys.argv[1:]
    log = Path(os.environ["HARNESS_LOG"]) / (side + ".jsonl")
    child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def record(**fields):
        with log.open("a") as stream:
            stream.write(json.dumps(dict(t=time.monotonic(), pid=child.pid, **fields)) + "\n")

    record(event="start")
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda s, frame: child.send_signal(s))

    def pump(source, dest, direction):
        try:
            for line in source:
                try:
                    data = json.loads(line)
                    for msg in data if isinstance(data, list) else [data]:
                        record(direction=direction, **describe(msg))
                except (ValueError, AttributeError, TypeError, KeyError):
                    record(direction=direction, invalid=True)
                dest.write(line)
                dest.flush()
        except BrokenPipeError:
            pass
        finally:
            dest.close()

    # Separate file objects avoid interpreter shutdown racing a blocked stdin reader.
    threading.Thread(target=pump, args=(os.fdopen(os.dup(0), "rb"), child.stdin, "in"),
                     daemon=True).start()
    pump(child.stdout, os.fdopen(os.dup(1), "wb"), "out")
    code = child.wait()
    record(event="exit", code=code)
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main())
