# Second engineering review

Reviewer: Claude Opus 5.5. This is the second independent review, after [the first review](REVIEW-gpt-6.3.md). I started skeptical of every claim and reran each one. Then I drove the launchers from real hosts in front of real reference servers.

Labels used throughout:

* **Verified (ran it):** I executed it on this machine and observed the result.
* **Reasoned:** read from the spec, docs or code, and not executed.

All runs used x86-64 Linux, Rust 1.100.1 stable and 1.85.0, and Python 3.14.10 and 3.8.20. Caches and host configs lived in scratch directories, and every process I signalled was one I had spawned. Nothing was committed, staged, pushed or published.

## Verdict

The first review left a sound structure: a single-owner event loop, generation-tagged upstream events, a POSIX supervisor, bounded queues and a strong differential harness. I kept all of that.

Its central product claim did not survive contact with real hosts. Its tests used an *unversioned* synthetic probe. The two hosts I could run (Claude Code 2.1.348 and Codex 0.177.4) both send a *versioned* `server/discover` before every handshake. Against today's TypeScript-SDK reference servers, which are dual-era, that probe started the real server in essentially every session. That defeats the tool's only purpose. Codex also defeated the list cache by itself, through a `_meta.progressToken`. Several robustness changes in the first review turned slow or large-but-valid traffic into hung calls or killed sessions.

After the changes below, every host and server pair I could run starts the server only in the first session, and when a tool is actually called. The table under "Real host evidence" has the numbers.

## Findings

Severity reflects user impact for the tool's stated purpose: "do not start servers that are not used".

| # | Severity | Finding | Evidence | Status |
| --- | --- | --- | --- | --- |
| 1 | Critical | Dual-era servers never stay lazy under dual-era hosts | Verified with Claude Code and Codex in front of server-everything 2.4.1 | Fixed |
| 2 | Critical | Claude Code's versioned probe starts legacy servers after the five-minute hint | Verified | Fixed |
| 3 | Critical | Codex `tools/list` is never cached | Verified with real Codex traffic | Fixed |
| 4 | High | Startup `list_changed` burst leaves nothing cached | Verified with Codex and server-everything | Fixed |
| 5 | High | Valid large or duplicate-key replies are dropped and the call hangs forever | Verified | Fixed |
| 6 | High | Slow host plus notification burst kills the session | Verified | Fixed |
| 7 | High | Replacing the launcher on disk breaks later starts in running sessions | Verified | Fixed |
| 8 | Medium-high | 250 ms + 300 ms shutdown grace kills servers that flush on EOF | Verified | Fixed |
| 9 | Medium | Server stderr discarded | Verified | Reversed |
| 10 | Medium | `clientInfo.version` in the cache key | Verified traffic, reasoned impact | Fixed |
| 11 | Medium | `wrap` drops the entry's env from the cache identity | Verified | Fixed |
| 12 | Medium | Server-ended `subscriptions/listen` dropped | Verified by test, spec quoted | Fixed |
| 13 | Medium | Client roots/progress notifications start a stopped server | Verified by test | Fixed |
| 14 | Medium | A probe still pending at `initialize` kills and restarts the server | Verified by test | Fixed |
| 15 | Low | Codex TOML wrap re-spells arrays and ignores env | Verified by unit test | Fixed |
| 16 | Low | Deep JSON error text differs between the launchers | Verified | Fixed |
| 17 | Low | Windows `npx` resolves to the extensionless POSIX script | Reasoned only | Fixed |
| 18 | Test quality | Secret-leak assertion was vacuous | Verified | Fixed |

### 1. Critical: dual-era servers never stay lazy under dual-era hosts

**Verified (ran it).** The probes ran directly against the servers:

* server-everything 2.4.1 and server-filesystem 2.4.3, both TypeScript SDK 2.x, answer a versioned `server/discover`.
* They also accept a legacy `initialize`, but only right after `server/discover`. After any other 2026-era traffic they reject it with -32022.

