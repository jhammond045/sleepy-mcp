# Benchmarks: what an idle MCP server costs

`memory_start.py` measures how much memory and startup time a stdio MCP server
costs when nothing calls it, launched the way client configs launch it
(`npx -y pkg`, `uvx pkg`, `npx -y mcp-remote URL`). It then measures the same
server behind sleepy-mcp with a warm cache. It uses only the Python 3 standard
library and runs on Linux only (it reads `/proc`).

* [results.json](results.json): raw results, documented below. Use this file for charts.
* [results.md](results.md): the same results as tables. Regenerate it with `--render`.

## Run it

```sh
python3 benchmarks/memory_start.py --sleepy /path/to/sleepy-mcp \
    --runs 5 --concurrent 5 --idle 3 --out results.json --md results.md
# re-render tables (and recompute the multi-agent arithmetic) without running anything:
python3 benchmarks/memory_start.py --render results.json --out results.json --md results.md
```

Options: `--only everything,memory` picks servers. `--path` sets the PATH the
servers see (default `/usr/bin:/bin`, the system node/npm/uv rather than a
version-manager shim). `--cache-dir` sets the persistent package caches
(default `~/.cache/sleepy-release/bench-cache`). Set `BENCH_KEEP_LOGS=DIR` to
keep the servers' stderr.

What it touches:

* The launched servers get a separate `HOME`, npm cache, uv cache, `XDG_*`
  directories and mcp-remote config directory, all under `--cache-dir`. It
  never reads your real client configs or credentials, and passes no tokens.
* sleepy-mcp gets a fresh cache directory (`SLEEPY_MCP_CACHE`) in a temp
  directory. That directory is deleted at exit.
* It needs the network only to download packages. Nothing contacts a remote
  service at runtime. The mcp-remote bridge talks to a fake Streamable-HTTP
  MCP server on 127.0.0.1 that runs inside the harness.
* The harness becomes a child subreaper (`prctl(PR_SET_CHILD_SUBREAPER)`), so
  every process the launched command creates stays its descendant. It only
  ever signals its own descendants: no `pkill` and no signals by name. Every
  run checks that nothing survived.

## Method

For each server:

1. **Warm-up (not recorded):** one handshake fills the npx/uvx caches. Timed
   runs then start a cold process from warm package caches.
2. **Direct, `--runs` times:**
   * spawn the command in a new session;
   * send `initialize`, `notifications/initialized` and `tools/list`
     (time = spawn to a complete `tools/list` response);
   * wait `--idle` seconds, then sum memory over the whole process tree;
   * send one `tools/call` (time = request to response);
   * wait again and measure the tree again.
3. **Through sleepy-mcp:** one untimed warm-up fills its cache. Then
   `--runs` times: the same handshake. It is answered from the cache, and the
   tree must be the sleepy-mcp process alone (`served_from_cache_all_runs`).
   Wait and measure, then send the same `tools/call`, which starts the real
   server on demand. Record that call's latency and the tree after it.
4. **Concurrent copies:** `--concurrent` copies run at once, as with that many
   agent sessions. Total tree memory is measured, direct and through sleepy-mcp.

Memory per process comes from `/proc/<pid>/smaps_rollup`:

* **RSS:** resident pages. Shared pages (the node binary, libc, ICU) count in
  full in every process that maps them, so a summed RSS **double-counts**.
* **PSS:** each shared page is divided among the processes that map it.
  Summed PSS is the tree's fair share of RAM. Use it as the headline.
* **USS** (Private_Clean + Private_Dirty): pages only this process holds,
  which is roughly what killing it frees.
* **SwapPss:** recorded too. It was 0 for every tree in this run.

## results.json schema (`schema_version` 1)

Memory is in MiB (2^20 bytes) and time in seconds. Every statistic is an object
`{median, min, max, n, values}`.

```
schema_version, generated_at
host:    machine, kernel, cpus, mem_total_gib, node, npm, uv, sleepy_version, python,
         at_start/at_end {loadavg[3], mem_available_mib, swap_used_mib}
method:  runs, idle_wait_s, protocol_version, memory_units, time_units, memory_source, warmup
servers[]:
  id, label, launcher ("npx" | "uvx"), argv (as in a client config), call {name, arguments},
  call_note?, browser_call?, server_info {name, title?, version}, tool_count, tool_names
  direct:
    runs, ok_runs, errors[]
    initialize_s, handshake_s          spawn -> initialize response, spawn -> tools/list response
    processes_at_tools_list
    idle        {processes, rss_mib, pss_mib, uss_mib, swap_pss_mib, example_tree[]}
    after_call  (same shape)           tree after one tools/call
    after_browser (playwright only)    tree after browser_tabs opened a headless browser
    call_s, browser_call_s?            latency of that call (server already running)
    call_returned_error                true if the call answered an error (intended for chrome-devtools)
  sleepy:  same fields, plus argv and served_from_cache_all_runs.
           handshake_s here is answered from the cache; call_s includes starting the server.
  concurrent:
    direct|sleepy {copies, ok, processes, rss_mib, pss_mib, uss_mib, swap_pss_mib,
                   pss_per_copy_mib, rss_per_copy_mib}   (single measurements, not stats)
mcp_remote_http_log: [[http_method, path, jsonrpc_method|null, count], ...]
multi_agent:
  formula, per_server_tree_pss_mib, per_server_tree_rss_mib, per_server_tree_pss_mib_concurrent,
  per_server_by_id_pss_mib {id: MiB}, sleepy_idle_pss_mib, sleepy_idle_rss_mib, call_fractions[],
  rows[] {servers, sessions, direct_pss_mib, direct_pss_mib_shared, direct_rss_sum_mib,
          sleepy_pss_mib_call_frac_<f> for each f}
  assumptions[]
```

