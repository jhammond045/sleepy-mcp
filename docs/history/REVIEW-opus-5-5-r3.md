# Third engineering review: lazy in both eras, no configuration

Reviewer: Claude Opus 5.5. This follows the [second review](REVIEW-opus-5-5.md). The owner made one decision before work started, and this review does not reopen it. The decision is **zero configuration**: no new flag, config key or environment variable. The goal is cold-start laziness in both protocol eras, so the real server starts only when a tool call, or another request that genuinely needs it, arrives.

Labels used throughout:

* **Verified (ran it):** I executed it on this machine and observed the result.
* **Reasoned:** read from the spec, docs or code, and not executed.

All runs used x86-64 Linux, Rust 1.100.1 stable, and Python 3.14.10 plus 3.12.16 for the conformance suite. Caches and host config homes lived in scratch directories under `~/.cache/sleepy-mcp-r3`. `~/.claude*` and `~/.codex*` were not modified: the `~/.codex/auth.json` hash was the same before and after. The scratch Codex auth copy had its refresh token blanked and was deleted afterwards, and the Claude token was passed only through the environment. Every process I signalled was one I had spawned. Nothing was committed, staged, pushed or published.

## Verdict

The second review made dual-era hosts lazy by steering them into the legacy era. Steering needed a speculative legacy `initialize` after the host's probe, a 5 s timer, a held probe answer and an era marker. Modern-only servers still started in every session, and `--no-cache` was the documented way to keep a host in the 2026 era.

The 2026 era is now as lazy as the legacy era by itself, so the steering is removed. The host keeps the era it chose. Discovery and listings are cached under sleepy-mcp's own policy, and Claude Code's `subscriptions/listen` is answered locally while the server is stopped. With Claude Code 2.1.348 and Codex 0.177.4 in front of a dual-era server (server-everything 2.4.1) and a modern-only server, starts are 1 for a cold session, 0 for a warm session without a tool call, and 1 for a warm session with a call. **Verified (ran it).** The era marker survives only for legacy-only servers, where it is still needed (see "Legacy-era steering re-evaluated").

## What changed

### 2026-era caching on sleepy-mcp's own policy

* **Eligible:** `server/discover`, and `tools|prompts|resources|resources/templates` lists when params hold nothing but `_meta`. A listen's acknowledgement is also stored, per filter.
* **Only complete results:** `resultType` absent or `complete`, a list array and no `nextCursor`, or discovery with `supportedVersions` and `capabilities`. Errors, cursor pages, `input_required`, retries and per-call results are never stored. `tests/test_protocol.py: test_modern_results_never_cached` covers pages, list errors and an unknown listen filter.
* **Key:** the legacy identity (name, resolved argv, executable size and mtime, cwd, explicit env and `--cache-key-env`) plus `["modern", method, profile, other params]`. The profile is `[protocolVersion, clientInfo without version, clientCapabilities]`. Other `_meta` keys are ignored. That covers Codex's `progressToken`, Claude Code's tool-use ID and vendor keys.
* **Reuse:** the server's `ttlMs: 0`, short TTLs and `cacheScope: private` no longer decide reuse. Snapshots follow `--cache-ttl` like legacy ones. They are replaced by every live fetch and fetched again after every start. The spec rationale is in [DESIGN.md](../DESIGN.md#cache-identity-and-freshness). `private` allows reuse "for the same authorization context". This cache is per user (0700), per configuration and per credential variable, so it never crosses contexts. *(Superseded by the security review: the key cannot see ambient credentials, and resource listings now persist only when public. See [REVIEW-security-fixes.md](REVIEW-security-fixes.md) H2.)*
* **What the host sees on a served copy:** `ttlMs: 300000`. `cacheScope` is the server's `public` if it sent that, otherwise `private`.
  * **Why rewrite the TTL.** The server's value describes a fetch that may be days old, and a `0` makes a TTL-honouring host ask before every use.
  * **Why five minutes.** It equals server-everything's own discovery TTL. It bounds how long a host without a listen stream (Codex) keeps a listing that sleepy-mcp refreshed after a start. Clients SHOULD NOT poll on TTL, so it causes no chatter.
  * **Why keep the scope.** Changing private to public would let a shared gateway behind the host cross users, which the spec forbids. Changing public to private is allowed but pointless.
  * **Live results** relayed from a running server are unchanged.
* `FORMAT` is now 5, so second-review markers and snapshots are ignored.

### `subscriptions/listen` parked while stopped

