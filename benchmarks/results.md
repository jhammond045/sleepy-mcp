# Idle cost of stdio MCP servers, with and without sleepy-mcp

Generated 2026-12-18T06:27:56-0800 by `memory_start.py` on x86_64, 8 CPUs, 15.5 GiB RAM, kernel 7.3.6-17-omarchy; node v26.13.1, npm 12.2.3, uv 0.13.12 (093e301bd 2026-12-01 x86_64-unknown-linux-gnu), sleepy-mcp 0.3.0. 5 runs per cell; values are **median (min-max)**. Memory in MiB, time in seconds.

The machine was not idle: load average [7.17, 6.14, 5.37] at start and [6.72, 6.48, 5.9] at end, 6965 MiB available, 6270 MiB of swap in use by other processes.

Tree = the launched command and every descendant (for `npx -y pkg` with npm 12: the `npm exec` process plus the node server; other npm versions may add an `sh`). PSS splits shared pages between the processes that map them, so it adds up; RSS counts shared pages in full in every process. Measured 3 s after the handshake.

## Started directly (as the client config launches it)

| Server | version | procs | tree PSS | tree RSS (sum) | tree USS | spawn to tools/list (s) |
| --- | --- | --- | --- | --- | --- | --- |
| server-everything (npx) | mcp-servers/everything 2.5.0 | 2 | 125.4 (125.0-127.2) | 204.6 (203.9-206.2) | 101.9 (101.0-103.7) | 1.06 (1.00-1.07) |
| server-filesystem (npx) | secure-filesystem-server 2.5.0 | 2 | 130.4 (129.9-131.5) | 212.2 (210.7-212.9) | 106.2 (105.6-107.1) | 1.01 (0.97-1.20) |
| server-memory (npx) | memory-server 2.2.4 | 2 | 118.6 (117.6-120.5) | 196.2 (195.2-197.2) | 95.2 (94.1-97.3) | 0.95 (0.89-1.25) |
| @playwright/mcp (npx) | Playwright 1.67.0-alpha-2026-12-17 | 2 | 163.7 (139.2-164.5) | 235.0 (234.3-235.1) | 132.6 (131.0-134.0) | 1.20 (1.13-1.48) |
| chrome-devtools-mcp (npx) | chrome_devtools 1.17.0 | 2 | 135.0 (132.8-135.6) | 213.9 (212.8-214.6) | 100.1 (97.6-100.5) | 1.16 (1.10-1.25) |
| mcp-server-time (uvx) | mcp-time 2026.12.18 | 2 | 104.4 (104.2-104.6) | 120.1 (120.0-120.5) | 103.3 (103.2-103.6) | 1.06 (0.96-1.25) |
| mcp-remote bridge (npx) to a local HTTP server | fake-http-mcp 0.0.1 | 2 | 144.6 (118.1-145.9) | 218.9 (216.0-219.6) | 112.7 (107.8-114.4) | 1.19 (1.17-1.80) |

### Where the tree's memory goes (the run nearest the median)

| Server | process | RSS | PSS |
| --- | --- | --- | --- |
| server-everything (npx) | `npm exec @model` | 112.1 | 70.0 |
| server-everything (npx) | `node-MainThread` | 92.5 | 55.3 |
| server-filesystem (npx) | `npm exec @model` | 112.2 | 70.1 |
| server-filesystem (npx) | `node-MainThread` | 100.0 | 60.3 |
| server-memory (npx) | `npm exec @model` | 112.0 | 70.6 |
| server-memory (npx) | `node-MainThread` | 84.1 | 48.0 |
| @playwright/mcp (npx) | `npm exec @playw` | 113.2 | 76.0 |
| @playwright/mcp (npx) | `node-MainThread` | 121.8 | 87.7 |
| chrome-devtools-mcp (npx) | `npm exec chrome` | 111.8 | 72.1 |
| chrome-devtools-mcp (npx) | `chrome-devtools` | 102.7 | 62.9 |
| mcp-server-time (uvx) | `uv` | 46.8 | 43.0 |
| mcp-server-time (uvx) | `python` | 73.4 | 61.4 |
| mcp-remote bridge (npx) to a local HTTP server | `npm exec mcp-re` | 112.3 | 74.6 |
| mcp-remote bridge (npx) to a local HTTP server | `node-MainThread` | 106.5 | 70.0 |

## Through sleepy-mcp, warm cache

| Server | idle procs | idle PSS | idle RSS | spawn to tools/list (s) | first tools/call (s, starts server) | tree PSS after call | tree RSS after call |
| --- | --- | --- | --- | --- | --- | --- | --- |
| server-everything (npx) | 1 | 1.58 (1.55-1.59) | 3.42 (3.39-3.43) | 0.004 (0.003-0.066) | 1.19 (1.07-7.27) | 129.3 (115.1-130.3) | 212.4 (211.0-213.4) |
| server-filesystem (npx) | 1 | 1.48 (1.42-1.53) | 3.32 (3.26-3.38) | 0.004 (0.003-0.149) | 1.02 (1.00-3.05) | 131.3 (119.8-132.8) | 218.0 (217.3-218.7) |
| server-memory (npx) | 1 | 1.47 (1.38-1.53) | 3.32 (3.19-3.38) | 0.003 (0.003-0.017) | 0.93 (0.93-2.13) | 121.5 (120.4-122.2) | 203.1 (202.0-203.6) |
| @playwright/mcp (npx) | 1 | 1.55 (1.46-1.59) | 3.39 (3.30-3.43) | 0.003 (0.003-0.004) | 1.55 (1.51-1.55) | 169.8 (168.8-170.3) | 245.5 (244.5-245.6) |
| chrome-devtools-mcp (npx) | 1 | 1.68 (1.62-1.72) | 3.53 (3.47-3.57) | 0.004 (0.004-0.089) | 1.56 (1.50-6.88) | 187.7 (171.7-194.6) | 277.9 (277.2-278.3) |
| mcp-server-time (uvx) | 1 | 1.32 (1.23-1.34) | 3.16 (3.07-3.18) | 0.006 (0.006-0.173) | 1.28 (1.02-4.84) | 106.7 (106.3-107.4) | 127.2 (126.5-127.7) |
| mcp-remote bridge (npx) to a local HTTP server | 1 | 1.25 (1.16-1.29) | 3.08 (2.97-3.14) | 0.002 (0.002-0.003) | 1.24 (1.17-1.56) | 145.2 (136.4-149.6) | 224.4 (223.6-228.0) |

