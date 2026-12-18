# Threat model

This model covers both launchers (the Rust binary and `python/sleepy_mcp.py`), which implement the same behavior. It reflects the hardening in [REVIEW-security-fixes.md](history/REVIEW-security-fixes.md) and its re-check in [REVIEW-security-fixes-r2.md](history/REVIEW-security-fixes-r2.md). Statements are verified on Linux x86-64 unless marked otherwise.

## What sleepy-mcp is

A host (Claude Code, Codex, an IDE) starts sleepy-mcp as if it were a stdio MCP server. sleepy-mcp answers what it can from a per-user cache. It starts the real server only when a request needs it, and stops it again on idle if asked. It also rewrites host configs (`wrap`, `unwrap`) on request.

It runs as the user, with the user's environment, and it is **not a sandbox**. A server it starts has every permission the user has.

## Assets

| Asset | Where it lives |
| --- | --- |
| Credentials that select an account (tokens, profiles) | The host config's `env` blocks, the inherited environment, files and keychains the server reads |
| Cached discovery results, listings, instructions and listen acknowledgements | `SLEEPY_MCP_CACHE`, `$XDG_CACHE_HOME/sleepy-mcp` or `~/.cache/sleepy-mcp`, in plaintext |
| Host configs and their backups | The file given to `wrap`/`unwrap`, and `NAME.bak`, `NAME.bak.N` beside it |
| The host session | stdio between host and launcher: request state, IDs, subscriptions |
| The process tree | The server, its descendants, the supervisor or watchdog |

## Trust

