# Slow discovery and a second no-call start

## Finding — verified (ran it)

Claude Code 2.1.348 can give up on discovery during a slow **cold** start. It then sends a legacy `initialize` to the same process. On the baseline, the late successful discovery reply warmed modern discovery while the client filled a legacy catalog. On the next launch Claude got a fast, positive probe reply, chose modern and started the server for its first uncached modern list. Separately, a burst of tool changes could discard unrelated in-flight prompt and resource lists, leaving the legacy catalog incomplete too.

The direct-launch test went from **2 failures in 32 fresh-cache pairs to 0 in 32**. A controlled 3.4 s startup delay went from **4 in 4 to 0 in 4**. Both implementations now remember the successful fallback for the opening probe's profile and invalidate only the listings that changed.

## Real-host reproduction — verified (ran it)

I built the unmodified checkout and the fix on x86-64 Linux with Rust 1.100.1 stable, using an external `CARGO_TARGET_DIR` and `mise exec rust@stable -- cargo build --release --locked`. Both stress runs used the release executable as the MCP command with arguments `["--", "/absolute/path/to/rec.sh"]`. The same recorder appended a start line, then ran `exec npx -y @modelcontextprotocol/server-everything@2.4.1 stdio`. The environment set `SLEEPY_MCP_CACHE` to a private tmpfs directory. Each pair started with an empty directory, used the same working directory, host configuration and recorder, and ran this twice consecutively.

```sh
claude -p --model haiku --strict-mcp-config --mcp-config mcp.json \
  --allowedTools 'mcp__ev__*' --output-format text \
  "Reply with the single word hi. Do not use any tools." </dev/null
```

The pair counts use the recorder only. There was no outer wrapper, wire capture or verbose logging in these two loops. All 128 commands exited successfully with `hi`. Each cold session cost one start.

| Cold outcome | Baseline pairs | Baseline warm starts | Fixed pairs | Fixed warm starts |
| --- | ---: | ---: | ---: | ---: |
| Five modern JSON files | 30 | 0 | 30 | 0 |
| Two JSON files and a legacy lock | 2 | 2 | 2 | 0 |

The baseline failures were pairs 13 and 28. Both warm sessions ended with six JSON files and a lock. The cold fallback in the fixed run occurred in pairs 7 and 21. Both stayed at two files and a lock. I never observed a five-file cold cache followed by a sixth legacy file. The final file count alone cannot establish the order.

### Failing wire trace — verified (ran it)

In a separate run with the same direct launch and recorder, I captured a failure on pair 8. A temporary Linux stdio tap on the launcher timestamped reads of stdin and writes to stdout and stderr, including `SLEEPY_MCP_LOG` lifecycle messages. The tap cleared its preload setting before the server was spawned. The extract below omits payloads and uses milliseconds since each launch. An arrow points toward the message recipient.

```text
cold
    1.486  host -> proxy   server/discover   id=server-discover-probe-1  2026-07-28
    1.918  stderr          [sleepy-mcp] starting upstream (direct)
 2837.026  stderr          npm notice run npx
 3047.817  host -> proxy   initialize        id=0  2025-11-25
 3836.436  stderr          Starting default (STDIO) server...
 3941.428  proxy -> host   successful discovery for server-discover-probe-1
 4002.710  proxy -> host   successful initialize for 0
 4011–4012 proxy -> host   four notifications/tools/list_changed
 4037.170  host -> proxy   notifications/initialized, tools/list 1, prompts/list 2, resources/list 3
 4104–4113 proxy -> host   all three results
 4143.200  host -> proxy   tools/list 4
 4191.574  proxy -> host   tools result
 4364–4376                 roots/list exchange and notifications/message
 5216.428  stderr          [sleepy-mcp] upstream stopped

warm
    0.739  host -> proxy   server/discover   id=server-discover-probe-1  2026-07-28
    1.540  proxy -> host   successful discovery
  112.355  host -> proxy   subscriptions/listen  id=listen:0
  122.929  proxy -> host   notifications/subscriptions/acknowledged
  186.608  host -> proxy   server/discover 0
  201.291  proxy -> host   successful discovery
  336.551  host -> proxy   prompts/list 1, resources/list 2, tools/list 3  (one read)
  353.456  stderr          [sleepy-mcp] starting upstream (direct)
 3173–3186 proxy -> host   all three results
 4086.659  stderr          [sleepy-mcp] upstream stopped
```

The cold 51,077-byte JSON file contained `initialize`, `tools/list`, `prompts/list` and `resources/list`. Its timestamp preceded the warm launch. The other cold file held modern discovery. Claude included the tasks extension in its probe capabilities and omitted it in legacy initialization. No tool call, duplicate launch or warm `initialize` occurred. The listen was acknowledged before the warm start.

**Reasoned from the trace and dispatch code.** The launcher processes frames in order. The first miss was `prompts/list`. Neither the parked listen nor the second discovery needed a process. The named server's startup time crossed the host's roughly three-second probe deadline. The client-side implementation of that timer was not inspected.

### Why a second fix was necessary — verified (ran it)

I inserted a 3.4 s delay before starting the locally installed server-everything 2.4.1 with Node. The first implementation remembered fallback and successfully served the warm handshake and tools. It still started upstream for prompts. In this trace two tool changes arrived at 3772.338 and 3772.602 ms, the host sent all three lists at 3772.841 ms, and two more tool changes arrived at 3773.119 and 3773.308 ms. The baseline's single generation counter disqualified every in-flight list. Only tools were requested again. The resulting snapshot lacked prompts and resources. The same incomplete catalog was present in baseline pair 13.