## After a browser is opened (direct runs, headless, one blank tab)

| Server | tool | procs | tree PSS | tree RSS (sum) | call time (s) |
| --- | --- | --- | --- | --- | --- |
| @playwright/mcp (npx) | browser_tabs | 14 | 486.2 (483.0-499.7) | 1148.5 (1143.3-1167.5) | 0.37 (0.30-2.58) |

## Native URL entries (reasoned, not measured)

A `type: http` / `url` entry starts no local process, so it adds nothing to the process trees above. The client still connects at session start: it sends initialize and tools/list over HTTP (and runs OAuth discovery when the server asks for it), keeps the tool schemas in its own heap, and does this once per session, so S sessions open S connections to the remote server. That costs network round-trips at startup, not resident server memory on this machine.


## Several copies at once (one per agent session)

| Launch | copies | total PSS | PSS per copy | total RSS (sum) | single-copy PSS (median) |
| --- | --- | --- | --- | --- | --- |
| server-everything (npx), direct | 5 | 534.7 | 107.0 | 1021.0 | 125.4 |
| server-everything (npx), sleepy | 5 | 3.8 | 0.8 | 17.0 | 1.6 |
| server-filesystem (npx), direct | 5 | 554.6 | 110.9 | 1057.2 | 130.4 |
| server-filesystem (npx), sleepy | 5 | 3.7 | 0.7 | 16.8 | 1.5 |
| server-memory (npx), direct | 5 | 504.7 | 101.0 | 983.6 | 118.6 |
| server-memory (npx), sleepy | 5 | 3.5 | 0.7 | 16.6 | 1.5 |
| @playwright/mcp (npx), direct | 5 | 684.1 | 136.8 | 1188.7 | 163.7 |
| @playwright/mcp (npx), sleepy | 5 | 3.8 | 0.8 | 16.8 | 1.6 |
| chrome-devtools-mcp (npx), direct | 5 | 539.7 | 107.9 | 1067.4 | 135.0 |
| chrome-devtools-mcp (npx), sleepy | 5 | 4.7 | 0.9 | 17.5 | 1.7 |
| mcp-server-time (uvx), direct | 5 | 389.7 | 77.9 | 601.7 | 104.4 |
| mcp-server-time (uvx), sleepy | 5 | 2.7 | 0.5 | 15.6 | 1.3 |
| mcp-remote bridge (npx) to a local HTTP server, direct | 5 | 582.6 | 116.5 | 1098.5 | 144.6 |
| mcp-remote bridge (npx) to a local HTTP server, sleepy | 5 | 2.3 | 0.5 | 15.6 | 1.2 |

## Multi-agent arithmetic (computed, not measured)

Per-server tree: 130.4 MiB PSS (212.2 MiB RSS sum), the median over the servers above. sleepy-mcp idle: 1.48 MiB PSS. direct = N x S x per_server_tree; sleepy = N x S x (sleepy_idle + f x per_server_tree).

Shared-page column: S > 1 uses the measured per-copy PSS of 5 concurrent copies (107.9 MiB).

| servers x sessions | direct (PSS) | direct (PSS, shared pages) | direct (RSS sum) | sleepy, f=0 | sleepy, f=0.1 | sleepy, f=0.25 | sleepy, f=1 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 8 x 1 | 1.02 GiB | 1.02 GiB | 1.66 GiB | 12 MiB | 116 MiB | 273 MiB | 1.03 GiB |
| 8 x 5 | 5.10 GiB | 4.22 GiB | 8.29 GiB | 59 MiB | 581 MiB | 1.33 GiB | 5.15 GiB |
| 8 x 10 | 10.19 GiB | 8.43 GiB | 16.57 GiB | 118 MiB | 1.13 GiB | 2.66 GiB | 10.31 GiB |
| 8 x 20 | 20.38 GiB | 16.86 GiB | 33.15 GiB | 237 MiB | 2.27 GiB | 5.33 GiB | 20.61 GiB |

Assumptions: every session (main agent or subagent) launches its own copy of every configured stdio server; f = fraction of (session, server) pairs where the session calls at least one tool on that server; that copy then costs a full server tree on top of the launcher; direct_pss_mib assumes every copy costs a single copy's PSS; direct_pss_mib_shared uses the measured per-copy PSS of 5 concurrent copies (shared library and binary pages split between copies), which is the better estimate for S > 1; per-server cost is the median measured server; a config with playwright/chrome-devtools-style servers costs more.


Requests the fake HTTP server saw from mcp-remote (method, path, JSON-RPC method, count): GET /mcp None x68, GET /.well-known/oauth-protected-resource/mcp None x17, GET /.well-known/oauth-protected-resource None x17, GET /.well-known/oauth-authorization-server/mcp None x17, GET /.well-known/oauth-authorization-server None x17, GET /.well-known/openid-configuration/mcp None x17, GET /mcp/.well-known/openid-configuration None x17, POST /mcp initialize x34, POST /mcp notifications/initialized x34, POST /mcp tools/list x18, POST /mcp tools/call x10

