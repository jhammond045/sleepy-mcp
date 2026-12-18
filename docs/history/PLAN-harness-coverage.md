# Plan: isolated real-harness coverage

This is a plan. Nothing in it is implemented yet. It extends the host evidence in [COMPATIBILITY.md](../COMPATIBILITY.md). Today only Claude Code and Codex have been run for real, by hand, in the [second](REVIEW-opus-5-5.md), [third](REVIEW-opus-5-5-r3.md) and [slow discovery](REVIEW-gpt-6.3-r2.md) reviews. The plan adds a repeatable, isolated runner, covers Gemini CLI and pi first, and then covers the other common hosts.

Labels used throughout:

* **[V]** Verified during planning (2026-12-17) on this machine. Either I ran it (`--help` and `--version` only, sandbox probes with no harness session, `npm view`, `gh release view`) or I read the installed code or docs. Appendix A lists what was run.
* **[R]** Reasoned from public docs, search results, other harnesses or general knowledge. Each [R] item must be checked by the first run of its adapter.

No harness session or model call was started while writing this plan. Nothing was built, and no real config directory was read or written.

## 1. Summary

* **Runner.** Add `tests/harness/` with one adapter file per host, plus shared pieces:
  * a recorder and a wire tap,
  * a deterministic mock model server (`mockmodel.py`),
  * a bubblewrap sandbox profile.

  Each case runs three host sessions against one empty `SLEEPY_MCP_CACHE`: cold without a call, warm without a call, and warm with one tool call. Every session runs inside its own sandbox.
* **Isolation is enforced, not hoped for.** Each case runs under `bwrap` with these properties:
  * The real home directory is replaced by an empty tmpfs, so `~/.claude*`, `~/.codex*`, `~/.gemini*`, `~/.pi`, `~/.cursor`, `~/.config` and the rest are invisible.
  * The root filesystem is read-only.
  * There is no D-Bus or keyring socket.
  * The PID namespace is private. Its teardown kills anything left behind, and nothing is ever killed by name.
  * For mock runs the network namespace is private and only loopback works.

  The tmpfs home also acts as a canary. A host that ignores `$HOME` writes there, and the case fails. **[V]** These sandbox properties worked unprivileged on this machine (Appendix A).
* **Credentials: mock first.** A single stdlib Python server speaks four wire APIs: Anthropic Messages, OpenAI Responses, OpenAI Chat Completions and the Gemini REST API. It emits a scripted call to `echo` when the prompt asks for one. It also records the tool result the host sends back, which proves the result was correct end to end. Most important hosts can be pointed at it: Claude Code, Codex, Gemini CLI, pi, Copilot CLI, OpenCode, Goose, Crush, Qwen Code, Continue and probably Cline. Hosts with proprietary backends (Cursor CLI, Amp and Kiro) need real keys and are gated behind an environment variable.
* **Model-free tier.** Several hosts can connect to MCP servers without a model:
  * `pi mcp list` **[V docs]**
  * `gemini mcp list` **[V code]**
  * `claude mcp get` **[V help]**
  * `cursor-agent mcp list-tools` **[V help]**

  These give start counts and handshake traces before the mock exists.
* **First deliverable (about one day).** pi and Gemini CLI connect-tier rows in the matrix, with no credentials and no mock.

## 2. Pass criteria and terms

A **start** is one launch of the real server: one `start` line in `FAKE_MCP_STARTLOG`, or in the recorder log for real servers. A **case** is one host version, one server and one era variant. A case runs these sessions in order, sharing one `SLEEPY_MCP_CACHE` and one sandboxed host home:

| Session | Prompt | Required result |
| --- | --- | --- |
| S0 direct (optional, diagnostic) | text only | Host works with the server without sleepy-mcp. Records how often the host itself starts the server. |
| S1 cold | text only | Exactly 1 start. The host exits 0. |
| S2 warm, no call | text only | 0 starts. No live server at any point. The host saw the same tool list as S1. |
| S3 warm + call | "call echo" | Exactly 1 start. Exactly one upstream `tools/call`. The mock log shows the tool result text: `echo:sleepy-check-42` from the fake server or `Echo: sleepy-check-42` from server-everything. The host's final output contains `SLEEPY-DONE`. |

The connect tier (§6) uses the host's own MCP list command. It requires 1 start cold and 0 starts warm, with a listing that contains `echo`.

**Every session must also meet these conditions:**

* **Clean shutdown.** After the host exits, no process of the case remains in the sandbox PID namespace within 6 s. That covers sleepy-mcp's 2 s EOF grace plus 2 s TERM grace, with margin. The server's exit is logged.
* **Isolation canary.** The tmpfs home is still empty, and nothing was written outside `/mnt/work` and `/tmp`.
* **Runtime cap.** 120 s per session, 15 min per host. A session past its cap fails, and the namespace teardown kills it.
* **2026-era hosts with a listen stream.** Exactly one acknowledgement per session reaches the host, as in [REVIEW-opus-5-5-r3.md](REVIEW-opus-5-5-r3.md).
* **Profile stability.** The initialize or probe parameters in S1 and S2 are identical apart from `clientInfo.version` and the `_meta` keys sleepy-mcp already ignores. If they differ, the case is not failed outright. The row is marked "profile churn" and the difference is reported. See E4 in §10.

Real-credential runs are not deterministic. If the model never calls the tool, the run is *inconclusive*, not failed. It is retried at most twice, each retry with a fresh cache.

## 3. Ranked hosts

User-base signals are approximate:
* JetBrains research (Aug 2026): Claude Code 39 % adoption, Copilot 21 %, OpenCode 7 %.
* Other trackers put Cursor at about 18 to 19 %.
* No reliable figures exist for the CLIs of Gemini, Codex, Goose, Crush, Qwen, Amp, Kiro or pi. **[R]**

Cost ratings:
* **A:** installed here and can use the mock.
* **B:** needs an npm or binary install into the tools prefix, and can use the mock.
* **C:** needs real credentials.
* **D:** GUI only.

| Rank | Host | Users | Headless driver | Model-free connect | Mock API | Cost | Priority |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | Claude Code 2.1.348 (npm has 2.1.351) | Highest | `claude -p` **[V]** | `claude mcp get` **[V help]** | Anthropic | A | P0 calibration (known 1/0/1) |
| 2 | VS Code agent mode / Copilot Chat | Highest by installs | none. Extension test host under `xvfb-run` **[V present]**, calling `vscode.lm.invokeTool` | the same extension test, no model **[R]** | not needed | D (scriptable) | P1, optional |
| 3 | Cursor CLI 2026.12.10 | High (IDE) | `cursor-agent -p --force --approve-mcps --trust` **[V help]** | `cursor-agent mcp list-tools ev` **[V help]** | none, proprietary endpoint | A+C | P1, gated |
| 4 | GitHub Copilot CLI (npm 1.0.128) | High | `copilot -p … --allow-all-tools` **[R]** | none known | OpenAI-compatible via BYOK (`COPILOT_PROVIDER_*`, `COPILOT_OFFLINE=true`) **[R docs]** | B | P1 |
| 5 | Codex CLI 0.177.4 (npm 0.178.0) | High | `codex exec` **[V]** | none (`codex mcp list` only prints config) **[R]** | OpenAI Responses (`wire_api = "chat"` is no longer supported **[V strings]**) | A | P0 calibration (known 1/0/1) |
| 6 | Gemini CLI 0.73.0 (npm 0.74.0) | High | `gemini -p` **[V]** | `gemini mcp list` (really connects) **[V code]** | Gemini REST via `GOOGLE_GEMINI_BASE_URL` (the "gateway" auth type) **[V code]** | A | **P0** |
| 7 | OpenCode (GitHub v2.6.1; npm `opencode-ai` stuck at 1.19.6) **[V]** | Medium (7 %) | `opencode run` **[R]** | `opencode mcp list` **[R]** | OpenAI-compatible custom provider **[R docs]** | B | P1 |
| 8 | Cline CLI (npm `cline` 3.0.77) | Medium | `cline -y "…"` **[R docs]** | `cline mcp …` **[R]** | probably OpenAI-compatible **[R]** | B | P2 |
| 9 | Goose 1.64.0 | Medium | `goose run -t … --no-session` **[R]** | none | OpenAI via `OPENAI_HOST` **[R docs]** | B | P2 |
| 10 | Qwen Code (npm 0.30.6, a Gemini CLI fork) | Medium | `qwen -p` **[R]** | `qwen mcp list` **[R]** | OpenAI via `OPENAI_BASE_URL` **[R]** | B | P2 |
| 11 | Crush 1.1.0 | Low to medium | `crush run -q -y` **[R docs]** | none | `openai-compat` provider **[R]** | B | P2 |
| 12 | Kiro CLI | Low to medium | `kiro-cli chat --no-interactive --trust-all-tools` **[R docs]** | none | none, proprietary (`KIRO_API_KEY`) | C | P2, gated |
| 13 | Amp | Low | `amp -x` **[R]** | none | none, proprietary (`AMP_API_KEY`) | C | P2, gated |
| 14 | pi 1.10.0 (distribution package) | Low, but the maintainer uses it | `pi -p` **[V]** | `pi mcp list --json` **[V docs]** | OpenAI Chat via `models.json` `baseUrl` **[V docs]** | A | **P0** |
| 15 | Continue CLI (npm 1.5.47, unchanged since 2026-06) **[V]** | Low and falling | `cn -p --config` **[R docs]** | none | OpenAI `apiBase` **[R]** | B | P3 |

