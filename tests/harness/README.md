# Real CLI coverage on Linux

These are opt-in integration tests. Five real CLIs run against a stdlib HTTP model on loopback. No external model, login, key, copied user configuration or browser is involved. See the [first matrix](../../docs/COMPATIBILITY.md) and [review](../../docs/history/REVIEW-harness-m1.md). A red row is useful evidence. The full matrix deliberately includes incompatible pairs.

## Prepare

Use an unprivileged Linux account with bubblewrap, user/PID/network namespaces, Python 3.10+ at `/usr/bin/python3`, and Node 24+ at `/usr/bin/node`. Use the CLI installations in [versions.json](versions.json). The tested layouts are a Claude executable, npm packages for Codex and Gemini, the system pi wrapper and the native Antigravity CLI (`agy`) from Google's installer (`~/.local/bin/agy`). The runner finds these commands on PATH. It exposes the selected executable or package read-only. A separate npm prefix with the four npm CLIs under `node_modules/.bin` can be selected with `SLEEPY_HARNESS_TOOLS`; `agy` is still taken from PATH. This alternative layout is for the draft workflow and has not been calibrated, and the draft workflow does not install `agy` yet. agy updates itself in place, and a run stops when an installed version differs from its pin; after an update, measure again and change the pin.

Use the [interop setup](../interop/README.md) outside the checkout, or install just the one SDK fixture into its own private prefix. Only setup needs network access.

```sh
umask 077
root="$HOME/.cache/sleepy-mcp-harness"
export SLEEPY_MCP_SDK="$root/tools/sdk"
mkdir -p "$SLEEPY_MCP_SDK" "$root/tmp"
export TMPDIR="$root/tmp"
npm install --prefix "$SLEEPY_MCP_SDK" --cache "$root/tools/npm-cache" \
  --ignore-scripts --no-audit --no-fund @modelcontextprotocol/server-everything@2.4.1
export CARGO_TARGET_DIR="$HOME/.cache/sleepy-mcp-build"
mise exec rust@stable -- cargo build --release --locked -j2
export SLEEPY_MCP_BIN="$CARGO_TARGET_DIR/release/sleepy-mcp"
export SLEEPY_HARNESS_REQUIRE=1
```

Omit `SLEEPY_MCP_BIN` to exercise the Python launcher. Without `SLEEPY_HARNESS_REQUIRE=1`, missing dependencies cause a skip. A version mismatch fails before running that host. The disabled [weekly draft](../../.github/workflows/harness.yml) uses `--track-latest` to record new CLI versions and fail on drift without updating pins. The SDK version always has to match.

## Run

```sh
python3 -B tests/harness/test_mockmodel.py
python3 -B tests/harness/test_analyze.py
python3 -B tests/harness/test_isolation.py
python3 -B tests/harness/run.py --harness claude,codex --server dual --repeat 1
python3 -B tests/harness/run.py --report "$root/matrix.json"
python3 -B tests/harness/report.py "$root/matrix.json"
python3 -B tests/harness/report.py --fingerprint pi "$root/matrix.json"
python3 -B tests/harness/run.py --harness pi,gemini --tier connect --repeat 1
python3 -B tests/harness/run.py --harness pi --pi-2026 --server modern,dual,everything
python3 -B tests/harness/run.py --harness agy --repeat 5
```

The default is five fresh repetitions of the session tier for each host and each of `legacy,dual,modern,everything`. Each repetition gets a new private host home, project and cache. Three separate invocations share those directories, in order. The two-session connect tier has a separate cache and uses `pi mcp list --json` or `gemini mcp list`. Gemini checks connectivity without listing tools, so it fails the strict listing criterion. agy has no connect tier: `agy mcp list` prints the configuration without starting a server. pi uses only built-in MCP with direct exposure. The forced revision is diagnostic and is separate from default negotiation.

agy runs in Gemini API key mode, the only one without a Google sign-in: `modelProvider: "gemini"` in `~/.gemini/antigravity-cli/settings.json`, a dummy `GEMINI_API_KEY` and `GOOGLE_GEMINI_BASE_URL` at the mock. It runs with `-p --no-server` (an embedded language server, no shared daemon) and `AGY_CLI_DISABLE_AUTO_UPDATE=true`. agy names MCP tools in its system prompt and offers them through `call_mcp_tool`. The mock acts as a model would: it reads the tool's schema file with `read_file`, then calls `call_mcp_tool` with arguments from that schema.

The [fingerprints](fingerprints/) retain observed method order, profile keys, era, listen acknowledgements, start counts, echo and errors for each default session pattern. `notifications/roots/list_changed` is left out of the method order, because agy sends it at varying points. The draft compares these with the CLI output, including the known failures (two among the first four hosts, and agy with Everything). Review a difference alongside the raw traces before updating a pin or fingerprint.

Every invocation, including version checks, is serialized by the same `flock`. Set `SLEEPY_HARNESS_PAUSE_FILE` to a path to refuse new launches while it exists. The runner uses nice level 10, a 120 s host process deadline (lower with `--timeout`), six seconds for descendants to exit and a 15 min budget per host. Host commands run in their own sessions. Detached processes are visible to the PID namespace check. Namespace teardown removes survivors. Tests never search for or signal a process by name.

The runner passes an environment allowlist, mounts the root and fixtures read-only, covers the account home with empty tmpfs, hides runtime sockets and uses private PID, IPC and network namespaces. Only loopback is available. The relocated HOME, XDG paths, TMPDIR and cache are under `/mnt/work`. An inotify watch catches even transient writes to the masked account home. A failed namespace check or canary stops the run. There is no unsandboxed fallback. The mock uses only dummy strings for keys. `--real HOST` is gated by `SLEEPY_HARNESS_REAL=1` and still refuses to run. No credential handling is implemented.

## Score and diagnose

* Cold text must start one real server, warm text zero, warm echo one. The host must see the same tools cold and warm. Tool schemas are hashed after sorting by name. Each active listen needs exactly one acknowledgement with the host's ID.
* The echo must reach the server once with `sleepy-check-42`. The model must receive the matching tool-result text and the CLI must finish with `SLEEPY-DONE`. A successful process exit or a plausible assistant reply alone cannot pass.
* Every host and recorded server must exit cleanly with no remaining processes. Profile differences are reported separately. No direct session, idle dwell or failure injection is included in the headline counts.

The first printed path is the private run directory. It holds the launcher copy, its SHA-256 in `summary.json`, exact version output and per-case logs. Each phase contains `host.jsonl` (host to launcher), `upstream.jsonl` (launcher to server), `mock.jsonl`, stdout, stderr and sandbox status when available. The inner wire tap records the server PID and exit status. The fake independently logs the same PID. Both taps relay frames unchanged. A direction of `in` points toward the server. Model logs exclude headers and prompt bodies. Keep raw logs private. Only summary paths under the harness root are accepted for `--report`.

To recheck scores after changing the analyzer, run `python3 -B tests/harness/analyze.py "$run" > "$root/rescored.json"` with the printed run directory as `$run`. Pass one or more summaries to `report.py` to aggregate all observed start patterns. Full profiles, methods, list timings, call counts and failures remain in the JSON. A changed launcher digest or missing log file warrants inspection. Runs are retained for diagnosis. Delete only your own completed run directories when done.
