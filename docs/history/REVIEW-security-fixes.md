# Security review fixes

This document maps each finding of the pre-release security review (H1–H4, M1–M10, L1–L8, I1–I2) to its status, the change, and the tests that cover it. Line references in the review are against the pre-rename snapshot. The re-check of this hardening, and the fixes it led to, are in [REVIEW-security-fixes-r2.md](REVIEW-security-fixes-r2.md).

**Method.** Each finding first got a test in `tests/test_security.py` (unless noted), run against both launchers:

1. The test was run against a frozen copy of the pre-fix tree. For L5 only, that copy also had a test-only `SLEEPY_MCP_TEST_FAULT=guard-spawn` hook.
2. The test failed there.
3. The fix went in, identically in Rust and Python.
4. The test passed on both.

On the pre-fix tree, the 73 tests had these results:

| Launcher | Tests that fail | Tests that pass (guards) |
| --- | --- | --- |
| Python | 61 | 12 |
| Rust | 63 | 10 |

The tests that pass on the old tree guard behavior the fixes must keep. Nine pass on both old launchers:
- `h1_direct_command_mode_is_unchanged`
- `h3_failed_legacy_handshake_records_nothing`
- `m10_termination_is_handled_while_output_is_backed_up`
- `m2_reads_and_restarts_follow_the_current_executable`
- `m3_probe_then_legacy_stays_lazy`
- `m4_refused_refresh_invalidates_the_legacy_listing`
- `m9_linked_or_shared_files_are_ignored`
- `m9_relative_and_dotted_cache_paths_are_normalized`
- `m9_special_lock_files_do_not_block`

The rest pass on only one old launcher:
- **Old Python only:** `l2_ids_match_exactly`, `l4_reserved_key_is_refused_at_any_depth` (a Rust-only defect) and `l5_inherited_descriptors_never_reach_the_server` (Python already launched with `close_fds`).
- **Old Rust only:** `l3_unencodable_ids_get_a_null_id` (a Python-only defect).

**Platforms.** All runtime evidence is from x86-64 Linux:
- Rust 1.100.1;
- Python 3.14.10 at runtime;
- the Python source also parses with the 3.8 grammar.

The Rust crate type-checks and passes clippy for `aarch64-apple-darwin`, `x86_64-apple-darwin` and `x86_64-pc-windows-gnu`. **⚠ macOS** in the table marks behavior that differs by platform or has never run on macOS after these changes: it **needs native macOS re-verification**. The earlier macOS run used the pre-hardening snapshot.

## Status