**Before (forwarding design):**

* Claude Code 2.1.348 forwards the versioned probe, gets a 2026 answer and goes modern. It sends `server/discover`, `subscriptions/listen`, `server/discover`, then modern lists.
* server-everything lists carry `ttlMs: 60000`. server-filesystem's discover is `ttlMs: 0` and `cacheScope: private`.
* So every Claude Code or Codex session after a minute started the server. Claude Code's open `subscriptions/listen` then pinned it against idle stop.

I observed this with intermediate builds that still forwarded the probe. The first-review tree has the same forwarding path (reasoned from `src/proxy.rs`).

**After:** the launcher holds the host's first probe answer and tries a legacy `initialize` on the same process. It uses the host's own probe `clientInfo` and capabilities, minus `extensions`, and protocol 2025-11-25.

* **If the server accepts:** the probe is answered with -32601. The host falls back to legacy, which the spec allows. The handshake result is reused for the host's real `initialize` when the params match exactly, as Claude Code's do. An era marker records this for later sessions.
* **If it refuses:** the host gets the server's real answer and stays modern.

Results:

* Claude Code + server-everything: the first session makes 1 start, later no-tool sessions 0, and a tool session 1.
* Codex + server-everything: the first session makes 2 starts, later sessions 0.

Tests: `test_dual_era_server_becomes_lazy`, `test_dual_era_mismatched_handshake`, `test_modern_only_server_stays_transparent`, `test_no_speculation_mid_session`, `test_pipelined_probe_and_initialize`, `test_warm_learns_dual_era`, `test_failed_initialize_forgets_era`.

### 2. Critical: the five-minute hint let Claude Code's probe start legacy servers

**Verified (ran it).** The first review cached a -32601 discover answer as a five-minute "unsupported discovery" hint:

* Aging the hint to 301 s raised the start count from 1 to 2 for a no-tool Claude Code-style session.
* A -32602 answer was never hinted. FastMCP v1 (`mcp` 1.30) answers -32602, so for it every session started the server.

The hint is replaced by a durable per-server era marker under the legacy TTL:

* Any legacy error except -32022 counts, and that exact error is what gets replayed.
* A successful legacy handshake also writes the marker, including the speculation in finding 1, `warm` and `doctor`.
* A failed legacy handshake removes the marker.

Tests: `test_probe_legacy_marker_is_durable` (-32601 and -32602), `test_warm_records_server_era`.

### 3. Critical: Codex lists were never cached

**Verified (ran it).** I recorded real Codex 0.177.4 traffic: it sends `tools/list` with `{"_meta":{"progressToken":0}}`. The first review cached only empty params, so every Codex session forwarded the list and started the server. Params containing only `_meta` are now a plain listing in both launchers.

Tests: `test_codex_list_with_progress_token`, Rust unit test `list_params_and_ids`.

### 4. High: a startup change burst left nothing cached

**Verified (ran it).** server-everything 2.4.1 sends four `notifications/tools/list_changed` right after `initialize`. Each one invalidated the cached lists. Codex lists once and never lists again, so nothing was ever stored and every Codex session started the server.

The launcher now marks the list stale, waits until notifications stop for 250 ms, then re-lists from the live server. It does not forward a synthetic notification. Idle stop waits for those refreshes.

Test: `test_refresh_after_startup_list_changed` (peer mode `burst`).

### 5. High: large-but-valid or duplicate-key replies were dropped and the call hung

**Verified (ran it).** Two causes:

* **Ceiling counted string contents.** The first review's one-million structural-element ceiling counted commas and colons inside strings. A tool returning a 3 MB text result with 1.5 million commas, which is ordinary CSV, was "too large". The reply was dropped, and the host's call never completed.
* **Strict decoding on the wire.** A reply with a duplicate key failed the same way.

Fixes, in both launchers:

* The ceiling now counts only outside strings.
* Wire decoding keeps the last duplicate key. Strict decoding stays for config and cache files.
* An undecodable upstream reply whose `id` can still be scanned becomes a -32603 error for that call. An undecodable client frame gets -32700 with its scanned id.

