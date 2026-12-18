"""Optional SDK matrix. See tests/interop/README.md for isolated setup."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

here = Path(__file__).resolve().parent
root = Path(os.environ.get("SLEEPY_MCP_SDK", here / ".sdk")).resolve()
node = root / "node_modules/.bin"
py = root / ".venv/bin/python"
legacy = root / "legacy14/bin/python"
launcher = os.getenv("SLEEPY_MCP_BIN", str(here.parents[1] / "python/sleepy_mcp.py"))
if not (py.exists() and legacy.exists() and (node / "mcp-server-everything").exists()
        and (node / "mcp-server-filesystem").exists() and (node / "mcp-inspector").exists()
        and shutil.which("node") and shutil.which("uvx")):
    print("SKIP SDK matrix (set SLEEPY_MCP_SDK to a prepared directory)")
    sys.exit(1 if os.getenv("SLEEPY_MCP_REQUIRE_SDK") else 0)

with tempfile.TemporaryDirectory() as tmp:
    cases = {}
    for label, cmd, tool, args in [
        ("everything", [str(node / "mcp-server-everything")], "echo", {"message": "hello"}),
        ("filesystem", [str(node / "mcp-server-filesystem"), tmp], "list_allowed_directories", {}),
        ("FastMCP", [str(legacy), str(here / "fast.py")], "echo", {"message": "hello"}),
        ("time", [shutil.which("uvx"), "--offline", "--from", "mcp-server-time==2026.12.5", "mcp-server-time"], "get_current_time", {"timezone": "UTC"}),
    ]:
        cases[label] = {"command": launcher, "args": ["--name", label, "--", *cmd], "name": tool, "input": args}
    local = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TMPDIR") if key in os.environ}
    env = dict(local, HOME=tmp, XDG_CACHE_HOME=tmp, SDK=str(root), CASES=json.dumps(cases),
               SLEEPY_MCP_CACHE=tmp + "/cache", UV_TOOL_DIR=tmp + "/tools", UV_PYTHON_DOWNLOADS="never")
    env.update(UV_CACHE_DIR=str(root / "uv-cache"), UV_PYTHON_INSTALL_DIR=str(root / "pythons"))
    preflight = subprocess.run(cases["time"]["args"][3:] + ["--help"], env=env, capture_output=True, timeout=15)
    if preflight.returncode:
        print("SKIP offline uvx dependency missing", preflight.stderr.decode()[:500])
        sys.exit(1 if os.getenv("SLEEPY_MCP_REQUIRE_SDK") else 0)
    for cmd in [["node", here / "client.mjs"], [py, here / "client.py"]]:
        subprocess.run(cmd, env=env, timeout=100, check=True)
    config = Path(tmp) / "inspector.json"
    config.write_text(json.dumps({"mcpServers": {"example": {
        "command": launcher, "args": cases["everything"]["args"], "env": {"SLEEPY_MCP_CACHE": tmp + "/cache"}
    }}}))
    res = subprocess.run([node / "mcp-inspector", "--cli", "--config", config, "--server", "example",
                          "--method", "tools/list"], env=env, capture_output=True, text=True, timeout=50)
    assert res.returncode == 0 and "echo" in res.stdout, (res.stderr, res.stdout[:500])
    print("PASS Inspector CLI tools/list")
