# Known limitations

What sleepy-mcp does not do, or does imperfectly, in this release. Each item says when it applies, what you would see and what to do about it. Most come from the pre-release security reviews ([history](history/)). Evidence for the client and platform rows is in [COMPATIBILITY.md](COMPATIBILITY.md).

## Cache correctness

### A stale listing can survive a server upgrade under lock contention (accepted)

The second security re-check rated this High. The maintainer accepted it as a documented, very unlikely edge case instead of a third hardening round.

**When.** All of these in one session:
* Another process holds the cache directory's lock (`.sleepy-mcp.lock`) for longer than the 800 ms a cache write waits for it. sleepy-mcp itself holds it for milliseconds, so this needs a stuck or deliberately blocking process.
* A cache write fails for that reason and stays pending in the session.
* The server's executable or script is replaced on disk (an upgrade), and the same session restarts it (after an idle stop or a crash).

A related case: while that lock is held, a refresh the server refused (`-32001`) removes the cached listing, but an older successful answer from another session that is still running can land about a second later. A session that should be refused can then be served that older listing once, until its retry reaches the server.

**Effect.** The old server's tool listing is saved under the new server's cache key. Later sessions see the previous version's tool descriptions and schemas without starting the server. Tool calls always go to the live server, so a stale listing never runs old code. It can offer a tool that no longer exists (the call fails) or hide a new one.

**What to do.** Run `sleepy-mcp forget NAME` after upgrading a server, or start one session with `--refresh`. Use `--no-cache` for a server whose listing must never lag. The cache expires after `--cache-ttl` (7 days by default). For 2026-era hosts, any session that starts the server fetches again what it served from the cache, stores the new answer and sends `list_changed` if it differs.

### The cache key cannot see ambient credentials

