# Detailed changelog of the 0.3.0 development

The full change record behind the [0.3.0 release notes](../../CHANGELOG.md), as kept during development and the security reviews (before the release-preparation fixes).

## 0.3.0 development

### Security

Fixes for the pre-release security review. See [the per-finding record](REVIEW-security-fixes.md), [threat model](../THREAT-MODEL.md) and [SECURITY.md](../../SECURITY.md). Both launchers changed identically. Cache format 6 ignores earlier snapshots and markers.

- **Breaking:** a `sleepy-mcp.json` in the current directory is no longer read. Named servers come only from `--config`, `SLEEPY_MCP_CONFIG` or `~/.config/sleepy-mcp/servers.json`, and `doctor` and `list` print the source. A manifest's relative paths resolve against the manifest, and relative `PATH` entries are skipped for manifest launches (H1).
- 2026-era cache entries are keyed by the whole request `_meta` except the progress token and client version. Legacy listings with other `_meta` bypass the cache. Resource listings persist only when the server marks them public with a positive TTL. Served TTLs never exceed an entry's remaining validity, and `--no-cache` forgets in-memory listings on stop. The docs state what the key cannot see (ambient credentials) and what to do about it (H2).
- Legacy hosts that list resources (Gemini CLI) now start the server in each such session. This is the measured laziness cost of H2 (see [COMPATIBILITY.md](../COMPATIBILITY.md#laziness-cost-of-the-hardening)).
- Era markers are per client profile and hold no server text. Legacy markers last at most 24 h and rejection markers at most 1 h (H3).
- Batch and session output budgets apply, and a listen inside a batch is refused. EOF, signals and deadlines are handled while output to the host is backed up (H4, M10).
- `wrap` keys every environment location (nested `command.env`, Codex `env_vars`, structurally parsed TOML env tables) and declines file-based environments. In-place edits are locked, verified against concurrent changes, and keep owner and mode or refuse. Backups are exclusive and private, `NAME.bak.N`, beside the real file. `unwrap` accepts only the generated shape (M1, M6–M8).
- Results are saved only under the executable identity and era they came from. Refused or timed-out refreshes invalidate entries. Session and cache-directory quotas apply, with a sweep. The cache directory is used through a checked handle (M2–M5, M9).
- Server stderr is escaped in logs. Model-visible failures and the restart notice are fixed text (L1). IDs match exactly, and upstream listen IDs are strings. Reverse requests and listen acknowledgements have deadlines (L2). Encoding failures, Rust/Python parsing differences and superlinear error recovery are fixed (L3, L4, L6).
- The supervisor reaps adopted descendants continuously and keeps the server's leader until its group is gone. Inherited descriptors never reach a server. Failing starts back off up to 30 s. A missing supervisor is announced and replaced by a watchdog (L5).
- CI actions are pinned to commit SHAs and checkouts drop credentials. Interop npm installs use a lockfile. Tag builds are gated on tests and version match, and a separate job writes the checksum manifest (L8).

### Security re-check (round 2)

Fixes for the re-check of the hardening. See [the per-item record](REVIEW-security-fixes-r2.md). Both launchers changed identically, and the cache format is unchanged.

- Implicit configuration needs an absolute home: the user manifest needs an absolute `HOME`, the default cache an absolute `XDG_CACHE_HOME` or `HOME`. A manifest launch whose `PATH` had only relative entries gets the system default instead of an empty `PATH` (finding 1).
- Byte budgets charge what is retained and written: batch members reserve their error at admission, and a batch whose errors could not fit one frame is refused whole with one `-32600`. Pending requests are charged with their IDs, reverse-request IDs and acknowledged listen filters are charged, and subscription replay counts whole records (finding 3).
- The cache sweep removes only exactly named temporary files, classifies records and locks first, never unlinks a held lock, and leaves unpaired locks for an hour. `wrap --in-place` no longer removes a file that was already at its lock path (finding 4).
- An invalidation that cannot be merged while another session holds the directory lock removes the record and is retried (finding 5).
- The 60 s stalled-host limit runs only while a backlog makes no progress, and the host's EOF is seen behind queued input (finding 6).
- An interpreter's options are read with its own grammar, so `python3 -X dev server.py` binds `server.py`. A command line with more than four files that could be the script is never reused (finding 7).
- A legacy marker served from the cache is not saved again, so its 24 h lifetime runs from the live evidence (finding 8).
- Listen IDs match the whole string, never reuse an ID a reverse request holds, and a listen is refused in a batch in either era. Python routes a cancel that completes a batch toward its issuer (finding 9).
- `unwrap` applies the launcher's own number checks and requires the options exactly as `wrap` writes them (finding 10).
- Cache quotas hold after every write (finding 11). Server stderr keeps a UTF-8 sequence split across reads together, so a split C1 control is escaped (finding 12). Exponents above 99999 in magnitude are refused by both launchers (finding 13). A public resource listing is valid no longer than the server's own `ttlMs` (finding 2).
- Lock opens retry `ENOENT` and `EEXIST` until their deadline. A native macOS run showed concurrent cold starts failing to lock while another process unlinked the lock file.
- `wrap` output for a document with non-integer numbers is now indented by the Python launcher too, byte for byte as in Rust.
- macOS, Windows and distribution residuals are documented (findings 14, 15 and L7). macOS needs a native re-run.

### Other changes

- Rename the project from lazy-mcp to sleepy-mcp before the first release. The binary, Python script, `SLEEPY_MCP_*` variables, cache and config paths changed with it; there are no compatibility aliases.
- Add a serial, opt-in Linux [CLI matrix](../../tests/harness/README.md) with isolated homes, private PID and network namespaces, four local mock APIs, wire traces and real server start and exit counts. Cover Claude Code, Codex, Gemini CLI and built-in pi MCP. See [measured results](REVIEW-harness-m1.md).
- Replay an opening modern-only `-32022` rejection for the same requested revision. With built-in pi 1.10.0 and a modern-only fixture this removes the redundant warm handshake launch. The first cold session still starts twice.
- Forward extensible post-initialize RPCs and support versioned handshake-free requests, subscriptions, discovery fallback, reverse requests and JSON-RPC batches.
- Replace thread-per-start forwarding with a session loop, bounded queues, deadlines and on-demand process supervision. Add experimental Windows support.
- Separate cache identities by client, executable, cwd and selected environment. Keep paginated responses live. Earlier snapshots are ignored.
- Add doctor, version, JSON list output, explicit warm profiles, cache controls, call timeout, cwd and environment overrides.
- Add project and nested command JSON support, simple Codex TOML edits and atomic backups. Reject ambiguous JSON input.
- Stop logging argv. The server's stderr is relayed unchanged, bounded and lossy, to the host's MCP log. Failure tails inside protocol errors require explicit `--stderr-tail`.
- Keep 2026-era hosts lazy with no configuration. `server/discover` and plain listings are cached per client profile under sleepy-mcp's own policy, whatever `ttlMs` or `cacheScope` the server sends (resource listings: see Security above). Served copies say `ttlMs: 300000` and keep a `public` scope, otherwise `private`. A `subscriptions/listen` is acknowledged locally while the server is stopped, opened upstream on any start, bridged under the host's IDs and reopened after an idle stop. Listings served from the cache are fetched again after each start, and a change is announced on the host's stream. Claude Code 2.1.348 and Codex 0.177.4, with server-everything 2.4.1 and modern-only or dual-era servers: one start for a cold session, none for a warm session without a tool call. The proxy no longer initiates a speculative legacy handshake. A per-server era marker lets the proxy answer probes to legacy-only servers locally.
- Fix an extra start after a cold discovery timeout. When a client falls back to `initialize` and fills the legacy catalog before using any modern listings, remember its choice under that probe profile. Other clients can still discover the same dual-era server. See the [wire trace and regression tests](REVIEW-gpt-6.3-r2.md).
- Fetch lists again after a live change notification settles. Invalidate only the affected in-flight requests, so startup tool changes no longer discard prompts and resources.
- Serve Codex's `tools/list` with `_meta.progressToken` from the cache, and leave `clientInfo.version` out of the cache key so host updates keep the cache.
- Relay a server's end of a `subscriptions/listen` stream (`notifications/cancelled` on stdio) to the host under the host's listen ID. An ended stream no longer blocks idle stop.
- Relay large and duplicate-key replies instead of hanging the call. An undecodable reply with a recoverable id becomes an error response.
- Give servers 2 s after EOF and 2 s after SIGTERM, stop them off the event loop, and apply backpressure to a slow host instead of dropping its session.
- Keep restarts working after the launcher binary or script is replaced on disk. `wrap` adds the entry's env keys to the cache identity, and TOML unwrap restores the original bytes.
- Add protocol, interoperability, stress and differential tests and draft CI artifacts. See [evidence and limitations](../COMPATIBILITY.md).
