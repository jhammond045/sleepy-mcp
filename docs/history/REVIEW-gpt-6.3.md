# First engineering review

## Pass 1, before fixes

Verified (ran it) on the initial tree with stable Rust and Python 3.14.10. Four Rust unit tests passed. Both release Rust and Python printed ALL PASSED on the original conformance suite.

Reasoned from reading both implementations, in priority order. Reproduction steps follow each severity.

* High. Prime a cache, reconnect, send tasks/get or an extension. The allowlist fabricates method errors. A versioned modern discover also cannot work. Initialize errors lose code and data. During handshake Python drops reverse replies.
* High. Change credentials, capabilities, requested version or PATH. Shared cached arrays cross profiles. A list_changed immediately followed by list can return stale results. A repeated nextCursor loops. Failed refresh re-dates stale data.
* High. Burst requests into startup then disconnect, crash or cancel. Unbounded start threads, generational races, unchecked writes, idle check then stop and stale readers can lose or duplicate answers. Reverse cancellation leaks upstream IDs. A failed subscribe pins idle forever.
* High. Close upstream stdout, hang a child, kill the launcher, spam stderr or fill a pipe. There are unreaped or orphaned children, blocking writes and unbounded buffers. Full argv, raw stderr, predictable temp names and permissive file creation can disclose data. Point forget at a directory containing unrelated JSON.
* High. Break a backup path or use a symlink and rewrite a config. Backup failures and direct truncation risk loss. Invalid args, nested definitions and non-stdio entries are mishandled. A missing explicit config may silently use a different local file.
* Medium. Send malformed JSON, a scalar, a batch or an integer above u64. Expect crashes, missing responses, individual replies or precision loss. Python and Rust disagree on generated names, PATH, timeouts, flags and shutdown.
* Medium. CLI warm can report success for a partial refresh. Existing tests use global process-name counts and blocking readline with ineffective deadlines. Unix-only imports prevent Windows builds.

## Pass 1, reproduction and fixes

**Verified (ran it).** The 41 original checks passed on each baseline. The initial 16 additional cases exposed 6 assertion failures and 8 errors on the original Rust release and 10 failures and 6 errors on Python. This counted absent features as well as bugs. The two original Rust passes were the early reverse exchange and the malformed-cache case. The original Python front failed both. The setup used isolated cache roots and only signalled children from the current test.

| Severity | Change | Evidence |
| --- | --- | --- |
| High | Replaced the startup allowlist with lifecycle-aware routing. Kept unversioned probes local, forwarded versioned RPCs, retained server errors and accepted reverse traffic during initialize | Verified by warm extension, discovery, rejection and reverse tests |
| High | Split snapshots by profile, cwd, effective explicit env, selected inherited env and resolved executable stamp. Preserved complete results and forwarded pagination. Added TTL, refresh, invalidation and no-cache controls | Verified by profile, clock, PATH mutation, pagination, metadata, notification and differential tests |
| High | Moved both launchers to a generation-aware session loop with FIFO startup, pending maps, reverse translation, replay, deadlines and bounded pipe queues | Verified by duplicate, cancellation, replay, burst, idle and blocked-pipe tests |
| High | Added a POSIX supervisor, process groups, stdin closure and bounded escalation. Suppressed raw argv, stdout noise and default stderr forwarding. Hardened snapshot permissions and atomic replacement | Verified on x86-64 Linux with child and grandchild PIDs, abrupt exit, stderr flood, invalid cache and mode checks. Other OS behavior reasoned only |
| High | Guarded edits with validated input, backup-first replacement, preservation of links and permission bits, and transport filtering. Restricted forget to generated snapshot names | Verified with symlinks, backup refusal, duplicate keys, comments/trailing comma handling by strict parsing, common client shapes, TOML and unrelated cache JSON |
| Medium | Added batch response aggregation, exact large integer handling, bounded malformed-input recovery and matching names/options | Verified with reverse and forward batches, long numeric IDs and mixed-launcher sessions |
| Medium | Added diagnostic, listing and version commands, warm identity override, manifest validation, separate test deadlines and PID-local assertions | Verified with CLI cases, real installation and both full test suites |

