# Compatibility and evidence

Verified means a local run on x86-64 Linux unless a row or section says macOS. Reasoned means a conclusion from code, a schema or linked documentation. A config fixture only verifies the editor. The first review used no live accounts. The second and third reviews ran the real Claude Code and Codex CLIs, with temporary config homes and cache directories, in front of the Rust release binary. Desktop apps and remote services were not used. Exact commands and output are in the review logs ([first](history/REVIEW-gpt-6.3.md), [second](history/REVIEW-opus-5-5.md), [third](history/REVIEW-opus-5-5-r3.md), [slow discovery](history/REVIEW-gpt-6.3-r2.md)).

## Protocol

| Revision | Verified locally | Reasoned limits |
| --- | --- | --- |
| [2024-11-05](https://modelcontextprotocol.io/specification/2024-11-05/basic) | Version sent and cache identity tested with the fake peer | Legacy wire subset. No historical SDK installed |
| [2025-03-26](https://modelcontextprotocol.io/specification/2025-03-26/basic) | Client and server batch fixtures, mixed requests and notifications, version profile | Nested requests inside a batch are dispatched individually |
| [2025-06-18](https://modelcontextprotocol.io/specification/2025-06-18/basic) | Cold and cached initialize, listing, call and reverse request fixtures | Batch tolerance remains enabled |
| [2025-11-25](https://modelcontextprotocol.io/specification/2025-11-25/schema) | Negotiated-version mismatch, task methods and legacy callbacks | No end-to-end durable task implementation tested |
| [2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/schema) | Direct RPC, discovery with and without fallback, discovery and listings cached under the proxy's own policy for `ttlMs: 0`, short-TTL and `private` servers, served `ttlMs`/`cacheScope`, listen parking, bridging, replay after idle stop, host and server cancels, refresh after start, and modern-only, dual-era and legacy-only fake servers | No complete MRTR, extension or subscription service certification. Resource-update notifications are only reasoned |
| Unknown revisions | Future request with a different negotiated reply, custom methods and errors | The endpoints remain responsible for selecting a common version |

## Servers and clients

The following SDK runs used each launcher separately. The TS column uses the official TypeScript SDK from JavaScript. The Python column uses the official Python client. Inspector ran in CLI mode only.

| Server | TS SDK 1.32.2 | Python SDK 2.3.0 | Inspector 2.19.0 |
| --- | --- | --- | --- |
| Everything 2.4.1 (dual-era) | Verified list, echo, prompts, resources, roots, sampling, elicitation, progress and tools changed | Verified list and echo | Verified tools/list |
| Filesystem 2.4.3 (dual-era) | Verified list and list_allowed_directories in a scratch directory | Verified list and list_allowed_directories | Reasoned only |
| FastMCP from Python mcp 1.30.0 | Verified list and echo | Verified list and echo | Reasoned only |
| mcp-server-time 2026.12.5 via uvx | Verified list and get_current_time | Verified list and get_current_time | Reasoned only |
| mcp-remote | No SDK run | No SDK run | No Inspector run |

**Local bridge, verified separately.** In the [stdio benchmark](../benchmarks/results.md), `npx -y mcp-remote URL` completed the handshake, listed tools and called a tool through sleepy-mcp against a local mock HTTP server. The bridge probed OAuth discovery paths each time it started. Its idle process tree used 145 MiB PSS directly (median of five runs), excluding the mock. No live service or login was tested.

**Native URLs, reasoned.** A client connecting directly over HTTP or SSE has no local server process for sleepy-mcp to wrap. The client still needs to connect and request listings each session. The benchmark didn’t measure that traffic.

| Host | Config or transport evidence | Application runtime |
| --- | --- | --- |
| [Claude Code](https://code.claude.com/docs/en/mcp) | Verified project and top-level JSON | Verified 2.1.348 (`claude -p --model haiku`) with the Rust launcher. Third review: server-everything 2.4.1 (dual-era) and the modern-only, dual-era and legacy-only fake servers. A prompt discovery reply keeps the host in the 2026 era. The [slow discovery review](history/REVIEW-gpt-6.3-r2.md) also verified a cold probe timeout against server-everything, followed by reuse of the host's legacy catalog. Starts: 1 cold, 0 warm without a tool call, 1 warm with a call, the call succeeding. One listen acknowledgement per session. Second review: roots relay, server-filesystem 2.4.3 and a hard kill with no orphans |
| Claude Desktop, [Cursor](https://cursor.com/docs/context/mcp), Windsurf | Verified common mcpServers fixture and synthetic Desktop and Windsurf round trips | Reasoned only |
| [Cline](https://docs.cline.bot/mcp/configuring-mcp-servers), Roo, Kilo | Verified preservation of disabled and nested env, synthetic Roo and Kilo round trips including alwaysAllow | Reasoned only |
| [Antigravity CLI](https://antigravity.google/docs/mcp) (`agy`) | Verified `~/.gemini/config/mcp_config.json` and a project's `.agents/mcp_config.json` (mcpServers; `serverUrl` or `url` is remote) in setup fixtures. With agy 1.6.0 itself, in a sandbox: `agy mcp list` shows a wrapped entry, sessions leave the wrapped file byte-identical, and `agy mcp add` and `agy mcp disable` keep it (and its 0600 mode) | Verified 1.6.0 (`agy -p --no-server`) with a local mock in the automated matrix below. It speaks 2026-07-28 (`server/discover`, then `tools/list` and `subscriptions/listen`) and falls back to `initialize` for a legacy-only server. It starts every configured server at session start, including for a project file. Starts: 1 cold, 0 warm without a call, 1 warm with a call |
| [Gemini CLI](https://geminicli.com/docs/tools/mcp-server/) (deprecated; succeeded by Antigravity CLI) | JSON mcpServers | Verified 0.73.0 with a local mock in the automated matrix below. Its known limitations are unchanged |
| pi | JSON mcpServers, direct tool exposure | Verified with a local mock in the automated matrix below |
| [Codex CLI](https://developers.openai.com/codex/mcp/) | Verified simple TOML tables, comments, environment subtable, inline env tables and refusal of multiline args | Verified 0.177.4 (`codex exec`) with the Rust launcher against server-everything 2.4.1 and the modern-only, dual-era and legacy-only fake servers. Codex stays in the 2026 era (legacy only for the legacy-only server), with `progressToken` list requests and tool calls. Starts: 1 cold, 0 warm without a call, 1 warm with a call. Raise the host startup budget for cold downloads |
| [VS Code/Copilot](https://code.visualstudio.com/docs/copilot/reference/mcp-configuration) | Verified servers map and SSE exclusion. Input references are retained by design | Reasoned only |
| [Zed](https://zed.dev/docs/ai/mcp) | Verified nested context_servers.command.path and flat command JSON | Reasoned only |
| Continue | Reasoned manual YAML editing only | Reasoned only |
| Rust rmcp, Java and C# SDKs | Reasoned newline stdio and JSON-RPC forwarding | Reasoned only |

## Hosts, automated

**Verified (ran it), 2026-12-17.** [Runner](../tests/harness/README.md) with real Linux CLIs and a loopback mock model. The release launcher and server-everything 2.4.1 ran from local installations. All other servers are the named eras of `tests/fake_server.py`. Each repetition starts with a fresh home and cache. Counts give real server starts for cold text, warm text and warm echo. A pass requires 1/0/1, matching tool lists, one upstream call, the right tool result returned to the model, the final answer, clean exits and enforced isolation. See the [review](history/REVIEW-harness-m1.md) for traces and caveats.

This table is the **post-replay** run (the Antigravity CLI rows come from a later run, described below the table). Every row had five fresh repetitions with the same counts. The 240 sessions of the first four hosts passed containment and shutdown checks, including all 160 server exits. The listen column counts requests and acknowledgements per session. Everything is dual-era. Claude's second discovery follows its listen. Repeated tools listings on cold connections followed tool-change notifications.

<!-- harness:begin -->
| Host | Server | Opening sequence | Era | Cold lists | Listen / ack | Starts | Echo | Pass |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Claude Code 2.1.348 | fake legacy | discover → initialize | legacy | tools | 0/0 | 1/0/1 | 5/5 | 5/5 |
| Claude Code 2.1.348 | fake dual | discover → listen → discover | 2026 | tools | 1/1 | 1/0/1 | 5/5 | 5/5 |
| Claude Code 2.1.348 | fake modern-only | discover → listen → discover | 2026 | tools | 1/1 | 1/0/1 | 5/5 | 5/5 |
| Claude Code 2.1.348 | Everything 2.4.1 | discover → listen → discover | 2026 | prompts, resources, tools | 1/1 | 1/0/1 | 5/5 | 5/5 |
| Codex 0.177.4 | fake legacy | discover → initialize | legacy | tools | 0/0 | 1/0/1 | 5/5 | 5/5 |
| Codex 0.177.4 | fake dual | discover | 2026 | tools | 0/0 | 1/0/1 | 5/5 | 5/5 |
| Codex 0.177.4 | fake modern-only | discover | 2026 | tools | 0/0 | 1/0/1 | 5/5 | 5/5 |
| Codex 0.177.4 | Everything 2.4.1 | discover | 2026 | tools | 0/0 | 1/0/1 | 5/5 | 5/5 |
| Gemini CLI 0.73.0 | fake legacy | initialize | legacy | tools | 0/0 | 1/0/1 | 5/5 | 5/5 |
| Gemini CLI 0.73.0 | fake dual | initialize | legacy | tools | 0/0 | 1/0/1 | 5/5 | 5/5 |
| Gemini CLI 0.73.0 | fake modern-only | initialize rejected | none | — | 0/0 | **1/0/0** | 0/5 | 0/5 |
| Gemini CLI 0.73.0 | Everything 2.4.1 | initialize | legacy | prompts, tools ×2, resources | 0/0 | 1/0/1 | 5/5 | 5/5 |
| pi 1.10.0 | fake legacy | initialize | legacy | tools | 0/0 | 1/0/1 | 5/5 | 5/5 |
| pi 1.10.0 | fake dual | initialize | legacy | tools | 0/0 | 1/0/1 | 5/5 | 5/5 |
| pi 1.10.0 | fake modern-only | initialize → discover | 2026 | tools | 1/1 | **2/0/1** | 5/5 | 0/5 |
| pi 1.10.0 | Everything 2.4.1 | initialize | legacy | tools ×2 | 0/0 | 1/0/1 | 5/5 | 5/5 |
| Antigravity CLI 1.6.0 | fake legacy | discover → initialize | legacy | tools | 0/0 | 1/0/1 | 5/5 | 5/5 |
| Antigravity CLI 1.6.0 | fake dual | discover → listen | 2026 | tools | 1/1 | 1/0/1 | 5/5 | 5/5 |
| Antigravity CLI 1.6.0 | fake modern-only | discover → listen | 2026 | tools | 1/1 | 1/0/1 | 5/5 | 5/5 |
| Antigravity CLI 1.6.0 | Everything 2.4.1 | discover → listen (rejected cold) | 2026 | tools | 1/0 cold, 1/1 warm | 1/0/1 | 5/5 | **0/5** |
<!-- harness:end -->

**Antigravity CLI rows: verified (ran it), 2026-12-18**, in a separate run with the same runner, the Rust release launcher and five fresh repetitions per row: 60 sessions, all isolated and cleanly shut down, 40 server starts and 40 clean server exits. agy ran in Gemini API key mode (`modelProvider: "gemini"`, a dummy `GEMINI_API_KEY`, `GOOGLE_GEMINI_BASE_URL` at the loopback mock), the only mode without a Google sign-in. agy offers MCP tools lazily: the model reads the tool's schema file, then calls it through `call_mcp_tool`, which the mock does too. Its discovery and listing `_meta` hold only the protocol version, client info and capabilities. Per-conversation values appear only in `tools/call`, which always reaches the server. It sends `notifications/roots/list_changed` at varying points around discovery.

**Two strict failures remain** among the first four hosts. pi's first legacy handshake on a modern-only server still costs a separate process. Replaying the rejection improved its baseline 2/1/2 to 2/0/1 with all echoes correct. Gemini never tried discovery after the rejection. Its 1/1/1 became 1/0/0 because warm sessions fail locally. The [before and after traces](history/REVIEW-harness-m1.md) explain the counts. The full repeat preceded the final TTL invalidation correction. Five fresh repetitions of each affected row on the final build reproduced these results.

**Antigravity CLI with Everything fails one strict check, and not because of sleepy-mcp.** Starts (1/0/1) and the echo are correct in every repetition. In the cold session, Everything 2.4.1 answers agy's `subscriptions/listen` with `-32601 Method not found`, so the host gets no acknowledgement. Without sleepy-mcp, agy gets the same error from the server. A direct probe shows why: agy sends an unversioned `notifications/roots/list_changed` before the discovery reply. After that notification, Everything answers listen with `-32601`; without it, Everything acknowledges. In warm sessions, the proxy acknowledges the parked listen locally. When a tool call starts the server, the proxy opens the stream on the new connection before anything else, and Everything acknowledges it. The dual-era and modern-only fake servers acknowledge agy's listen in every phase.

### After the security hardening

**Verified (ran it), 2026-12-17**, on the hardened tree ([fixes](history/REVIEW-security-fixes.md)). It used `run.py --harness claude,codex,gemini,pi --server everything,dual --repeat 1`, once with the Rust release launcher and once with the Python launcher. The two launchers gave identical counts (cold / warm / warm with a call):

| Host | Everything 2.4.1 | fake dual |
| --- | --- | --- |
| Claude Code 2.1.348 | 1/0/1 | 1/0/1 |
| Codex 0.177.4 | 1/0/1 | 1/0/1 |
| Gemini CLI 0.73.0 | **1/1/1** | 1/0/1 |
| pi 1.10.0 | 1/0/1 | 1/0/1 |
| Antigravity CLI 1.6.0 | 1/0/1 | 1/0/1 |

The Antigravity CLI row was added on 2026-12-18 (Rust launcher: five repetitions; Python launcher: three). Everything still fails its cold listen check, as above.

**Load loop.** A separate driver on the same isolation ran 15 trials with the Rust launcher in front of server-everything 2.4.1:
- each trial used a fresh home, project and cache;
- it ran the real Claude Code 2.1.348 CLI with the mock model;
- each trial had three consecutive text-only sessions with no tool call;
- the inner wire tap served as the start recorder.

All 15 trials gave 1/0/0 starts, with no isolation, shutdown, listen or answer errors.

### Laziness cost of the hardening

| Change | Who pays | Cost | Evidence |
| --- | --- | --- | --- |
| Legacy resource listings are never persisted (H2) | Legacy-era hosts that list resources (Gemini CLI) with servers that advertise resources. Antigravity CLI lists only tools in a session (verified) | One server start in **every** session, including sessions without a tool call. Gemini CLI 0.73.0 with Everything 2.4.1: warm starts 0 → 1 (3/3 before, 3/3 after). Median warm session 1.79 s → 2.44 s with the server installed locally. A cold `npx` download adds its own time | Verified, harness before/after on the same machine |
| 2026 resource listings persist only when `public` with a positive `ttlMs` (H2) | 2026-era hosts that list resources, with servers that mark them private or give no lifetime | One start per session that lists resources | Reasoned. Claude Code with Everything 2.4.1 is unaffected (1/0/1): Everything marks them public |
| The whole `_meta` is in the 2026 key, and legacy listings with extra `_meta` bypass the cache (H2) | Hosts that put a per-session value (a trace or session ID) in `_meta` | A cache miss in every session | Reasoned. Claude Code, Codex, Gemini CLI, pi and Antigravity CLI are unaffected (rows above) |
| Era markers are per client and expire: legacy 24 h, rejection 1 h (H3) | 2026-era hosts with a legacy-only server, and pi with a modern-only server | One start per client profile after the marker expires, at most once a day (legacy) or once an hour (rejection) | Reasoned from the TTLs |
| Identity includes an interpreter's script and small executables' digests (M2) | Anyone whose launcher or script changes | One start after the change, as for any cache miss | Reasoned |
| A refused or timed-out refresh invalidates the entry (M4) | Servers that fail a refresh | The next session starts the server | Reasoned |
| `--no-cache` forgets in-memory listings on stop (H2) | `--no-cache` together with `--idle-stop` | A listing after an idle stop starts the server again | Reasoned, by design |

Idle memory and binary size were measured with `rss.py`: a warm cache, the server stopped, and the median of three runs per protocol era.

| Launcher | Before hardening | After hardening | After round 2 |
| --- | --- | --- | --- |
| Rust glibc release, size | 855,744 B | 948,560 B (+11%) | 976,824 B (+3.0%) |
| Rust musl release, size | 963,464 B | 1,057,736 B (+10%) | not measured |
| Rust glibc, idle RSS | 2.84–2.88 MiB | 2.87–2.92 MiB | 2.93–3.00 MiB |
| Rust musl, idle RSS | 0.95–0.97 MiB | 0.98–1.01 MiB | not measured |
| Python 3.14 fallback, idle RSS | 24.0 MiB | 26.9 MiB | 28.0 MiB |

Round 2 measured both trees back to back on the same day: the round-1 build at a median 3,012 KiB (Rust) and 27,536 KiB (Python), the round-2 build at 3,040 KiB and 28,690 KiB. See [the round 2 verification](history/REVIEW-security-fixes-r2.md#verification).

The Python increase comes from compiling a larger script at startup: the script is not byte-compiled when run directly. Compiling the old source alone retained 8.5 MiB, and the new one 10.7 MiB.

## Known limitations

Gemini CLI with a modern-only server, pi's extra first start, Gemini's per-session start for servers with resources and every other known gap are collected, with what to do about each, in [KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md). Gemini CLI is deprecated in favour of Antigravity CLI (`agy`), which reads its own file and has neither Gemini CLI limitation: it negotiates 2026-07-28 with a modern-only server and does not list resources in a session.

## macOS native verification

**Verified (ran it) on 2026-12-17** on an Apple M4 (arm64), macOS 27.2.1, case-insensitive APFS, against the **round-2 hardened tree** (identical source by SHA-256). Rows: the arm64 release binary, the Python launcher on Homebrew Python 3.15.3 and on Apple's `/usr/bin/python3` 3.9.6, the Rust binary driven by the 3.9.6 test harness, and the x86-64 binary under Rosetta.

| Suite | Result on every row |
| --- | --- |
| `cargo fmt --check`, `cargo clippy -D warnings`, `cargo test` (22), release build | Pass (arm64 and x86-64) |
| `test_conformance.py`, `test_protocol.py` | Pass |
| `differential.py` | Pass where run (it needs the Rust binary) |
| `stress.py` | Pass, 7 checks. The fd/thread/RSS drift check is skipped: there is no `/proc` |
| `interop/run.py` with the SDKs | Pass 9/9 (arm64 Rust, Python 3.15, Rosetta) |
| `test_security.py` (111) | Pass except three test-environment failures, below |

* **Fixed since then in the tests, not the product.** `test_m5_sweep_removes_only_exact_temporary_names` used two names that are one file on case-insensitive APFS. `test_m10_a_slow_reader_that_makes_progress_is_not_ended` assumed Linux pipe reads (256 KiB) and timer behavior and could not finish in its budget; the launchers kept the session alive in every diagnostic run. `test_h1_implicit_cache_needs_an_absolute_location` saw bytecode Apple's Python 3.9 writes under `$HOME/Library/Caches` when `HOME=.`.
* **The macOS lock race is fixed.** Concurrent cold starts and concurrent in-place `wrap` editors passed 20/20 and 40/40 on every launcher. They failed up to 14/20 and 9/40 on the round-1 tree.
* **Process cleanup.** A deleted or replaced launcher binary, ended four ways (SIGKILL, SIGTERM, stdin close, normal exit), left no server, grandchild or watchdog in 32/32 cases. A server that ignores EOF and SIGTERM was reaped within 4.5 s.
* **Stall handling with the real 60 s limit.** An idle healthy client was kept for 65 s, a client that stopped reading was ended at 59.4 s, and EOF or SIGTERM behind a backlog ended the session in under 0.5 s.
* **Size and memory.** Binary 919,312 B (arm64) and 912,824 B (x86-64). Idle warm-cache RSS: 2.62–2.66 MiB (Rust arm64), 4.2–4.4 MiB (Rust under Rosetta), 33.6 MiB (Python 3.15.3), 26.0 MiB (Python 3.9.6).
* **Not run on macOS.** Python 3.8 itself, the real-CLI harness (it needs Linux namespaces) and the fixes made during release preparation (quota accounting, record names, linked locks, number spelling; see [DESIGN.md](DESIGN.md#revisions-before-the-first-release)). Those need one more native run of `test_security.py`, `differential.py` and `test_protocol.py` before the macOS rows can be called current.

## Platforms

| Target | Build evidence | Runtime evidence |
| --- | --- | --- |
| x86_64 Linux GNU | Verified stable Rust and local install. The third review relied on clippy's `incompatible_msrv` lint for 1.85, with no 1.85 toolchain installed | Verified conformance, stress and interop |
| x86_64 Linux musl | Verified static release build | Verified conformance |
| aarch64 Linux musl | Verified static release cross-build with rust-lld | Reasoned only |
| x86_64 and aarch64 macOS | Verified natively (Apple silicon; x86_64 under Rosetta): fmt, clippy, unit tests and release builds of the round-2 tree | **Verified natively on the round-2 tree** ([summary](#macos-native-verification)): every suite passes apart from three test-environment problems since fixed in the tests. The round-1 lock-open race (`ENOENT` during a concurrent unlink) is fixed natively. The release-preparation fixes still need a native re-run |
| Windows x86_64 GNU | Verified cargo check and clippy | Reasoned experimental job and shim handling, no Windows runtime |
| Windows x86_64 MSVC | Reasoned draft workflow | Reasoned only |
| Python | Verified 3.8.20 and 3.14.10 on Linux: release preparation ran every suite under both, with both launchers (under 3.8 one TOML check is skipped because it needs `tomllib`). Apple's 3.9.6 and Homebrew 3.15.3 on macOS for the round-2 tree | Verified on Linux and macOS, experimental on Windows |

**Idle memory per server.** The [five-run Linux benchmark](../benchmarks/results.md) sampled the whole process tree 3 seconds after the handshake and tool list. PSS splits shared pages among processes. Median PSS was 119–164 MiB for `npx -y` (both Node processes, including `npm exec`), 104 MiB for `uvx` and about 1.5 MiB for sleepy-mcp 0.3.0 (glibc) with a warm cache. Summing RSS counts shared pages repeatedly and gives 196–235 MiB for the `npx` trees. The linked tables list all server and runtime versions.

**Earlier launcher RSS by platform** (warm cache, server stopped): about 1 MiB for the Linux x86-64 musl build, 3 MiB for the Linux glibc build, 2.6 MiB for Rust on macOS arm64, and 26 to 34 MiB for the Python fallback (28 MiB with Python 3.14 on Linux; 26 and 34 MiB with Python 3.9 and 3.15 on macOS). The roughly 1 MiB figure applies only to the static Linux musl build.

**Windows remains experimental** (review finding L7). These gaps are known and untested:
* **Batch shims (`.cmd`, `.bat`).** They are refused when any argument holds a listed shell metacharacter, but command-interpreter parsing is not fully covered by that list. Prefer a native executable or an explicit interpreter.
* **Process cleanup.** The fallback runs a bare `taskkill` resolved from `PATH`. Rust waits for its output without a timeout, and Python's timed fallback can raise before its kill and wait.
* **Early descendants.** The job object is assigned after the child starts, so descendants it creates first can escape the job.
* **Cache, backups and edited configs.** They get none of the POSIX owner and mode checks. Replacement files inherit the directory's ACLs, and reparse points (junctions) are not checked.
* **No locks.** Cold starts are not coalesced, record merges take no directory lock and replace a record without checking that it is the one they read, and concurrent in-place edits are not serialized. The lock-open retry and the lock identity check of round 2 are POSIX only.
* **Native evidence.** The job-object layout and the shim handling have only been type-checked, with no native runtime test.

The proxy speaks stdio to a server or a local bridge. It doesn’t handle HTTP, SSE or LSP framing itself. The host owns user approval, server configuration, OAuth and executable trust. Servers can change behavior based on data the proxy cannot see. Read the [cache and process limits](DESIGN.md) before enabling restart or sharing a cache directory.
