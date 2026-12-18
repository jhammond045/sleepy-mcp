# Changelog

All notable changes to sleepy-mcp. Versions follow [Semantic Versioning](https://semver.org/); before 1.0, a minor version may change behavior.

## 0.3.0 — unreleased

First public release.

### Added

- A stdio MCP proxy that answers the handshake and the tool, prompt and resource listings from a per-user cache and starts the real server only when a request needs it. Optional idle stop (`--idle-stop`) with restart on demand.
- Both protocol eras: the legacy `initialize` handshake (2024-11-05 to 2025-11-25) and 2026-07-28 discovery, listings and `subscriptions/listen`, which stay lazy with no configuration. Requests, reverse requests, notifications, progress, cancellation and batches are relayed in both directions.
- Two launchers with identical behavior and one cache: a small static Rust binary and a single-file Python 3.8+ fallback.
- `wrap` and `unwrap` to put existing client configs (JSON maps, Claude's per-project maps, VS Code, Zed, simple Codex TOML) behind sleepy-mcp and back, with locked in-place edits and private backups. `doctor`, `warm`, `list`, `forget`, manifests and per-server options.
- `setup`: finds the configs of Claude Code, Claude Desktop, Codex CLI, Gemini CLI, pi, Cursor, Windsurf, VS Code, Zed, Cline, Roo, Kilo and Continue under the home directory (and `./.mcp.json`), shows what it would wrap and what it leaves alone, asks once (on `/dev/tty` when stdin is a pipe), wraps with the same locked, backed-up edit, and offers to start each newly wrapped server once to check it (with the entry's environment, a Codex `env` table included). Configs name a `sleepy-mcp` on `PATH` that links to the running launcher (such as Homebrew's stable path) in preference to its real, versioned path. `--yes`, `--dry-run`, `--no-warm`; idempotent.
- `status` (and `status --json`): per config file, what is wrapped; per wrapped server, its cache state and whether its launcher still exists and is this version. Starts nothing.
- `unwrap --all` (and `--dry-run`): restores every wrapped entry setup finds.
- `install.sh`: a POSIX installer for Linux and macOS that downloads the release executable, checks its SHA-256 against the release's `SHA256SUMS`, installs to `~/.local/bin` without sudo and offers to run `setup`; `--version`, `--no-setup`, `--uninstall` (which keeps the binary only while configs still run that very file). `cargo binstall` metadata and a Homebrew formula template (`packaging/homebrew`).
- The sleepy-mcp cat: still above `--help`, moving for about 1.3 s at the top of `setup`, `status` and `install.sh` on an interactive terminal (a key ends it; `TERM=dumb`, `CI` or `NO_COLOR` keep it still), and never in serve or proxy mode, in `status --json`, or with output to a pipe.
- `list` without a manifest says where it looked and exits 0; missing or unreadable manifests and configs are reported in plain words, without the operating system's error text.
- Verified with Claude Code, Codex CLI, Gemini CLI and pi (real CLIs, sandboxed), the official TypeScript and Python SDKs and several real servers. See [COMPATIBILITY.md](docs/COMPATIBILITY.md).

### Security

The release went through a pre-release security review and two re-checks; both launchers were changed identically. Highlights: named servers come only from `--config`, `SLEEPY_MCP_CONFIG` or the user's config (never the current directory); the cache key covers the client's request context, the executable and an interpreter's script, and the variables a wrapped entry sets; resource listings persist only when the server marks them public; the cache directory is private and used through a checked handle with size quotas; session byte budgets, exact ID matching and escaped diagnostics; supervised process groups. The full record is in [docs/history](docs/history/) (including the [detailed development changelog](docs/history/CHANGELOG-0.3-development.md)), the model in [THREAT-MODEL.md](docs/THREAT-MODEL.md).

Fixed during release preparation, with regression tests: the quotas count the record just written (the Python launcher could exceed them on Btrfs), record names match as whole strings, a lock file with other links is never made private, and numbers are written back as spelled so a rewritten config always reads back.

### Known limitations

A stale listing can survive a server upgrade under abnormal cache-lock contention (accepted), Gemini CLI starts servers with resources in every session, Windows is experimental, and the final fixes are verified natively on Linux only. See [KNOWN-LIMITATIONS.md](docs/KNOWN-LIMITATIONS.md).

### Changes for testers of earlier drafts

- Renamed from lazy-mcp: the binary, script, `SLEEPY_MCP_*` variables, cache and config paths changed, with no compatibility aliases.
- **Breaking:** a `sleepy-mcp.json` in the current directory is no longer read.
- The cache format is 6; earlier snapshots and markers are ignored.