pi is ranked last by user base but is P0: it is installed, cheap to drive, the owner uses it, and it is the third distinct MCP client implementation (§6.4).

**Configuration fixtures only, no runtime:**
* **Claude Desktop:** no official Linux build.
* **Windsurf and Cursor IDE:** GUI only. The Cursor CLI covers Cursor's MCP client. **[R]**
* **Zed:** GUI only.
* **Roo, Kilo:** VS Code extensions. Kilo also ships a CLI (`@kilocode/cli` 7.9.0, an OpenCode fork) and can be added later.

## 4. Isolation design

### 4.1 What must never be touched

* **Real host state.** The user's `~/.claude*`, `~/.codex*`, `~/.gemini*`, `~/.pi`, `~/.cursor`, `~/.copilot`, `~/.qwen`, `~/.kiro`, `~/.cline`, `~/.continue`, `~/.config/{opencode,goose,crush,amp,cursor}` and `~/.local/share/*`. The rule covers reads and writes, including the OS keyring.
* **The synced workspace.** The repo lives in a synced folder. Run directories and secrets must never go there, not even in gitignored paths.
* **`$HOME/.cache/sleepy-mcp-build`.** It belongs to another agent. The runner reads `SLEEPY_MCP_BIN` once and copies that binary into the run directory.
* **Other processes on the machine.** The runner never runs `pkill`/`killall` and never signals anything outside its own namespace.

### 4.2 Layer 1: bubblewrap profile (enforced)

**[V]** The following ran unprivileged here (Appendix A). Run directories live under `${SLEEPY_HARNESS_ROOT:-$HOME/.cache/sleepy-mcp-harness}/<run-id>/<case>/`. That location is outside the synced workspace and outside `/tmp`, because Codex warns when `CODEX_HOME` is under the system temporary directory **[V]**. Inside the sandbox the run directory is mounted at `/mnt/work`.

```sh
bwrap --ro-bind / / \
  --tmpfs "$HOME" --tmpfs /tmp --tmpfs /run/user --tmpfs /dev/shm --tmpfs /mnt \
  --dev /dev --proc /proc --unshare-pid --unshare-net --die-with-parent --new-session \
  --ro-bind "$TOOLS"  /mnt/tools   \   # pinned harness installs, node, SDK servers
  --ro-bind "$REPO"   /mnt/src     \   # tests/ and python/ only (read-only)
  --ro-bind "$RUN/bin" /mnt/bin    \   # copy of SLEEPY_MCP_BIN
  --ro-bind "$HARNESS" /mnt/harness \  # tests/harness scripts
  --bind   "$CASE"    /mnt/work    \
  --tmpfs /etc/claude-code --tmpfs /etc/gemini-cli --tmpfs /etc/codex \   # mask system configs if present
  python3 -I /mnt/harness/inner.py /mnt/work/case.json
```

* **Environment.** The runner builds the environment explicitly with `Popen(env=…)` and never inherits the user's. It contains:
  * `HOME=/mnt/work/home`
  * the four XDG directories under it
  * `TMPDIR=/mnt/work/tmp`
  * `PATH=/mnt/tools/bin:/usr/bin:/bin`
  * `LANG`, and `TERM=dumb`
  * the host variables from §4.3

  It leaves out `DBUS_SESSION_BUS_ADDRESS`, `SSH_AUTH_SOCK`, `DISPLAY`, `WAYLAND_DISPLAY`, `XDG_RUNTIME_DIR`, `GH_TOKEN`, `*_API_KEY`, `NODE_OPTIONS` and `npm_config_*`, except as listed in §5.4.
* **No mise shims.** The runner uses a real node binary (`/usr/bin/node`, or a pinned one in `$TOOLS`). **[V]** Shims in an isolated home wrote `~/.local/state/mise/...`.
* **Network.** `--unshare-net` is used for every mock run. **[V]** Loopback works inside, and an outside fetch failed. Real-credential runs use `--share-net` but keep every other restriction.
* **Bash fallback.** Without bwrap (macOS, or a CI runner without user namespaces), the runner only relocates `HOME` and the per-host variables, adds the case marker of §4.6, and labels rows "isolation: relocated, not enforced". Real-credential mode refuses to run without bwrap.
* **Codex's own sandbox.** Codex may refuse to nest its sandbox inside bwrap. In that case, use `--sandbox danger-full-access` inside the outer sandbox and say so in the row. **[R]**

### 4.3 Layer 2: where each host keeps its state