The ceiling stays at 1,000,000. I briefly raised it to 4M, measured 0.8–1 GB RSS for a single frame at that ceiling and reverted. At 1M the peak measured 100–250 MB.

Tests: `test_wire_fidelity`, Rust unit tests `wire_decoding` and `id_scanner`.

### 6. High: a slow host could lose its session

**Verified (ran it).** The first review capped the client-bound writer backlog and failed the session when it filled. With a host reading slowly and a server emitting 20,000 notifications, the session died after about 688 messages.

The client writer now blocks the loop when full. Backpressure reaches the server through the bounded reader queue, as it would without the proxy. The server-bound writer keeps the fail-fast cap, so a server that stops reading still cannot wedge the proxy.

Test: `test_backpressure_slow_client`.

### 7. High: an upgrade broke running sessions

**Verified (ran it).** The supervisor re-executed the launcher's on-disk path. After replacing the binary, which is what a normal upgrade does, the next start or restart ran a different file, or failed with "cannot execute <server>". That message blames the server.

* **Rust:** re-executes `/proc/self/exe` on Linux. It sets its process name with `PR_SET_NAME` and keeps `argv[0]`, so `ps` and `top` still show `sleepy-mcp`.
* **Python:** passes the supervisor code to `python -I -S -c` through a private environment variable, which is removed before the server starts.

Test: `test_launcher_replaced_mid_session`. I also checked by hand that the server's environment does not contain the variable.

### 8. Medium-high: shutdown grace too short

**Verified (ran it).** 250 ms after EOF plus 300 ms after SIGTERM killed a test server that takes one second to flush on EOF. Grace is now 2 s plus 2 s. Graceful stops run on a reaper thread and are joined before exit, so the event loop never waits for them. Real servers exited within 0.03 s of EOF: server-everything and server-filesystem, measured.

Test: `test_graceful_stop_lets_server_flush`.

### 9. Medium: server stderr discarded

**Verified (ran it).** The first review stopped relaying server stderr by default. That output is the only diagnostic most users see: hosts show it in their MCP logs, and the baseline relayed it.

It is relayed again, unchanged, through a lossy 1 MiB buffer so a flood cannot block the server. The launcher's own lines still never include argv or env. The opt-in failure tail inside protocol errors stays opt-in.

Tests: `test_stderr_reaches_client_log`, and `test_framing_and_secrets` checks the launcher's own lines.

### 10. Medium: host version in the cache key

**Verified traffic; impact reasoned.** Claude Code 2.1.348 sends `clientInfo.version`, and its patch number climbs with frequent updates. Each update discarded every warmed legacy cache. The version is now left out of the profile. Every other `initialize` param stays in the key, including protocol version, capabilities and the rest of `clientInfo`.

### 11. Medium: `wrap` lost the entry's env in the cache identity

**Verified (ran it).** `wrap` moves an entry's `env` block to the host, which passes it to the launcher. The cache key only includes env keys named on the command line. So changing a token in the host config replayed the cached tool list from the old account.

`wrap` now adds `--cache-key-env K` for each env key. `unwrap` removes those flags.

Test: the updated wrap expectation in `tests/test_conformance.py`.

### 12. Medium: a server-ended subscription stream was dropped

**Verified by test; spec quoted.** The 2026-07-28 subscriptions page says that on stdio the server sends `notifications/cancelled` "solely to terminate a subscriptions/listen stream". The first review only translated cancellation of reverse requests, so this notice was dropped:

* The host never learned that its stream had ended.
* The pending listen blocked idle stop for the life of the session.

The real TypeScript client (`@modelcontextprotocol/client`) settles a listen only on that notice, keyed by its own string id. The launcher now forwards it with the host's listen id and retires the pending listen. If that listen was a batch member, it gets a -32800 cancellation error so the batch still completes.

