# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub's private vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability**. Do not open a public issue, discussion or pull request for a suspected vulnerability.

Include the launcher (Rust binary or Python script) and its `--version`, the operating system, the host (client) and server involved, and the smallest command, config or wire trace that reproduces the problem. Replace real credentials, account names and private listings with synthetic values. The maintainer will acknowledge the report, agree on a fix and a disclosure date with you, and credit you unless you prefer otherwise.

Maintainer note: private vulnerability reporting must be enabled in the repository settings (Settings → Code security) before the repository is published.

## Supported versions

Only the latest 0.3.x release receives fixes. 0.3.0 is the first public release.

## Threat model in short

sleepy-mcp is a stdio proxy that the MCP host starts in place of a server. It runs with the user's permissions and inherits the user's environment. It is **not a sandbox**: the server it starts can do anything the user can. The full model is in [docs/THREAT-MODEL.md](docs/THREAT-MODEL.md).

What it defends:

* **The configuration it runs.** Named servers come only from `--config`, `SLEEPY_MCP_CONFIG` or `~/.config/sleepy-mcp/servers.json`. A file in the project directory is never picked up, a home directory that is not absolute selects nothing, and manifest launches skip relative `PATH` entries.
* **The cache.** It lives in a private 0700 directory owned by the user and is opened through a directory handle. Linked, shared and foreign-owned directories and files are refused. Entries are keyed by everything sleepy-mcp can see that selects an account (see the limits below), never persist resource listings that a server marks private, keep a public one no longer than the server's own lifetime, and stay separated by protocol era and executable identity. The directory's size and file quotas hold after every write.
* **The host session.** Per-frame, per-batch and per-session byte budgets, bounded queues and deadlines apply, charged for what is actually retained and written. IDs are matched exactly. Server output reaches logs only with control characters escaped, and the model only sees fixed failure text unless `--stderr-tail` is set.
* **Config edits.** `wrap --in-place` and `unwrap --in-place` take an exclusive lock and keep a private backup beside the edited file. They refuse to write if the file changed meanwhile or would lose its owner or mode, and they only undo entries they generated, with values the launcher itself accepts.
* **Processes.** Each server runs in its own process group under a supervisor that ends the group when the server or the launcher exits. Without a supervisor, a watchdog does this, and a warning says so.

## Known limits

* **The cache key cannot see ambient credentials.** The key covers the resolved argv, the executable's identity (and an interpreter's script), the working directory, explicit `--env` and manifest `env` values, the variables named with `--cache-key-env`, and the client profile. A token in a file, a keychain, a browser session or an unlisted environment variable is invisible to it. A server that lists different tools or prompts per account without one of those inputs changing will be served the previous account's listing. Use `--cache-key-env` for every variable that selects an account, or use `--no-cache` for such servers.
* **Tool, prompt and discovery listings are reused even when the server says `private` or `ttlMs: 0`.** This is what keeps sessions lazy. They are reused only within the key above, in a single user's private cache.
* **Only an interpreter's script is in the identity.** Modules it loads by option (`--require`, `-r`, `-I`), packages it resolves and scripts behind `npx`, `uvx` or a wrapper are not, and an interpreter command line with too many unknown options is never reused.
* **Cached listings and instructions are plaintext.** Hashing protects only the key inputs, and guessable values can be recovered offline.
* **Supervision is best effort.** It cannot cover processes that leave the server's process group, a supervisor killed on its own, or uninterruptible kernel waits. In the degraded watchdog mode, a narrow PID-reuse window remains after the launcher dies.
* **Windows is experimental.** No cache or edit locks are taken there, and process cleanup, batch-shim argument handling and file ACLs are unverified (see [COMPATIBILITY.md](docs/COMPATIBILITY.md)).
* **A failed cache write can cross a server upgrade (accepted).** Under abnormal cache-lock contention a stale tool listing can outlive a server upgrade. Calls are always live. See [docs/KNOWN-LIMITATIONS.md](docs/KNOWN-LIMITATIONS.md#a-stale-listing-can-survive-a-server-upgrade-under-lock-contention-accepted) for the conditions and `sleepy-mcp forget NAME` / `--no-cache` as mitigations.
* **macOS was verified natively on the round-2 tree.** The small fixes made during release preparation ran on Linux only (see [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md#macos-native-verification)).
* **Releases are not signed or attested yet** (see [docs/DISTRIBUTION.md](docs/DISTRIBUTION.md)).