| Party | Trusted for | Not trusted for |
| --- | --- | --- |
| The user and the host | Choosing which servers run and with what config | — |
| Server code | Running with the user's permissions (inherent: it is the user's chosen program) | Keeping its output well-formed, small, prompt or free of control characters |
| Project directories (a cloned repository, the host's cwd) | Nothing | Selecting or replacing a named server, or a relative `PATH` entry |
| Other local users | Nothing | Reading or planting cache entries, locks or backups |
| Other programs of the same user | Same user, so not a security boundary | Concurrent edits to a config file are still detected rather than lost |
| The network | sleepy-mcp itself never connects anywhere | — |

## Boundaries and threats

| Boundary | Threat | Control | Finding |
| --- | --- | --- | --- |
| Project directory → named server | A repository ships `sleepy-mcp.json` that replaces a named server, or relies on a relative `PATH` entry | No implicit project manifest. Named servers come only from `--config`, `SLEEPY_MCP_CONFIG` or the user manifest, and `doctor`/`list` print the source. Relative paths resolve against the manifest. Relative or empty `PATH` entries are skipped for manifest launches, and a `PATH` left empty becomes the system default. Without an absolute home there is no implicit manifest or cache | H1 |
| Cache → another account or context | One account's private listing served to another | The 2026 key includes the whole request `_meta` except the progress token and the client version. A legacy listing that carries other `_meta` bypasses the cache. Resource listings persist only when the server marks them public with a positive lifetime, and are valid no longer than that lifetime. `--no-cache` forgets in-memory listings on stop | H2 |
| Cache → another client profile | A negotiation outcome or a server's error text replayed to a different client | Era markers are per client profile and minimal (no server text). Legacy markers last 24 h from their live evidence (a replay never renews one) and rejection markers 1 h | H3 |
| Cache → another executable or era | An upgrade's catalog saved under the old binary, or a legacy result filling a 2026 entry | Executable identity is captured at spawn and checked before saving, including every file an interpreter's options leave as its possible script; an undeterminable script disables reuse. Eras never fill or read each other's entries. A refused or timed-out refresh invalidates the entry, and an invalidation that cannot be merged under contention removes the record and is retried | M2, M3, M4 |
| Cache directory → other local users | Planted or swapped files and directories | The directory is opened as a handle and checked for owner and mode. Linked, shared and special files are refused. A size and count quota is enforced after every write. Cleanup removes only exactly recognized files and never a held lock | M5, M9 |
| Host ↔ launcher stdio | Memory or CPU exhaustion, stuck shutdown, confused IDs | Frame, batch, session and in-flight byte budgets that charge what is retained and written (IDs, filters, error reservations). Bounded scans and a shared number and exponent range. Independent EOF and TERM handling while output is backed up, with a stall clock that only runs while a backlog makes no progress. Exact, whole-string ID matching with per-origin IDs and deadlines for reverse requests and listen acknowledgements | H4, M10, L2, L3, L4, L6 |
| Server output → logs and the model | Terminal escapes in logs, server text or labels injected into model-visible errors | Control characters are escaped, including ones split across reads, and labels bounded. Model-visible failures and the restart notice use fixed text. The stderr tail is opt-in | L1 |
| Config rewrite | An env key that selects an account left out of the cache key. A lost concurrent edit. A backup written through a link. A foreign config "unwrapped" | Every env location is keyed (unkeyable sources are declined). Edits are locked, verified against concurrent change and keep owner and mode. Backups are exclusive, private and beside the real file. Unwrap only accepts the exact generated shape, with values the launcher itself accepts | M1, M6, M7, M8 |
| Process tree | Zombies, leaked descriptors, surviving group members, restart storms, unsupervised servers | Adopted descendants are reaped continuously. The leader stays unreaped until its group's final SIGKILL. Inherited descriptors are close-on-exec. Restarts back off. A watchdog takes over (announced) if the supervisor cannot start | L5 |
| Release pipeline | A moved action tag or credential leak in CI; a release file replaced after the build | Actions are pinned to commit SHAs and checkouts keep no credentials. Tag builds are gated on the tests and on version match, and a separate job writes the checksum manifest. Each executable and the manifest get a build provenance attestation, signed keylessly through Sigstore for the release workflow at the tag, by a job that alone may request an OIDC token and runs no repository code. Another job, alone allowed to write contents, verifies every signature again and creates a draft release; the maintainer publishes it by hand. `install.sh` verifies the signature before running the download when `gh` or `cosign` is installed. See [SECURITY.md](../SECURITY.md#verifying-a-release) | L8, 15 |

## Out of scope

* A malicious server. It runs with the user's permissions, and the proxy neither confines nor inspects it. For valuable secrets, isolate the server itself at the OS level.
* Attackers running as the same user. They can read the cache, the configs and the process environment directly.
* Remote transports (HTTP, SSE). Only stdio is proxied, so a separate trusted bridge is needed.
* Windows hardening (experimental platform, see L7 in [REVIEW-security-fixes.md](history/REVIEW-security-fixes.md)).
* Package distribution. npm and PyPI remain proposals (I2).

## Residual risks

* **Ambient credentials are invisible to the cache key.** Name every account-selecting variable with `--cache-key-env`, or use `--no-cache` for such servers.
* **Private and zero-TTL tool, prompt and discovery listings are reused within the key.** This deliberate trade-off keeps sessions lazy (see DESIGN.md). A server's `ttlMs` bounds only resource listings, the ones it decides to admit.
* **Hashes do not hide guessable values.** Cached listings and instructions are plaintext, and an attacker who can read the cache can guess low-entropy key inputs offline (I1).
* **Code an interpreter loads indirectly is not in the identity.** A module named by `--require`, `-r`, `--import` or `-I`, a package an interpreter resolves, and a script behind `npx`, `uvx` or a shell wrapper are not stamped. Pin them, or use `--no-cache`.
* **A failed cache write can cross a server upgrade (accepted).** While another process holds the directory lock for longer than 800 ms, a pending write can later save the old server's tool listing under its replacement's key. Calls stay live; listings can lag until `forget`, `--refresh` or expiry. Conditions and mitigation are in [KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md#a-stale-listing-can-survive-a-server-upgrade-under-lock-contention-accepted).
* **An invalidation's ordering can still be lost in two narrow cases**, both only while another session holds the directory lock for longer than 800 ms. A session can end before its retried invalidation is merged: the stale record is already removed, but an answer another session fetched before the change can still be saved later. And a writer that holds the lock and passed its identity check just before the removal can still rename its merged record afterwards.
* **The degraded watchdog mode keeps a narrow PID-reuse window.** It applies only after the launcher itself died, when the server leader may already have been reaped by another process. On macOS, the Python launcher reaps a leader before its group's final SIGKILL (no portable `waitid` peek there), and Rust treats a `waitid` error like "not exited" and caps its descriptor sweep at 65,536 (finding 14).
* **macOS was verified natively on the round-2 tree, not on the final release fixes.** Every macOS-affected change of both hardening rounds passed natively on Apple silicon, including the lock-open race (`ENOENT` during a concurrent unlink) that only macOS showed ([summary](COMPATIBILITY.md#macos-native-verification)). The small fixes made during release preparation ran on Linux only.
* **Windows has none of the POSIX file protections (L7).** No lock is taken there: cold starts are not coalesced, record merges have no directory lock and no identity check, and in-place edits are not serialized. Owner and mode checks, ACLs and reparse points are not handled, process cleanup relies on a job assigned after spawn, and nothing has run natively.
* **Distribution is authenticated only where a verifier runs (finding 15).** Release files are attested (SLSA build provenance, signed through Sigstore for this repository's release workflow at a `v*` tag), but `install.sh` checks that only when `gh` or `cosign` is installed, and otherwise relies on `SHA256SUMS` from the same release; `cargo binstall` and the Homebrew template check no attestation. A signature proves where a file was built, not that the tagged source, its dependencies or the build infrastructure were sound, and without `--version` the installer accepts any signed release, including an older one. The Windows artifact is built without a native test, and the Python SDK installs used by the interop tests have no transitive hashes. See [SECURITY.md](../SECURITY.md#verifying-a-release) and [DISTRIBUTION.md](DISTRIBUTION.md).