Test: `test_server_ends_subscription` failed first on Python, once for the dropped notice and once more for the stuck batch. It now passes on both launchers.

### 13. Medium: client notifications restarted stopped servers

**Verified by test.** `notifications/roots/list_changed` or `notifications/progress` from the host started a server that had been stopped. A fresh process asks for roots itself and has no request to report progress on. Both are now dropped while the server is down.

Test: `test_client_notifications_do_not_start`.

### 14. Medium: a pending probe at `initialize` restarted the server

**Verified (ran it); impact reasoned.** When `initialize` arrived while the host's probe was still unanswered, the first review stopped the process. It failed the probe with -32000 and started a second process for the handshake. `test_pipelined_probe_and_initialize` counts 2 starts on the first-review tree. A host that gives up on a slow probe, for example during a cold `npx` download, paid the cold start twice.

The process is now kept: `initialize` goes to the same process, and the abandoned probe is answered -32601. A process that was started only for an abandoned probe is stopped if the handshake is served from cache.

Tests: `test_pipelined_probe_and_initialize`, `test_unanswered_probe_does_not_restart`, `test_abandoned_probe_on_warm_cache`.

### 15–18. Low

* **TOML round-trip.** `wrap` wrote arrays as `["a","b"]`, but Codex itself writes `["a", "b"]`, so wrap followed by unwrap changed the file. Codex TOML entries also missed finding 11: `env` inline tables and `.env` subtables were ignored. Both are fixed. Rust test `inline_tables`. Verified.
* **Deep JSON error text.** At depth 129 and deeper, Rust said "invalid JSON" while Python said "JSON too deep". Both now say "JSON too deep", with a unit test at the boundary (120 ok, 121 refused). Verified.
* **Windows `npx`.** npm ships an extensionless POSIX `npx` script beside `npx.cmd`. The resolver tried the bare name first, so it picked a file Windows cannot execute. Bare names now try only executable extensions, in PATHEXT order. Reasoned only; there is no Windows runtime here.
* **Vacuous secret test.** `assertNotIn(b"hidden", s.err)` passed because stderr had not been read at that point. It now checks the launcher's own drained lines. Verified.

## Failing-first evidence on the first-review tree

**Verified (ran it).** I copied the first-review tree to scratch and overlaid only my `tests/test_protocol.py` and `tests/peer.py`. Then I ran the 21 regression tests I added or changed against both of its launchers: its Python file and its musl binary.

18 of the 21 failed on both launchers, each for the bug it targets. For example:

* `test_codex_list_with_progress_token` asserted `2 != 1 : a progressToken in _meta defeated the cache`.
* `test_probe_legacy_marker_is_durable` failed for -32601 (`2 != 1`) and for -32602 (`4 != 3`).
* `test_dual_era_server_becomes_lazy` got no probe error, because the probe was forwarded.
* `test_wire_fidelity` and `test_server_ends_subscription` timed out with no reply.
* `test_pipelined_probe_and_initialize` counted 2 starts.

Two of the 18 fail on a weaker point. `test_unanswered_probe_does_not_restart` and `test_abandoned_probe_on_warm_cache` see -32000 instead of -32601 for the abandoned probe. The first review did answer it, by killing the process.

The three that pass there guard against regressions in my own changes: `test_no_speculation_mid_session`, `test_modern_only_server_stays_transparent` and `test_framing_and_secrets`.

## First-review claims I disproved

| First-review claim | What I found |
| --- | --- |
| Claude Code probe "verified" | The conformance check sends `{"_meta":{}}`, an unversioned probe. The real probe is versioned, carries `title`, `description` and `websiteUrl` in clientInfo, and was forwarded. Verified. |
| "A legacy peer answering discovery with method-not-found … now starts once" | True only for five minutes, and never for -32602 servers. Verified. |
| Structural ceiling as safe malformed-input recovery | It rejected valid large text replies and hung the call. Verified. |
| "Bounded pipe queues" verified by blocked-pipe tests | Toward the host, the bound killed healthy sessions. Verified. |
| Suppressing default stderr as hardening | Reversed. It removed the user's only diagnostic, and the secret test that backed it was vacuous. Verified. |
| Grace periods "bounded escalation" | Bounded, but too short for ordinary flush-on-exit servers. Verified. |
| Profile-specific identity | Correct in principle. Including `clientInfo.version` made it churn on every host update. Reasoned. |