The key covers the resolved command and arguments, the executable (and an interpreter's script), the working directory, explicit `--env` and manifest `env` values, the variables named with `--cache-key-env`, and the client profile. A token in a file, a keychain or browser login, a default `~/.aws`-style profile or an unnamed inherited variable is invisible to it. If such a credential switches the account, the previous account's tool or prompt listing can still be served.

**What to do.** Name every account-selecting variable with `--cache-key-env` (`wrap` does this for each variable in the entry's `env`). Select file- or login-based accounts through `--env` so the choice is part of the key, or use `--no-cache` for that server. Run `sleepy-mcp forget NAME` after switching accounts by hand.

### Smaller cache gaps

* **`ruby -C DIR script.rb`.** The identity resolves a relative script against the original working directory, not `DIR`, so a replaced script is not noticed until `--refresh`, `forget` or expiry. Use an absolute script path or `--cwd DIR`.
* **Only an interpreter's script is in the identity.** Modules loaded by option (`--require`, `-r`, `-I`), resolved packages and scripts behind `npx`, `uvx` or a wrapper are not. A package-manager update therefore needs `forget` or `--refresh` (see [Is the cache stale after I upgrade a server?](../README.md#is-the-cache-stale-after-i-upgrade-a-server)).
* **Concurrent sessions do not coordinate invalidation.** A file-backed cache cannot tell an already-running session that another one refreshed a listing.

## Sessions under pressure

* **Lock contention adds latency.** While another process holds the cache directory lock, each cache write waits up to 800 ms, and every earlier failed write is retried with its own wait. With four writes pending, replies took up to 3.2 s in the review. This happens only while the lock is held abnormally long.
* **Batched subscriptions can lose replay.** Subscriptions are replayed after an idle or crash restart within a 4 MiB budget. If a host sends several large `resources/subscribe` requests in one JSON-RPC batch, all can be acknowledged although only those that fit the budget are replayed, and the host is not told. Ordinary subscriptions are a few hundred bytes. Leave `--idle-stop` off for servers that push updates, as advised in the [usage guide](USAGE.md#cache-idle-stop-and-configuration).
* **A very slow reader can be taken for a stalled one.** The 60 s stalled-host limit counts completed writes of up to 64 KiB as progress. A host that drains its output more slowly than that (for example 4 KiB every 5 s) is ended as stalled. Real hosts read continuously.
* **Read-ahead is finite.** With output to the host backed up, the launcher reads ahead at most 4,096 requests (and its byte budget). A host that keeps writing thousands of requests without reading can fill that, and its later EOF is then noticed only when the 60 s stall limit or a signal ends the session.

## Config rewriting

* **An edit lock replaced during an edit is removed.** If another program renames `.NAME.sleepy-mcp.lock` while `wrap --in-place` or `unwrap --in-place` holds it and puts a new file at that name, the edit's cleanup removes the new file. This needs deliberate interference during the edit.
* **`unwrap` compares only the generated prefix.** An entry written by hand in a nearly generated shape (`--name=demo` inline) is unwrapped and later rewrapped in the canonical form.
* **Formats.** JSON is reindented on a change. TOML support covers simple Codex server tables only. YAML, JSONC and complex TOML must be edited by hand.

## Clients

| Client | Limitation | Cause |
| --- | --- | --- |
| Gemini CLI (deprecated) | Starts the server in **every** session for servers that advertise resources (1/1/1 with Everything 2.4.1; tool-only servers 1/0/1). | Gemini speaks the legacy protocol, which cannot mark a resource listing as safe to share, so sleepy-mcp never caches legacy resource listings. This is the cost of the cache-safety rule. |
| Gemini CLI (deprecated) | A server that speaks only the 2026-07-28 protocol does not work, with or without sleepy-mcp. | Gemini never tries `server/discover` after the server rejects `initialize`. Bridging eras is out of scope. |
| Antigravity CLI 1.6.0 | Everything 2.4.1 rejects the initial subscription request even when launched directly. Listings and tool calls worked. | [The server rejects the request after an early roots notification](COMPATIBILITY.md#hosts-automated). |
| pi | With a 2026-07-28-only server, the first cold session starts the server twice (2/0/1). Later sessions are lazy. | pi tries `initialize` first. The rejection is remembered and replayed locally from then on. |
| Any host | A host that puts a per-session value (trace or session ID) in `_meta` misses the cache every session. | The whole `_meta` is part of the 2026-era key. None of the five tested hosts does this. |
| Desktop apps and IDEs | Claude Desktop, Cursor, Windsurf, VS Code, Zed, Cline, Roo and Continue are expected to work (same stdio and config formats) but were not run. | Not exercised. Please send a compatibility report. |

## Platforms

* **Linux** (x86-64) is verified end to end, including real CLIs. The aarch64 musl build is cross-compiled but has not been run.
* **macOS.** The round-two tree was verified natively on Apple silicon (arm64, and x86-64 under Rosetta), with Python 3.15 and Apple's 3.9: every suite passed apart from three test-environment problems, which are fixed in the tests for this release. The release-preparation fixes have not been re-run natively yet. Summary in [COMPATIBILITY.md](COMPATIBILITY.md#macos-native-verification).
* **Windows is experimental.** No cache or edit locks are taken (cold starts are not coalesced and concurrent edits are not serialized), there are no owner or mode checks, batch shims (`.cmd`, `.bat`) refuse shell metacharacters but are not fully covered, process cleanup is unverified, and nothing has run natively.
* **Supervision is best effort.** Processes that leave the server's process group, a supervisor killed on its own and uninterruptible kernel waits are not covered. In the degraded watchdog mode a narrow PID-reuse window remains after the launcher dies.

## Memory

The [Linux x86-64 benchmark](../benchmarks/results.md) measured the whole process tree 3 seconds after the handshake and tool list. PSS divides shared pages among the processes using them. Over five runs per server, median idle PSS was 119–164 MiB for the `npx -y` trees and 104 MiB for the `uvx` tree. A warm sleepy-mcp 0.3.0 launcher (glibc) used about 1.5 MiB PSS. See the linked results for server and runtime versions.

Earlier platform tests measured **RSS for the launcher alone** with a warm cache and the server stopped. RSS counts shared pages in full in each process.

| Launcher | Idle RSS |
| --- | --- |
| Rust, Linux x86-64 musl (static) | about 1 MiB |
| Rust, Linux x86-64 glibc | about 3 MiB |
| Rust, macOS arm64 | about 2.6 MiB |
| Python fallback (Linux and macOS) | 26 to 34 MiB, depending on the Python version |

Large schemas increase all of these. The Python fallback compiles its single script at every start. While the server runs, a supervisor process (about 2 MiB for Rust) and the server itself add their own memory.

## Scope and distribution

* **stdio only.** Newline-delimited UTF-8 JSON-RPC. Setup skips native HTTP and SSE entries, which have no local server process. It wraps [local stdio bridges](USAGE.md#remote-servers-and-local-bridges) such as `mcp-remote`. LSP `Content-Length` framing is not supported.
* **Not a sandbox.** The server runs with your permissions and environment. See the [threat model](THREAT-MODEL.md).
* **Signature checks depend on the install method.** From 0.3.0, each release binary and `SHA256SUMS` has a signed [GitHub artifact attestation](../SECURITY.md#verifying-a-release). The installer itself has no signature. Without `gh` or `cosign` 2.4+, it warns and checks only the checksum. Set `SLEEPY_MCP_VERIFY=require` to require a valid signature. Cargo Binstall and Homebrew skip signature checks. A valid signature identifies the build but can’t establish that the code is safe.
* **Launcher differences.** The two launchers behave identically on everything the test suites compare. Known differences remain in error paths only: for a frame whose numeric ID is itself out of range, Rust answers with the recovered numeric ID and Python with `null`, and Python writes the integer `-0` as `0`.