| Host | Relocation used by the adapter | Evidence |
| --- | --- | --- |
| Claude Code | `CLAUDE_CONFIG_DIR`, `HOME`; `--strict-mcp-config --mcp-config FILE`; `--no-session-persistence`; `DISABLE_AUTOUPDATER=1`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`. `--bare` (never reads keychain or OAuth) is a variant. | [V help, earlier reviews] |
| Codex | `CODEX_HOME`, `HOME`; `--ephemeral`, `--skip-git-repo-check`; `cli_auth_credentials_store = "file"`; `TMPDIR` must not contain `CODEX_HOME` | [V help, strings, warning text] |
| Gemini CLI | `HOME`, `GEMINI_CLI_HOME`, `GEMINI_CLI_SYSTEM_SETTINGS_PATH` and `GEMINI_CLI_SYSTEM_DEFAULTS_PATH` pointing at an empty JSON file, `GEMINI_FORCE_FILE_STORAGE=true`, `GEMINI_CLI_TRUST_WORKSPACE=true`, `GEMINI_CLI_NO_RELAUNCH=true`. It writes `~/.gemini/projects.json` even for `--version`. | [V code, ran] |
| pi | `PI_CODING_AGENT_DIR` or `--agent-dir`, `--no-session`, `PI_OFFLINE=1`, `PI_SKIP_VERSION_CHECK=1`. `--help` alone writes `~/.pi/agent/{auth.json,models-store.json}`. | [V help, docs, ran] |
| Cursor CLI | `HOME` and XDG. `--version` writes `$XDG_CONFIG_HOME/cursor/cli-config.json` and `$XDG_CACHE_HOME/cursor-compile-cache`. MCP config lives in `~/.cursor/mcp.json`. | [V ran, help] |
| Copilot CLI | `COPILOT_HOME`, `--additional-mcp-config @FILE`, `--disable-builtin-mcps`, `COPILOT_OFFLINE=true` | [R docs] |
| OpenCode | XDG directories, `OPENCODE_CONFIG` (path to a config file) | [R] |
| Goose | `XDG_CONFIG_HOME` (`goose/config.yaml`), `GOOSE_DISABLE_KEYRING=1`, `GOOSE_MODE=auto`, `--with-extension` | [R docs] |
| Crush | `CRUSH_GLOBAL_CONFIG`, `CRUSH_GLOBAL_DATA`, XDG directories; disable provider auto-update | [R docs v0.94] |
| Qwen Code | `HOME` (`~/.qwen`). The docs mention `--config-dir`. | [R] |
| Cline CLI | `--config DIR` (MCP file at `DIR/data/settings/cline_mcp_settings.json`), `CLINE_DATA_DIR` | [R docs] |
| Continue CLI | `--config FILE`; `HOME` (`~/.continue`) | [R docs] |
| Amp, Kiro | `HOME` and XDG directories; `AMP_API_KEY` or `KIRO_API_KEY` | [R docs] |

Each harness gets its own case directory, so none sees another's state.

### 4.4 Layer 3: environment as seen by sleepy-mcp

Hosts can filter what their MCP children inherit:
* **[V code]** Gemini's `mcp list` client redacts environment variables.
* **[R]** Codex passes only a small default set plus the entry's `env`.

So adapters never rely on inheritance. `SLEEPY_MCP_CACHE`, `FAKE_MCP_STARTLOG` and the recorder's paths go in the server entry's `env` block. Where possible they are passed as arguments to the tap instead. One finding for docs: users of hosts that filter the environment may find that an exported `SLEEPY_MCP_CACHE` silently does not apply (E6 in §10).

### 4.5 Verifying isolation

1. **Canary (pass/fail).** `inner.py` lists the tmpfs that replaces the real home before and after the host runs. It must be empty both times, because `HOME` points elsewhere. A file there means the host resolved its home through `getpwuid` and bypassed `$HOME`. Writes to `/tmp` and other tmpfs mounts are listed as information only.
2. **Decoy probe (developer check, per new adapter).** Bind empty directories at the real paths, such as `--bind decoy ~/.codex`, and run `--help`, `--version` and one connect-tier command. The decoys must stay empty. **[V]** This was done for claude, codex, gemini and pi `--help` during planning, and the decoys stayed empty.
3. **No hashing of the real files.** That would mean reading them. mtime and size checks on the real directories are not a criterion either. **[V]** `~/.codex/{state_5.sqlite,models_cache.json,logs_2.sqlite}` changed during planning, while my sandboxed `codex --help` provably wrote nothing there: another session on this machine wrote them. Such checks give false alarms on a shared machine.

### 4.6 Process hygiene

* **Inside the sandbox.** `inner.py` starts the mock on `127.0.0.1:0`, writes the host config with the port, and runs the host with `start_new_session=True` and a deadline. After the host exits, it waits up to 6 s and then lists `/proc`. It reports every remaining PID other than itself and the mock, with its name and arguments. That list is the stray-process assertion. Afterwards `inner.py` exits, and the kernel kills everything left in the PID namespace. **[V]** Two background `sleep` processes in a new session were gone after teardown.
* **Outside the sandbox.**
  * **Run lock:** a global `flock` on `$SLEEPY_HARNESS_ROOT/.lock`.
  * **Priority:** sandboxes run under `nice -n 10`.
  * **Concurrency:** `--jobs 1` is the default.
  * **Shared timing loop:** the runner refuses to start while a file named by `SLEEPY_HARNESS_PAUSE_FILE` exists, so the owner can protect a CPU-sensitive timing loop.
* **Bash fallback.** Every process gets `SLEEPY_HARNESS_CASE=<uuid>`, and the runner is a child subreaper. Cleanup signals only PIDs whose `/proc/PID/environ` (same uid) carries that marker: process group first, then each PID. Never by name.

### 4.7 Installs

`tests/harness/setup.py --pinned` installs every harness into `$SLEEPY_HARNESS_TOOLS`:
* `npm install --prefix … --cache …/npm-cache --ignore-scripts` (Codex needs its optional platform package; add `--include=optional`),
* GitHub release tarballs checked against sha256 pins (Goose, Crush, OpenCode v2, Kiro, Cursor),
* `uv tool install` into a scratch `UV_TOOL_DIR` where relevant.

Versions and hashes live in `tests/harness/versions.json`. The SDK servers come from the existing `tests/interop/setup.sh` directory: server-everything 2.4.1, server-filesystem, and FastMCP. Nothing is installed globally and nothing needs sudo.

An "installed" mode bind-mounts this machine's existing installs read-only instead:
* `~/.local/share/claude/versions/<v>`,
* `~/.local/lib/node_modules/@openai/codex` and `@google/gemini-cli`,
* `/usr/lib/pi-coding-agent`,
* `~/.local/share/cursor-agent/versions/<v>`.

That mode is for quick local checks. Versions drift daily: newer Claude Code, Codex, Gemini, Copilot, Crush and Qwen releases appeared on 2026-12-17 alone **[V npm]**, so the published matrix uses pinned installs.

## 5. Models and credentials

### 5.1 Decision: mock first

**Recommendation: build `tests/harness/mockmodel.py` and make it the default.** It removes credentials, cost and model nondeterminism, and it can run with no network at all. Its log also records exactly which tool names and schemas each host shows the model, which is compatibility evidence in its own right. Real models become a confirmation mode that is gated off by default.

### 5.2 Mock design

The mock is a single stdlib file (`http.server.ThreadingHTTPServer`, threads, SSE) with no dependencies.

| API | Endpoints | Request with tools → tool call | Tool result detection |
| --- | --- | --- | --- |
| Anthropic Messages | `POST /v1/messages` (stream and non-stream), `POST /v1/messages/count_tokens` | SSE: `message_start`, `content_block_start{tool_use}`, `input_json_delta`, `content_block_stop`, `message_delta{stop_reason: tool_use}`, `message_stop` | `tool_result` content block |
| OpenAI Responses | `POST /v1/responses` (SSE), `GET /v1/models` | `response.created`, `response.output_item.done{type: function_call, call_id, name, arguments}`, `response.completed{usage}` | `function_call_output` input item |
| OpenAI Chat | `POST /v1/chat/completions` (stream and non-stream), `GET /v1/models` | chunks with `delta.tool_calls[0]`, `finish_reason: tool_calls`, `[DONE]` | message with `role: tool` |
| Gemini | `POST /v1beta/models/{m}:streamGenerateContent?alt=sse`, `:generateContent`, `:countTokens`, `GET /v1beta/models` | candidate `parts[{functionCall{name, args}}]` | part with `functionResponse` |

**How the mock answers.** Decisions are stateless per request, plus a counter per case.

1. **The request carries a tool result.** The mock records the result text in `mock.jsonl` and answers with the text `SLEEPY-DONE <first 80 chars>`.
2. **The request asks for a call.** This applies when the last user message contains `SLEEPY-HARNESS:<case>:call`, the request offers tools, and no call has been issued yet in this case.
   * **Choosing the tool.** The mock picks the offered tool whose name, split on non-alphanumerics, ends in `echo`. Ties go to the name that contains the server name `ev`. That covers names such as `mcp__ev__echo` (Claude, pi), the Codex and Gemini forms, and Copilot's names.
   * **Choosing the arguments.** Required string properties get `sleepy-check-42`. If none is required, the mock fills `text`, `message` or `input`, else the first string property. The fake server uses `text` and server-everything uses `message`.
   * If no tool matches, the mock answers `SLEEPY-NO-TOOL` and logs the tool names it was offered. The case then fails with a listing diagnosis.
3. **Everything else.** Title generation, summaries, routers and next-speaker checks get the text `OK`. If the request demands JSON (Gemini `responseMimeType: application/json`, OpenAI `response_format`), the mock synthesizes a minimal object from the schema: first enum value, `""`, `0`, `false`. For example, Gemini's next-speaker check gets `user`. **[R]** Which side calls each host makes is learned from the mock log on its first run.

**Scenario variants**, selected through `case.json`:
* `dwell N`: hold the final answer open for N seconds, with SSE keepalives. Used to observe timer-driven listing or pings.
* `call-wait-call`: a second call after a delay. Used to exercise `--idle-stop` with a real host, which has never been run.
* `hang`: never answer. Used to exercise host timeouts and teardown.

**Logging.** One line per request records the path, model, a hash of the system prompt, the offered tool names, the decision and the elapsed time. Headers are never logged. The mock accepts any key.

### 5.3 Which hosts can use the mock

| Host | How to point it at the mock | Mockable |
| --- | --- | --- |
| Claude Code | `ANTHROPIC_BASE_URL`, `ANTHROPIC_API_KEY=mock`, `--model` any string | Yes [R, documented gateway use] |
| Codex | `[model_providers.mock] base_url, wire_api="responses", env_key, requires_openai_auth=false, supports_websockets=false, request_max_retries=0, stream_max_retries=0`, plus `model_provider="mock"` | Yes [V keys exist in binary; R behaviour] |
| Gemini CLI | `GOOGLE_GEMINI_BASE_URL` selects the "gateway" auth type, with the key empty or `GEMINI_API_KEY` | Yes [V code] |
| pi | `models.json` provider `{baseUrl, api: "openai-completions", apiKey, models[]}` | Yes [V docs] |
| Copilot CLI | `COPILOT_PROVIDER_BASE_URL`, `COPILOT_PROVIDER_TYPE=openai`, `COPILOT_PROVIDER_API_KEY`, `COPILOT_MODEL`, `COPILOT_OFFLINE=true` | Likely [R docs]. Must confirm that no GitHub login is needed. |
| OpenCode | provider with `npm: @ai-sdk/openai-compatible` and `options.baseURL`. The provider package must be prefetched into the cache once, during setup, with network. | Likely [R] |
| Goose / Qwen / Crush / Continue / Cline | `OPENAI_HOST` / `OPENAI_BASE_URL` / `openai-compat base_url` / `apiBase` / openai-compatible provider | Likely [R] |
| Cursor CLI, Amp, Kiro | proprietary backends. Cursor has `--endpoint` but speaks a private protocol. | No |

### 5.4 Real credentials (gated)

* **Gating.** Real-credential runs happen only with `SLEEPY_HARNESS_REAL=1` and a per-host opt-in such as `--real cursor`.
* **Keys only.** The runner accepts keys, never a user's auth files:
  * `ANTHROPIC_API_KEY`, or `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token`
  * `OPENAI_API_KEY` or `CODEX_API_KEY`
  * `GEMINI_API_KEY`
  * `CURSOR_API_KEY`, `AMP_API_KEY`, `KIRO_API_KEY`
  * a GitHub token for Copilot without BYOK
* **Delivery.** The orchestrator asks for each key with a private secret card set to write a file (`delivery: "file"`). The file lives outside the repo and the synced workspace. The runner reads it, puts the value only in the `Popen(env=…)` of that one bwrap process, and deletes the file at the end. Values never go into `bwrap --setenv`, because command lines are readable by other processes, while `/proc/PID/environ` is owner-only.
* **Subscription logins.** If a host supports only subscription login, the owner logs in once into a dedicated test profile, for example `CODEX_HOME=$SLEEPY_HARNESS_ROOT/auth/codex codex login`. That profile is never the real `~/.codex`. Each case gets a copy in its tmpfs. The earlier fallback of copying `~/.codex/auth.json` with a blanked refresh token is used only if the owner explicitly asks for it.
* **Logs.** Real runs never enable host debug logs, which could echo environment variables. Run directories are deleted unless `--keep` is given. Committed results contain only sandbox paths (`/mnt/...`).

## 6. Per-host plans

Each adapter writes its config, runs the S0–S3 sessions and the connect tier, and adds host-specific checks. The command shown is the session command. The prompt for S1 and S2 is `SLEEPY-HARNESS:<case>:text Reply OK.` and the prompt for S3 is `SLEEPY-HARNESS:<case>:call Use the ev echo tool.` The MCP entry is always named `ev`:

```text
command = /mnt/harness/tap.py
args    = --log /mnt/work/logs/<session>.tap.jsonl -- /mnt/bin/sleepy-mcp --name ev -- <server argv>
env     = {SLEEPY_MCP_CACHE: /mnt/work/cache, FAKE_MCP_STARTLOG: /mnt/work/logs/starts.log}
```

**Servers per host.** Every host gets `fake_server.py --era dual` and server-everything 2.4.1 through the recorder (`rec.sh`). Hosts that speak the 2026 era also get `--era modern`. Every host also gets `--era legacy`.

### 6.1 Claude Code (calibration, P0)

* **MCP behaviour [V, earlier reviews].**
  * Sequence: versioned `server/discover` probe (~3 s deadline, then legacy `initialize` on the same process), then `subscriptions/listen`, a second discover, the lists the server advertises, and `tools/call` only when the model calls a tool.
  * One listen per session.
  * The `MCP_TIMEOUT` environment variable sets the startup timeout.
* **Config.** `--mcp-config FILE` with `mcpServers` JSON. `wrap` supports it **[V fixtures]**.
* **Session command.** `claude -p --model mock-haiku --strict-mcp-config --mcp-config /mnt/work/mcp.json --allowedTools 'mcp__ev__*' --no-session-persistence --output-format stream-json --verbose "<prompt>"` with `CLAUDE_CONFIG_DIR=/mnt/work/home/.claude`, `ANTHROPIC_BASE_URL`, `ANTHROPIC_API_KEY=mock`.
* **Variant.** `--bare`, to learn whether it changes the client profile.
* **Connect tier.** `claude mcp add-json -s user ev …`, then `claude mcp get ev`. The folder must be trusted in the sandbox `.claude.json`, because untrusted folders show "Not checked" **[V help]**.
* **Purpose.** Prove that the runner and the mock reproduce the known 1/0/1, including the listen acknowledgement count, before trusting either on new hosts.

### 6.2 Codex (calibration, P0)

* **MCP behaviour.**
  * **[V, earlier reviews]** `server/discover` then `tools/list` with a `progressToken` in `_meta`. No listen.
  * **[V strings]** The client name is `codex-mcp-client`.
  * **[V strings]** A `CODEX_MCP_PROTOCOL_VERSION` environment variable exists. It only accepts `2026-07-28` and gives a forced-modern variant.
  * **[V strings]** Config keys include `startup_timeout_sec` (Codex's error message names it), `tool_timeout_sec`, `mcp_optional_startup_grace_ms` and `default_tools_approval_mode`.
  * **[R]** The default startup timeout is 10 s.
* **Config.** `$CODEX_HOME/config.toml` with `[mcp_servers.ev]` (`command`, `args`, an inline `env` table, `startup_timeout_sec = 30`, `default_tools_approval_mode = "approve"`). `wrap` supports it **[V]**. Codex ignores `model_providers` in project configs **[R docs]**, so the provider goes in the user config inside the sandbox.
* **Session command.** `codex exec --ephemeral --skip-git-repo-check --sandbox read-only --json -m mock-1 "<prompt>"` with `approval_policy = "never"` in the config. **[V earlier review]** Codex refuses unannotated MCP tools under `never` unless the server's approval mode is `approve`.
* **Purpose.** Calibration against the known 1/0/1, and a check that the mock's Responses events are sufficient.

### 6.3 Gemini CLI 0.73.0 (P0, new)

* **MCP behaviour [V code].**
  * The bundled TypeScript SDK has `LATEST_PROTOCOL_VERSION = "2025-11-25"`, and the bundle contains no `server/discover` or `subscriptions/listen` strings. **Gemini is a legacy-era-only host.**
  * Sessions use the client name `gemini-cli-mcp-client`. `gemini mcp list` uses a different profile: `mcp-test-client` 0.0.1, with a 5 s timeout. In an untrusted folder it reports stdio servers as disconnected and never spawns them.
  * Sessions list tools with a cursor loop up to 100 tools. They also discover prompts and resources.
  * When the server advertises `listChanged`, Gemini installs debounced re-list handlers.
  * The default per-server timeout is 10 min, configured as `timeout` in ms.
* **Config.**
  * Locations: `$GEMINI_CLI_HOME/.gemini/settings.json` (user), `.gemini/settings.json` (project), and a system file overridable by environment variable **[V code]**.
  * Format **[R docs]**: `mcpServers{command, args, env, cwd, timeout, trust, includeTools, excludeTools}`. Comments are tolerated **[R]**.
  * `wrap` works for comment-free files **[V fixture]**.
* **Settings written by the adapter [R, check the 0.73 schema].** Telemetry and usage statistics off, auto-update off, server `trust: true`.
* **Session command.** `gemini -p "<prompt>" -m mock-flash --output-format json --approval-mode yolo --allowed-mcp-server-names ev` **[V flags]**, with the §4.3 environment plus `GOOGLE_GEMINI_BASE_URL`.
* **Connect tier.** `gemini mcp list` cold, then warm. This warms only the `mcp-test-client` profile, so the session cases need their own cold run (E5).
* **Expected result.** Legacy era, no listen. Starts 1/0/1. The prompt and resource listings must be served from the cache.
* **Risks.**
  * Side model calls (router, next-speaker, loop detection) are handled by the mock's JSON synthesis.
  * The gateway auth type may change: 0.74.0 is already out.
  * COMPATIBILITY.md's note that an API key is needed before MCP connects no longer applies with the mock or with `mcp list`.

### 6.4 pi 1.10.0 (P0, new)

* **What pi is [V].**
  * pi is the coding agent from earendil-works/pi, formerly badlogic/pi-mono. It is published on npm as `@earendil-works/pi-coding-agent`; `@mariozechner/pi-coding-agent` stopped at 0.73.1.
  * This machine has the distribution package `pi-coding-agent 1.10.0-1`. `/usr/bin/pi` is a wrapper that sets `PI_SKIP_VERSION_CHECK=1`.
  * MCP has been built in since 0.99.0 (2026-09-29), as the `builtin:mcp` extension with pi's own client (`@earendil-works/pi-mcp`).
  * Before that, MCP needed the community `pi-mcp-adapter` extension (npm 7.0.1). Installing that extension replaces the built-in support.
* **MCP behaviour [V docs, CHANGELOG].**
  * Every connection starts with legacy `initialize`. pi does not probe dual-era servers.
  * pi switches to `server/discover` only when a server rejects `initialize`. On stdio, it starts the server once more if that server exits or refuses discovery.
  * `"protocol": "2026-07-28"` forces the modern era. pi then follows tool list changes on a `subscriptions/listen` stream and reopens it when it ends.
  * Since 1.2.0, pi does not list resources on connect.
  * Servers connect in the background at session start. The first prompt waits up to **10 s**, and only for servers with `direct` tools. Codemode or deferred servers are waited for up to 60 s when needed.
  * The per-request `timeout` defaults to 60 s, and progress notifications reset it.
  * To stop a server, pi closes stdin, sends SIGTERM, then sends SIGKILL **to the server's process group**. Since 1.9.1 it gives up after about 2.5 s.
  * pi does not support elicitation or sampling.
* **Config [V docs].**
  * Locations: `<agent-dir>/mcp.json` (user) and `.pi/mcp.json` (project, needs trust or `-a`).
  * Format: `mcpServers{command, args, env, cwd, timeout, protocol, enabled, exposure, toolExposure, description}`, plain JSON. Unknown fields are kept.
  * `wrap` supports it today. The `$schema` key and `exposure` are left alone. **[R from wrap code]**
* **Session command.** `pi -p --no-session --provider mock --model mock-1 --no-context-files --no-skills --no-prompt-templates --offline --mode json "<prompt>"` with `PI_CODING_AGENT_DIR=/mnt/work/home/.pi/agent` and the mock provider in `models.json`. The server uses `"exposure": "direct"`, so the model sees `mcp__ev__echo` itself and the mock need not write codemode JavaScript.
* **Connect tier (first deliverable).** `pi mcp list --json`. It connects to every enabled server, prints state, tools and errors, and exits 1 on failure **[V docs]**.
* **Era variants.**
  * pi-legacy is the default.
  * pi-2026 sets `"protocol": "2026-07-28"`. That makes pi the third real host to exercise sleepy-mcp's modern listen parking and bridging.
  * pi-default against `--era modern` exercises pi's rejection fallback. The expected result is a warm start in every session; see E1 in §10.
* **Process check.** pi's group SIGKILL hits only sleepy-mcp's own group. **[V code]** sleepy-mcp spawns its supervisor with `process_group(0)` and the server in yet another group, and the supervisor stops the server when its parent disappears. The stray assertion verifies this. Run it with server-everything, which takes a while to exit.

### 6.5 GitHub Copilot CLI (P1)

* **MCP behaviour [R].** Probably the TypeScript SDK, legacy era. It has a built-in GitHub MCP server, which the adapter disables.
* **Config [R docs].** `$COPILOT_HOME/mcp-config.json`, project `.mcp.json` or `.github/mcp.json`. The `mcpServers` entries carry `type: "local"|"stdio"` and `tools: ["*"]`. `wrap` accepts `type: local` **[V code `config::stdio`]**.
* **Session command.** `copilot -p "<prompt>" --allow-all-tools --disable-builtin-mcps --additional-mcp-config @/mnt/work/mcp.json` with the BYOK environment from §5.3. Check the flags against the installed `--help`.

### 6.6 OpenCode (P1)

* **Version.** v2 ships from GitHub releases (v2.6.1), while npm `opencode-ai` is stuck at 1.19.6 **[V]**. Pin the v2 binary.
* **Config [R docs].**
  * v1: `opencode.json(c)` with `mcp: {ev: {type: "local", command: [argv…], environment: {…}, enabled}}`.
  * v2: `mcp.servers.ev{…, disabled}`. v2 reportedly still accepts the v1 shape.
  * `wrap` does not support either today (§11).
* **Session command.** `opencode run --format json -m mock/mock-1 "<prompt>"` with `OPENCODE_CONFIG` set **[R]**.
* **Mock.** An openai-compatible provider. Prefetch the provider package into a template `XDG_CACHE_HOME` once, with network, and copy it into each case.
* **Risk.** OpenCode's MCP tool-listing timeout may be short (5 s in v1 **[R]**).

### 6.7 Cursor CLI 2026.12.10 (P1, gated)

* **Credentials.** `CURSOR_API_KEY` and `--share-net` are required. The endpoint is proprietary **[V help: `--endpoint` targets the Cursor API]**.
* **Config.** `~/.cursor/mcp.json` or `.cursor/mcp.json` with `mcpServers` **[V help]**. `wrap` supports it.
* **Connect tier.** `cursor-agent mcp list-tools ev`. It may need login **[R]**, and is tried first with no key.
* **Session command.** `cursor-agent -p --output-format stream-json --force --approve-mcps --trust --model <cheap> "<prompt>"` **[V flags]**.

### 6.8 Second wave (P2/P3)

| Host | Config and format | Session command | Notes |
| --- | --- | --- | --- |
| Goose | `$XDG_CONFIG_HOME/goose/config.yaml`, `extensions: {ev: {type: stdio, cmd, args, envs, timeout, enabled}}` (YAML) [R] | `goose run -t "<prompt>" --no-session --with-extension "ENV=… /mnt/harness/tap.py … -- sleepy-mcp …"` with `GOOSE_PROVIDER=openai`, `OPENAI_HOST`, `GOOSE_DISABLE_KEYRING=1`, `GOOSE_MODE=auto` | Rust `rmcp` client, so the era may differ. A third MCP client stack. |
| Crush | `crush.json`, `mcp: {ev: {type: stdio, command, args, env, timeout}}` [R docs] | `crush run -q -y "<prompt>"` with a custom `openai-compat` provider | Go client. `$(…)` in config runs at load time [R docs]. |
| Qwen Code | `~/.qwen/settings.json`, `mcpServers` (same as Gemini) [R docs] | `qwen -p "<prompt>" --yolo` with `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL` [R] | Shares Gemini CLI's code, so it is likely legacy era as well. |
| Cline CLI | `<config>/data/settings/cline_mcp_settings.json`, `mcpServers` with `disabled` and `autoApprove` [R docs] | `cline -y "<prompt>"` with an openai-compatible provider [R] | Stands in for the Cline and Roo MCP hub code. |
| Continue | `config.yaml` `mcpServers:` list (YAML) [R docs] | `cn -p --config /mnt/work/config.yaml "<prompt>"` with `provider: openai, apiBase` | Package not updated since 2026-06 [V], lowest priority |
| Kiro CLI | `~/.kiro/settings/mcp.json`, `mcpServers` [R] | `kiro-cli chat --no-interactive --trust-tools @ev --require-mcp-startup "<prompt>"` with `KIRO_API_KEY` [R docs] | Gated. `--require-mcp-startup` exits with code 3 on MCP failure [R docs]. |
| Amp | `~/.config/amp/settings.json`, `"amp.mcpServers"` [R] | `amp -x "<prompt>" --dangerously-allow-all` with `AMP_API_KEY` [R] | Gated |

### 6.9 VS Code (P1, optional, no model needed)

Build a test extension that runs under `@vscode/test-electron` 4.0.0 **[V npm]** inside `xvfb-run` **[V present]**. Give it its own `--user-data-dir` and `--extensions-dir` inside the case directory, and a workspace with `.vscode/mcp.json` (`servers.ev`, `type: stdio`). The extension does three things:

1. waits for `vscode.lm.tools` to contain the `ev` echo tool,
2. calls `vscode.lm.invokeTool` with the case argument,
3. asserts the result.

S1 and S2 activate without invoking, and S3 invokes. Doing this inside `--unshare-net` needs a pre-downloaded VS Code build in `$TOOLS`.

* **Why it is worth it.** VS Code is the largest MCP host by installs, and the one most likely to send `logging/setLevel` at connect (E3).
* **Effort.** About one day.

## 7. Measurement and analysis

* **`tap.py`** sits between the host and sleepy-mcp and copies frames unchanged in both directions.
  * It logs one JSONL line per frame: monotonic time, direction, method, id, era (from the versioned `_meta` or the initialize `protocolVersion`) and the client profile (`clientInfo` minus version, plus capability keys).
  * Payloads are kept only for initialize, discover, listen and the first `tools/call`.
  * It exits with sleepy-mcp's status and forwards TERM and INT to sleepy-mcp. It does not change the process group, so a host that kills the group (pi) behaves as it would without the tap.
* **Counting starts.** `FAKE_MCP_STARTLOG` is used for the fake servers. Real servers run behind `rec.sh`, which appends `start <pid>` and then execs the server.
* **Planned fixture change.** `fake_server.py` gains an `exit <pid> <code>` line through `atexit`, to prove clean shutdowns. This is a test change to make during implementation.
* **`analyze.py`** turns the logs of one session into fields:
  * `era`
  * `probe` (none, discover, or discover then initialize fallback)
  * `client_profile`
  * `lists` (methods with counts and time offsets)
  * `listen` (count and acknowledgements to the host)
  * `pings`
  * `other_methods` (for example `logging/setLevel`, `resources/subscribe`)
  * `starts`
  * `upstream_calls`
  * `tool_result_ok`
  * `strays`
  * `canary_ok`
  * `host_exit`
  * `elapsed`
  * `timeouts_observed` (such as a probe fallback after N ms)

  "Listing cadence" means re-lists within one session, from the `dwell` scenario. "Timer" means the same method repeating at a regular interval while the model is idle.
* **Profile diff.** S1 is compared with S2, and the connect tier with the session tier.

## 8. Layout, running and CI

```text
tests/harness/
  README.md          how to run, gates, troubleshooting
  run.py             CLI: --harness, --server, --tier connect,session,dwell,idle,chaos, --real HOST, --jobs, --keep, --installed, --report FILE
  setup.py           pinned installs into $SLEEPY_HARNESS_TOOLS (versions.json)
  versions.json      pins, sha256, last verified date
  isolation.py       case dirs, env allowlist, bwrap argv, fallback marker mode
  inner.py           in-sandbox init: mock, config render, run sessions, stray and canary checks, result.json
  mockmodel.py       four wire APIs (§5.2)
  tap.py, rec.sh     wire tap and start recorder
  servers.py         fake legacy/modern/dual, everything 2.4.1 (prepared SDK dir), filesystem
  analyze.py         logs to fields (§7); fingerprints
  report.py          summary.json to Markdown rows for COMPATIBILITY.md
  adapters/          claude.py codex.py gemini.py pi.py copilot.py opencode.py cursor.py goose.py crush.py qwen.py cline.py continue_cn.py kiro.py amp.py vscode/
  fingerprints/      per-host behaviour fingerprints (committed)
  test_mockmodel.py  unit tests: canned requests per API produce the expected SSE events