`example_tree` lists each process of the run nearest the median as
`{comm, cmdline, rss_mib, pss_mib}`. Paths under the home directory appear as
`~`, and the temp directory as `$BENCH_TMP`.

For a chart, the fields to use are:

* `servers[].direct.idle.pss_mib.median` against `servers[].sleepy.idle.pss_mib.median`
* `.min`/`.max` for error bars
* `servers[].direct.handshake_s` against `servers[].sleepy.handshake_s`

## Results, 2026-12-18

Setup: Linux x86-64 (8 CPUs, 15.5 GiB), node 26.13.1, npm 12.2.3, uv 0.13.12,
sleepy-mcp 0.3.0 (glibc release build). 5 runs per cell. Other work was running
on the machine (load average 6–7, 6.3 GiB of swap in use by other processes).
Full tables: [results.md](results.md).

| Server, as launched | idle tree PSS | idle tree RSS (sum) | spawn to tools/list | through sleepy-mcp: idle PSS / RSS | tools/list |
| --- | --- | --- | --- | --- | --- |
| server-everything 2.5.0 (`npx -y`) | 125 MiB (125–127) | 205 MiB | 1.06 s | 1.6 / 3.4 MiB | 4 ms |
| server-filesystem 2.5.0 (`npx -y`) | 130 MiB (130–132) | 212 MiB | 1.01 s | 1.5 / 3.3 MiB | 4 ms |
| server-memory 2.2.4 (`npx -y`) | 119 MiB (118–121) | 196 MiB | 0.95 s | 1.5 / 3.3 MiB | 3 ms |
| @playwright/mcp 1.67 alpha (`npx -y`), no browser | 164 MiB (139–165) | 235 MiB | 1.20 s | 1.6 / 3.4 MiB | 3 ms |
| chrome-devtools-mcp 1.17.0 (`npx -y`), no browser | 135 MiB (133–136) | 214 MiB | 1.16 s | 1.7 / 3.5 MiB | 4 ms |
| mcp-server-time (`uvx`) | 104 MiB (104–105) | 120 MiB | 1.06 s | 1.3 / 3.2 MiB | 6 ms |
| mcp-remote (`npx -y`) to a local HTTP server | 145 MiB (118–146) | 219 MiB | 1.19 s | 1.3 / 3.1 MiB | 2 ms |

Values are medians, with min–max in brackets where shown.

* **Where the memory goes.** Each `npx -y` tree has two processes: the
  `npm exec` process stays alive for the server's whole life (112 MiB RSS,
  70–76 MiB PSS), plus the node server itself (84–122 MiB RSS, 48–88 MiB PSS).
  The npm wrapper is more than half of every npx tree. The `uvx` tree is
  `uv` (47 MiB RSS) plus Python (73 MiB RSS).