The first review's statements about the minimum toolchain, Python 3.8, musl, the differential harness, cross-language cache reuse, batch handling, decimal ids and process-group cleanup all held up when I reran them.

## My own mistakes, caught in the hostile second pass

* **A 4M structural ceiling.** It measured up to about 1 GB RSS for one frame. Reverted to 1M.
* **The supervisor showed as `exe` in `ps`** after the `/proc/self/exe` change, and the Python supervisor's command line held its whole source. Fixed with `PR_SET_NAME` plus argv[0], and with env-delivered code.
* **An abandoned probe got no answer** in my intermediate design. This happened when `initialize` arrived while it was pending or on a warm cache hit, and it violates JSON-RPC. It now gets -32601 (`test_abandoned_probe_on_warm_cache`, `test_unanswered_probe_does_not_restart`).
* **An end-of-session legacy check.** This was my first era design. It failed against the real server-everything, which was era-locked after modern traffic. The speculative handshake moved to probe time.
* **Speculation mid-session.** A later `server/discover` in a modern session would have been answered -32601 and lost server state. It is now limited to the first request of a process (`test_no_speculation_mid_session`).
* **A Python `AttributeError`.** My re-list reached a refresh path whose `previous` map the Python launcher only set after a restart. It is now initialized.
* **Peer crash on a null clientInfo** in the speculative handshake. A default clientInfo is now sent.
* **Server-ended listens dropped** (finding 12). I found this while re-reading the subscriptions text in the second pass.

## Real host evidence

**Verified (ran it).** These runs used the Rust release binary only, with scratch config directories. Claude Code got its token through the environment. Codex used a copied `auth.json` with the refresh token replaced, and the real file's hash was unchanged. Session counts are server process starts.

| Host and server | First session | Later no-tool sessions | Tool session |
| --- | --- | --- | --- |
| Claude Code 2.1.348, legacy recorder | 1 | 0 | 1, `ECHO:zebra` |
| Claude Code 2.1.348, server-everything 2.4.1 | 1 (one `initialize`, reused) | 0 | 1, `Echo: giraffe` |
| Claude Code 2.1.348, server-filesystem 2.4.3 | 1 | 0 | 1 each |
| Codex 0.177.4, legacy recorder | 1 | 0 | — |
| Codex 0.177.4, server-everything 2.4.1 | 2 | 0 | `Echo: okapi` (earlier build) |

* **Roots relay.** In the filesystem tool session, a read outside Claude Code's workspace root was refused by the server, and a read inside returned `kiwi-42`.
* **Hard kill.** Killing the host mid long-running tool left no process behind within 6 s.
* **Launcher SIGKILL.** With either launcher, killing it mid call removed the supervisor and server within 0.05 s.
* **Idle stop.** At 1 s the server really exited. The next call restarted it, returned `Echo: two` and carried the restart notice.
* **No HOME, read-only cache parent.** Both launchers serve live and log "cache unavailable".
* **doctor.** On server-everything it prints `direct ok 16 tools 0.455s cache=saved` and exits 0. On a missing command it prints `FAIL … not installed` and exits 1.
* **Gemini CLI 0.73.0** needs an API key and was not exercised.

## Build, size and memory

**Verified (ran it).**

* **Static checks.** `cargo fmt --check` passes. `cargo clippy --locked -- -D warnings` reports 0 issues for x86_64-unknown-linux-gnu (`--all-targets`), x86_64-pc-windows-gnu, x86_64-apple-darwin and aarch64-apple-darwin.
* **Unit tests.** `cargo test --locked` passes 11 tests on stable 1.100.1 and on 1.85.0 (MSRV).
* **Dependencies.** Still `serde_json` and `libc`. Python is still stdlib-only, and its syntax was checked against 3.8 grammar and run under 3.8.20.