```

Adapter contract (Python, about 60–120 lines each):

```python
class Adapter:
    name = "gemini"; mock_api = "gemini"            # or anthropic | openai-responses | openai-chat | None
    needs = ["node"]; real_env = ["GEMINI_API_KEY"]  # gated keys, only with --real
    eras = ["legacy"]                                # variants it should be tested under
    def version(self, case) -> str: ...
    def write_config(self, case, server, variant) -> None: ...  # under case.home; mock URL known
    def env(self, case) -> dict: ...
    def connect_cmd(self, case) -> list | None: ...              # model-free listing
    def session_cmd(self, case, prompt) -> list: ...
    def final_text(self, stdout) -> str: ...                     # parse json / stream-json
```

**Gates.**
* `SLEEPY_HARNESS_TOOLS` and `SLEEPY_MCP_SDK` must be prepared. Otherwise the runner skips, or fails when `SLEEPY_HARNESS_REQUIRE=1`.
* `SLEEPY_HARNESS_REAL=1` enables gated credential cases.
* `SLEEPY_MCP_BIN` selects the launcher. The Python launcher is the default, as in the interop suite.

**Expected runtime** (mock, serial, warm installs) **[R]**:
* One session: 2–4 s for pi and Codex, 4–8 s for Claude Code and Gemini, because of Node startup and Gemini's relaunch.
* Per host: four servers × (S0–S3 plus two connect-tier runs) ≈ 24 runs, about 1.5–3 min.
* P0 set (four hosts): about 10 min. All mockable hosts: about 25–30 min.
* Real-credential cases: about 20–40 s each.

**CI.** Draft only. When implemented, this goes in a separate `.github/workflows/harness.yml`. Never run it from this plan.

```yaml
name: harness
on:
  workflow_dispatch: {inputs: {real: {type: boolean, default: false}}}
  schedule: [{cron: "17 6 * * 1"}]            # weekly drift check with --latest
  pull_request: {paths: ["src/**", "python/**", "tests/harness/**"]}