With both changes, the first delayed warm session received a local `-32601` at 0.796 ms, the cached legacy handshake at 8.755 ms and all three lists by 16.893 ms. In its next session the first `tools/call` arrived at 1835.533 ms, followed by the upstream start at 1835.793 ms. All four delayed cases returned `Echo: sleepy-check-42` on the call run.

## Choice of fix

**Verified (ran it).** I sent the recorded versioned discovery and legacy initialization to one instance of server-everything. After initialization, versioned lists still returned legacy payloads and a subsequent versioned discovery returned `-32601`. The tool list contained 20 tools, including `toggle-simulated-logging` and `toggle-subscriber-updates`. A fresh modern process returned 23 tools, with five modern-only names including `trigger-event` and `simulate-research-query`. Copying data across eras would misrepresent the server.

**Reasoned.** A second process to collect the other catalog would defeat the one-start requirement. Both implementations instead use the existing format-5 discovery slot for a profile-specific fallback decision. They require a successful opening probe that overlapped initialization, matching client names, and a complete plain legacy listing saved in response to the host. Either the probe or the listing can finish first. A matching opening probe then receives local method-not-found, allowing the client to repeat its working fallback. The real legacy params are still independently keyed and checked. No synthetic handshake, new timeout, option, background launch or per-call cache is involved. A successful late discovery clears any configuration-wide legacy marker. Other modern profiles remain independent.

For invalidation, each affected listing records the highest upstream ID sent before the change. Only replies for that method with newer IDs can refill it. Resources and resource templates share notifications. The same rule applies to client replies and refreshes in both eras.

## Regression evidence — verified (ran it)

* Before implementation, the new protocol fixture failed with an extra start on both launchers for both reply orders. The peer releases discovery on receipt of `initialize` or after a completed list, with no timing sleeps. The baseline differential check failed at `fallback not shared`. The new Rust conformance check also failed.
* The independent in-flight prompt test failed in both eras on both launchers with the first fix alone. The fixture sends a tool change before replying to a prompt request.
* The suite also covers profile isolation, changed legacy params, client upgrades, cache expiry, bypass, refresh, rejection of a cached fallback, and a late positive discovery with no client listing.

### Real hosts — verified (ran it)

The following runs used the Rust GNU release with separate temporary config homes and caches. I checked both the start recorder and the wire traffic. Each triple gives starts for cold no-call, warm no-call and warm echo in that order. Every echo request reached the server exactly once and returned `sleepy-check-42` with the appropriate server prefix. Codex used a read-only sandbox and an approval override for the test server in its temporary config.

| Server | Claude Code 2.1.348, Haiku | Codex 0.177.4 | Era |
| --- | --- | --- | --- |
| server-everything 2.4.1, preinstalled | 1 / 0 / 1 | 1 / 0 / 1 | Modern |
| fake_server.py --era modern | 1 / 0 / 1 | 1 / 0 / 1 | Modern |
| fake_server.py --era dual | 1 / 0 / 1 | 1 / 0 / 1 | Modern |
| fake_server.py --era legacy | 1 / 0 / 1 | 1 / 0 / 1 | Legacy |

### Local checks and footprint — verified (ran it)

| Check | Result |
| --- | --- |
| `cargo fmt --check`, `cargo clippy --locked --all-targets -- -D warnings` | Clean |
| `cargo test --locked` | 13 passed |
| `tests/test_protocol.py` | 68 tests per launcher |
| `tests/test_conformance.py` | 63 PASS lines per launcher, including the protocol suite check |
| `tests/differential.py` | Shared caches passed in both directions, including fallback |
| `tests/stress.py` | 7 checks per launcher |
| `tests/interop/run.py` | 9 checks per launcher, including the TypeScript and Python SDKs and Inspector |

Python was 3.14.10. The stripped GNU release grew from 847,968 to 850,800 bytes (+2,832 bytes, 0.33%). For each warm path, I alternated the two binaries against a small shared peer catalog and sampled Linux `smaps_rollup` after the replies. Medians of 11 processes per binary follow. The start log stayed at one entry per primed catalog.

| Warm path | Baseline RSS KiB (anonymous) | Fixed RSS KiB (anonymous) |
| --- | ---: | ---: |
| Legacy | 2832 (204) | 2876 (204) |
| Modern with listen | 2872 (240) | 2872 (240) |
| Timed-out probe with fallback | Extra server on the baseline | 2892 (224) |

## Limits

**Verified (ran it).** A separate exploratory run with a newly seeded temporary Claude config changed its probe capabilities between sessions by adding the tasks extension. That produced ten modern files, with no legacy lock. This was a different profile and correctly required a new fill. The direct counts above use a stable client profile. Some earlier exploratory runs with a preinstalled server reported an authentication failure and were excluded from the two complete `npx` loops.

**Reasoned.** A host that accepted legacy may keep its smaller legacy catalog until the decision expires, is forgotten or is replaced by live discovery. A host upgrade that removes legacy support but keeps the same profile may need `--refresh`. The fix cannot infer a never-seen handshake, recover data from a host killed mid-fill or guarantee reuse after a profile change, a failed disk write or an incomplete or paginated result. Old positive discovery entries without modern listings may still cost one fill. The race was exercised with real Claude Code on Linux. The forced delay was not tested with Codex, desktop clients or native Windows or macOS.