* **Parked.** While the server is stopped, a listen is acknowledged locally with the host's listen ID as subscription ID. The filter is the server's own acknowledgement of the same filter and profile from an earlier run. Without one, it is derived from the cached discovery capabilities the way the TypeScript SDK does it. On a cold cache the listen starts the server, and the real acknowledgement goes through.
* **Idle stop.** An acknowledged listen is not an open request, so idle stop still happens.
* **Bridged.** On any start, parked listens are opened upstream with the host's exact params before the waiting calls go out. This matches how legacy subscriptions are replayed. The server's acknowledgement is cached and swallowed, because the host already has one and the spec allows only one. Subscription IDs are remapped both ways.
* **Ends and cancels.** A server-ended stream (`notifications/cancelled` or a final result) reaches the host and is dropped. A host cancel is forwarded if the stream is open upstream.
* **Stop and restart.** On stop, streams are parked again and reopened on the next start. A listen still waiting for its first acknowledgement fails with the stop reason.
* **Refresh after start.** Every listing served from the cache in this session is fetched again. A difference is stored and announced as `notifications/{tools,prompts,resources}/list_changed` on each stream whose acknowledged filter covers it.
* **Server-announced changes.** A server's own `list_changed` still reaches the host, invalidates the related 2026-era entries, and triggers a re-fetch 250 ms after notifications go quiet.