permissions: {contents: read}
jobs:
  mock:
    runs-on: ubuntu-24.04
    timeout-minutes: 45
    steps:
      - uses: actions/checkout@v4
      - uses: dtolnay/rust-toolchain@stable
      - uses: actions/setup-node@v4
        with: {node-version: "24"}
      - uses: actions/setup-python@v5
        with: {python-version: "3.13"}
      - uses: astral-sh/setup-uv@v6
      - name: bubblewrap with unprivileged user namespaces (Ubuntu 24.04 restricts them via AppArmor)
        run: |
          sudo apt-get install -y bubblewrap xvfb
          sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
      - run: cargo build -j2 --release --locked
      - run: |
          export SLEEPY_MCP_SDK=$RUNNER_TEMP/sdk SLEEPY_HARNESS_TOOLS=$RUNNER_TEMP/tools SLEEPY_HARNESS_ROOT=$RUNNER_TEMP/runs
          bash tests/interop/setup.sh
          python3 tests/harness/setup.py ${{ github.event_name == 'schedule' && '--latest' || '--pinned' }}
          SLEEPY_HARNESS_REQUIRE=1 SLEEPY_MCP_BIN=$PWD/target/release/sleepy-mcp \
            python3 tests/harness/run.py --tier connect,session --report $RUNNER_TEMP/harness.json
      - if: always()
        uses: actions/upload-artifact@v4
        with: {name: harness, path: "${{ runner.temp }}/harness.json"}
  real:
    if: github.event_name == 'workflow_dispatch' && inputs.real
    environment: harness-credentials             # required reviewers; never on fork PRs
    runs-on: ubuntu-24.04
    steps: ["… as above, with --real claude,codex,gemini,cursor and keys from environment secrets …"]
