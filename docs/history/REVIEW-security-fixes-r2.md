# Security review fixes, round 2

This document answers the re-check of the hardening (findings 1–15 of the re-verification report, plus one defect from the native macOS run of the round-1 tree). Round 1 is in [REVIEW-security-fixes.md](REVIEW-security-fixes.md). Both launchers changed identically. The cache format is still 6.

**Method.** Each item first got a test in `tests/test_security.py` (finding 13 also in `tests/differential.py`), run against both launchers:

1. The test ran against a frozen copy of the round-1 tree (the tree the report reviewed).
2. It failed there.
3. The fix went into Rust and Python identically.
4. The test passed on both.

Two items needed a test-only hook in the frozen copy too, the same hook the fix ships with:
- `SLEEPY_MCP_TEST_STALL_MS` (digits, 1 to 60000) shortens the 60 s host-stall limit (item A).
- `SLEEPY_MCP_TEST_FAULT=lock-enoent` makes the first three creating lock opens of a process fail with `ENOENT` (item L).

Both do nothing unless set. They are documented in [DESIGN.md](../DESIGN.md#revisions-from-the-security-re-check-round-2).

The file now has 111 tests: the 73 of round 1, unchanged, and 38 new ones. The final test files were run against the frozen round-1 tree:

| Launcher | New tests that fail | New tests that pass | Round-1 tests |
| --- | --- | --- | --- |
| Rust | 33 | 5 | 73 pass |
| Python | 35 | 3 | 73 pass |

The new tests that pass on the old tree guard behavior the fixes must keep. Three pass on both old launchers:
- `m10_termination_with_input_queued_behind_a_backlog`
- `m10_a_stopped_reader_still_ends_the_session`
- `m2_unknown_options_with_plain_operands_stay_reusable`

Two pass on old Rust only, because the defect was Python's: `l2_a_host_cancel_completes_its_batch_toward_the_host` and `l2_a_server_cancel_completes_its_batch_toward_the_server`.

**Platforms.** All runtime evidence is from x86-64 Linux, with Rust 1.100.1 and Python 3.14.10. The Rust crate passes `cargo fmt --check` and `cargo clippy -D warnings` for the host, `aarch64-apple-darwin` and `x86_64-pc-windows-gnu`.

## Status

"Old" is the frozen round-1 tree, "new" this tree. Every new test passes on both new launchers.

| Item | Finding | Status | What changed | Tests (`tests/test_security.py`) | Old Rust / Python |
| --- | --- | --- | --- | --- | --- |
| A | **6** Stall timer counts idle time; queued input hides EOF (M10) | Fixed (⚠ macOS) | The 60 s clock starts when the writer goes from idle to busy, and each 64 KiB written is progress. Host input is read ahead (up to 4096 frames) by its own thread, so EOF is seen behind a backlog | `test_m10_an_idle_healthy_client_is_never_ended`, `test_m10_a_slow_reader_that_makes_progress_is_not_ended`, `test_m10_eof_behind_queued_input_is_seen`, `test_m10_termination_with_input_queued_behind_a_backlog` (guard), `test_m10_a_stopped_reader_still_ends_the_session` (guard) | 3 fail, 2 guards pass / same |
| B | **1** Implicit selection without an absolute home (H1) | Fixed | The user manifest needs an absolute `HOME` (else a message naming `--config` and `SLEEPY_MCP_CONFIG`). The default cache needs an absolute `XDG_CACHE_HOME` or `HOME` (else caching is unavailable and `doctor` says why). A manifest `PATH` with only relative entries becomes `/usr/bin:/bin` (Windows: `System32`), never empty | `test_h1_implicit_manifest_needs_an_absolute_home`, `test_h1_implicit_cache_needs_an_absolute_location`, `test_h1_an_all_relative_search_path_never_reaches_the_child_empty` | 3 fail / 3 fail |
| C | **4** Cleanup unlinks unrelated files or a held lock (M5, M6) | Fixed (⚠ macOS) | Records and locks are classified first. A temporary is only `.sleepy-<pid>-<hex>` exactly. An unpaired lock is reclaimed only when an hour old and not held (`forget`: when not held). A lock is never unlinked while held. Edit locks are unlinked only by the process that created them. A lock file with group or other bits in the private directory is tightened to 0600 | `test_m5_sweep_removes_only_exact_temporary_names`, `test_m5_sweep_never_unlinks_a_held_lock_of_a_dotted_server`, `test_m5_sweep_leaves_recent_unpaired_locks`, `test_m6_wrap_keeps_a_preexisting_file_at_the_lock_path` | 4 fail / 4 fail |
| D | **5** Lost invalidation under directory-lock contention (M4) | Fixed, narrow residual | A commit that carries an invalidation and cannot get the directory lock removes the record without the lock, and the changes stay pending: retried after 1, 2, 4, 8, 16 s, then dropped with a log line. A commit replaces only the record it read (identity checked just before the rename), so a removed record is not written back | `test_m4_invalidation_survives_directory_lock_contention`, `test_m4_a_contended_invalidation_is_retried` | 2 fail / 2 fail |
| E | **9** Ambiguous stream IDs and cancellation (H4, L2) | Fixed | A listen ID matches only `sleepy-listen-N` as a whole string (N: 1–19 digits, no leading zero, in range). A new listen skips any N whose ID a reverse request holds. A listen in a batch is refused in either era. Python completed a batch in the wrong direction when a cancel finished it | `test_l2_listen_ids_match_the_whole_string`, `test_l2_a_listen_never_takes_an_id_held_by_a_reverse_request`, `test_l2_a_host_cancel_completes_its_batch_toward_the_host`, `test_l2_a_server_cancel_completes_its_batch_toward_the_server`, `test_h4_an_unversioned_listen_is_refused_in_a_batch`; Rust unit test `proxy::tests` (`listen_uid`) | 3 fail, 2 pass / 5 fail (one crashed the launcher) |
| F | **3** Byte accounting omits retained and replacement data (H4, M5, L6) | Fixed, documented limits | Each batch member reserves its exact error size at admission. A batch whose errors cannot fit one frame, or that would pass the 64 MiB session budget, is refused whole (one null-ID `-32600`). Answers are charged their encoded size, and a final check guards the array. Pending requests are charged with their IDs, reverse-request IDs and acknowledged filters are charged, and replay counts whole records | `test_h4_a_batch_reply_with_long_ids_stays_within_a_frame`, `test_h4_a_batch_whose_errors_cannot_fit_is_refused_whole`, `test_h4_pending_requests_are_charged_their_own_ids`, `test_h4_reverse_request_ids_are_charged`, `test_h4_acknowledged_filters_are_charged`, `test_m5_subscription_replay_counts_whole_records` | 6 fail / 6 fail |
| G | **7** Interpreter option operands hide the script (M2) | Fixed, documented limits | Per-interpreter option grammars (python, pypy, node, nodejs, bun, ruby, perl, php, sh, bash, zsh). Operand options are skipped, `--` ends options, inline-code options mean no script. After an unknown option (other than `--name=value`) both following words are candidates, and every candidate that is a file is stamped. Over four candidate files, reuse is off for that command line | `M2Scripts`: `test_m2_python_option_operands_do_not_hide_the_script`, `test_m2_node_option_operands_do_not_hide_the_script`, `test_m2_an_ambiguous_script_bypasses_reuse`, `test_m2_unknown_options_with_plain_operands_stay_reusable` (guard); Rust unit test `cache::tests::interpreter_scripts` (the 6 old cases kept, 20 added) and the same 26 cases against Python's `script()` | 3 fail, guard passes / same |
| H | **8** Legacy markers renew from their own replay (H3) | Fixed | A marker that answered this session's probe is never saved again by the fallback that follows, so the 24 h runs from the live evidence. A live late probe still saves one | `test_h3_a_replayed_legacy_marker_never_renews_itself` | fail / fail |
| I | **10** Unwrap promotes an invalid command (M8) | Fixed | `unwrap` uses the launcher's own seconds check (digits, at most 2147483647, positive `--start-timeout`) and re-renders the options with the function `wrap` uses, requiring the same words (`007`, `00`, `+5` are refused) | `test_m8_unwrap_refuses_what_the_launcher_refuses`; Rust unit test `wrap::tests::generated_shapes` (3 cases added) | 6 of 7 subtests fail / same (`+5` was already refused) |
| J | **12** Split C1 controls in stderr (L1) | Fixed | An incomplete UTF-8 sequence at the end of a read waits for the next read, then is escaped whole. The rest is flushed at EOF | `test_l1_a_c1_control_split_across_writes_is_escaped`; Rust unit test `transport::tests::unfinished_utf8_is_held` and the same cases against Python's `incomplete()` | fail / fail |
| J | **13** Exponent range differs (L4) | Fixed | One rule in both launchers, on the wire and in files: an exponent above 99999 in magnitude is refused (`number out of range`, `-32700` on the host wire). If both the length and exponent limits are crossed, the first in the bytes is reported | `test_l4_exponent_range_is_shared`; `tests/differential.py` (7 frames and 3 documents added) | fail / fail; old differential fails on `1e1000000000000000000` |
| J | **11** Quotas only at sweep time (M5, M9) | Fixed | After every record write, the least recently written other records are evicted until the directory holds at most 2048 records and 256 MiB. Lock files are empty and not counted. The lock mode check is item C | `test_m5_quotas_hold_when_records_are_written` | fail (2072 records) / fail (2072) |
| J | **2** Unkeyed account switches; server TTL only an admission test (H2) | Documented residual, lifetime fixed | A public resource listing with a positive `ttlMs` is now valid only for that `ttlMs` (or `--cache-ttl`, if shorter). Tools, prompts and discovery keep sleepy-mcp's own policy. Ambient credentials remain invisible to the key (documented since round 1) | `test_h2_a_public_resource_listing_never_outlives_the_server_lifetime` | fail / fail |
| L | macOS: a lock open fails with `ENOENT` during a concurrent unlink | Fixed (⚠ macOS) | Every lock open (directory lock, cold-fill locks, edit lock) retries `ENOENT` and `EEXIST` until its deadline, then re-checks that the name still points at the locked inode | `LockRace`: `test_lock_race_cold_lock_survives_enoent`, `test_lock_race_records_are_saved_despite_enoent`, `test_lock_race_concurrent_editors_survive_enoent` | 3 fail / 3 fail |
| K | **14** macOS and watchdog guarantees need native evidence | Documented | See the list below and [THREAT-MODEL.md](../THREAT-MODEL.md#residual-risks) | — | — |
| K | **15** Distribution evidence incomplete (L7, L8, I2) | Documented | [DISTRIBUTION.md](../DISTRIBUTION.md#residual-risks-at-the-first-release), [COMPATIBILITY.md](../COMPATIBILITY.md#platforms) | — | — |
| K | L7 Windows | Documented | Windows takes no cache or edit locks at all, and the round-2 lock fixes are POSIX only ([COMPATIBILITY.md](../COMPATIBILITY.md#platforms)) | — | — |

Two further fixes came out of the new tests:
- **`wrap` output parity.** For a document containing a non-integer number, the Python launcher wrote compact JSON where Rust indents. Python now indents such documents byte for byte as Rust does. A `differential.py` document guards it.
- **Python `--idle-stop` with thousands of digits** raised Python's integer-conversion error instead of `invalid seconds`. The shared seconds check reads at most ten significant digits.

The tomllib-based tests now skip with a message on Python older than 3.11, and `differential.py` still prints SKIP without `SLEEPY_MCP_BIN`.

## Needs native macOS re-verification

None of this has run on macOS. Each line names what to run there (Rust and Python), and why it may differ.

- **Lock-open race (item L).** `tests/test_protocol.py` `Cases.test_cold_race` ×20, `tests/test_security.py` `Wrap.test_m6_concurrent_editors_both_land` ×20, and a concurrent `wrap --in-place` loop on the native macOS machine, for both launchers. The native run of the round-1 tree found both tests flaky there, which is how the `ENOENT` was seen. Linux exercises the retry only through `SLEEPY_MCP_TEST_FAULT=lock-enoent`.
- **Lock identity and tightening (items C, L).** `flock` plus the `fstatat` name-to-inode check, and `fchmod` 0600 of a lock file: `M5Budgets`, `LockRace`, `M9CacheDirectory`.
- **Record identity check before rename (item D).** `fstatat` device and inode on APFS: `M4Invalidation`.
- **Stall timing and read-ahead (item A).** Pipe write sizes and `SIGPIPE` timing differ: `H4Budgets` (the `test_m10_*` tests).
- **Write-time eviction (item J, finding 11).** `readdir` order and mtime precision on APFS: `test_m5_quotas_hold_when_records_are_written`.
- **Stderr carry (item J, finding 12).** Pipe read boundaries: `L1Diagnostics`.
- **Absolute home and default `PATH` (item B).** `/usr/bin:/bin` on macOS: `H1Manifest`.
- **Everything already listed for round 1:** supervision, the descriptor sweep, the cache directory handle, edit locks and backups ([round 1 notes](REVIEW-security-fixes.md#platform-notes-macos)), and finding 14's residual races (waitid errors treated as "no exit", the 65,536 descriptor cap, the Python leader reaped before the final group signal, the watchdog pipe after launcher death).

## Residuals

- **Item D.** Two narrow cases need the directory lock held elsewhere for over 800 ms. A session can end before its retried invalidation lands: the stale record is already removed, but an answer another session fetched before the change can still be saved. And a writer that holds the lock and passed its identity check just before the removal can still rename afterwards.
- **Item F.** A batch is refused whole when its members' errors could not fit one frame, even if its real answers would have. This is conservative by design. Readers still allocate a whole frame (up to 64 MiB, shared 128 MiB in flight) before it is charged. The Python launcher encodes an answer before checking its size, so one encoded copy briefly exceeds the budget.
- **Item G.** Only the script is stamped. Modules loaded by option (`--require`, `-r`, `--import`, `-I`), packages an interpreter resolves, and anything behind `npx`, `uvx` or a shell wrapper are not. Interpreters outside the list (`deno`, `java -jar`, `dotnet`) get no script stamp at all. Pin them or use `--no-cache`. An unknown option followed by a file name can add a harmless extra stamp.
- **Finding 2.** Ambient credentials (files, keychains, unlisted variables) remain invisible to the key. Tool, prompt and discovery listings are reused even when the server says private or `ttlMs: 0`. Because served freshness is the least validity in a record, a capped resource listing also shortens the `ttlMs` served with the other listings of the same context while it lasts.
- **Finding 11.** Eviction lists the directory after each record write (at most a few thousand `fstatat` calls). Records of other servers are evicted oldest first, as in the sweep.
- **Findings 14, 15, L7.** Not fixed. See the list above, [THREAT-MODEL.md](../THREAT-MODEL.md#residual-risks), [DISTRIBUTION.md](../DISTRIBUTION.md#residual-risks-at-the-first-release) and [COMPATIBILITY.md](../COMPATIBILITY.md#platforms).

## Behavior changes users may notice

- Without an absolute `HOME`, named serving needs `--config` or `SLEEPY_MCP_CONFIG`, and caching needs `SLEEPY_MCP_CACHE`.
- A batch whose errors alone could not fit one frame gets a single `-32600` "Batch too large" with a null ID.
- `python3 -X dev server.py` and similar now bind `server.py`. An interpreter command line with more than four files that could be its script is never served from the cache, and `--verbose` says so.
- A public resource listing is served from the cache only for its own `ttlMs`.
- `unwrap` leaves an entry alone when a number in it is out of the launcher's range or not written as `wrap` writes it.
- A number with an exponent above 99999 in magnitude is a parse error in both launchers.
- A client's legacy marker expires 24 h after the live probe that created it, even if it was replayed meanwhile: that client pays one probe with a start per day.

## Verification

All of this ran on the final tree on x86-64 Linux, unless marked reasoned.

| Check | Rust | Python |
| --- | --- | --- |
| `cargo fmt --check`; `cargo clippy --locked -D warnings` for the host, `aarch64-apple-darwin`, `x86_64-pc-windows-gnu` | pass (type-check only for the two cross targets) | — |
| `cargo test --locked` | 22/22 | — |
| `tests/test_security.py` | 111/111 | 111/111 |
| `tests/test_protocol.py` | 75/75 | 75/75 |
| `tests/test_conformance.py` | 75/75 | 75/75 |
| `tests/differential.py` (Python against Rust, both directions) | pass; prints SKIP without `SLEEPY_MCP_BIN` | (same run) |
| `tests/stress.py` | 7/7 | 7/7 on reruns; see the note below |
| `tests/interop/run.py` (offline SDK directory from round 1) | 9/9 | 9/9 |

**Stress flake (Python, once).** In the gate run, the descriptor-drift check of `stress.py` saw 10 descriptors at its first sample and 6 at its second, and failed. Four full reruns and 15 runs of that block alone, with every descriptor listed, all saw 6 and 6. That first sample waits at most 4 s for cache files to close, so a slow `fsync` (btrfs) could leave the record write's four descriptors open (directory, directory lock, temporary file, cold-fill lock). That is a guess: it did not reproduce, so it is not verified.

**Real CLIs** ([harness](../../tests/harness/README.md), `run.py --harness claude,codex,gemini,pi --server everything,dual --repeat 3`), cold / warm / warm with a call, identical for both launchers and identical to round 1:

| Host | Everything 2.4.1 | fake dual |
| --- | --- | --- |
| Claude Code 2.1.348 | 1/0/1 ×3 | 1/0/1 ×3 |
| Codex 0.177.4 | 1/0/1 ×3 | 1/0/1 ×3 |
| Gemini CLI 0.73.0 | 1/1/1 ×3 (the documented H2 cost) | 1/0/1 ×3 |
| pi 1.10.0 | 1/0/1 ×3 | 1/0/1 ×3 |

**Load loop.** Round 1's driver, unchanged: 15 trials of real Claude Code 2.1.348 against server-everything 2.4.1 with the Rust launcher, each trial a fresh home, project and cache, then three text-only sessions. All 15 gave 1/0/0 starts, with no errors. Warm sessions took 0.32–0.90 s.

**Size and idle memory** (`rss.py`: a warm cache, the server stopped, 2 s idle; three runs of three samples, both trees measured back to back):

| | Round 1 | Round 2 |
| --- | --- | --- |
| Rust glibc release, size | 948,560 B | 976,824 B (+3.0%) |
| Rust glibc, idle RSS | 2,968–3,028 KiB (median 3,012) | 3,000–3,072 KiB (median 3,040) |
| Python 3.14 fallback, idle RSS | 27,432–27,576 KiB (median 27,536) | 28,644–28,728 KiB (median 28,690) |

The Python increase follows the script's size (139,193 → 161,832 bytes), which is compiled at startup.

**Not run here (reasoned):** macOS (see the list above), Windows, the musl and ARM builds, and Python versions other than 3.14.10. The Python launcher and its embedded supervisor parse with `ast.parse(..., feature_version=(3, 8))`, and a scan found none of the common post-3.8 standard-library calls. That check is best effort, and no 3.8 interpreter ran this round.
