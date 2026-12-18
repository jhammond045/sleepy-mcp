# Isolated CLI coverage, milestone 1

2026-12-17, x86-64 Linux. **Verified (ran it)** means a command ran locally. **Reasoned** marks conclusions from the code or test design. The [runner instructions](../../tests/harness/README.md) cover reproducing and rescoring a run. The [matrix](../COMPATIBILITY.md#hosts-automated) separates application evidence from config round trips.

## Verified (ran it) — baseline

I built the untouched Rust GNU release outside the checkout with `mise exec rust@stable -- cargo build -j2 --release --locked`. Each run retained a copy under its own `bin/sleepy-mcp`. Both headline copies had SHA-256 `8e828f4f08cc06060ec4de7517d48b52161b1b3f7d90b72b06aaafb28c181e16`. There was no committed runner revision. The local evidence directories under `~/.cache/sleepy-mcp-harness` were `20261217-200349-md5fn3gh` for Claude Code and pi, and `20261217-200622-4jt9z2pq` for Gemini CLI and Codex. These contain private mock-run logs. No raw host output belongs in the checkout.

The installed versions reported `2.1.348 (Claude Code)`, `codex-cli 0.177.4`, `0.73.0` (Gemini) and `1.10.0` (pi). I checked the installed server-everything package version, 2.4.1, before exposing its Node modules read-only. Each repetition used one fresh cache, home and project and three separate PID and network namespaces. Each start was recorded between the release proxy and the server, including the actual server PID and exit status. The fake also wrote its own PID log. The other tap recorded the host side. The scorer compared the sorted tool definitions and checked that the model received the expected echo in a tool result. The mock never inferred success from a prompt or the final answer.

The baseline passed **70 of 80 triples**. Each cell gives starts for cold text / warm text / warm echo. Every pattern repeated five times with fresh caches. The 240 host processes and 180 real server processes exited cleanly. All 240 canaries stayed clean. There were no strays, no differences in normalized cold/warm profiles, 60 listens with 60 matching acknowledgements and 75 upstream calls with 75 correct results.

| Baseline host | Fake legacy | Fake dual | Fake modern-only | Everything 2.4.1 | Triples passed |
| --- | --- | --- | --- | --- | --- |
| Claude Code 2.1.348 | 1/0/1 | 1/0/1 | 1/0/1 | 1/0/1 | 20/20 |
| Codex 0.177.4 | 1/0/1 | 1/0/1 | 1/0/1 | 1/0/1 | 20/20 |
| Gemini CLI 0.73.0 | 1/0/1 | 1/0/1 | **1/1/1, no echo** | 1/0/1 | 15/20 |
| pi 1.10.0 | 1/0/1 | 1/0/1 | **2/1/2** | 1/0/1 | 15/20 |

### Verified (ran it) — host behavior

* Claude Code used the Anthropic Messages stream, strict MCP config and direct exposure with tool search off. It probed with `server/discover`. The legacy fake elicited `initialize`. On modern connections it opened a listen, discovered again and listed tools. With Everything it also listed prompts and resources. There was one acknowledgement per modern session including the call-triggered restart.
* Codex used Responses SSE, read-only sandbox mode, an ephemeral session, a required server and the per-server approval override. The mock respected the namespace on its function call. Codex warned about fallback metadata for the synthetic model. It discovered then listed tools without a listen, or initialized after the legacy probe error.
* Gemini used `gemini-cli-mcp-client` with a legacy handshake. Automatic gateway selection failed before MCP with exit 41. Selecting `gemini-api-key` explicitly, supplying the literal `mock` and pointing `GOOGLE_GEMINI_BASE_URL` at the local server worked. Everything elicited prompt, tool and resource listings. The CLI sometimes appended refresh diagnostics after its JSON response. The adapter reads the first JSON object. On modern-only rejection the host exited 0 without offering echo or sending discovery. The call prompt got `SLEEPY-NO-TOOL`.
* Built-in pi used Chat Completions and `exposure: direct`. It initialized even on dual-era servers. On the modern-only fake each cold session launched a server for `initialize`, received `-32022` with `supported: ["2026-07-28"]`, then launched a second server for discovery, tool listing and listen. Warm text launched one server just to repeat the rejected handshake. Warm echo launched that server and then another for the listen and call. The result was right in every case.
* The separate model-free checks in `20261217-200150-503450tl` used one cold/warm pair per server. pi listed echo with 1/0 starts on legacy, dual and Everything. On modern-only it used 2/1 and cancelled the cold listen before an acknowledgement reached it. Gemini's `mcp list` used `mcp-test-client`, initialized and sent a legacy ping on successful connections. It printed connected status on stderr without listing tools, so all four failed the connect tier's listing criterion. The three compatible pairs used 1/0 and modern-only used 1/1. These checks do not seed session caches.
* In a separate diagnostic (`20261217-201153-veg7xqp8`), forcing pi to `2026-07-28` gave 1/0/1 with one acknowledgement per session against the dual and modern fakes and Everything. This was one triple per pair. The headline rows use the default protocol.
* Synthetic Claude Desktop, Windsurf, Roo, Kilo, Zed and pi config fixtures wrapped and unwrapped in both launchers. Commented JSON was refused.

## Verified (ran it) — containment

An unprivileged probe saw PID 1 and itself, an empty mount at the account home, a read-only root and only the loopback interface. A loopback connection succeeded and a connection to a documentation-only external address returned network unreachable. Real home contents were never used for verification. Each version and session invocation checked the private PID and network namespaces, the empty home before and after, an inotify canary and remaining PIDs. The mock was an in-process server thread. The sole lock covered all host launches, including diagnostics.

Negative controls passed. A probe that created and immediately removed a file under the masked account home tripped the canary. A deliberately detached sleeper was reported after the grace period. Its inherited file lock was free after namespace teardown. A timed-out process was reported too. These probes used the run lock and the same sandbox as the CLIs.

## Verified (ran it) — step 2

Only the modern-only rejection replay had evidence. None of the baseline sessions used versioned `ping` or `logging/setLevel`. Gemini's diagnostic ping was unversioned. I left both methods unchanged.

Before editing either launcher, the new warm-session test counted three starts across a cold/warm pair instead of two on **both** implementations. The scope and bypass cases also failed. The differential test failed with `modern-only rejection not shared`. Both implementations now store the same format-5 marker for the same configuration and requested revision when the first upstream handshake returns `-32022` offering only `2026-07-28`. A replay preserves the error and uses the current request ID, leaving the client free to discover. Successful discovery keeps that marker. Successful legacy initialization clears it. A further test reproduced a stale rejection on both launchers when a shorter TTL hid the marker during a successful live handshake. The final invalidation checks for that tag irrespective of its age.

| Modern-only fake, default protocol | Before | After | Correct echoes before / after | Strict passes after |
| --- | --- | --- | --- | --- |
| pi 1.10.0 | 5 × 2/1/2 | 5 × 2/0/1 | 5/5 and 5/5 | 0/5 |
| Gemini CLI 0.73.0 | 5 × 1/1/1 | 5 × 1/0/0 | 0/5 and 0/5 | 0/5 |

In the first pi warm echo trace before the fix, the first server got just `initialize` and exited after rejecting it. The next received `subscriptions/listen`, `tools/call` and two refresh requests. After replay, the warm echo trace starts with that listen on the only server. Gemini receives the same rejection locally on both warm launches. It still never sends a modern request.

### Evidence and checks

The full repeated matrix after replay used `20261217-201428-huus_179`, launcher SHA-256 `45c6cd6456d49b77af139e168b621ef8a833766e22946ebb5633fd2064ba8f11`. The later TTL invalidation correction changed the release digest to `262f735346acd483c051952e694a485804bb89644fbbce4cfc96346efb5a889d`. The full repeat used the earlier copy throughout. Across the two matrices, starts fell from 180 to 160. The host method sequences, normalized profiles, tool digests, listen counts, calls and results agreed across corresponding runs. All 480 sessions met the isolation and shutdown criteria, with no strays or profile churn. Both matrices passed 70/80 triples and delivered 75/80 echoes. Neither affected pair meets all criteria, so a complete matrix intentionally exits 1. The [design](../DESIGN.md#protocol-boundaries) describes the scope and expiry rules.

I repeated the two affected rows five times each on the final Rust build in `20261217-202203-9ibx5sj5`. A Python launcher smoke test in `20261217-202304-y8zx__dg` used one pi triple each on modern-only and dual. All twelve triples matched the corresponding full-repeat traces on the scored fields, including the known failures. The [behavior fingerprints](../../tests/harness/fingerprints/) summarize the full post-replay run. They exclude timing, PIDs and request IDs.

| Final check on Linux, Rust 1.100.1 and Python 3.14.10 | Result |
| --- | --- |
| Formatting, clippy with warnings denied, locked Rust tests | Clean, 13 passed |
| Conformance including the protocol suite, separately on Rust and Python | 65 PASS lines including the suite check, 75 protocol tests each |
| Differential | Shared caches and wire results passed in both directions, including rejection replay |
| Stress | 7/7 each |
| Interop with prepared SDKs, offline uvx and Inspector CLI | 9/9 each |
| Harness tests | 6 mock API, 5 scoring and 4 containment checks passed |

One earlier Python protocol run timed out waiting for the second reply in `test_early_reverse` while other checks were running. Three isolated retries and the full Python conformance rerun passed unchanged. The cause was not established.

## Reasoned — owner decisions and residual risks

* **pi cold starts.** The proxy stops a server on a failed handshake. Keeping it alive for discovery could remove the second cold start, but changes failure handling, especially if a server exits on rejection. This needs a separate decision and tests. Rejection replay alone cannot change the first cold negotiation.
* **Gemini and modern-only servers.** Document this pair as unsupported unless a future client negotiates the modern revision. Serving it would require a protocol translation decision. A cached rejection does not provide a legacy catalog.
* **Cache scope.** A configuration that changes protocol support behind a stable command or based on hidden credentials may replay an obsolete rejection until refresh, expiry or a live successful handshake. Use the existing identity controls or disable caching.

These are short sessions with controlled model decisions, direct tool exposure and test-specific approval settings. Different profiles, slower installs, background timers, paginated catalogs or actual model behavior can change results. The taps add Python startup and pipe latency. They can observe an acknowledgement written toward a client, but cannot prove the client consumed it. This is a test boundary for trusted installations. The harness does not claim to sandbox arbitrary hostile native programs.

## Not run

No real model or credential tests, remote servers, VS Code, desktop apps, community pi adapter, idle or chaos scenarios, historical CLI versions, Windows or macOS. Copilot CLI and OpenCode were absent from PATH and were deferred. No additional wrap formats were implemented. The weekly workflow remains disabled and unexecuted. The complete CLI matrix used the Rust release. Python coverage included the two pi smoke cases and the shared protocol and cache tests.