* **The site's 89 MiB.** It matches the node server process alone
  (server-everything's leaf is 92 MiB RSS here). It leaves out the `npm exec`
  process that a typical `npx -y` config also runs.
* **Several sessions.** Five concurrent copies cost 78–137 MiB PSS per copy,
  15–25% less than one copy alone, because copies share the binary and library
  pages.
* **Through sleepy-mcp, idle.** The tree is one process of 1.2–1.7 MiB PSS
  (3.1–3.5 MiB RSS), about 0.5–0.9 MiB PSS per copy with 5 copies. It answers
  `tools/list` in 2–6 ms (medians; rare outliers up to 0.17 s on the loaded
  machine).
* **The first tool call through sleepy-mcp** starts the server. It takes
  0.9–1.6 s (median), with outliers up to 7 s while the machine was busy. The
  tree after it is the server's tree plus about 2.5 MiB PSS: sleepy-mcp and its
  small `--internal-guard` process.
* **Browsers.**
  * Playwright's tree after `browser_tabs` opens one headless blank tab:
    14 processes, 486 MiB PSS (483–500), 1.15 GiB RSS summed.
  * chrome-devtools-mcp's tree grows to 193 MiB PSS / 272 MiB RSS after its
    first (invalid-argument) call, without Chrome.
* **mcp-remote** completed the handshake, `tools/list` and `tools/call`
  against the fake server without OAuth. On every start it still probed six
  OAuth/OIDC discovery paths (all answered 404), sent four `GET /mcp` (405),
  and sent `initialize` twice (see `mcp_remote_http_log`). The numbers above are
  the whole bridge process tree. The HTTP server is not counted.
* **Native URL entries** (`type: http` / `url` in the client config) were
  reasoned about, not measured. They start no local process, so they add
  nothing to the trees above. At session start the client still connects,
  sends `initialize` and `tools/list` over HTTP (with OAuth when the server
  requires it), keeps the tool schemas in its own process, and repeats that for
  every session. The cost is network round-trips and a remote session per agent
  session, not local server memory.

### Multi-agent arithmetic

Each session (main agent or subagent) launches its own copy of every
configured stdio server. The table uses the median server (130 MiB PSS
alone, 108 MiB per copy when copies run together) and sleepy-mcp's
1.5 MiB. `f` is the fraction of (session, server) pairs that actually call a
tool, each of which then pays for a full server tree.

| 8 servers × S sessions | direct, PSS | direct, PSS with shared pages | sleepy, f = 0 | f = 0.1 | f = 0.25 |
| --- | --- | --- | --- | --- | --- |
| S = 1 | 1.0 GiB | 1.0 GiB | 12 MiB | 116 MiB | 273 MiB |
| S = 5 | 5.1 GiB | 4.2 GiB | 59 MiB | 581 MiB | 1.3 GiB |
| S = 10 | 10.2 GiB | 8.4 GiB | 118 MiB | 1.1 GiB | 2.7 GiB |
| S = 20 | 20.4 GiB | 16.9 GiB | 237 MiB | 2.3 GiB | 5.3 GiB |

This is arithmetic from the measurements. The 20-session direct cases were not
run: they exceed this machine's RAM, and in practice the OS would swap. A
config that includes a browser server costs more per copy: 164 MiB idle, and
about 0.5 GiB once its browser is open.

### Verdict on "about 250 MB per server"

* **Measured on the honest metric** (PSS of the whole tree), an idle
  `npx`-launched server costs **119–164 MiB** (125–172 MB). The median of the
  seven servers is 130 MiB (137 MB). When several sessions run copies at once,
  each copy costs about 108 MiB. A `uvx` Python server costs 104 MiB.
* **~250 MB matches only one way of counting:** RSS summed over an `npx` tree,
  which double-counts shared pages, and only for the heavier servers.
  * Playwright: 235 MiB = 246 MB.
  * mcp-remote: 219 MiB = 230 MB.
  * chrome-devtools-mcp after its first call: 272 MiB = 286 MB.
  * The median npx tree on that metric is 212 MiB (222 MB). The uvx server is
    120 MiB.
* **Real servers exceed 250 MB by a wide margin only with a browser open:**
  Playwright with one blank tab is 486 MiB PSS.
* **The site's 89 MiB is too low** for a typical config. It is one node
  process of a locally installed server, with no `npm exec` wrapper. Under the
  same metric (RSS), an npx tree is 196–235 MiB.

### What the site chart should show

* The headline per-server cost is **about 130 MiB per idle `npx`-launched
  server** (whole process tree, PSS; 104–164 MiB across seven public servers),
  against **about 1.5 MiB** for an idle sleepy-mcp launcher.
* Bars per server from `direct.idle.pss_mib`, with min–max error bars. Note
  that a browser server grows to about 0.5 GiB once it opens a browser.
* Time to tool list: about 1.0–1.2 s direct, 2–6 ms from the cache.
* If you show RSS, label it "RSS, counts shared pages in every process". Do not
  mix it with PSS on the same axis.
* For the multi-agent picture, use the PSS columns above and say they are
  computed (N × S × per-server), not measured at that scale.

### Caveats

* **PSS depends on the machine.** Shared pages are split with *every* process
  mapping them, including other node processes on this machine (editors, the
  host's own MCP servers). That is the most likely reason Playwright's and
  mcp-remote's minimum PSS dip by about 25 MiB in one run each. With fewer
  other node processes running, the same tree's PSS is higher; with more, it
  is lower. USS (95–133 MiB per npx tree) is the floor: what killing the tree
  frees.
* **Memory is sampled once,** 3 s after the handshake, with the server quiet.
  V8 and Python heaps grow with use and are not measured after heavy work.
  Idle servers can also be swapped out over hours under memory pressure. That
  lowers RSS but not the cost; SwapPss was 0 during these short runs.
* **The machine was loaded** (load average 6–7 on 8 CPUs), so timings are
  noisy: see the min/max ranges. Memory ranges are tight.
* **Timings include npm's default behavior.** An unversioned `npx -y pkg`
  launch may check the registry before starting. Pinning a version or working
  offline could change the time, not the memory.
* **Versions matter.** npm 12 runs the server without an intermediate `sh`;
  other npm versions, node versions, macOS and Windows differ.
* **Tool calls used:**
  * chrome-devtools-mcp: `navigate_page` with missing arguments, so the server
    starts and validates but Chrome is not launched. The call answers an
    error, as intended.
  * Playwright: `browser_close` with no page open.
* **The mcp-remote target is a minimal fake server,** not a real remote MCP
  service.
