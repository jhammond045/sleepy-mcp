# Optional SDK runs

Use recent Node (24+), npm, Python 3.11+ and uv on POSIX. The setup script installs dependencies into a private scratch directory. It needs network access. The actual test uses local processes, a temporary filesystem root, a stub sampling reply and a declined elicitation. No model key is needed. Inspector uses CLI mode only.

```sh
export SLEEPY_MCP_SDK="$(mktemp -d)"
bash tests/interop/setup.sh
python3 tests/interop/run.py
SLEEPY_MCP_BIN="$PWD/target/release/sleepy-mcp" python3 tests/interop/run.py
```

npm packages install with `npm ci` from `tests/interop/package-lock.json`, which pins every transitive package with its integrity hash; install scripts stay disabled. The Python SDKs pin only their top-level version for now (marked TODO in `setup.sh`). The runner skips when prerequisites are missing. Set `SLEEPY_MCP_REQUIRE_SDK=1` in CI to make an incomplete setup fail. A prepared directory contains Node modules, the current Python client venv, a separate v1 FastMCP venv and an offline uvx cache. The SDK major versions have different server APIs. Remove the scratch directory after testing when you no longer need the tooling.
