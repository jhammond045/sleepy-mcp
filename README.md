# sleepy-mcp

<p align="center"><img src="assets/logo/sleepy.gif" alt="A sleepy cat curled up under floating Zs, with the sleepy-mcp wordmark" width="289"></p>

Your MCP servers nap until an agent actually needs them.

## The problem

An agent host (Claude Code, Codex, Gemini CLI, Cursor, …) starts **every** configured stdio [MCP](https://modelcontextprotocol.io/) server at the beginning of **every** session, only to ask each one for its list of tools. Most sessions never call most of those tools. Each server is still a Node or Python process, often behind `npx` or `uvx`, that costs startup time and tens of megabytes for the whole session. Ten servers in three open sessions are thirty such processes.

## The fix

Put `sleepy-mcp` in front of each server. It answers the handshake and the tool, prompt and resource listings from a small per-user cache, and starts the real server only when a request needs it, such as a tool call. The host notices nothing: same tools, same results.

## Numbers

Measured on Linux x86-64 with [server-everything](https://www.npmjs.com/package/@modelcontextprotocol/server-everything) 2.4.1 installed locally (no `npx` download), median of three runs:

| | Server started directly | Through sleepy-mcp, warm cache |
| --- | --- | --- |
| Time until the host has the tool list | 0.33–0.37 s | 3 ms |
| Memory while no tool is called | 89 MiB (one Node process) | 1.2 MiB (one launcher, no server) |

The first session (empty cache) starts the server as usual, and so does any session that calls a tool. With `npx` or `uvx` in front of the server, the direct column also pays for the package manager's own process and resolution time.

Idle launcher memory by build: about **1 MiB** for the static Linux musl binary, 3 MiB for Linux glibc, 2.6 MiB on macOS (Apple silicon), and 26–34 MiB for the single-file Python fallback. Larger tool schemas raise all of these. Real server starts with real CLIs are in the table under [Supported clients](#supported-clients).

## Quickstart

**1. Install** on Linux or macOS:

```sh
curl -fsSL https://jhammond045.github.io/sleepy-mcp/install.sh | sh
```

The installer downloads the prebuilt executable for your computer from the latest [GitHub release](https://github.com/jhammond045/sleepy-mcp/releases), checks it against the release's `SHA256SUMS`, puts it in `~/.local/bin` (no sudo) and offers to run `sleepy-mcp setup`. The checksum catches a damaged download. It does not prove who published the release: releases are not signed yet.

To read the script before running it:

```sh
curl -fsSLO https://jhammond045.github.io/sleepy-mcp/install.sh
less install.sh
sh install.sh                    # options: --version vX.Y.Z, --no-setup, --uninstall, --help
```

Other ways to install:

```sh
cargo binstall sleepy-mcp                  # the same release executable, through cargo-binstall
cargo install --locked sleepy-mcp          # build it from crates.io (Rust 1.85 or newer)
```

You can also download `sleepy-mcp-<target>` and `SHA256SUMS` from a release yourself. Without Rust or a prebuilt binary, use the Python fallback (Python 3.8+, standard library only): run `python3 python/sleepy_mcp.py` wherever this README says `sleepy-mcp`.

**2. Set up your clients.** Close running agent sessions first: a running client can rewrite its config and undo the change.

```sh
sleepy-mcp setup
```

`setup` finds the configs of the MCP clients on this computer, plus `./.mcp.json` in the current directory. It shows what it would change and asks once before changing anything:

```text
  CLIENT       FILE                         STDIO  WRAPPED  TO WRAP  LEFT ALONE
  Claude Code  ~/.claude.json                   3        0        2  1 remote, 1 unsupported
  Codex CLI    ~/.codex/config.toml             1        0        1  1 remote
  Gemini CLI   ~/.gemini/settings.json          0        0        0  -

Wrap 3 servers in 2 files? [y/N]
```

Each stdio server entry then goes through sleepy-mcp, and every edited file gets a private backup beside it. Remote (URL) servers and anything setup cannot edit safely are left alone, with the reason. Next, setup offers to start each newly wrapped server once: the check verifies that each server starts and pre-downloads its packages. It does not fill your clients' caches, which are per client: each client fills its own in its first session. `--dry-run` only shows the plan; `--yes` skips the question. Run it again any time: wrapped entries are not touched twice.

```sh
sleepy-mcp status          # what is wrapped, and each server's cache; starts nothing
sleepy-mcp unwrap --all    # put every config back the way it was
```

**3. Use your agents as usual.** Restart running sessions. Each client's first session starts each server once to fill its cache; after that, sessions that do not call a tool start nothing.

**By hand.** `wrap` rewrites one config file. It previews on stdout by default; `--in-place` edits the file and writes a private backup beside it first.

```sh
sleepy-mcp wrap .mcp.json                          # preview (may show secrets from the file)
sleepy-mcp wrap ~/.codex/config.toml --in-place    # edit
sleepy-mcp unwrap ~/.codex/config.toml --in-place  # restore
```

An entry like `{"command": "npx", "args": ["-y", "@modelcontextprotocol/server-everything"]}` becomes `{"command": "/path/to/sleepy-mcp", "args": ["--name", "everything", "--", "npx", "-y", "@modelcontextprotocol/server-everything"]}`. `doctor` really starts a server through sleepy-mcp, completes a handshake and reports timing, the tool count and whether the cache can be written:

```sh
sleepy-mcp doctor -- npx -y @modelcontextprotocol/server-everything
```

## Supported clients

Verified with the real command-line clients against a local mock model, in isolated sandboxes, on Linux. Starts are real server processes for a cold session, a warm session without a tool call, and a warm session with one ([evidence](docs/COMPATIBILITY.md#hosts-automated)).

| Client | Status | Config | Starts: cold / warm / warm with a call |
| --- | --- | --- | --- |
| Claude Code 2.1.348 | Verified | `.mcp.json`, `~/.claude.json` | 1 / 0 / 1 |
| Codex CLI 0.177.4 | Verified | `~/.codex/config.toml` | 1 / 0 / 1 |
| Gemini CLI 0.73.0 | Verified, with limits | `~/.gemini/settings.json` | 1 / 0 / 1 for tool-only servers; 1 / 1 / 1 for servers with resources |
| pi 1.10.0 | Verified | `~/.pi/agent/mcp.json` | 1 / 0 / 1 |
| Claude Desktop, Cursor, Windsurf, VS Code / Copilot, Zed, Cline, Roo, Kilo, Continue | Expected to work: same stdio transport, config formats tested with `wrap` and `setup`, applications not run | see [usage](docs/USAGE.md#client-configurations) | — |

Any stdio MCP server should work; the [official SDKs and several real servers](docs/COMPATIBILITY.md#servers-and-clients) were tested, across protocol revisions 2024-11-05 to 2026-07-28. Tried another client? Please open a [compatibility report](https://github.com/jhammond045/sleepy-mcp/issues/new/choose).

## FAQ

**Does it change what my agent can do?** No. Every tool call, read and other request goes to the real server, started on demand. Only the handshake and the listings are answered from the cache, and those are what the server itself said earlier.

**When does the server start?** On the first request that needs it: a tool call, a prompt or resource read, a cursor page, a cache miss (first session, changed client, changed credentials) or a notification. `--verbose` (or `SLEEPY_MCP_LOG=1`) logs each start and stop to the host's MCP log. `--idle-stop SEC` stops it again after a quiet period (off by default; leave it off for browsers, REPLs and servers that push updates).

**My tools look stale after an update.** Run `sleepy-mcp forget NAME` (the `--name` in the wrapped entry), or start one session with `--refresh`. The cache key follows the command, the executable and an interpreter's script, but not packages that `npx` or `uvx` resolve. Entries expire after 7 days (`--cache-ttl`).

**I use several accounts or tokens with one server.** `wrap` adds `--cache-key-env` for every variable in the entry's `env`, so a changed token never serves another account's listing. Credentials sleepy-mcp cannot see (a token file, a keychain, a default cloud profile) need `--cache-key-env`, an explicit `--env`, or `--no-cache`. See [known limitations](docs/KNOWN-LIMITATIONS.md#the-cache-key-cannot-see-ambient-credentials).

**The host timed out on the first start.** A cold package download can exceed the host's deadline. Run `doctor` once to warm it, or raise the host's startup timeout and `--start-timeout` (120 s by default).

**Where does the server's output go?** Its stderr passes through to the host's MCP log, as if the host had started it. Failures shown to the model use fixed text; `--stderr-tail` adds the last 600 characters, which can contain secrets.

**Rust binary or Python script?** Same behavior, same cache, same test suites. The binary answers from the cache in milliseconds (the script in about 0.1 s) and uses a tenth of the memory or less; the script needs nothing but Python.

**Does it work on Windows?** Experimentally. It builds and the logic is shared, but there are no file locks and nothing has run natively. See [known limitations](docs/KNOWN-LIMITATIONS.md#platforms).

**Remote (HTTP/SSE) servers?** Not directly: sleepy-mcp speaks stdio only. Use a trusted stdio bridge such as `mcp-remote` behind it.

**Is it safe?** sleepy-mcp is not a sandbox: the server runs with your permissions, as it would without sleepy-mcp. The cache lives in a private (0700) directory and stores listings in plain text. Read the [trust boundary](docs/USAGE.md#trust-boundary) and [SECURITY.md](SECURITY.md).

## Known limitations

The short version; details and workarounds are in [docs/KNOWN-LIMITATIONS.md](docs/KNOWN-LIMITATIONS.md).

* Under abnormal cache-lock contention (a process holding the cache lock for more than 800 ms) combined with a server upgrade inside the same session, a stale tool listing can be cached for the new version. Calls stay live. Run `sleepy-mcp forget NAME` after upgrading a server, or use `--no-cache`.
* Gemini CLI starts servers that advertise resources in every session, and cannot use servers that speak only the 2026-07-28 protocol (with or without sleepy-mcp). pi pays one extra start in its first session with such a server.
* Credentials sleepy-mcp cannot see need `--cache-key-env` or `--no-cache`.
* Windows is experimental. The release-preparation fixes have not yet been re-run natively on macOS.

## Documentation

* [Usage reference](docs/USAGE.md): `setup`, `status` and `unwrap --all`, client configs, `wrap`/`unwrap`, request handling, cache, idle stop, manifests.
* [Known limitations](docs/KNOWN-LIMITATIONS.md) and [compatibility evidence](docs/COMPATIBILITY.md).
* [Design](docs/DESIGN.md), [threat model](docs/THREAT-MODEL.md), [security policy](SECURITY.md).
* [Distribution](docs/DISTRIBUTION.md), [releasing](docs/RELEASING.md), [changelog](CHANGELOG.md).
* [Contributing](CONTRIBUTING.md), and the [review history](docs/history/) behind the current design.

## License

[MIT](LICENSE) © 2026 Jacob Hammond