Binary sizes:

| Build | Bytes |
| --- | --- |
| x86-64 GNU release | 809,632 |
| x86-64 musl static-pie, now | 918,408 |
| x86-64 musl, baseline | 729,992 |
| x86-64 musl, after first review | 852,840 |

Idle memory of the musl launcher on a warm cache hit with no server running, over several samples:

| Tree | RSS | Private anonymous | Threads |
| --- | --- | --- | --- |
| Baseline | 716–756 kB | 96 kB | 2 |
| After first review | 944–1024 kB | 240 kB | 3 |
| Now | 852–952 kB | 112 kB | 3 |

The remaining growth over the baseline is clean, shared, file-backed pages of the larger binary: 664 kB grew to 804 kB, and that memory is reclaimable and shared between launchers. Private memory is up 16 kB, which is the client-writer thread that keeps the loop from blocking on the host pipe. I judged that worth keeping. README still says "about 0.9 MiB".

## Remaining risks and open questions

**Reasoned unless stated.**

* **Dual-era servers are moved to the legacy era.** Hosts then cannot use 2026-only features with them: `subscriptions/listen`, multi-round-trip results, and TTL-governed modern caching. A client that speaks only 2026 would get -32601 from a dual-era server that would have served it. `--no-cache` keeps the 2026 era. Maintainer decision: add an explicit `--modern` opt-out per server?
* **Modern-only servers remain non-lazy.** Their caching is bounded by their own TTLs, and an open `subscriptions/listen` still pins them. Parking listen requests while the server is stopped was designed but not implemented.
* **Speculation is retried in every session for modern-only servers,** at the cost of one extra round trip on a running process. There is no negative marker.
* **Upgrades across eras.** The era marker shares the seven-day legacy TTL. A server upgraded from dual-era to modern-only costs one failed handshake, which removes the marker.
* **Codex's first session makes two starts.** Its `initialize` params (2025-06-18, Codex capabilities) differ from the speculative handshake, so that process is replaced. Later sessions make none.
* **Escaped descendants.** Processes that call `setsid` escape the process group. They are reaped by the Linux subreaper but not signalled.
* **Process-group difference.** The Python supervisor uses `setsid` and Rust uses `setpgid`. Both are verified to clean up the tested trees.
* **Reserved serde key.** A wire object whose only key is `$serde_json::private::Number` may decode as a number in Rust, because of `arbitrary_precision`. Reasoned, not exercised.
* **Coverage gaps.** Not exercised: Gemini CLI, desktop hosts, native Windows and macOS runtime, and long-duration workloads. The real-host runs used the Rust launcher. The Python launcher was covered by the same protocol, interop and stress suites.

## Final output excerpts

**Verified (ran it).** These are literal tails from the last runs, after every change above.

The `rc=` lines come from my runner script. The interop excerpts are filtered to result lines; the SDK servers' own stderr banners are omitted.

### Cargo test (stable 1.100.1)

`cargo test -j2 --locked`

```text
Running unittests src/main.rs (<target>/debug/...)
running 11 tests
test cache::tests::sha256_known_vector ... ok
test proxy::tests::distinguish_probe ... ok
test proxy::tests::accept_only_complete_pages ... ok
test codex::tests::inline_tables ... ok
test cache::tests::canonical_profile ... ok
test codex::tests::comments ... ok
test tests::parses_generic_command ... ok
test tests::id_scanner ... ok
test proxy::tests::list_params_and_ids ... ok
test tests::rejects_bad_input ... ok
test tests::wire_decoding ... ok
test result: ok. 11 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.10s
```

### Cargo test (MSRV 1.85.0)

`cargo test -j2 --locked`, with the 1.85.0 toolchain's cargo and rustc

```text
test result: ok. 11 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.11s
```