```

## 9. Reporting and version drift

* **Generated matrix.** `report.py` writes a "Hosts, automated" table into COMPATIBILITY.md between `<!-- harness:begin -->` and `<!-- harness:end -->`. Columns:
  * Host and version
  * Date
  * Model (mock or real)
  * Server
  * Era used
  * Probe
  * Listings at connect
  * Listen (count/acks)
  * Starts: direct, cold, warm, call
  * Tool result
  * Shutdown/strays
  * Isolation (enforced or relocated)
  * Pass
  * Caveats

  The rows are labelled "Verified (ran it)" with the runner commit. The hand-run rows from the reviews stay as history.
* **Pins.** `versions.json` pins each host and records `last_verified`.
* **Weekly drift job.** The scheduled job installs `--latest` and compares behaviour fingerprints with `fingerprints/<host>.json`. A fingerprint holds the ordered method sequence, era, client profile keys, list counts and observed timeouts. Any change marks the row "drifted", fails the job and uploads the difference. Updating a pin is a reviewed change: new pin, new fingerprint, new matrix row.

## 10. Proxy changes I expect

Each item gets a failing protocol or conformance test first, in both implementations, as the reviews did. Each is decided only after a harness run confirms it.

| # | Expected issue | Evidence | Proposed change |
| --- | --- | --- | --- |
| E1 | **Legacy-first host with a modern-only server (pi by default) starts the server in every warm session.** pi sends `initialize` and gets `-32022`, then discovers. A failed handshake is never cached, and the era marker exists only for legacy-only servers. So each warm `initialize` needs a live process. | [V pi docs; V DESIGN] Predicted warm no-call = 1 | Add a "modern-only" marker per configuration, the mirror of the legacy marker. Cache the `-32022` rejection with its `supported` list and replay it locally. pi then falls back to `server/discover`, which the modern cache serves. Clear the marker when a handshake succeeds. |
| E2 | **A versioned `ping` starts the server.** This is a residual risk the third review already documented. It matters for 2026-era hosts that keep connections alive. | [V REVIEW-r3 residual risks] Hosts unknown | Answer `{}` locally while the server is stopped, in both eras. |
| E3 | **`logging/setLevel` at connect starts the server.** It counts as an ordinary post-initialize request. VS Code is expected to send it when a server advertises `logging`, as server-everything does. | [R] | Answer locally while stopped, record the level, and replay it on start. The replay already exists. |
| E4 | **Profile churn.** A host puts per-session values in initialize params, capabilities or `_meta`, so the cache key changes every session. A related case was seen with Claude's probe capabilities after a re-seeded config. | [V REVIEW-gpt-6.3-r2 limits] | Detect first, with the S1/S2 diff. Normalise only specific, proven fields. A wrong cache hit is worse than a start. |
| E5 | **One host, several profiles.** Gemini uses `mcp-test-client` for `mcp list` and `gemini-cli-mcp-client` for sessions; Claude's health check may differ too. Each profile costs one cold start. | [V Gemini code] | Document it. No code change. |
| E6 | **Hosts filter the environment.** An exported `SLEEPY_MCP_CACHE` or `--cache-key-env` variable may never reach sleepy-mcp. | [V Gemini mcp list redaction; R Codex] | Docs: put variables in the entry's `env`. Optionally add `--cache-dir`, but the owner's no-configuration rule argues against a new flag. |
| E7 | **Paginated listings stay live.** Gemini follows cursors. | [V code] | None. Already documented. |
| E8 | **A host kills the process group.** | [V pi docs; V sleepy-mcp spawns supervisor and server in separate groups] | Expected to work already. Verified by the stray check. |
| E9 | **Short host connect deadlines:** pi 10 s for direct servers, `gemini mcp list` 5 s, Codex 10 s **[R]**. sleepy-mcp's 800 ms cold-fill lock adds at most 0.8 s. | [V docs/code] | None. Report deadlines per host. Raise them in the test configs for cold real servers. |
| E10 | **Double spawn at session start.** Some hosts may spawn the server twice, for example a listing process plus a session process, making cold 2. | [R] | Detect only. The existing lock covers legacy fills. |
| E11 | **`wrap` ignores some formats silently.** A file whose servers sit under an unknown key (`mcp` for OpenCode and Crush, `"amp.mcpServers"`) comes back unchanged with exit 0. | [V from reading `wrap.rs`] | Add those keys (§11), and print "no stdio servers found" with a nonzero exit when nothing matched. |

## 11. `wrap` / `unwrap` format coverage

| Host | File | Shape | `wrap` today | Needed |
| --- | --- | --- | --- | --- |
| Claude Code, Claude Desktop, Cursor, Windsurf, Kiro, Qwen, Cline, Roo, pi, Copilot (`.mcp.json`, `mcp-config.json`) | JSON | `mcpServers` | Yes. `type: local` counts as stdio, other keys are preserved. [V code, fixtures] | Add fixtures for the pi (`exposure`, `protocol`, `$schema`), Copilot (`tools`) and Kiro shapes. |
| Gemini CLI | `settings.json` (may contain comments) | `mcpServers` | Yes when it has no comments | Decide on JSONC (below). |
| VS Code | `.vscode/mcp.json` (JSONC) | `servers` plus `inputs` | Yes when it has no comments | JSONC |
| Zed | `settings.json` (JSONC) | `context_servers` | Yes when it has no comments | JSONC |
| Codex | `config.toml` | `[mcp_servers.*]` | Simple tables only [V] | None |
| OpenCode v1/v2 | `opencode.json(c)` | `mcp.{name}` / `mcp.servers.{name}`; `command` is an **array**; `environment` | **No** | Scan `mcp` and `mcp.servers`. Accept an array `command` (wrap as `[sleepy-mcp, --name, n, --, …orig]`). Read `environment` for `--cache-key-env`. |
| Crush | `crush.json` | `mcp.{name}{type: stdio, command, args, env}` | **No** | Scan `mcp`. |
| Amp | `settings.json` | `"amp.mcpServers"` | **No** | Scan that literal key. |
| Goose | `config.yaml` | `extensions.{name}{cmd, args, envs}` | No (YAML) | Document manual editing or `--with-extension`. |
| Continue | `config.yaml`, `.continue/mcpServers/*.yaml` | list | No (YAML) | Document manual editing. |

**JSONC options.**
* **Option (a), recommended:** a span-preserving edit, like `codex.rs`. Parse with comments and trailing commas allowed, locate the `command` and `args` value spans of eligible entries, and splice in new literals. The rest of the file stays byte-identical. About one day in each implementation.
* **Option (b):** keep refusing JSONC and document it.

YAML stays out of scope. It would need a parser dependency, against the deliberate standard-library-only stance.

## 12. Risks and unknowns

1. **Mock fidelity.** Hosts may depend on undocumented stream events or side calls: Codex Responses event details, Claude Code beta features or token counting, Gemini router and next-speaker JSON. *Mitigation:* the mock logs unknown paths. Each adapter's first run is an iteration loop. A gated real run confirms each P0 host at least once.
2. **Hosts that will not use the mock.** Copilot BYOK may still require a GitHub login. OpenCode may need a network fetch for its provider package. Cursor, Amp and Kiro need real keys. *Mitigation:* gating, and a prefetch step during setup.
3. **bwrap availability.** Ubuntu 24.04 restricts unprivileged user namespaces through AppArmor, so CI needs the sysctl step. macOS has no bwrap, so its rows are "relocated, not enforced". Codex's own sandbox inside bwrap is unverified.
4. **Offline delays.** Hosts may stall on update checks or telemetry while offline. *Mitigation:* disable them with environment variables and measure elapsed time. A stall becomes a caveat, not a failure.
5. **Daily version churn** (verified today). *Mitigation:* pins, fingerprints and the weekly drift job.
6. **Claude's roughly 3 s probe deadline.** A cold server can push Claude into legacy fallback (documented in [REVIEW-gpt-6.3-r2](REVIEW-gpt-6.3-r2.md)). *Mitigation:* preinstalled servers. `analyze.py` classifies the fallback instead of failing.
7. **Secrets exposure.** *Mitigation:* §5.4, and no debug logs in real mode.
8. **CPU-sensitive machine.** Node startups are bursty. *Mitigation:* the run lock, `nice`, `--jobs 1`, the pause file, and runs scheduled around the owner's timing loop.
9. **Unverified shapes.** OpenCode v2 config, Crush flags, Goose YAML schema, Cline provider config and the Copilot flags are all [R]. Each adapter starts by checking the installed `--help` and docs inside the sandbox.
10. **pi's codemode default.** With `direct` exposure the test is unrealistic, but the MCP wire traffic is identical. A codemode variant is optional, through the mock emitting a one-line codemode script.

## 13. Work breakdown (ordered, smallest useful first)

Effort is in agent-hours, including tests and iteration. The lanes are A (runner core), B (mock), C (adapters), D (proxy), E (`wrap`) and F (reporting and CI).

| Step | Work | Depends on | Effort | Lane |
| --- | --- | --- | --- | --- |
| 1 | `isolation.py`, `inner.py` (bwrap, canary, strays, lock), `tap.py`, `rec.sh`, minimal `analyze.py` | none | 6–8 h | A |
| 2 | **pi connect tier** (`pi mcp list --json`): fake legacy, dual and modern, plus everything. First matrix rows, no credentials. | 1 | 2 h | C |
| 3 | Gemini connect tier (`gemini mcp list`) | 1 | 1.5 h | C |
| 4 | Mock core, Anthropic API and unit tests | none | 4 h | B (parallel with 1) |
| 5 | Claude Code adapter calibration: S0–S3 must reproduce 1/0/1 with one acknowledgement | 1, 4 | 2–3 h | C |
| 6 | Mock Responses API and Codex calibration | 4, 5 | 3–4 h | B, C |
| 7 | Mock Chat API and pi session cases (legacy, 2026, modern-only server) | 4, 2 | 3 h | B, C |
| 8 | Mock Gemini API (JSON side calls) and Gemini session cases | 4, 3 | 4–5 h | B, C |
| 9 | E1 modern-only marker, if step 7 confirms it, in both implementations with conformance and protocol tests | 7 | 4–6 h | D |
| 10 | `report.py`, COMPATIBILITY rows, fingerprints | 5–8 | 3 h | F |
| 11 | Copilot CLI and OpenCode adapters | 1, 4 | 3 h each | C |
| 12 | Cursor CLI adapter (gated; connect tier tried without a key first) | 1 | 2 h | C |
| 13 | E2 and E3 local `ping` and `logging/setLevel`, once a host is seen sending them | evidence | 3–4 h | D |
| 14 | `wrap` keys (`mcp`, `mcp.servers`, array commands, `environment`, `amp.mcpServers`) and the no-match warning | none | 4–6 h | E (any time) |
| 15 | Goose, Crush, Qwen, Cline, Continue adapters | 1, 4 | 2–3 h each | C |
| 16 | Kiro and Amp (gated) | 1 | 2 h each | C |
| 17 | VS Code extension-test adapter | 1 | 6–8 h | C |
| 18 | JSONC span-preserving `wrap` (option a) | 14 | 8 h | E |
| 19 | CI `harness.yml`, setup `--latest`, drift job | 10 | 2–3 h | F |
| 20 | `dwell`, `idle` (`--idle-stop` with a real host) and `chaos` (host killed mid-call) tiers | 7 | 4 h | A, C |

* **P0 (steps 1–10):** about 35–45 h.
* **Everything:** about 95–120 h.

**Parallel work.**
* Lanes A and B start together. Step 14 (`wrap`) is independent and can start at any time.
* After steps 1 and 4, each adapter is one file that one agent can own: Gemini, pi, Copilot, OpenCode and the P2 hosts can be written concurrently.
* Runs are serialised by the run lock, so only the writing happens in parallel.
* The lane D fixes are written by the agent that owns both implementations and the conformance suite, after an adapter has produced evidence.

## 14. Questions for the owner

1. **Isolation mechanism.** Do you accept bwrap (user namespaces) as the enforced isolation, including enabling it in CI with the AppArmor sysctl? Are fallback rows ("relocated, not enforced") acceptable on macOS?
2. **Mock-first and real credentials.** Is mock-first acceptable? Which real keys, if any, will you provide for gated confirmation runs: Anthropic or a `setup-token`, OpenAI or Codex, Gemini, Cursor, Copilot or GitHub, Amp, Kiro? Is a dedicated test login profile acceptable for Codex instead of any copy of `~/.codex`?
3. **Versions.** Should the matrix pin today's installed versions (Claude Code 2.1.348, Codex 0.177.4, Gemini 0.73.0, pi 1.10.0, Cursor 2026.12.10) or the latest (2.1.351, 0.178.0, 0.74.0)? I recommend the installed versions, so the first rows continue the reviews, with the drift job tracking latest.
4. **Network.** May setup download harness packages and release binaries (pinned, into `$SLEEPY_HARNESS_TOOLS`)? May OpenCode's provider package be prefetched?
5. **Location and timing.** Where should run directories live? I recommend `~/.cache/sleepy-mcp-harness`, which is outside the synced workspace and outside `/tmp`. When may harness runs use CPU, given the timing loop? Should the runner honour a pause file?
6. **GUI and minor hosts.** Is the VS Code extension-test harness (about one day) worth it? Are Claude Desktop, Windsurf, Zed, Roo and Kilo fine as configuration-only coverage?
7. **Proxy behaviour.** Do you pre-approve E1 (local replay of a modern-only server's `-32022`), E2 (local versioned `ping`) and E3 (local `logging/setLevel` with replay), if the harness runs confirm them? All three keep the no-configuration rule.
8. **`wrap` scope.** Should `wrap` cover OpenCode, Crush and Amp shapes? Should it get span-preserving JSONC editing (option a), or keep refusing JSONC (option b)? YAML stays manual.
9. **pi variants.** Test only pi's built-in MCP (1.10.0), or also the `pi-mcp-adapter` extension used before 0.99?

## Appendix A. Evidence gathered while planning

All of these ran on 2026-12-17, x86-64 Linux. None started a session, contacted a model or ran under the real home with write access to host configs.

* **Installed hosts.** `claude --version`, `codex --version`, `gemini --version`, `pi --version` and `cursor-agent --version` each ran under `env -i HOME=<scratch>`. Results: 2.1.348, codex-cli 0.177.4, 0.73.0, 1.10.0, 2026.12.10-878bda3.
  * In the scratch home, Gemini wrote `~/.gemini/projects.json`, pi wrote `~/.pi/agent/{auth.json,models-store.json}` (for `--help`), and Cursor wrote `$XDG_CONFIG_HOME/cursor/cli-config.json` and a compile cache. Mise shims wrote `~/.local/state/mise`.
  * Codex warned that `CODEX_HOME` was under the system temporary directory.
* **Decoy probe.** `bwrap --dev-bind / / --tmpfs $HOME --ro-bind ~/.local ~/.local --bind <decoy> ~/.codex` (likewise for `~/.gemini`, `~/.pi`, `~/.claude`, `~/.cursor`, `~/.config`) ran the `--help` of codex, gemini, pi and claude, and the `mcp --help` of all five hosts. Every decoy stayed empty, and each host wrote only into the scratch `HOME`.
* **Sandbox probe** (Python only, no host). `bwrap --ro-bind / / --tmpfs $HOME --tmpfs /tmp --tmpfs /run/user --tmpfs /mnt --dev /dev --proc /proc --unshare-pid --unshare-net --die-with-parent --new-session` printed:
  * `loopback: mock-ok`
  * `network: blocked (URLError)`
  * `pid1 is bwrap | visible pids: [1, 2, 4, 5, 6]`
  * `home listing: []`
  * `real config visible? False False`

  The canary file written to `$HOME` inside the sandbox did not exist outside. After exit, no `sleep 30/31` process from the sandbox remained. The first attempt failed with `Can't create file /harness: Read-only file system`, which is why mount points go under `--tmpfs /mnt`.
* **Noisy mtime check.** `~/.codex` mtime changed during planning. `state_5.sqlite`, `models_cache.json` and `logs_2.sqlite` were rewritten by another process; only names and mtimes were listed. The decoy probe proved the sandboxed Codex did not touch them.
* **Gemini CLI 0.73.0 bundle, read.**
  * `GEMINI_CLI_HOME` replaces `os.homedir()` for `.gemini`.
  * `GOOGLE_GEMINI_BASE_URL` selects auth type `gateway`, with key `apiKey || GEMINI_API_KEY || ""`.
  * Other variables present: `GEMINI_CLI_TRUST_WORKSPACE`, `GEMINI_CLI_SYSTEM_SETTINGS_PATH`, `GEMINI_CLI_SYSTEM_DEFAULTS_PATH`, `GEMINI_FORCE_FILE_STORAGE`, `GEMINI_CLI_NO_RELAUNCH`.
  * `LATEST_PROTOCOL_VERSION = "2025-11-25"`, and no `server/discover` or `subscriptions/listen` strings.
  * Client names: `gemini-cli-mcp-client`, and `mcp-test-client` for `mcp list`, with `MCP_LIST_DEFAULT_TIMEOUT_MSEC = 5e3`. Untrusted stdio servers are reported as disconnected.
  * `MCP_DEFAULT_TIMEOUT_MSEC = 10 * 60 * 1e3`. A cursor loop is capped at 100 tools.
* **Codex 0.177.4 binary strings.** Contains `` `wire_api = "chat"` is no longer supported ``, `requires_openai_auth`, `supports_websockets`, `stream_idle_timeout_ms`, `startup_timeout_sec`, `tool_timeout_sec`, `mcp_optional_startup_grace_ms`, `default_tools_approval_mode`, `cli_auth_credentials_store`, `codex-mcp-client`, `server/discover`, `subscriptions/listen`, and `unsupported CODEX_MCP_PROTOCOL_VERSION … expected 2026-07-28`.
* **pi 1.10.0 docs and CHANGELOG, read** (`/usr/lib/pi-coding-agent/docs/{mcp,models-configuration,configuration}.md`): the facts in §6.4. Built-in MCP arrived in 0.99.0, MCP 2026-07-28 support in 1.8.0, and the group-kill and 2.5 s exit fixes in 1.9.0 and 1.9.1. The package is `@earendil-works/pi-coding-agent`, repository `earendil-works/pi`.
* **Help text, read.** `claude --help` (`--bare`, `--strict-mcp-config`, `--mcp-config`, `--no-session-persistence`, and `mcp get`/`list` health-checking with folder trust), `codex exec --help`, `gemini --help` and `gemini mcp --help`, `pi --help` and `pi mcp --help`, `cursor-agent --help` and `cursor-agent mcp --help`.
* **sleepy-mcp code, read.**
  * `wrap.rs` scans only `mcpServers`, `servers`, `context_servers` and `projects.*`, and accepts string commands.
  * `config::stdio` accepts `type` `stdio` or `local`.
  * In `transport.rs`, the supervisor is spawned with `process_group(0)`, and the server gets another `process_group(0)` inside the supervisor, which watches `getppid()`.
* **Latest releases** from `npm view` and `gh release view`: Claude Code 2.1.351, Codex 0.178.0, Gemini 0.74.0, Copilot 1.0.128, Crush 1.1.0, Qwen Code 0.30.6, cline 3.0.77, `@continuedev/cli` 1.5.47 (modified 2026-06-18), `opencode-ai` 1.19.6 (npm) versus OpenCode v2.6.1 (GitHub), Goose v1.64.0, `@vscode/test-electron` 4.0.0, `pi-mcp-adapter` 7.0.1.
* **Tools present.** `bwrap`, `xvfb-run`, `Xvfb`, `podman`, `docker`, `/usr/bin/node`.

## Appendix B. Sources (web, for [R] items)

* pi history and the adapter: [pi-mcp-adapter README](https://cdn.jsdelivr.net/gh/nicobailon/pi-mcp-adapter@main/README.md), [pi-coding-agent 0.73.1 README](https://unpkg.com/@mariozechner/pi-coding-agent@0.73.1/README.md)
* Codex: [configuration reference](https://developers.openai.com/codex/config-reference), [advanced configuration](https://developers.openai.com/codex/config-advanced)
* Copilot CLI: [config directory](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-config-dir-reference), [MCP servers](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers), [BYOK](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/use-byok-models), [BYOK changelog](https://github.blog/changelog/2026-04-07-copilot-cli-now-supports-byok-and-local-models/)
* OpenCode: [MCP servers](https://opencode.ai/docs/mcp-servers/), [v2 MCP servers](https://v2.opencode.ai/docs/mcp-servers), [providers](https://opencode.ai/docs/en/providers/)
* Goose: [config file](https://block.github.io/goose/docs/guides/config-files), [environment variables](https://block.github.io/goose/docs/guides/environment-variables), [`goose run` man page](https://www.mankier.com/1/goose-run)
* Crush: [README](https://raw.githubusercontent.com/charmbracelet/crush/main/README.md), [`crush run`](https://next-docs.charm.land/crush/cli/run.html), [MCP configuration](https://next-docs.charm.land/crush/configuration/mcps.html)
* Qwen Code: [MCP](https://qwenlm.github.io/qwen-code-docs/en/users/features/mcp/)
* Cline CLI: [configuration](https://docs.cline.bot/cline-cli/configuration)
* Continue: [CLI configuration](https://docs.continue.dev/cli/configuration), [headless mode](https://docs.continue.dev/cli/headless-mode)
* Kiro: [headless mode](https://kiro.dev/docs/cli/headless/)
* User base: [JetBrains Research, Aug 2026](https://blog.jetbrains.com/research/2026/08/ai-coding-agent-adoption-2026/), [Pragmatic Engineer 2026 tooling survey](https://newsletter.pragmaticengineer.com/p/ai-tooling-2026?open=false), [Tech-Insider](https://tech-insider.org/ai-coding-assistants-2026/)
