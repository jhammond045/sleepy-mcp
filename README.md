# sleepy-mcp

<p align="center"><img src="assets/logo/sleepy.gif" alt="A sleepy cat curled up under floating Zs, with the sleepy-mcp wordmark" width="289"></p>

Your MCP servers nap until an agent actually needs them.

[Quickstart](#quickstart) · [Memory and startup time](#memory-and-startup-time) · [Agents and subagents](#agents-and-subagents) · [Supported clients](#supported-clients) · [Stale cache?](#is-the-cache-stale-after-i-upgrade-a-server)

An agent session normally starts a copy of every configured stdio [MCP](https://modelcontextprotocol.io/) server just to find out what tools are available. A subagent with its own session does the same. Those copies stay in memory even if nobody calls a tool.

Put `sleepy-mcp` in front of each server. The first session fills a disk cache for that client. Later sessions can reuse the handshake and eligible tool, prompt and resource lists. A tool call, a read or a cache miss starts the real server.

## Memory and startup time

Idle `npx -y` servers used **119–164 MiB PSS** per process tree in our tests. The `uvx` server used **104 MiB**. The median across all seven servers was **130 MiB**. With a warm cache, only the sleepy-mcp launcher ran, at **about 1.5 MiB** per server.

![Measured idle memory and time to list tools for seven servers, followed by computed memory for eight servers across agent sessions. Values and assumptions follow.](assets/memory-start.svg)

* **Memory** covers the whole process tree, sampled 3 seconds after the handshake and tool list, before any tool call. Proportional set size (PSS) divides shared pages among the processes using them. With `npx -y`, two Node processes stayed alive. Counting only the server misses `npm exec`, roughly half the total. Summed RSS counts shared pages more than once. It reached 196–235 MiB per `npx` tree. Only the heaviest approached 250 MB by that measure.
* **Time from launch to the tool list** was about 1.0–1.2 s directly and 2–6 ms from cache. Startup moves to the first tool call, which took 0.9–1.6 s through sleepy-mcp. Once Playwright opened one blank headless browser tab, its tree used 486 MiB PSS.

These are medians from five runs per server on a busy Linux x86-64 machine with warm package caches. We used sleepy-mcp 0.3.0 (glibc), Node 26.13.1, npm 12.2.3 and uv 0.13.12. We ran Everything and Filesystem 2.5.0, Memory 2.2.4, Playwright 1.67 alpha, Chrome DevTools 1.17.0 and the mcp-remote bridge to a local test server through `npx -y`. Time 2026.12.18 ran through `uvx`. The [full results](benchmarks/results.md) give the reported versions and ranges. See the [method](benchmarks/README.md) or regenerate the chart with `python3 benchmarks/make_chart.py`.

## Agents and subagents

Eight servers across ten independent sessions give you 80 server trees when started directly. With a warm cache, each session starts eight small launchers and wakes only the servers it needs.

**Computed PSS for eight servers.** We estimated these totals from measured medians. We didn’t run these workloads at scale. The last three columns show sleepy-mcp with different shares of session–server pairs calling at least one tool.

| Sessions | Direct | sleepy-mcp, no calls | 10% used | 25% used |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 1.0 GiB | 12 MiB | 116 MiB | 273 MiB |
| 5 | 5.1 GiB | 59 MiB | 581 MiB | 1.3 GiB |
| 10 | 10.2 GiB | 118 MiB | 1.1 GiB | 2.7 GiB |
| 20 | 20.4 GiB | 237 MiB | 2.3 GiB | 5.3 GiB |

Each pair costs 130.44 MiB directly, or 1.48 MiB for the launcher plus 130.44 MiB if it starts the server. This assumes no other requests wake servers and no extra memory for active work. Copies can share pages. Using the 107.93 MiB per copy measured with five concurrent copies lowers the direct estimate at 20 sessions to 16.9 GiB.

## Quickstart

**1. Install** on Linux or macOS:

```sh
curl -fsSL https://jhammond045.github.io/sleepy-mcp/install.sh | sh
```

The installer puts the latest [release binary](https://github.com/jhammond045/sleepy-mcp/releases) in `~/.local/bin` without sudo and offers to run `sleepy-mcp setup`. It checks `SHA256SUMS` and verifies the binary’s signature if you have `gh` with attestation support or `cosign` 2.4+. A failed check stops the install. Without a verifier it prints a warning and uses the checksum alone.

<details>
<summary>Ask your coding agent to install sleepy-mcp</summary>

Paste this prompt into Claude Code, Codex, Antigravity CLI or another coding agent.

```text
Install sleepy-mcp for me. Never use sudo or paste secrets.
In a fresh temporary directory, download and read the installer before running it.
curl -fsSLO https://jhammond045.github.io/sleepy-mcp/install.sh
Install to ~/.local/bin. With gh or cosign 2.4+, run SLEEPY_MCP_VERIFY=require sh install.sh --no-setup.
Stop if verification fails. If neither tool is available, ask before using sh install.sh --no-setup.
Use the installed binary for all steps. Stay outside projects unless I explicitly ask to include one.
Leave .mcp.json and .agents/mcp_config.json alone unless I specifically approve them.
Remind me to close other agent sessions first. Setup edits client configs and names running clients it detects.
Run sleepy-mcp setup --dry-run and show me the plan. Wait for my explicit approval before wrapping or editing any config.
Only after I confirm, run sleepy-mcp setup for the approved plan. Ask before starting servers for the optional check.
Run sleepy-mcp status and report the result. Explain how to undo with sleepy-mcp unwrap --all and where to find backups beside each edited file.
If anything is unexpected, check https://github.com/jhammond045/sleepy-mcp/blob/main/docs/USAGE.md and https://github.com/jhammond045/sleepy-mcp/blob/main/README.md.
```

</details>

<details>
<summary>Inspect the script and verify the release</summary>

The script itself carries no signature. These commands let you read it first and require a valid release signature.

```sh
curl -fsSLO https://jhammond045.github.io/sleepy-mcp/install.sh
less install.sh
SLEEPY_MCP_VERIFY=require sh install.sh
```

From 0.3.0, every release binary and `SHA256SUMS` has a GitHub artifact attestation. This repository’s `.github/workflows/release.yml` signs it for the release tag through Sigstore without a long-lived key. The release includes a `<file>.sigstore.json` bundle for each file. To check a download by hand, substitute its name for `FILE` in both places.

```sh
gh attestation verify FILE --bundle FILE.sigstore.json --repo jhammond045/sleepy-mcp
```

Verification needs network access to Sigstore and works without a GitHub login. The manual command checks the repository. The installer also checks the release workflow and tag. A valid signature identifies the build. It cannot tell you whether the code is safe. `SLEEPY_MCP_VERIFY=skip` disables that signature check. Cargo Binstall and Homebrew skip it too. See [release verification](SECURITY.md#verifying-a-release).

</details>

<details>
<summary>Install with npm</summary>

Only the npm command needs Node 18+. Close other agent sessions before setup. Run `npx sleepy-mcp setup`, or run `npm install -g sleepy-mcp` followed by `sleepy-mcp setup`.

The first run checks the checksum and copies the native executable from the matching `@jhammond045/sleepy-mcp-*` platform package to `~/.local/bin/sleepy-mcp`. It’s the same binary the shell installer uses. There are no install scripts. Setup points clients at that copy so the proxy starts without Node. **Never put `npx sleepy-mcp` in client configs.** It would launch Node for every entry in every session.

Update with `npx sleepy-mcp@latest --version`. To remove it, run `sleepy-mcp unwrap --all`, delete `~/.local/bin/sleepy-mcp`, then run `npm uninstall -g sleepy-mcp` if you installed it globally. See the [npm guide](npm/README.md).

</details>

<details>
<summary>Install with Homebrew</summary>

```sh
brew install jhammond045/tap/sleepy-mcp
```

Homebrew checks the SHA-256 in the formula but not the signature. Run `sleepy-mcp setup` afterwards; if your configs should keep working across `brew upgrade`, use the stable path `sleepy-mcp setup --launcher $(brew --prefix)/opt/sleepy-mcp/bin/sleepy-mcp`. Run `sleepy-mcp unwrap --all` before `brew uninstall`.

</details>

<details>
<summary>Install with Cargo or use Python</summary>

**Cargo**

```sh
cargo install --locked sleepy-mcp   # build from crates.io with Rust 1.85+
```

**Python** needs only the Python 3.8+ standard library. Run `python3 python/sleepy_mcp.py` wherever this README says `sleepy-mcp`.

</details>

**2. Set up your clients.** Close running agent sessions first. They can rewrite configs and undo the change. Setup names running clients it detects.

```sh
sleepy-mcp setup
```

Setup looks for client configs under your home directory and checks `./.mcp.json` and `./.agents/mcp_config.json` in the current directory. Run it outside your projects to leave project files alone. It shows a plan and asks before editing. Here’s an abridged example.

```text
  CLIENT                   FILE                              STDIO  WRAPPED  TO WRAP  LEFT ALONE
  Claude Code              ~/.claude.json                        3        0        3  1 remote
  Codex CLI                ~/.codex/config.toml                  1        0        1  1 remote
  Antigravity CLI          ~/.gemini/config/mcp_config.json      1        0        1  1 remote
  Gemini CLI (deprecated)  ~/.gemini/settings.json               0        0        0  -

Wrap 5 servers in 3 files? [y/N]
```

Setup wraps local stdio commands, including bridges such as `npx mcp-remote URL`. Native HTTP/SSE entries have no local server process, so setup skips them. It also lists anything it can’t edit safely. It saves a private backup beside each edited file. `--dry-run` shows the plan only. `--yes` skips confirmation.

The optional [server check](docs/USAGE.md#running-it) starts newly wrapped user servers once to check startup and download packages. It skips both project files and **doesn’t fill client caches**.

```sh
sleepy-mcp status          # what is wrapped, and each server's cache; starts nothing
sleepy-mcp unwrap --all    # undo wrapping in the configs setup finds
```

**3. Use your agents as usual.** Restart running sessions. Each client fills its own cache on first use. Later sessions can list tools without starting the server.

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
| Antigravity CLI (`agy`) 1.6.0 | Verified | `~/.gemini/config/mcp_config.json`, `./.agents/mcp_config.json` | 1 / 0 / 1 |
| Gemini CLI 0.73.0 (deprecated) | Verified, with limits | `~/.gemini/settings.json` | 1 / 0 / 1 for tool-only servers, 1 / 1 / 1 with resources |
| pi 1.10.0 | Verified | `~/.pi/agent/mcp.json` | 1 / 0 / 1, or 2 / 0 / 1 with modern-only servers |
| Claude Desktop, Cursor, Windsurf, VS Code / Copilot, Zed, Cline, Roo, Kilo, Continue | Expected to work over stdio. The apps haven’t been run. Edit Continue’s YAML by hand | see [usage](docs/USAGE.md#client-configurations) | — |

Antigravity CLI succeeds Gemini CLI. It normally starts every configured server each session and lists only tools. With sleepy-mcp it passed all five runs on each legacy, dual and modern-only test server. Everything 2.4.1 also had the expected starts and tool results, but rejected Antigravity’s first subscription request with or without the proxy.

See the [SDK and server tests](docs/COMPATIBILITY.md#servers-and-clients) for protocol revisions 2024-11-05 to 2026-07-28. Tried another client? Please open a [compatibility report](https://github.com/jhammond045/sleepy-mcp/issues/new/choose).

## Is the cache stale after I upgrade a server?

It can be, until something refreshes it. Calls and reads always go to the real server, so a stale listing never runs old code. It can offer a tool that no longer exists (the call then fails) or hide a new one.

**What the cache key covers.** Each cached handshake and listing is stored under a SHA-256 hash of:

* the server's name (`--name`) and its resolved command and arguments
* the executable's size and modification time, plus a content digest if it's at most 1 MiB, and the same for the script an interpreter such as `python` or `node` runs
* the working directory
* explicit environment (`--env K=V`, a manifest's `env`) and the variables named with `--cache-key-env`. `wrap` names every variable in the entry's `env`. Their values go into the hash only and are never written to the cache.
* the client profile, which includes the protocol era: the host's `initialize` params, or the `_meta` of its 2026-era requests. `clientInfo.version` is left out on purpose, so a host update keeps the cache.

**What it can't see.**

* Code loaded at run time: the package `npx` or `uvx` resolves, or the modules a script imports. The key sees `npx` itself, not the package version. Pin one (`pkg@1.2.3`) and an upgrade becomes a change to the command.
* Ambient credentials: a token file, a keychain or browser login, a default cloud profile, an inherited variable you didn't name.
* Tools that change upstream with no change to the command, such as a remote service behind `mcp-remote` or a server that reads its own config file.

**When an entry is replaced.** Each cached answer expires 7 days after it was fetched (`--cache-ttl SEC`). A key change selects a new entry, so the next session starts the server once. Whenever the server starts, sleepy-mcp lists it again and saves the answer. If a listing changed, the host gets `list_changed`: a 2026-era host on its listen stream, a legacy host if the server advertises `listChanged`. The handshake the host got at session start stays as it was until the next session. A server you only list and never call keeps its cached list until it expires or you refresh it.

| To | Do this |
| --- | --- |
| Refresh one server | `sleepy-mcp forget NAME` (the `--name` in the wrapped entry). Its next session starts it once. |
| Refresh every server | `sleepy-mcp forget` with no name |
| Skip cache reads for one session | Add `--refresh` before `--` in the entry, start a session, then remove it. That session still saves what it fetches. |
| Never cache a server | Add `--no-cache` or `--cache-ttl 0` to its entry |
| See what is cached | `sleepy-mcp status` shows each wrapped server's newest record as fresh or expired, with its age and counts. It doesn't check that the record matches the current command. |

## What happens on the first call after the server was asleep?

The host's request waits while sleepy-mcp starts the server. Nothing is sent to the host meanwhile. sleepy-mcp sends the server the host's own `initialize` params and `notifications/initialized`, then forwards the waiting requests in order. A 2026-era host has no handshake, so its requests go straight to the new process. With a mock server that took 3 s to start, two calls sent while it slept were both answered after 3.1 s by one process. Real servers took 0.9 to 1.6 s (medians) on our test machine ([cold-start cost by server type](docs/USAGE.md#cold-start-cost-by-server-type)).

* **If the start fails.** `--start-timeout SEC` (120 by default) bounds the `initialize` handshake. Every waiting request then fails with fixed text, such as `MCP server initialize timed out. Increase --start-timeout for a cold install or run warm` or `MCP server exited before answering`. A tool call gets it as an `isError` result, other requests as JSON-RPC error `-32000`. The server's stderr is in the host's MCP log. `--stderr-tail` adds its last 600 characters to the message. Nothing is retried. A 2026-era tool call has no handshake to wait for, so only `--call-timeout SEC` (off by default) limits it, and that includes the start.
* **Requests in flight.** Requests that arrive during the start wait behind it. If the host cancels one, it's dropped and the start goes on.
* **Servers that keep state** (browsers, REPLs, anything with a session) work as they do without sleepy-mcp: one process per host session, started later. State is lost only if the process stops mid-session, after an idle stop or a crash. The next successful legacy tool result then carries a one-time note, `[sleepy-mcp] The MCP server stopped after idle and was restarted. In-memory state was reset.` (`exited and was restarted` after a crash), unless `--stateless` is set.
* **Servers that need credentials at startup.** Variables from the entry's `env` reach the server as before, and `wrap` keys the cache on them with `--cache-key-env`. OAuth, a keychain, a token file or a login runs when the server starts, so at the first call instead of at session start. A login that needs a person holds that call until it's done or a timeout fires. We haven't tested a real login. With a warm cache, an expired token that stops the server from starting shows up as a failed first call, not at session start. The cache can't see which account such a login picks ([ambient credentials](docs/KNOWN-LIMITATIONS.md#the-cache-key-cannot-see-ambient-credentials)).
* **Host tool-call timeouts shorter than a start.** The host gives up and reports its own timeout. sleepy-mcp keeps starting the server, so a retry finds it ready or nearly ready. In our test, a host that cancelled after 1 s of a 3 s start got its retry answered 2 s later, with one start. To avoid that first failure, warm `npx` or `uvx` downloads with `sleepy-mcp doctor`, or raise the host's tool timeout.

### Do idle servers get shut down again after being woken?

Not by default. Once woken, a server stays up until the host session ends, as it would without sleepy-mcp. `--idle-stop SEC` (manifest key `idle_stop_sec`, default 0 for off) stops it after SEC seconds with no message in either direction. Host pings count as messages. An open request, a server request the host hasn't answered, or a successful legacy `resources/subscribe` holds it up. An acknowledged 2026 `subscriptions/listen` stream does not. The next request that needs the server starts it again. That drops its in-memory state and adds the note above to the next legacy tool result unless `--stateless` is set. Leave idle stop off for browsers, REPLs, tasks and servers that push updates. In our test with `--idle-stop 2`, the mock server was gone 3.5 s after the last call, and the next call started a new process and got its answer in under 0.2 s.

### If the server crashes mid-session

sleepy-mcp doesn't restart it right away. The next request that needs the server starts a fresh one. We checked this with both launchers by sending SIGKILL to the real server process under the proxy.

* **A request in flight** got its answer within 10 ms: an `isError` result `MCP server exited before answering` for a tool call, JSON-RPC error `-32000` for anything else. If the server wrote to stderr, the text adds a pointer to the host's MCP log. A write to a server that had closed its input failed the same way after 0.25 s, with `MCP server upstream write failed or queue full`. The proxy kept running and printed no error of its own.
* **While the server is down,** cached listings are still served without a start.
* **The next request** started a new process and was answered in under 0.1 s. A legacy session first replays the host's `initialize` params, `notifications/initialized` and successful `resources/subscribe` requests. A 2026-era session reopens its `subscriptions/listen` streams, and the host sees no second acknowledgement.
* **What is lost.** All in-memory state, as with an idle stop. The next successful legacy tool result carries `[sleepy-mcp] The MCP server exited and was restarted. In-memory state was reset.` unless `--stateless` is set. 2026-era results get no note. A request the dead server had sent to the host, such as `roots/list`, is dropped, so a late answer goes nowhere.
* **Limits.** A server that fails before answering anything backs off from its second failure in a row: 1 s, then 2, 4 and so on up to 30 s. Requests meanwhile fail at once with `MCP server keeps failing to start; sleepy-mcp waits a few seconds before the next attempt`. The count is per host session. A server that starts fine and then crashes on every call has no limit. Each request restarts it once, and nothing is retried.

## FAQ

**Does it cache tool results?** No. Calls and reads always go to the real server. The cache can serve an older listing until it refreshes.

**When does the server start?** A tool call, a prompt or resource read, a cursor page, a cache miss or a notification can start it. `--verbose` (or `SLEEPY_MCP_LOG=1`) logs each start and stop to the host's MCP log. [Idle stop](#do-idle-servers-get-shut-down-again-after-being-woken) can stop it again. It's off by default.

**My tools look stale after an update.** Run `sleepy-mcp forget NAME`. See [Is the cache stale after I upgrade a server?](#is-the-cache-stale-after-i-upgrade-a-server)

**I use several accounts or tokens with one server.** `wrap` adds `--cache-key-env` for every variable in the entry's `env`, so changing a token there selects a new cache entry. Credentials sleepy-mcp cannot see (a token file, a keychain, a default cloud profile) need `--cache-key-env`, an explicit `--env`, or `--no-cache`. See [known limitations](docs/KNOWN-LIMITATIONS.md#the-cache-key-cannot-see-ambient-credentials).

**The host timed out on the first start.** A cold package download can exceed the host's deadline. Run `doctor` once to warm it, or raise the host's startup timeout and `--start-timeout` (120 s by default).

**Where does the server's output go?** Its stderr passes through to the host's MCP log, as if the host had started it. Failures shown to the model use fixed text; `--stderr-tail` adds the last 600 characters, which can contain secrets.

**Rust binary or Python script?** Same behavior, same cache, same test suites. The binary starts faster and uses [less memory](docs/KNOWN-LIMITATIONS.md#memory). The script needs only Python.

**Does it work on Windows?** Experimentally. It builds and the logic is shared, but there are no file locks and nothing has run natively. See [known limitations](docs/KNOWN-LIMITATIONS.md#platforms).

**What about remote servers?** Check how your client connects.

* **A URL field in the config** means the client speaks HTTP or SSE itself. Setup leaves it alone. There’s no local server process to save memory on. We expect the client to connect and list tools each session. We didn’t benchmark that path.
* **A command such as `npx mcp-remote URL` or `mcp-proxy-for-aws`** starts a local stdio bridge. Setup wraps it and sleepy-mcp caches its listings like any other stdio server. The `mcp-remote` tree used 145 MiB PSS idle. It completed the handshake, listed tools and called a tool against a local mock HTTP server. It probed OAuth discovery paths on every start.

**Is it safe?** sleepy-mcp is not a sandbox: the server runs with your permissions, as it would without sleepy-mcp. The cache lives in a private (0700) directory and stores listings in plain text. Read the [trust boundary](docs/USAGE.md#trust-boundary) and [SECURITY.md](SECURITY.md).

## Known limitations

The short version; details and workarounds are in [docs/KNOWN-LIMITATIONS.md](docs/KNOWN-LIMITATIONS.md).

* Under abnormal cache-lock contention (a process holding the cache lock for more than 800 ms) combined with a server upgrade inside the same session, a stale tool listing can be cached for the new version. Calls stay live. Run `sleepy-mcp forget NAME` after upgrading a server, or use `--no-cache`.
* Gemini CLI (deprecated) starts servers that advertise resources in every session, and cannot use servers that speak only the 2026-07-28 protocol (with or without sleepy-mcp). pi pays one extra start in its first session with such a server.
* Credentials sleepy-mcp cannot see need `--cache-key-env` or `--no-cache`.
* Windows is experimental. The release-preparation fixes have not yet been re-run natively on macOS.

## Documentation

* [Usage reference](docs/USAGE.md): `setup`, `status` and `unwrap --all`, client configs, `wrap`/`unwrap`, request handling, cache, idle stop, cold-start cost, manifests.
* [Known limitations](docs/KNOWN-LIMITATIONS.md) and [compatibility evidence](docs/COMPATIBILITY.md).
* [Design](docs/DESIGN.md), [threat model](docs/THREAT-MODEL.md), [security policy](SECURITY.md).
* [Distribution](docs/DISTRIBUTION.md), [releasing](docs/RELEASING.md), [changelog](CHANGELOG.md).
* [Contributing](CONTRIBUTING.md), and the [review history](docs/history/) behind the current design.

## License

[MIT](LICENSE) © 2026 Jacob Hammond