### Rust release conformance

`SLEEPY_MCP_BIN=<release>/sleepy-mcp python3 tests/test_conformance.py`

```text
test_toml (__main__.Cases.test_toml) ... ok
test_unanswered_probe_does_not_restart (__main__.Cases.test_unanswered_probe_does_not_restart) ... ok
test_warm_doctor_list_forget (__main__.Cases.test_warm_doctor_list_forget) ... ok
test_warm_extension_and_cache (__main__.Cases.test_warm_extension_and_cache) ... ok
test_warm_learns_dual_era (__main__.Cases.test_warm_learns_dual_era) ... ok
test_warm_records_server_era (__main__.Cases.test_warm_records_server_era) ... ok
test_wire_fidelity (__main__.Cases.test_wire_fidelity) ... ok

----------------------------------------------------------------------
Ran 54 tests in 27.984s

OK
PASS protocol, transport, cache and config regressions

ALL PASSED
rc=0
```

### Rust musl conformance

`SLEEPY_MCP_BIN=<musl>/sleepy-mcp python3 tests/test_conformance.py`

```text
----------------------------------------------------------------------
Ran 54 tests in 27.974s

OK
PASS protocol, transport, cache and config regressions

ALL PASSED
rc=0
```

### Python conformance (3.14.10)

`python3 tests/test_conformance.py`

```text
----------------------------------------------------------------------
Ran 54 tests in 39.954s

OK
PASS protocol, transport, cache and config regressions

ALL PASSED
rc=0
```

### Python 3.8.20 conformance

`python3.8 tests/test_conformance.py`

```text
----------------------------------------------------------------------
Ran 54 tests in 37.425s

OK
PASS protocol, transport, cache and config regressions

ALL PASSED
rc=0
```

### Differential

`SLEEPY_MCP_BIN=<release>/sleepy-mcp python3 tests/differential.py`

```text
PASS differential wire and shared cache in both directions
rc=0
```

### Rust stress

`SLEEPY_MCP_BIN=<release>/sleepy-mcp python3 tests/stress.py`

```text
PASS 300 startup requests, 3000 calls (fds, threads, RSS KiB) (6, 6, 3420) (6, 6, 3424)
PASS 20 MiB round trip
PASS malformed byte stream
PASS concurrent cache writers/readers
PASS TERM/HUP/INT/KILL with grandchildren
PASS repeated idle, crash and restart
PASS blocked pipes and deadlines
rc=0
```

### Python stress

`python3 tests/stress.py`

```text
PASS 300 startup requests, 3000 calls (fds, threads, RSS KiB) (6, 6, 24740) (6, 6, 24844)
PASS 20 MiB round trip
PASS malformed byte stream
PASS concurrent cache writers/readers
PASS TERM/HUP/INT/KILL with grandchildren
PASS repeated idle, crash and restart
PASS blocked pipes and deadlines
rc=0
```

### Rust interop (SDK and Inspector)

`SLEEPY_MCP_SDK=<scratch> SLEEPY_MCP_REQUIRE_SDK=1 SLEEPY_MCP_BIN=<release>/sleepy-mcp python3 tests/interop/run.py`

```text
PASS TS everything list_changed roots sampling elicitation progress
PASS TS filesystem roots
PASS TS FastMCP
PASS TS time
PASS Python SDK everything
PASS Python SDK filesystem
PASS Python SDK FastMCP
PASS Python SDK time
PASS Inspector CLI tools/list
rc=0
```

### Python interop (SDK and Inspector)

`SLEEPY_MCP_SDK=<scratch> SLEEPY_MCP_REQUIRE_SDK=1 python3 tests/interop/run.py`

```text
PASS TS everything list_changed roots sampling elicitation progress
PASS TS filesystem roots
PASS TS FastMCP
PASS TS time
PASS Python SDK everything
PASS Python SDK filesystem
PASS Python SDK FastMCP
PASS Python SDK time
PASS Inspector CLI tools/list
rc=0
```
