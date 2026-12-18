# sleepy-mcp

Your MCP servers nap until an agent actually needs them.

An agent host (Claude Code, Codex, Gemini CLI, Cursor, …) starts every configured stdio MCP server at the beginning of every session, only to ask it for its list of tools. sleepy-mcp sits in front of each server, answers the handshake and the listings from a small per-user cache, and starts the real server only when a request needs it, such as a tool call. Full documentation: [github.com/jhammond045/sleepy-mcp](https://github.com/jhammond045/sleepy-mcp#readme).

This npm package installs sleepy-mcp, which is a native executable, not a Node program.

## Set up your clients

Close running agent sessions first, then:

```sh
npx sleepy-mcp setup
```

`setup` finds the configs of the MCP clients on this computer (plus `./.mcp.json`), shows what it would change, and asks once before changing anything. Each wrapped entry then starts its server through sleepy-mcp. `--dry-run` only shows the plan. Undo it any time with `npx sleepy-mcp unwrap --all`.

Or install the command:

```sh
npm install -g sleepy-mcp
sleepy-mcp setup
sleepy-mcp status
```

## What runs where

The first time it runs, this package copies its executable to **`~/.local/bin/sleepy-mcp`** (or `$SLEEPY_MCP_INSTALL_DIR/sleepy-mcp`), the same file the [shell installer](https://jhammond045.github.io/sleepy-mcp/install.sh) installs. No sudo; nothing else is written. Then, every time, it runs that copy.

Your MCP client configs name that copy, never `npx` or this package: Node is not involved when an agent starts a server. That is the point: a server started through `npx` costs Node processes, which sleepy-mcp exists to avoid. Do not put `npx sleepy-mcp` in a client config yourself; run `setup`, or `wrap` (see the [usage reference](https://github.com/jhammond045/sleepy-mcp/blob/main/docs/USAGE.md)).

When you run the `sleepy-mcp` command from npm, a short Node launcher checks and runs the copy. Where Node supports it (22.15 or newer, 23.11 or newer; not on Windows), sleepy-mcp replaces the launcher's process, so no Node process stays behind. Otherwise Node waits for it, forwards signals and exits with its status. (`npx` itself also stays until the command ends.)

The executable comes from one of the optional dependencies `@jhammond045/sleepy-mcp-linux-x64`, `sleepy-mcp-linux-arm64`, `sleepy-mcp-darwin-arm64`, `sleepy-mcp-darwin-x64` or `sleepy-mcp-win32-x64`. npm installs only the one for your computer. Each holds the release executable from the [GitHub release](https://github.com/jhammond045/sleepy-mcp/releases) of the same version. The Linux builds are static, so they run with glibc or musl.

## Checks

* Before it copies anything, the launcher checks the executable's SHA-256 against the value recorded in this package when it was built from the GitHub release's `SHA256SUMS`. On any mismatch it stops and runs nothing.
* It works without install scripts (`--ignore-scripts`, pnpm, Yarn): all of the above happens when you run the command.
* It replaces `~/.local/bin/sleepy-mcp` only with a newer version, in one atomic rename, so running servers keep running. A newer sleepy-mcp already there is kept and run (with a note); so is the same version built another way. It does not replace anything that is not sleepy-mcp, a link, or a directory.
* Where the values come from: before these packages were built, the publishing workflow checked the release's `SHA256SUMS` and each file's [GitHub artifact attestation](https://github.com/jhammond045/sleepy-mcp/blob/main/docs/RELEASING.md) (signed by the repository's release workflow for exactly that tag). The packages are published from GitHub Actions with [npm provenance](https://docs.npmjs.com/generating-provenance-statements); `npm audit signatures` in a project that installs them checks it. The launcher itself checks only the SHA-256.

## Updating and removing

* **Update:** `npx sleepy-mcp@latest --version` (or `npm install -g sleepy-mcp@latest` and run `sleepy-mcp --version` once). The new version replaces `~/.local/bin/sleepy-mcp` the next time the npm command runs, and every wrapped config uses it from then on. If `~/.local/bin` comes before npm's directory on your `PATH`, `sleepy-mcp` runs the copy directly and never updates it: use `npx sleepy-mcp@latest --version`.
* **Remove:** `sleepy-mcp unwrap --all` puts your client configs back. Then delete `~/.local/bin/sleepy-mcp`, and `npm uninstall -g sleepy-mcp` if you installed it. Uninstalling the npm package alone leaves the copy, so wrapped configs keep working.

## Options

* `SLEEPY_MCP_INSTALL_DIR=/absolute/dir` installs and runs the copy there instead of `~/.local/bin`.
* `SLEEPY_MCP_NPM_NO_EXEC=1` makes the launcher run sleepy-mcp as a child process instead of replacing itself (what it always does on Windows).

## Platforms

Linux x64 and ARM64, macOS (Apple silicon and Intel), Windows x64 (experimental: built, not tested natively). On anything else the launcher stops with a message; build from source with `cargo install --locked sleepy-mcp`. Under Rosetta, an x64 Node on Apple silicon gets the Intel build.

## License

MIT