| Finding | Status | What changed | Tests (`tests/test_security.py` unless noted) |
| --- | --- | --- | --- |
| **H1** Project replaces a named server | Fixed | No implicit `./sleepy-mcp.json`. Named servers come only from `--config`, `SLEEPY_MCP_CONFIG` or `~/.config/sleepy-mcp/servers.json`, and `doctor`/`list` print which. A manifest's relative `cwd` and command resolve against the manifest's directory. Relative and empty `PATH` entries are skipped when finding and running a manifest server | `H1Manifest`: `test_h1_project_manifest_is_never_discovered`, `test_h1_manifest_source_is_reported`, `test_h1_relative_paths_resolve_against_the_manifest`, `test_h1_relative_search_path_entries_are_refused`, `test_h1_direct_command_mode_is_unchanged` (guard) |
| **H2** Private listings cross accounts | Fixed, with a documented limit | 2026 entries are keyed by the request's whole `_meta` except `progressToken` and `clientInfo.version`. A legacy listing with any other `_meta` member bypasses the cache. Resource and template listings persist only when the server says `cacheScope: public` with a positive `ttlMs`, so never in the legacy era. Tools, prompts and discovery stay cached under sleepy-mcp's policy even when private or `ttlMs: 0` (trade-off in DESIGN.md). Served `ttlMs` never exceeds what is left of the entry. A refresh never replays an earlier context. `--no-cache` forgets in-memory listings when the server stops. The docs now state what the key can and cannot see | `H2Contexts`: `test_h2_modern_metadata_partitions_the_cache`, `test_h2_legacy_list_metadata_bypasses_the_cache`, `test_h2_legacy_resources_are_not_persisted`, `test_h2_modern_resources_need_a_public_positive_lifetime`, `test_h2_refresh_never_replays_an_earlier_context`, `test_h2_no_cache_forgets_listings_when_the_server_stops`, `test_h2_served_freshness_never_exceeds_remaining_validity`; Rust unit tests in `proxy.rs` (`served`, `persistable`) |
| **H3** Negotiation markers replay errors across profiles | Fixed | Markers are per client profile and minimal, with no server text. The legacy marker is written only when a `-32601`/`-32602` probe error (or no answer) is followed by a working legacy handshake. It replays a fixed `-32601` for at most 24 h. The rejection marker stores only the requested revision, replays a rebuilt `-32022` for at most 1 h, and discover errors are not evidence. Cache format 6 | `H3Negotiation`: `test_h3_discover_errors_are_not_negotiation_evidence`, `test_h3_legacy_marker_is_minimal_and_per_client`, `test_h3_rejection_marker_is_minimal_per_client_and_short_lived`, `test_h3_failed_legacy_handshake_records_nothing` (guard) |
| **H4** Batch assembly exceeds byte limits | Fixed | Budgets for each batch (a frame minus room for short errors) and for all of a session's open batches (64 MiB). Members over the budget get `-32603`. A `subscriptions/listen` inside a batch is refused with `-32600`. Writer and in-flight budgets are shared by all readers | `H4Budgets`: `test_h4_batch_responses_have_an_aggregate_budget`, `test_h4_listen_is_refused_in_a_batch` |
| **M1** Wrapping omits account-selecting variables | Fixed | `--cache-key-env` now covers every env location: `env`, nested `command.env` and Codex `env_vars`. TOML env tables are parsed structurally (dotted, quoted and spaced headers, inline tables, continuations). Unrecognized env syntax is refused, `envFile`/`env_file` are declined with a note (exit 1), and re-wrapping adds keys for new entries | `Wrap`: `test_m1_nested_commands_key_every_env_location`, `test_m1_toml_env_tables_are_parsed_structurally`, `test_m1_unrecognized_toml_env_syntax_is_refused`, `test_m1_rewrap_adds_keys_for_new_env_entries`, `test_m1_unkeyable_env_sources_are_declined`; unit tests `wrap::generated_shapes`, `wrap::env_locations`, `codex::inline_tables`, `codex::keys`, `codex::comments` |
| **M2** Catalog saved under a replacement's identity | Fixed | Executable identity (argv0 and an interpreter's script: size, mtime, and a digest up to 1 MiB) is captured at spawn and checked before anything is saved. Reads and restarts follow the current executable | `M2Identity`: `test_m2_replaced_executable_is_not_saved_under_its_successor`, `test_m2_reads_and_restarts_follow_the_current_executable` (guard) |
| **M3** Legacy results populate modern entries | Fixed | A session's era gates both reads and writes. Legacy results never fill 2026 entries and the reverse, and a legacy session never reads 2026 entries | `M3Eras`: `test_m3_legacy_session_results_do_not_fill_modern_entries`, `test_m3_legacy_session_does_not_read_modern_entries`, `test_m3_modern_traffic_does_not_fill_the_legacy_snapshot`, `test_m3_probe_then_legacy_stays_lazy` (guard) |
| **M4** Failed refresh keeps an old catalog | Fixed | A refused or timed-out refresh writes an invalidation, and an answer older than an invalidation never replaces it | `M4Invalidation`: `test_m4_refused_refresh_invalidates_the_modern_entry`, `test_m4_refused_refresh_invalidates_the_legacy_listing` (guard), `test_m4_timed_out_refresh_invalidates_the_entry`, `test_m4_an_older_answer_never_replaces_a_newer_invalidation` |
| **M5** No aggregate quota | Fixed | Held request bytes are capped at 64 MiB. A session keeps at most 256 contexts (4 MiB) and 1024 resource subscriptions (4 MiB). A cache-directory sweep caps the directory at 2048 files and 256 MiB, removes files of other servers untouched for 30 days plus expired and stray files, and spares held locks. `forget` also reclaims lock files | `M5Budgets`: `test_m5_pending_requests_have_a_byte_budget`, `test_m5_resource_subscriptions_are_capped`, `test_m5_sweep_removes_expired_abandoned_and_stray_files`, `test_m5_sweep_bounds_the_directory_and_spares_held_locks`, `test_m5_forget_reclaims_lock_files` |
| **M6** Concurrent in-place editors lose an edit | Fixed | In-place edits take a lock beside the file (`.NAME.sleepy-mcp.lock`, 10 s). They read the file pinned with its revision and re-verify content and revision before the rename ("changed by another program during the edit; nothing written"). Owner and mode are kept via `fchown`/`fchmod`, or the edit is refused | `Wrap`: `test_m6_concurrent_editors_both_land`, `test_m6_a_change_during_the_edit_is_refused`, `test_m6_metadata_is_kept_or_the_edit_refused` |
| **M7** Symlinked config misplaces or loses the backup | Fixed | The path is resolved first, and all I/O goes through a handle on the real file's directory. Backups are `NAME.bak`, then `NAME.bak.1`, `.2`, …, created exclusively with mode 0600, never replacing or aliasing a file. A hard-linked config is refused. The backup path is printed | `Wrap`: `test_m7_backup_stays_beside_the_linked_file`, `test_m7_backup_never_aliases_or_replaces_another_file`; `tests/test_protocol.py` `test_abort_backup_and_unsupported` |
| **M8** Unwrap accepts foreign configurations | Fixed | Unwrap requires the exact generated shape (`--name`, `--cache-key-env` and the launcher, nothing else). A bare map or list must be server-shaped | `Wrap`: `test_m8_unwrap_requires_the_generated_shape`, `test_m8_bare_maps_must_be_server_maps` |
| **M9** Cache path checks separate from use | Fixed | The cache directory is opened once as a handle (`O_NOFOLLOW`, checked owner and mode), and every file operation is relative to it (`openat`, `renameat`, `unlinkat`). A linked directory, a foreign-owned one, or one with any group or other permission bits (even 0755) is refused rather than tightened | `M9CacheDirectory`: `test_m9_linked_cache_directory_is_not_used`, `test_m9_shared_cache_directory_is_not_used`, `test_m9_relative_and_dotted_cache_paths_are_normalized` (guard), `test_m9_linked_or_shared_files_are_ignored` (guard), `test_m9_special_lock_files_do_not_block` (guard) |
| **M10** Backpressure suspends deadlines and shutdown | Fixed | EOF, signals and deadlines are handled independently of a backed-up host writer. A host that reads nothing for 60 s while output is backed up is treated as gone | `H4Budgets`: `test_m10_eof_is_handled_while_output_is_backed_up`, `test_m10_termination_is_handled_while_output_is_backed_up` (guard) |
| **L1** Raw diagnostics reach logs and the model | Fixed | Server stderr is relayed with C0, DEL and C1 control characters escaped (`\xNN`, `\u00NN`). Names in output are escaped and bounded to 64 characters. Model-visible failures read `MCP server <fixed reason>`, without the configured name. The stderr tail stays opt-in (`--stderr-tail`) and is escaped. The restart notice is fixed text, only on successful legacy `tools/call` results with a content array | `L1Diagnostics`: `test_l1_server_stderr_is_escaped_in_logs`, `test_l1_model_visible_failures_are_fixed_text`, `test_l1_restart_notice_is_fixed_and_only_on_successful_legacy_results`; `tests/test_conformance.py` broken-server check |
| **L2** Ambiguous IDs strand work | Fixed | IDs are compared by exact value (numbers by exact decimal: `7.0` and `70e-1` match `7`, `7.0000000000000001` does not). Upstream listens use string IDs (`sleepy-listen-N`), so a server's IDs can never collide with them. A server's `notifications/cancelled` matches a listen first, then a reverse request. Duplicate outstanding reverse IDs get `-32600`. Unanswered reverse requests expire after `--call-timeout` (600 s when unlimited). Unacknowledged listens expire after the start timeout. A refused batch member still completes its batch | `L2Identifiers`: `test_l2_ids_match_exactly`, `test_l2_duplicate_reverse_ids_are_refused`, `test_l2_server_cancel_ends_the_listen_and_reused_ids_are_refused`, `test_l2_unanswered_reverse_requests_expire`, `test_l2_unacknowledged_listen_expires`, `test_l2_a_refused_batch_member_completes_the_batch`; Rust unit test `proxy::tests` (uid) |
| **L3** Invalid encodings terminate the launcher | Fixed | A non-UTF-8 working directory no longer panics (Rust) or raises (Python). An ID that cannot be encoded (a lone surrogate) is answered with a null ID | `Parsing`: `test_l3_non_utf8_working_directory`, `test_l3_unencodable_ids_get_a_null_id` |
| **L4** Rust and Python disagree | Fixed | The reserved serde key `$serde_json::private::Number` is refused at any depth, including escaped spellings. A number token is limited to 1024 characters in both launchers. Rewrite output stays within the config limit. A differential parity check covers 20 frames and 8 strict documents | `Parsing`: `test_l4_reserved_key_is_refused_at_any_depth`, `test_l4_numeric_budget_is_shared`, `test_l4_rewrite_output_stays_within_the_limit`; `tests/differential.py` (parity block) |
| **L5** Supervision gaps | Fixed (⚠ macOS) | Adopted descendants are reaped continuously (Linux subreaper). The server's leader is only peeked at (`waitid(WNOWAIT)`) until its group's unconditional final SIGKILL. The launcher also finishes a group whose leader exited while a descendant holds the pipes. Rust marks inherited descriptors close-on-exec at startup, on every launch path. Restarts back off from the second consecutive start that fails before any answer (1, 2, 4 … 30 s, fixed message). The executable identity is kept from startup and never replaced by a different binary. If the supervisor cannot start, the launcher warns once and a `/bin/sh` watchdog stops the server's group when the launcher dies | `L5Supervision`: `test_l5_adopted_descendants_are_reaped_while_running`, `test_l5_inherited_descriptors_never_reach_the_server`, `test_l5_a_failed_supervisor_is_announced_and_the_server_still_reaped`, `test_l5_a_dead_leader_does_not_spare_its_group`, `test_l5_failing_starts_back_off`; `tests/stress.py` (signals, crash and restart); `tests/stress.py` SKIPs, rather than passing, on platforms without `/proc` |
| **L6** Disproportionate parsing work | Fixed | One bounded linear scan recovers IDs from malformed frames (at most 1024 bytes per ID, linear regular expressions in Python). The size limit is checked before a BOM is stripped. The in-flight budget (2 × 64 MiB) is shared by all readers | `Parsing`: `test_l6_malformed_frames_cost_linear_work`, `test_l6_a_byte_order_mark_does_not_hide_an_oversized_file` |
| **L7** Windows paths | Documented, not fixed | Windows stays experimental. The gaps are listed in COMPATIBILITY.md: batch shims, bare `taskkill` without a timeout, job assignment after spawn, no ACL or reparse-point checks | — |
| **L8** Build provenance | Partly fixed | Actions are pinned to commit SHAs, resolved read-only with `gh api`. Checkouts use `persist-credentials: false`. Interop npm installs use `npm ci` with a lockfile (integrity hashes for all 252 packages). Tag builds are gated on native tests and on the tag matching both launchers' version, use a pinned toolchain (1.100.1) and include the license. A separate job writes `SHA256SUMS`. Nothing is published, signed or attested. **TODO:** hash-lock the Python SDK installs (needs PyPI access, not available here), then add signing or attestation and a second clean build before any publication | `.github/workflows/*.yml`, `tests/interop/package-lock.json` |
| **I1** Hashing has a narrow benefit | Documented | README trust boundary, SECURITY.md and THREAT-MODEL.md state what hashing protects and what remains plaintext | — |
| **I2** npm/PyPI remain proposals | Documented | DISTRIBUTION.md lists the packaging requirements: no install-time downloads, exact platform dependency, verification against a signed manifest, failing closed | — |

