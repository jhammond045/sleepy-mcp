# Using sleepy-mcp

The reference for everything the [README](../README.md) only summarizes: setting up client configs, client configurations, rewriting configs, how each kind of request is handled, the cache, idle stop, manifests, cold-start cost and the trust boundary. Known gaps are in [KNOWN-LIMITATIONS.md](KNOWN-LIMITATIONS.md).

## Ask your agent to install sleepy-mcp

Paste this into a coding agent on Linux or macOS. The [README](../README.md#quickstart) also covers manual installation.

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

## Command line

```text
sleepy-mcp [options] -- COMMAND [ARGS...]
sleepy-mcp [--config FILE] [serve] NAME
sleepy-mcp [options] warm|doctor [NAME ...] | -- COMMAND ...
sleepy-mcp [--config FILE] list [--json]
sleepy-mcp forget [NAME ...]
sleepy-mcp wrap|unwrap [FILE|-] [--in-place] [--only a,b] [--skip a,b] [--launcher PATH]
sleepy-mcp setup [--yes] [--dry-run] [--no-warm] [--launcher PATH]
sleepy-mcp status [--json]
sleepy-mcp unwrap --all [--dry-run]
```

Put proxy flags before `--`. Everything after it is a literal argument. Use an explicit interpreter for scripts without a shebang. There is no shell command expansion. `sleepy-mcp --help` lists every option, below the sleepy-mcp cat. Options are spelled with dashes, and a flag takes no value (`--yes=1` is refused: `unexpected value`).

**The cat.** `--help` (and `sleepy-mcp` alone) print the logo above the usage, always still and without control sequences. `setup` and `status` show it at the top only when stdout is a terminal: it moves for about 1.3 s (any key ends it) when `TERM` is set and not `dumb`, `CI` and `NO_COLOR` are unset and the window is larger than 28 x 9; otherwise it stands still. With output to a pipe or file, `status --json`, and every other command (above all serve and proxy mode, whose stdout is MCP), there is no logo at all. The cursor is hidden while it moves and always shown again, also on Ctrl-C or `SIGTERM`. `install.sh` shows the same cat on stderr when stderr is such a terminal, and its still pose for `--help`.

`doctor` actually starts the command, performs a legacy handshake, checks advertised listings and reports launch mode, elapsed time, tool count and cache write status. Use commands and configs you trust. A direct launch needs no manifest:

```sh
sleepy-mcp --name files -- npx -y @modelcontextprotocol/server-filesystem /absolute/project
```

## Setup, status and unwrap --all

`setup` puts the stdio servers of every MCP client config it finds behind sleepy-mcp, using the same locked, backed-up, atomic edit as `wrap --in-place` (see [Rewrite existing files](#rewrite-existing-files)). `status` shows the result. `unwrap --all` undoes it.

**Close running agent sessions first.** A running client can rewrite its config and undo the change: Claude Code rewrites `~/.claude.json` while it runs. setup and `unwrap --all` name the clients they see running (best effort, from the process list). They never stop or signal anything. Restart sessions afterwards to use the change.

### Where setup looks

Under your home directory (`APP` is `~/Library/Application Support` on macOS and `~/.config` elsewhere), plus the project files `.mcp.json` and `.agents/mcp_config.json` in the current directory:

| Client | File |
| --- | --- |
| Claude Code | `~/.claude.json` (including its `projects.*.mcpServers`), `./.mcp.json` |
| Claude Desktop | `APP/Claude/claude_desktop_config.json` |
| Codex CLI | `~/.codex/config.toml` |
| Antigravity CLI (`agy`) | `~/.gemini/config/mcp_config.json`, `./.agents/mcp_config.json` |
| Gemini CLI (deprecated) | `~/.gemini/settings.json` |
| pi | `~/.pi/agent/mcp.json` |
| Cursor | `~/.cursor/mcp.json` |
| Windsurf | `~/.codeium/windsurf/mcp_config.json` |
| VS Code, VS Code Insiders | `APP/Code/User/mcp.json`, `APP/Code - Insiders/User/mcp.json` |
| Zed | `~/.config/zed/settings.json` |
| Cline, Roo Code, Kilo Code | their `mcp_settings.json` under `APP/Code/User/globalStorage/` |
| Continue | `~/.continue/mcpServers/*.json` |

An empty file counts as one without servers (Antigravity CLI creates an empty `mcp_config.json` when it first starts).

Gemini CLI is deprecated; its successor, Antigravity CLI, reads only its own `mcp_config.json`, not Gemini CLI's `settings.json`. setup still finds and wraps both, and marks Gemini CLI `(deprecated)` in its table and in `status` (`status --json` keeps the plain name).

Configs elsewhere are not found: a project's `.cursor/mcp.json` or `.vscode/mcp.json`, Antigravity plugin servers in `~/.gemini/config/plugins/*/mcp_config.json`, a Codex home moved with `CODEX_HOME`, a Claude config moved with `CLAUDE_CONFIG_DIR`. Wrap those with `wrap FILE --in-place`.

### Remote servers and local bridges

Look at how the client reaches the server.

* **Native HTTP or SSE.** An entry with a URL field starts no local server process. Setup leaves it alone, so sleepy-mcp can’t save local server memory there. We expect the client to connect and request the tool list in each session. We didn’t measure that path.
* **A local stdio bridge.** A command such as `npx mcp-remote URL` or `mcp-proxy-for-aws` runs on your computer. Setup wraps the command even when an argument is a URL. A warm cache can answer listings without starting the bridge.

In the [bridge benchmark](../benchmarks/results.md), `npx -y mcp-remote URL` used 145 MiB PSS idle for the local process tree. It completed the handshake, `tools/list` and a tool call against a mock HTTP server on the same machine. It probed OAuth discovery paths on every start, even though the mock required no login. We didn’t test a live service or the AWS bridge.

### What setup leaves alone

Setup gives a reason for each item it skips.

* Native URL entries and other non-stdio transports (listed as `remote`).
* Entries with an environment file (`envFile`) or commands or arguments other than plain strings.
* Entries that already run sleepy-mcp in a form `wrap` didn’t write, such as `sleepy-mcp serve NAME`.
* Files it can’t edit safely, including JSON with comments or trailing commas, hard-linked files, files owned by another user and unreadable files.
* Continue's YAML files, which it lists for you to edit by hand.

### Running it

```sh
sleepy-mcp setup             # show the plan, ask once, then edit
sleepy-mcp setup --dry-run   # show the plan only
sleepy-mcp setup --yes       # no question (scripts)
```

* **The plan.** A table per file (stdio servers, already wrapped, to wrap, left alone), then the servers to wrap, entries to update (wrapped, but a variable in `env` is not keyed yet) and what is left alone.
* **The question.** setup asks once: `Wrap N servers in M files? [y/N]`. It asks on the terminal even when stdin is a pipe (as in `curl ... | sh`), through `/dev/tty`. With no terminal at all it changes nothing, prints the exact `setup --yes` command and exits 1.
* **The edits.** Each file is edited in place with a private backup beside it (`NAME.bak`, then `NAME.bak.1`, …); the backup's path is printed. A symlinked config is edited at its real path. setup is idempotent: run it again and it finds nothing to wrap.
* **The launcher.** Configs name the launcher that ran setup: a `sleepy-mcp` on `PATH` that leads to it through links, if there is one (so Homebrew's `/opt/homebrew/bin/sleepy-mcp` is written, not the versioned Cellar path behind it, and an upgrade keeps configs working), otherwise its own file (the Python launcher: its script). Another `sleepy-mcp` on `PATH` is not used. `--launcher PATH` names another. `wrap` follows the same rule.
* **The server check.** After editing, setup offers to start each newly wrapped server once (`[Y/n]`; automatic with `--yes`; never with `--no-warm`). This is `doctor --no-cache` with the entry's arguments and environment (a Codex entry's `env` table included, its TOML strings read as Codex reads them), three at a time, at most 150 s each, with a line per server as it finishes. It shows that each server starts and downloads its `npx` or `uvx` packages. A failure (often a token or setting that only your agent provides) is reported and changes nothing. The check does not fill the cache your agents use, because the cache is per client: each client's first session still starts each server once. Servers from the project files `./.mcp.json` and `./.agents/mcp_config.json` are never started, since your agent asks before it starts project servers.
* **Exit status.** 0 when done, when there is nothing to do or when you answer no; 1 with no terminal and no `--yes`, or when an edit failed; 2 for a wrong option; 130 when interrupted.

### status

```sh
sleepy-mcp status
sleepy-mcp status --json     # the same, as one JSON document
```

For each config file found: how many servers are wrapped, not wrapped, remote or unsupported, or why the file is left alone. For each wrapped server:
* its cache: `fresh` or `expired` with its age and tool, prompt and resource counts; `missing` (not cached yet); or `disabled` (`--no-cache` or `--cache-ttl 0`);
* its launcher: this executable; another copy of the same version; another version; `unknown`; or **missing**, in which case the client cannot start the server (`unwrap --all`, then `setup`, repairs it). The version is read from the file without running it.

It also shows the cache directory, its file count and size, and what to do next. `status` never starts a server, never runs a launcher and never creates the cache directory. It exits 0 unless it cannot run at all (no home directory).

### unwrap --all

```sh
sleepy-mcp unwrap --all --dry-run   # list what it would restore
sleepy-mcp unwrap --all
```

Restores every entry in the exact shape `wrap` writes, in every file setup finds, each with a new backup. Entries that run sleepy-mcp in another shape are listed and left alone, and the exit status is then 1. Run it before uninstalling sleepy-mcp: a config that names a missing launcher cannot start its server.

### Names

`setup` and `status` are commands, so a manifest server with one of those names is started with `sleepy-mcp serve setup`. `list` without a manifest says so and exits 0 (`[]` with `--json`); every other command that needs a manifest exits 1 with the same message.

## Client configurations

The simplest route is `sleepy-mcp setup` (above), or `sleepy-mcp wrap FILE` (below) for one file. Both write these entries for you. The examples follow each client's config format. Claude Code, Codex CLI, Antigravity CLI, Gemini CLI and pi were run for real (see [COMPATIBILITY.md](COMPATIBILITY.md)); the desktop applications and IDEs were not. Substitute real absolute paths. Keep your existing environment, input references, working directory, approvals and timeouts.

### Claude Code, Antigravity CLI, Gemini CLI, pi, Claude Desktop, Cursor, Windsurf, Cline and Roo

For a [Claude Code project](https://code.claude.com/docs/en/mcp), use `.mcp.json` (user-scope servers live in `~/.claude.json`). Use the same `mcpServers` entry in [Antigravity CLI's](https://antigravity.google/docs/mcp) `~/.gemini/config/mcp_config.json` (or a project's `.agents/mcp_config.json`), the deprecated Gemini CLI's `~/.gemini/settings.json`, pi's `~/.pi/agent/mcp.json`, Claude Desktop's JSON, Cursor's `.cursor/mcp.json`, the Windsurf MCP JSON, or [Cline's MCP settings](https://docs.cline.bot/mcp/configuring-mcp-servers). Keep client-specific keys such as `disabled`, `alwaysAllow`, and Antigravity's `disabledTools`, `tools` and `timeoutSeconds`, on the outer entry. `agy mcp add NAME -- /absolute/bin/sleepy-mcp --name NAME -- COMMAND ARGS...` writes the same entry (with `-e KEY=VALUE`, also pass `--cache-key-env KEY` after `--name NAME`, as wrap does). `agy mcp add`, `enable` and `disable` leave a wrapped entry's command and arguments as they are.

```json
{
  "mcpServers": {
    "files": {
      "command": "/absolute/bin/sleepy-mcp",
      "args": ["--name", "files", "--", "npx", "-y", "@modelcontextprotocol/server-filesystem", "/absolute/project"]
    }
  }
}
```

### VS Code and Copilot

Use the [VS Code format](https://code.visualstudio.com/docs/copilot/reference/mcp-configuration) in `.vscode/mcp.json`. Keep `inputs` at top level.

```json
{
  "inputs": [],
  "servers": {
    "time": {"type": "stdio", "command": "sleepy-mcp", "args": ["--", "uvx", "mcp-server-time"]}
  }
}
```

### Codex CLI

For [Codex config.toml](https://developers.openai.com/codex/mcp/), give the host enough time for the first install.

```toml
[mcp_servers.time]
command = "/absolute/bin/sleepy-mcp"
args = ["--name", "time", "--", "uvx", "mcp-server-time"]
startup_timeout_sec = 125
```

### Zed

In [Zed settings](https://zed.dev/docs/ai/mcp), use the `context_servers` shape your version accepts. The rewriter accepts both flat command strings and nested `command.path` entries.

```json
{"context_servers":{"time":{"command":"sleepy-mcp","args":["--","uvx","mcp-server-time"]}}}
```

### Continue

Edit YAML manually. The following is a server-list example.

```yaml
mcpServers:
  - name: time
    command: sleepy-mcp
    args: ["--", "uvx", "mcp-server-time"]
```

### Rewrite existing files

```sh
sleepy-mcp wrap .mcp.json --only files               # preview on stdout
sleepy-mcp wrap .mcp.json --in-place --skip database
sleepy-mcp unwrap .mcp.json --in-place
sleepy-mcp wrap ~/.codex/config.toml --in-place
```

- Each wrapped entry gets `--cache-key-env` for every environment key it sets: the `env` block, a nested `command.env` and Codex `env_vars`. A changed token or profile in the host config then never serves another identity's cached listings. Only a hash of the values enters the cache key. An entry whose environment comes from a file (`envFile`, `env_file`) cannot be keyed: it is left unwrapped with a note, and the command exits 1. Wrapping an already wrapped entry adds keys for new environment entries.
- JSON support includes the maps above, Claude's `projects.*.mcpServers`, a bare name map, a definition list and a single object. Native URL entries and other non-stdio transports stay untouched. Commands that run [stdio bridges](#remote-servers-and-local-bridges) are eligible. Only string commands and string argument arrays are eligible.
- `--launcher PATH` overrides the discovered program. Repeat that option when unwrapping a custom executable name. `--only` and `--skip` take comma-separated names. Idle, timeout, cache and diagnostic flags can be embedded in the wrapped args.
- Preview is the default and may show secrets. An in-place change follows symlinks to the real file and edits it there, under a lock beside it (`.NAME.sleepy-mcp.lock`).
  - **Backup.** It first writes a private (0600) backup beside the real file: `NAME.bak`, or `NAME.bak.1`, `.2`, … if that exists. A backup never replaces or aliases another file, and its path is printed. Backups accumulate, so remove old ones when you no longer need them.
  - **Replacement.** The file is swapped atomically for a sibling with the same owner and mode. If either cannot be kept, or the file changed while being edited, nothing is written. A hard-linked config is refused. Review outputs before using them.
- `unwrap` restores only entries in the exact shape `wrap` generates (the launcher with `--name`, `--cache-key-env` and `--`). Anything else, including hand-edited proxy flags, is left as it is. A bare name map or list must look like server entries.
- JSON gets reindented on a change. Duplicate keys, comments and trailing commas are refused. For `.toml`, only simple Codex server tables with single-line JSON-compatible command and argument literals are supported. Environment tables are parsed by structure (dotted, quoted and inline forms). Surrounding lines and comments are kept. Unsupported syntax is refused. Use manual editing for YAML, JSONC or complex TOML.

## Request handling

| Traffic | What happens |
| --- | --- |
| Unversioned probe or unknown request before initialization | Local `-32601`. A legacy ping returns `{}`. |
| Legacy `initialize` | Exact client profile hit or a live handshake. If an opening handshake was rejected with `-32022` and only 2026-07-28 was offered, the same requested revision gets that rejection locally while stopped. A host such as pi can then discover without a warm start. |
| `notifications/initialized` | The proxy sends one per real handshake, even when the client omits it. |
| `tools/list`, `prompts/list`, `resources/list`, `resources/templates/list` | A complete cached tool or prompt listing can serve a plain request while stopped. Live, parameterized and cursor requests go upstream, and so does a request with any `_meta` member other than a progress token. Paginated responses remain live. Legacy resource listings are never stored, because the legacy protocol cannot mark them as shareable: hosts that list resources (Gemini CLI) start the server for them. |
| Any other post-initialize request | Starts or uses the server, including tasks, completions and extensions. |
| Versioned 2026 `server/discover` and plain listings | The host keeps the era it chose. The first answer is cached per request context and served while the server is stopped. The context is the whole `_meta` except a progress token and the client's version. Discovery, tool and prompt listings are cached whatever `ttlMs` or `cacheScope` the server sent. Resource and template listings are stored only when the server marks them `public` with a positive `ttlMs`. A served copy says `ttlMs: 300000` (never more than its remaining validity) and keeps the server's `public` scope, otherwise `private`. Cursor pages, errors and incomplete results go upstream and are never stored. The proxy remembers, per client, that a legacy-only server refused its probe (24 h). It also remembers when that client fell back to legacy during a slow probe and cached a listing. In both cases the host can retry with `initialize` locally. |
| Versioned 2026 `subscriptions/listen` | Never starts the server by itself once the cache is warm. While the server is stopped the stream is acknowledged locally, with the server's own earlier acknowledgement or one derived from its cached capabilities, and parked. When anything else starts the server, the stream is opened there with the host's params and bridged under the host's IDs. No second acknowledgement reaches the host. An acknowledged stream does not block idle stop. |
| Any other versioned 2026 request | Starts or uses the server: tool calls, reads, completions, tasks and extensions. |
| Roots, sampling, elicitation, progress and cancellations | Relayed in both directions, translating request and subscription IDs as needed. Server pings are answered locally. |
| Failure or timeout | A failed tool call gets an `isError` result. Other local failures use JSON-RPC errors with fixed text such as `MCP server exited before answering`: no server name and no server output unless `--stderr-tail` is set. Upstream errors retain their codes and data. When a start fails before the server answered anything and the host's opening versioned `server/discover` is still unanswered (no handshake or other 2026-era traffic yet), that probe gets `-32601` (`MCP server did not start (initialize reports why)`), so a discover-first host (Claude Code, Codex, Antigravity CLI) sends `initialize` and reports that failure with its message. Codex otherwise shows only `discover and legacy initialize both failed`. Nothing about the server's era is recorded. Calls are never retried automatically. A server that fails to start twice in a row is not launched again for 1 s, then 2, 4, … up to 30 s. |

**Waiting for a start.** A request that needs the server waits while it starts. Nothing is sent to the host meanwhile. In a legacy session, sleepy-mcp first sends the server the host's own `initialize` params, bounded by `--start-timeout` (120 s), and forwards the waiting requests once it answers. `--call-timeout` counts from that forward. A 2026-era session has no handshake. Its requests go to the new process at once. `server/discover` is bounded by `--start-timeout`, any other request only by `--call-timeout` (unlimited by default), which then includes the start. The wait holds at most 4096 requests and 64 MiB. A request the host cancels while it waits is dropped, and the start goes on. A start that takes longer than `--start-timeout` also removes the cached handshake or discovery answer, so the next session starts the server right away. What this means for stateful servers, credentials and host timeouts is in the [README](../README.md#what-happens-on-the-first-call-after-the-server-was-asleep).

## Cache, idle stop and configuration

`--cache-ttl SEC` defaults to 604800 seconds. `--no-cache` or a zero TTL disables persistent caching, and forgets in-memory listings whenever the server stops. `--refresh` bypasses disk reads and updates entries. Disk failure falls back to live service. Use `--cache-key-env VAR` repeatedly for inherited variables that affect listings. Explicit `--env K=V` and manifest environment overrides already participate.

The key also covers:
* the server's name (`--name`, the manifest name, or one derived from the command)
* the resolved command and arguments
* the executable's identity, and for an interpreter, its script's: size, modification time and, up to 1 MiB, a content digest
* the working directory
* the request profile

The profile is the client's initialize params minus `clientInfo.version`, so host updates keep the cache. For a 2026-era request it is the whole `_meta` minus a progress token and the client's version. Cache files from 0.2 and earlier 0.3 drafts are ignored.

**What the key cannot see.** The key protects only against what sleepy-mcp can observe: argv, the executable, the client profile, explicit environment and the variables you name. It cannot see ambient credentials:
* a token in a file the server reads;
* a keychain or browser login;
* `~/.aws`-style profiles selected by default;
* an inherited variable you did not name.

If such a credential changes the account, a cached tool or prompt listing from the previous account can still be served, because sleepy-mcp reuses those even when the server marks them private (that is what keeps sessions lazy).
* **Account-selecting environment variables.** Name each one with `--cache-key-env` (`wrap` does this for every variable in the host config's `env`).
* **File- or login-selected accounts.** Point the server at an explicit file or profile through `--env`, so the choice is part of the key. Otherwise use `--no-cache` for that server.
* **Switching accounts by hand.** Run `sleepy-mcp forget NAME` after switching.

The key can't see code loaded at run time either: the package `npx` or `uvx` resolves, or the modules a script imports. Nor can it see tools that change upstream with no change to the command (a remote service behind a bridge, a config file the server reads). Pin package versions in the command, or refresh by hand after an upgrade. The [README](../README.md#is-the-cache-stale-after-i-upgrade-a-server) lists the ways to force a refresh.

**Refresh after a start.** Every start fetches listings again and saves them, so the next session sees a change. In a legacy session that is every listing the server advertises. A changed one is announced with `notifications/{tools,prompts,resources}/list_changed` if the server's new handshake advertises `listChanged`. In a 2026-era session it is what the host was served from the cache, announced on each listen stream whose filter covers the change. The handshake a host got at session start is not replaced while that session runs. A session that never starts the server serves the cached copy until it expires.

**A slow first launch can select legacy.** If the host sends `initialize` before its first discovery reply and then uses a legacy listing, the next matching probe gets a local `-32601`. This lets that host reuse the legacy catalog it actually fetched. Other client profiles can still use modern discovery. The two catalogs can contain different tools. To negotiate again, use `--refresh`, run `forget`, or let the cache expire.

**A warmup is profile-specific.** `warm` and `doctor` use a synthetic 2025-11-25 client by default. That can prime the package manager. What they learn about the server's protocol era is recorded for their own synthetic profile only, because era markers are per client. Your host's first session still needs to start the server once, because a host's profile differs from any synthetic one. Pass the exact legacy initialize **params object** in `--client-init FILE` to prefill or inspect its profile. Use the same launcher name, cwd and command.

```sh
sleepy-mcp warm --client-init client.json --name time -- uvx mcp-server-time
sleepy-mcp --config servers.json list --json --client-init client.json
sleepy-mcp forget time
```

`forget` without a name removes all current-format cache snapshots and their lock files. The cache directory is `SLEEPY_MCP_CACHE`, otherwise `$XDG_CACHE_HOME/sleepy-mcp` or `~/.cache/sleepy-mcp`.
* **Ownership and mode.** It must be owned by you and accessible only to you (0700). A symlinked directory, or one with any group or other permission, is refused rather than repaired.
* **Sweep.** A sweep keeps it under 2048 files and 256 MiB, removing the least recently written files first. It also removes expired entries and files of servers unused for 30 days.

`--idle-stop SEC` defaults to zero (off), so once started a server runs until the host session ends. With idle stop set, the quiet period restarts with every message in either direction, including host pings and server notifications. A stop closes the server's input, and on POSIX sends SIGTERM to its process group after 2 s and SIGKILL 3 s later. Open requests, reverse requests and successful legacy `resources/subscribe` subscriptions prevent an idle stop. An acknowledged 2026 `subscriptions/listen` stream does not. It is parked while the server is stopped and opened again on the next start. Changes that happen while the server is stopped are not pushed. The next start fetches listings again, as described under *Refresh after a start* above. An idle or crash restart drops in-memory state. A server that crashed is started again only by the next request that needs it ([details](../README.md#if-the-server-crashes-mid-session)). The first subsequent legacy tool result with a content array gets a one-time note unless `--stateless` is set. Logging level and subscriptions are replayed best effort. Leave idle stop off for browsers, REPLs, tasks and servers that push updates.

A manifest can use `servers` or `mcpServers` with either `run` or `command` plus `args`.

```json
{"servers":{"time":{
  "run":["/opt/bin/mcp-server-time"],
  "fallback":["uvx","mcp-server-time"],
  "cwd":"{{HERE}}",
  "env":{"TZ":"UTC"},
  "idle_stop_sec":300,
  "start_timeout_sec":120,
  "call_timeout_sec":30,
  "cache_ttl_sec":3600,
  "cache_key_env":["PROFILE"],
  "stateless":true
}}}
```

Run `sleepy-mcp --config servers.json time`.
* **Where named servers come from.** The first configured source wins among `--config`, `SLEEPY_MCP_CONFIG` and the user config at `~/.config/sleepy-mcp/servers.json`. A `sleepy-mcp.json` in the current or project directory is never read, so a cloned repository cannot replace a named server. `doctor` and `list` print which manifest was used.
* **Relative paths.** A relative `cwd` or command resolves against the manifest's own directory. Relative and empty `PATH` entries are skipped when finding and running a manifest server.
* **Fallback.** It is for a missing executable.
* **Placeholders.** `{{HERE}}`, `{{HOME}}` and `{{LIB}}` expand in manifest paths, argv and env. `SLEEPY_MCP_LIB` sets the library directory.
* **Overrides.** Use `--cwd DIR` or repeated `--env KEY=VALUE`.

## Cold-start cost by server type

With a warm sleepy-mcp cache, a session lists tools without the server, and the first tool call pays for the start. These are medians of five runs, with the range in parentheses, from the [benchmark](../benchmarks/results.md). It ran on one Linux x86-64 machine (8 CPUs, 15.5 GiB RAM) on 2026-12-18 with warm npm and uv package caches. The machine was busy (load average about 7). It used sleepy-mcp 0.3.0 (glibc), Node 26.13.1, npm 12.2.3, uv 0.13.12 and a client speaking the 2025-06-18 handshake.

| Server, as launched | Direct: spawn to tool list (s) | Through sleepy-mcp: first `tools/call` (s) | Idle, sleepy-mcp only (MiB PSS) | Tree after the call (MiB PSS) |
| --- | ---: | ---: | ---: | ---: |
| Everything 2.5.0, `npx -y` | 1.06 | 1.19 (1.07-7.27) | 1.58 | 129.3 |
| Filesystem 2.5.0, `npx -y` | 1.01 | 1.02 (1.00-3.05) | 1.48 | 131.3 |
| Memory 2.2.4, `npx -y` | 0.95 | 0.93 (0.93-2.13) | 1.47 | 121.5 |
| Playwright MCP 1.67 alpha, `npx -y` | 1.20 | 1.55 (1.51-1.55) | 1.55 | 169.8 |
| Chrome DevTools MCP 1.17.0, `npx -y` | 1.16 | 1.56 (1.50-6.88) | 1.68 | 187.7 |
| mcp-server-time 2026.12.18, `uvx` | 1.06 | 1.28 (1.02-4.84) | 1.32 | 106.7 |
| `mcp-remote` bridge to a local mock HTTP server, `npx -y` | 1.19 | 1.24 (1.17-1.56) | 1.25 | 145.2 |

The call time covers starting the server, its handshake and one cheap tool. The Playwright call was `browser_close` with no page open, and the Chrome DevTools call had invalid arguments on purpose, so neither opened a browser. In direct runs, opening one blank headless Playwright tab on a running server took another 0.37 s (0.30-2.58) and grew its tree to 486 MiB PSS. The bridge talked to a mock over loopback, with no login.

Heavier servers can take much longer: a browser server that launches a real Chrome, anything that downloads on first run, and `npx` or `uvx` with a cold package cache. The first call after a cache-cold `npx` is dominated by the download, not by sleepy-mcp. Those cases are unmeasured, as are servers in containers, smaller machines and macOS. Run `sleepy-mcp doctor -- COMMAND` to time a start on your own machine.

## Trust boundary

Run trusted servers and configs only. The child inherits your environment and permissions, and sleepy-mcp is not a sandbox. See the [threat model](THREAT-MODEL.md) and [security policy](../SECURITY.md).

* **Storage.** Keep the cache and backups in private directories. New POSIX cache directories and files use 0700 and 0600 respectively.
  * The cache stores server-supplied instructions, schemas and listings in plaintext.
  * Hashing protects only the key inputs, and a guessable value (a short profile name) can be recovered from its hash offline.
  * Hashing does not sanitize server output.
  * For identity-sensitive, secret-bearing or dynamically authorized listings, use `--no-cache`.
* **Credentials.** Never put them in command arguments or names: the launcher, the supervisor and the server all see argv.
* **Diagnostics.** The server's stderr reaches the host's logs with control characters escaped. `--stderr-tail` also copies up to 600 characters into protocol errors that reach the model, and that can expose secrets. Protect diagnostic output.
