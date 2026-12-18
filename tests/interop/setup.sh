#!/usr/bin/env bash
set -euo pipefail
: "${SLEEPY_MCP_SDK:?Set SLEEPY_MCP_SDK to an empty absolute scratch directory}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p "$SLEEPY_MCP_SDK"
cd "$SLEEPY_MCP_SDK"
export UV_CACHE_DIR="$PWD/uv-cache" UV_PYTHON_INSTALL_DIR="$PWD/pythons" UV_TOOL_DIR="$PWD/tools"
# npm packages come from the committed lockfile: every transitive package pinned with its integrity hash.
cp "$here/package.json" "$here/package-lock.json" .
npm ci --cache "$PWD/npm-cache" --ignore-scripts --no-fund --no-audit --prefix "$PWD"
# TODO(L8): the Python SDKs below pin only their top-level version. Hash-lock them
# (`uv pip compile --generate-hashes`, then `uv pip install --require-hashes`) from a machine
# with PyPI access; the security-fix pass had no network access to PyPI.
uv venv --python "$(command -v python3)" .venv
uv pip install --python .venv/bin/python mcp==2.3.0
uv venv --python "$(command -v python3)" legacy14
uv pip install --python legacy14/bin/python mcp==1.30.0
uvx --from mcp-server-time==2026.12.5 mcp-server-time --help >/dev/null