## Platform notes (macOS)

These parts behave differently on macOS and have not run there after the hardening:
- **Supervision (L5).** There is no subreaper on macOS, so orphans go to launchd and the adopted-descendant test is Linux-only. The leader peek uses `waitid(P_PID, WNOWAIT)`, which compiles for macOS. If a system leaves `si_pid` unset, the Rust launcher falls back to `si_signo`. The Python launcher peeks only on Linux. Elsewhere it reaps first and then kills the group (a narrow PID-reuse window, as before).
- **Executable identity (L5 add-on).** On macOS, re-executing the supervisor uses the path recorded at startup. If its device and inode no longer match (deleted or replaced binary), the supervisor is not started. The warning and the watchdog take over instead.
- **Descriptor sweep (L5).** On macOS the startup sweep uses an `fcntl` loop up to `min(OPEN_MAX, 65536)`, because `close_range` is not available there.
- **Cache directory handle (M9), edit locks and backups (M6, M7).** These use POSIX `openat`/`renameat`/`flock`/`fchown`. They are type-checked for macOS but not run there.

## Behavior changes users may notice

- **Project-level `./sleepy-mcp.json` is no longer read.** Pass `--config`, set `SLEEPY_MCP_CONFIG`, or use the user manifest.
- **Legacy hosts that list resources start the server in every session.** Legacy resource listings are no longer persisted. Measured with Gemini CLI 0.73.0 and server-everything 2.4.1 (see COMPATIBILITY.md).
- **Error text has changed.**
  - Model-visible errors no longer contain the server's name.
  - The restart notice is a fixed sentence.
  - Repeated failed starts answer "keeps failing to start; sleepy-mcp waits a few seconds before the next attempt" until the backoff passes.
- **`wrap`/`unwrap` editing behaves differently.**
  - `wrap` declines entries whose environment comes from a file (`envFile`, `env_file`) and exits 1.
  - `unwrap` refuses entries it did not generate.
  - Backups accumulate as `NAME.bak.N` instead of being replaced.
- **Upstream listen IDs on the wire are strings** (`sleepy-listen-N`).

## Not fixed, and why

- **L7, Windows.** Not fixed by owner decision: Windows stays experimental until it is tested on native runners.
- **L8, remaining work.**
  - Signing, attestation and the reproducibility comparison need publishing decisions and credentials that are out of scope.
  - The Python SDK hash lock needs PyPI access, which this pass did not have.
- **H2, remaining risk.** The cache key still cannot see ambient credentials. This is inherent and is now documented with concrete advice.
