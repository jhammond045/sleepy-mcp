# Changelog

All notable changes to sleepy-mcp. Versions follow [Semantic Versioning](https://semver.org/); before 1.0, a minor version may change behavior.

## Unreleased

- Docs: the README now says what the cache key covers and how to force a refresh, what happens on the first call after the server was asleep, whether idle servers stop again, and what happens when the server crashes mid-session. The usage guide adds a cold-start table from the benchmark.

## 0.3.1 — 2026-12-18

### Added

- The npm packages (`sleepy-mcp` and `@jhammond045/sleepy-mcp-<os>-<cpu>`) are first published with 0.3.1, with npm provenance. `npx sleepy-mcp setup` and `npm install -g sleepy-mcp` work. The crate is on crates.io too (`cargo install --locked sleepy-mcp`), and Homebrew users can run `brew install jhammond045/tap/sleepy-mcp`.

### Fixed

- A server that fails to start on a cold cache (an expired login in a wrapper script, a missing command) is now reported with its message by Codex. The host's opening `server/discover` gets `-32601` (`MCP server did not start (initialize reports why)`), and the `initialize` that follows reports the failure. Before, Codex showed only `handshaking with MCP server failed: discover and legacy initialize both failed`. Claude Code and Antigravity CLI fall back the same way. Nothing about the server's era is recorded.

## 0.3.0 — 2026-12-18

First public release.

### Added

- A stdio MCP proxy that answers the handshake and the tool, prompt and resource listings from a per-user cache and starts the real server only when a request needs it. Optional idle stop (`--idle-stop`) with restart on demand.
- Both protocol eras: the legacy `initialize` handshake (2024-11-05 to 2025-11-25) and 2026-07-28 discovery, listings and `subscriptions/listen`, which stay lazy with no configuration. Requests, reverse requests, notifications, progress, cancellation and batches are relayed in both directions.
- Two launchers with identical behavior and one cache: a small static Rust binary and a single-file Python 3.8+ fallback.
- `wrap` and `unwrap` to put existing client configs (JSON maps, Claude's per-project maps, VS Code, Zed, simple Codex TOML) behind sleepy-mcp and back, with locked in-place edits and private backups. `doctor`, `warm`, `list`, `forget`, manifests and per-server options.
- `setup`: finds the configs of Claude Code, Claude Desktop, Codex CLI, Antigravity CLI (`agy`), Gemini CLI (deprecated), pi, Cursor, Windsurf, VS Code, Zed, Cline, Roo, Kilo and Continue under the home directory (and `./.mcp.json` and `./.agents/mcp_config.json`), shows what it would wrap and what it leaves alone, asks once (on `/dev/tty` when stdin is a pipe), wraps with the same locked, backed-up edit, and offers to start each newly wrapped server once to check it (with the entry's environment, a Codex `env` table included). Configs name a `sleepy-mcp` on `PATH` that links to the running launcher (such as Homebrew's stable path) in preference to its real, versioned path. `--yes`, `--dry-run`, `--no-warm`; idempotent.
- `status` (and `status --json`): per config file, what is wrapped; per wrapped server, its cache state and whether its launcher still exists and is this version. Starts nothing.
- `unwrap --all` (and `--dry-run`): restores every wrapped entry setup finds.
- `install.sh`: a POSIX installer for Linux and macOS that downloads the release executable, checks its SHA-256 against the release's `SHA256SUMS`, installs to `~/.local/bin` without sudo and offers to run `setup`; `--version`, `--no-setup`, `--uninstall` (which keeps the binary only while configs still run that very file). `cargo binstall` metadata and a Homebrew formula template (`packaging/homebrew`).
- Signed releases: each executable and `SHA256SUMS` carries a GitHub artifact attestation (SLSA build provenance, signed keylessly through Sigstore by the release workflow for the release's tag) and ships with a `.sigstore.json` bundle. `install.sh` verifies it before the download first runs when `gh` or `cosign` is installed, installs nothing when the check fails or the bundle is missing, and says in one line when there was nothing to check with; `SLEEPY_MCP_VERIFY=require` refuses to install without a check, `SLEEPY_MCP_VERIFY=skip` leaves it out. How to verify by hand is in [SECURITY.md](SECURITY.md#verifying-a-release). The tag workflow creates the GitHub release itself, as a draft that the maintainer checks and publishes.
- The sleepy-mcp cat: still above `--help`, moving for about 1.3 s at the top of `setup`, `status` and `install.sh` on an interactive terminal (a key ends it; `TERM=dumb`, `CI` or `NO_COLOR` keep it still), and never in serve or proxy mode, in `status --json`, or with output to a pipe.
- `list` without a manifest says where it looked and exits 0; missing or unreadable manifests and configs are reported in plain words, without the operating system's error text.
- npm packaging (published from 0.3.1 on): `npx sleepy-mcp setup` or `npm install -g sleepy-mcp`. Per-platform `@jhammond045/sleepy-mcp-*` packages hold the native binaries (no install scripts). The launcher checks a baked SHA-256, copies the binary to `~/.local/bin/sleepy-mcp` and runs that copy, so client configs never name an `npx` path. Published by `.github/workflows/npm.yml` after the release is verified.
- `benchmarks/`: a stdlib-only script and results for idle memory (whole process tree, PSS) and time to list tools, direct versus through sleepy-mcp, for seven real servers. An idle `npx -y` server costs 119–164 MiB, not the 89 MiB the first drafts said.
- Setup and `status` treat an empty (0-byte) client config as having no servers; Antigravity CLI creates one on first start.
- Verified with Claude Code, Codex CLI, Antigravity CLI, Gemini CLI and pi (real CLIs, sandboxed), the official TypeScript and Python SDKs and several real servers. See [COMPATIBILITY.md](docs/COMPATIBILITY.md).

### Security

The release went through a pre-release security review and two re-checks; both launchers were changed identically. Highlights: named servers come only from `--config`, `SLEEPY_MCP_CONFIG` or the user's config (never the current directory); the cache key covers the client's request context, the executable and an interpreter's script, and the variables a wrapped entry sets; resource listings persist only when the server marks them public; the cache directory is private and used through a checked handle with size quotas; session byte budgets, exact ID matching and escaped diagnostics; supervised process groups. The full record is in [docs/history](docs/history/) (including the [detailed development changelog](docs/history/CHANGELOG-0.3-development.md)), the model in [THREAT-MODEL.md](docs/THREAT-MODEL.md).

Fixed during release preparation, with regression tests: the quotas count the record just written (the Python launcher could exceed them on Btrfs), record names match as whole strings, a lock file with other links is never made private, and numbers are written back as spelled so a rewritten config always reads back.

### Known limitations

A stale listing can survive a server upgrade under abnormal cache-lock contention (accepted), Gemini CLI starts servers with resources in every session, Windows is experimental, and the final fixes are verified natively on Linux only. See [KNOWN-LIMITATIONS.md](docs/KNOWN-LIMITATIONS.md).

### Changes for testers of earlier drafts

- Renamed from lazy-mcp: the binary, script, `SLEEPY_MCP_*` variables, cache and config paths changed, with no compatibility aliases.
- **Breaking:** a `sleepy-mcp.json` in the current directory is no longer read.
- The cache format is 6; earlier snapshots and markers are ignored.