## Pass 2, hostile review

**Verified (ran it).** Reviewed the working-tree difference against the pristine copy using `diff -ruN`, excluding git internals, scratch and bytecode. Added failing cases before correcting these issues.

* High. The first modern fake had a legacy serverInfo instead of modern supportedVersions. Correcting it exposed two starts on two public discoveries. Both clients now reuse a valid public result, drop private or zero-TTL data and honor separate receipt times. Expiration was forced by changing the stored timestamp. The [2026 schema](https://modelcontextprotocol.io/specification/2026-07-28/schema) and [cache rules](https://modelcontextprotocol.io/specification/2026-07-28/server/utilities/caching) informed the correction.
* High. A modern stream notification exposed upstream ID 1 instead of client ID "sub". Added subscription metadata translation for acknowledgment, events and close. The synthetic stream test verifies all three.
* High. Ignoring discovery then sending initialize yielded an already-busy error. A legacy peer answering discovery with method-not-found caused three starts over two sessions. The proxy now supersedes an unanswered probe, reuses a responsive process and keeps a short unsupported-discovery hint. The latter case now starts once.
* Medium. Four concurrent cold clients started four processes. A bounded POSIX lock and second read reduced that fixture to one per implementation. A plain list with empty metadata also incorrectly started an extra process. Empty metadata now follows the plain request path.
* Medium. A long fractional ID rounded in Python. Decimal parsing and encoding preserve its value. Large integers and decimal numbers round-trip in the tests. Executable text without a shebang did not run via an implicit shell on this Linux machine.
* Medium. The framing fixture once exceeded a one-second cold-start deadline while other builds and suites ran. Five isolated repetitions passed. The framing test now reserves five seconds for startup. The separate stalled-handshake and call tests retain their one-second deadlines.
* Medium. A first SDK run reached Python's tool result but the test used the v1 spelling of the v2 SDK error field. The corrected v2 test and both SDK matrices passed, including a fresh setup from the checked-in script. The test clients use a temporary home, local file root, stub sampling and declined elicitation.
* Low. Clippy identified a complex parser type, a collapsible branch and an unused import. All were corrected, with no new runtime dependencies.

## Verification record

**Verified (ran it)** on x86-64 Linux with Rust 1.100.1, Rust 1.85.0, Python 3.14.10 and 3.8.20. The first attempt at an isolated secondary Rust toolchain ran out of scratch space. Retrying with a repository-local ignored rustup home succeeded. The minimum toolchain version was checked explicitly. Stable Cargo used the external build directory requested in the brief.

- `cargo fmt --check`, `cargo clippy --locked --all-targets -- -D warnings`, `cargo test -j2 --locked`, `cargo build -j2 --release --locked` and `cargo install --locked --offline --path . --root <scratch> -j2` succeeded. The installed binary reported 0.3.0. Minimum Rust passed the seven unit tests.
- `python3 tests/test_conformance.py` passed with and without `SLEEPY_MCP_BIN`. Also passed on Python 3.8 and the x86-64 musl binary. The runner executes the original checks plus the 34 regression methods in `test_protocol.py`. `tests/differential.py` compared scripted responses and checked cross-language cache reuse in both directions.
- Both launchers passed `tests/stress.py` and `tests/interop/run.py`. Tool versions and the scope of each test appear in [the matrix](../COMPATIBILITY.md). Missing-tool skip behavior also ran. The test setup is described in [the SDK instructions](../../tests/interop/README.md).
- Compiled static Linux musl binaries for x86-64 (852840 bytes) and ARM64 (760280 bytes). GNU x86-64 Windows, Intel macOS and ARM64 macOS passed cargo check. Local YAML parsing of both workflows, shell syntax and README config and link checks succeeded. No workflows were run on GitHub.
- One small-cache warm sample gave 1.0 MiB RSS on musl, 2.9 MiB GNU, 22.1 MiB Python 3.14 and 15.8 MiB Python 3.8. The original GNU and Python 3.14 samples were 2.6 and 19.2 MiB. The new features cost some size and memory. RSS varies and is not a guarantee. Active supervision adds a helper process. Stress metrics below are two snapshots around the 3000-call loop, not proof of freedom from leaks.

## Residual risks and human decisions

**Reasoned from code and specs.** No general compatibility guarantee follows from these runs. The scope is newline JSON stdio. Specific host UIs, real OAuth flows, remote bridges, native Windows/macOS runtime behavior, long-duration workloads, live package downloads under client deadlines and untested language SDKs remain open. The brief's Windows goal is experimental. Job assignment can race process creation. An independently killed supervisor, detached Unix descendants and pathological process or filesystem behavior remain outside the guarantees. The stress suite checked recorded PIDs including zombies after bounded waits. It did not simulate arbitrary reparenting or prove every process tree is contained.

Legacy data can be permission-sensitive. Selected credentials are hashed for identity, but arbitrary server output can contain secrets. Use no-cache for such data. Cold legacy coalescing is best effort. Expired profiles and empty advisory lock files may accumulate. Large or hostile traffic can consume significant memory or terminate a connection. Deadlines cannot guarantee server-side cancellation. Active task state, capabilities and external side effects cannot be reconstructed after a crash. Reverse or ordinary requests without deadlines can stay open. Strict JSON edits can reformat files. YAML, JSONC and complex TOML should be edited manually. See [design](../DESIGN.md) for the concrete policy choices.

**Open decisions for the maintainer.** Confirm the provisional version, release targets, opt-in failure tails, short discovery hint and profile-specific warm behavior before any release. Decide whether to require native Windows and macOS acceptance runs or keep those targets explicitly experimental. No commit, staging, tag, remote change or publishing step was performed.

## Final output excerpts

Verified (ran it). These are literal tails from the last successful runs.


### Cargo test

```text
running 7 tests
test cache::tests::sha256_known_vector ... ok
test proxy::tests::accept_only_complete_pages ... ok
test codex::tests::comments ... ok
test tests::parses_generic_command ... ok
test cache::tests::canonical_profile ... ok
test proxy::tests::distinguish_probe ... ok
test tests::rejects_bad_input ... ok

test result: ok. 7 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s

```

### Rust release conformance

```text
test_warm_extension_and_cache (__main__.Cases.test_warm_extension_and_cache) ... ok

----------------------------------------------------------------------
Ran 34 tests in 10.820s

OK
PASS protocol, transport, cache and config regressions

ALL PASSED
```

### Python conformance

```text
test_warm_extension_and_cache (__main__.Cases.test_warm_extension_and_cache) ... ok

----------------------------------------------------------------------
Ran 34 tests in 26.887s

OK
PASS protocol, transport, cache and config regressions

ALL PASSED
```

### Minimum Rust

```text
test cache::tests::canonical_profile ... ok

test result: ok. 7 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s

```

### Python 3.8 conformance

```text
Ran 34 tests in 22.742s

OK
PASS protocol, transport, cache and config regressions

ALL PASSED
```

### Musl conformance

```text
Ran 34 tests in 14.426s

OK
PASS protocol, transport, cache and config regressions

ALL PASSED
```

### Differential

```text
PASS differential wire and shared cache in both directions
```

### Rust stress

```text
PASS 300 startup requests, 3000 calls (fds, threads, RSS KiB) (6, 6, 3692) (6, 6, 3700)
PASS 20 MiB round trip
PASS malformed byte stream
PASS concurrent cache writers/readers
PASS TERM/HUP/INT/KILL with grandchildren
PASS repeated idle, crash and restart
PASS blocked pipes and deadlines
```

### Python stress

```text
PASS 300 startup requests, 3000 calls (fds, threads, RSS KiB) (6, 6, 23300) (6, 6, 23408)
PASS 20 MiB round trip
PASS malformed byte stream
PASS concurrent cache writers/readers
PASS TERM/HUP/INT/KILL with grandchildren
PASS repeated idle, crash and restart
PASS blocked pipes and deadlines
```

### Rust SDK and Inspector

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
```

### Python SDK and Inspector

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
```
