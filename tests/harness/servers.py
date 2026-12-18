"""Keep argv identical between launches. The phase belongs in env, outside the cache key."""
from pathlib import Path

WORK = Path("/mnt/work")
PY = ["/usr/bin/python3", "-IB", "/mnt/harness/tap.py"]


def entry(server, phase):
    if server == "everything":
        argv = ["/usr/bin/node", "/mnt/sdk/node_modules/.bin/mcp-server-everything", "stdio"]
    else:
        argv = ["/usr/bin/python3", "-IB", "/mnt/fake_server.py", "--era", server]
    proxy = ["/mnt/bin/sleepy-mcp", "--name", "ev", "--"]
    log = WORK / phase
    return {"command": PY[0], "args": [*PY[1:], "host", *proxy, *PY, "upstream", *argv],
            "env": {"SLEEPY_MCP_CACHE": str(WORK / "cache"), "HARNESS_LOG": str(log),
                    "FAKE_MCP_STARTLOG": str(log / "fake.log")}}