What is lost while stopped, and what a restart after idle stop does mid-listen, are documented in [DESIGN.md](../DESIGN.md#protocol-boundaries) under *Listen streams*.

### Legacy-era steering re-evaluated

These are removed:
* The speculative legacy handshake (`held`, `held_init`, `spec_init`, `Kind::Check`, `CHECK_SECS`, `LEGACY_VERSION`, `first_uid` and the `speculative_init` helpers, in both implementations).
* The `-32601` answer to the probe for servers that also speak 2026-07-28.
* The README text about `--no-cache` keeping hosts in the 2026 era.

These remain:
* **The era marker, for legacy-only servers.** It is written on a legacy probe error, or when the probe went unanswered, initialize worked and no late answer arrived. Without it, a dual-era host probing a legacy-only server would start the server in every session just to learn that the probe fails. Evidence: Claude Code and Codex against `fake_server.py --era legacy` gave 1 start cold, 0 warm (the probe got `-32601` locally) and 1 with a call. **Verified (ran it).**
* **`warm` and `doctor` probing.** They probe only to learn this. A late valid answer to an abandoned probe is still cached for host sessions and keeps the server in the 2026 era (`test_late_probe_answer_keeps_modern_era`).

### Tests and fixtures

* `tests/fake_server.py --era legacy|modern|dual`. Modern discovery and lists return `ttlMs: 0, private`, and the listen is acknowledged with the honoured subset. In the dual era, the legacy initialize is refused with -32022 after other 2026-era traffic, as with the TS SDK.
* `tests/peer.py` gained a 2026-era server (TTL modes `zero`, `private`, `slow_discover`, `pages`, `list_error`, `PEER_CHANGED`) with real listen streams. Its echo reports how many streams were open when a modern `tools/call` arrived.
* `tests/test_protocol.py` has 63 tests, up from 54, with the recorded Claude Code and Codex `_meta`. New tests:
  * `test_modern_host_dual_era_server`, `test_modern_host_modern_only_server` (`ttlMs: 0` public and private)
  * `test_codex_modern_session`
  * `test_parked_listen_bridges_and_replays`, `test_host_cancels_parked_listen`, `test_server_ends_bridged_listen`
  * `test_modern_results_never_cached`, `test_modern_refresh_after_start`, `test_announced_change_refreshes_modern_cache`
  * `test_late_probe_answer_keeps_modern_era`
  * Second-review tests that encoded steering were rewritten to the new contract: `test_modern_policy`, `test_modern_list_ignores_server_ttl`, `test_codex_legacy_server`, `test_modern_only_server_stays_transparent`, `test_warm_keeps_dual_era_modern`, `test_failed_initialize_forgets_era`.
* `tests/test_conformance.py` section 12 covers {modern, dual} fake servers × {Claude Code, Codex} sessions: cold 1, warm 0 with no live process, served TTL and scope, warm with a call 1, and one acknowledgement.
* `tests/differential.py` adds a 2026-era session warmed by one launcher and replayed by the other: 0 starts and identical replies apart from `ttlMs`, in both directions.
* `tests/stress.py` checks format 5. Its fd and thread check now waits for a cache write in flight. On btrfs, where fsync is slow, this check failed for the baseline as well. **Verified (ran it)**: the baseline binary failed 2 of 2 runs on `~/.cache` and passed on tmpfs.

## Evidence

### Tests written first, failing for their reason (verified, ran it)

The new `tests/test_protocol.py` was run against the untouched baseline: the Rust baseline binary and the baseline `python/sleepy_mcp.py`. Both runs gave `Ran 63 tests ... FAILED (failures=12, errors=4)`, the same 14 test methods on each launcher. The reasons:

* **`KeyError: 'result'`.** The probe was steered to `-32601` (`test_modern_host_dual_era_server`, `test_codex_modern_session`, `test_late_probe_answer_keeps_modern_era`, `test_warm_keeps_dual_era_modern`).
* **`2 != 1 : a warm session without a tool call started the server`** (`test_modern_host_modern_only_server`, `test_host_cancels_parked_listen`).
* **`60000 != 300000`.** The server's TTL was passed through.
* **`2 != 1 : private`.** A private result was not reused (`test_modern_policy`, `test_modern_list_ignores_server_ttl`).
* **`3 != 1 : a parked listen started the server`** (`test_parked_listen_bridges_and_replays`, `test_server_ends_bridged_listen`).
* **`'old' != 'new'`.** There was no refresh after start (`test_modern_refresh_after_start`, `test_announced_change_refreshes_modern_cache`).
* **`test_modern_results_never_cached`** failed on the baseline because the steering flow started extra processes: 3 instead of 2 starts, 6 instead of 5, and 7 instead of 5. It guards the new code.

Other new checks:
* **Conformance section 12:** 14 failures against each baseline launcher.
* **Differential 2026-era case:** the baseline failed at `assert starts == 1` on the cold session.
* **Bridge ordering assertion** (`streams` is 1 when the call arrives): it failed on the first version of this change with `0 != 1 : the call reached the server before the host's listen`. That build sent the waiting call before reopening the listen, and the real server-everything log showed the same order. It passes after the fix.

### Final runs on the final code (verified, ran it)

| Check | Result |
| --- | --- |
| `cargo fmt --check` | clean |
| `cargo clippy --locked --all-targets -- -D warnings` for x86_64-linux-gnu, x86_64-windows-gnu, x86_64-apple-darwin and aarch64-apple-darwin | 0 warnings each |
| `cargo test --locked` | 13 passed |
| Conformance, Rust release (gnu) | 61 PASS checks, then protocol `Ran 63 tests ... OK`, `ALL PASSED` |
| Conformance, Rust release (musl, static) | the same, `ALL PASSED` |
| Conformance, Python 3.14.10 | the same, `ALL PASSED` |
| Conformance, Python 3.12.16 | `ALL PASSED`. This ran on the previous iteration; the only later change is the listen and call ordering |
| `tests/differential.py` (Python ⇄ Rust) | `PASS differential wire and shared cache in both directions (legacy and 2026-07-28 era)` |
| `tests/stress.py` | 7 of 7 PASS for each launcher |
| `tests/interop/run.py` with SDKs (TS SDK 1.32.2, Python SDK, Inspector, server-everything, server-filesystem, FastMCP, mcp-server-time) | 9 of 9 PASS for each launcher |

### Real hosts (verified, ran it)

**Setup**
* **Binary:** the final Rust release binary (`sleepy-mcp-new` in the scratch dir).
* **Hosts:** Claude Code 2.1.348 ran as `claude -p --model haiku --strict-mcp-config --mcp-config <temp file>` with `CLAUDE_CONFIG_DIR` in scratch. Codex 0.177.4 ran as `codex exec --sandbox read-only -c approval_policy="never"` with `CODEX_HOME` in scratch.
* **Cache:** each case had its own empty `SLEEPY_MCP_CACHE`.
* **Start counting:** one recorder sat between the host and sleepy-mcp, and a second one between sleepy-mcp and the server. A start is one `start` line in the inner recorder's log.
* **Prompts:** "Reply with exactly the word OK. Do not call any tools." for cold and warm. "Call the ev server's echo tool …" for the call run.
* **Codex approval setting:** Codex refuses unannotated MCP tools under `approval_policy="never"` before sending anything ("MCP tool call requires approval"). Its first attempt on the fake servers therefore showed 0 starts and no call, which is correct for sleepy-mcp but not the intended check. All Codex runs in the table used `default_tools_approval_mode = "approve"`.

| Host | Server | Era the host used | Cold | Warm, no call | Warm + tool call | Warm served `ttlMs` / scope | Acks to host per session |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Claude Code | server-everything 2.4.1 (dual-era) | 2026 | 1 | 0 | 1, `Echo: sleepy-check-42` | 300000 / public | 1, 1, 1 |
| Claude Code | `fake_server.py --era modern` | 2026 | 1 | 0 | 1, `echo:sleepy-check-42` | 300000 / private | 1, 1, 1 |
| Claude Code | `fake_server.py --era dual` | 2026 | 1 | 0 | 1 | 300000 / private | 1, 1, 1 |
| Claude Code | `fake_server.py --era legacy` | legacy (probe answered `-32601` locally after cold) | 1 | 0 | 1 | n/a | 0 |
| Codex | server-everything 2.4.1 | 2026 | 1 | 0 | 1, `Echo: sleepy-check-42` | 300000 / public | n/a (no listen) |
| Codex | `fake_server.py --era modern` | 2026 | 1 | 0 | 1 | 300000 / private | n/a |
| Codex | `fake_server.py --era dual` | 2026 | 1 | 0 | 1 | 300000 / private | n/a |
| Codex | `fake_server.py --era legacy` | legacy | 1 | 0 | 1 | n/a | n/a |

**What the hosts sent**
* **Claude Code, every session:** `server/discover` (probe), `subscriptions/listen`, `server/discover`, the lists the server advertises, then `tools/call` only in the call run.
* **Codex:** `server/discover`, `tools/list` (with `progressToken`), then `tools/call`.

**What happened on the call-triggered start (upstream log, Claude Code + server-everything):** `subscriptions/listen` (id 1), `tools/call` (id 2), then the refresh fetches. The server's acknowledgement was swallowed, and the host saw exactly one acknowledgement in that session. No server or launcher process was alive 3 s after any host exited, and every server exited 0 on EOF.

**Second-review behaviour for comparison.** The baseline steered these hosts to legacy for dual-era servers. For modern-only servers it started the server in every session, which `test_modern_host_modern_only_server` reproduces. I did not rerun the baseline against real hosts in this review. **Reasoned from the failing-first runs.**

### Footprint (verified, ran it)

| | Baseline | Now | Change |
| --- | --- | --- | --- |
| Release binary, x86_64 gnu (stripped, LTO, `opt-level = "s"`) | 809,632 B | 847,968 B | +38,336 B (+4.7%) |
| Release binary, x86_64 musl static | 918,408 B | 955,272 B | +36,864 B (+4.0%) |
| Idle launcher RSS, musl, warm legacy session (median of 7) | 912 KiB (anon 116) | 920 KiB (anon 112) | +8 KiB, code pages |
| Idle launcher RSS, musl, warm 2026-era Claude Code session (median of 7) | 964 KiB (anon 140), **plus a running server** | 1004 KiB (anon 132), **no server** | +40 KiB launcher. The server is no longer running: server-everything idles at 88 MiB |
| Python launcher RSS in the stress run | n/a | about 25 MiB | not compared |

## Residual risks

1. **Private results are now persisted.** Previously a `private` or `ttlMs: 0` 2026-era result was never stored. It now is, with the same identity as legacy listings. Credentials that the key cannot see are the existing legacy risk, now extended to these servers: files, keychains, browser logins, or inherited variables not passed with `--cache-key-env` or `wrap`. Mitigations: `forget`, `--refresh`, `--no-cache` per server, and `wrap` adding env keys.
2. **Staleness while stopped.** A stopped server announces nothing. Claude Code learns of a change after the next start, through the synthesized `list_changed`. Codex has no listen and lists once per session, so it sees the refreshed listing in its next session. A host that honours the served TTL may keep a listing for up to 5 minutes longer than a `ttlMs: 0` server intended.
3. **Derived acknowledgements.** If no real acknowledgement is cached for a filter, the local one follows the TypeScript SDK's rule. A server with a different rule could honour a different subset for that one session. The real acknowledgement is cached at the next start and used from then on.
4. **Concurrent servers can still race the bridge.** The listen is written before the waiting call, but a server that handles requests concurrently could register it after starting the call. Notifications in that window are lost, although refresh after start still covers listings the host was served from the cache. Server-side state tied to a stream does not survive a restart.
5. **Unchanged from earlier reviews:**
   * A modern `ping` is forwarded and would start the server. Real hosts do not send one before a call, and server-everything answers it with -32601.
   * A batch containing a listen keeps the batch reply open until the stream ends.
   * Mid-session discovery errors teach "legacy" through `learn_era`. A later failed legacy handshake removes the marker, so this corrects itself.
6. **One file per profile.** Each new host profile (a different client name or capabilities) costs one start before it is warm. Host version updates do not, because `clientInfo.version` is not in the key.

## Not covered

* **Gemini CLI.** Not run: it needs an API key before it connects MCP servers.
* **Desktop and editor hosts.** Claude Desktop, Cursor, VS Code, Windsurf, Zed and Cline were not run.
* **Native platforms.** No native Windows or macOS runtime was run. The Windows and macOS targets were only checked with clippy.
* **Toolchains.** The Rust 1.85 MSRV toolchain is not installed here, so I relied on clippy's `incompatible_msrv` lint against `rust-version = "1.85"`. Python 3.8 was not run either, only a 3.8 grammar check.
* **Real servers.** A real (non-fixture) modern-only server was not run; that case used `fake_server.py --era modern`. server-filesystem was not rerun against real hosts in this review.
* **Notifications.** Resource-update notifications (`resourceSubscriptions`) were not exercised end to end.
* **Idle stop with real hosts.** Not run with Claude Code or Codex. Idle stop mid-listen is covered by `test_parked_listen_bridges_and_replays` with the fake peer.
