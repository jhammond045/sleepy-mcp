# Distribution plan

**Verified locally.** Cargo builds the CLI from this checkout, and `cargo package` builds the packaged crate from its own file list. The Linux x86-64 and ARM64 musl artifacts were cross-targeted with stable Rust. Only x86-64 was executed. Cargo installation used an isolated root. There is no published package or release from this work. The release procedure is in [RELEASING.md](RELEASING.md).

**The tag workflow** ([release.yml](../.github/workflows/release.yml)) is built as follows. Its default permissions are read-only; two jobs get more, each only what it needs, and neither runs code from the repository.
* **Gate.** It runs nothing until the tag matches the version of both launchers and the tests pass natively on Linux and macOS.
* **Build.** It then compiles five targets with a pinned Rust toolchain and `--locked`, and places each executable with the license in a workflow artifact.
* **Manifest.** A separate job downloads those artifacts and writes one `SHA256SUMS` manifest.
* **Attest.** A job holding only `id-token: write` and `attestations: write` (besides read) attests each executable and the manifest on its own with `actions/attest-build-provenance`: SLSA build provenance, signed keylessly through Sigstore's public-good instance for the workflow's OIDC identity (repository, workflow file, tag, commit). It keeps one Sigstore bundle per file and verifies each with `gh attestation verify`.
* **Draft release.** A job holding only `contents: write` verifies the checksums and every signature again, checks the tag against `Cargo.toml`, and creates a **draft** release with the twelve files (five executables, `SHA256SUMS`, six bundles). It never publishes; the maintainer checks and publishes the draft ([RELEASING.md](RELEASING.md)).
* **Dry run.** Run by hand, the workflow builds the same artifacts and never creates a release; with the `attest` input it also rehearses the signing, under an identity that names the branch, which the installer rejects.
* **Actions.** All actions are pinned to commit SHAs (`actions/attest-build-provenance` v4.2.2, which pins `actions/attest` inside) and checkouts keep no credentials.

The attest and release jobs have not run on GitHub yet: actionlint checks the workflow, and their shell steps ran locally against stand-in files and a stub `gh`. The rehearsal (`gh workflow run release.yml -f attest=true`) is their first real run.

Before publication, the remaining steps are:
* review the package name and version;
* add native Windows tests (Windows is experimental);
* confirm executable names;
* protect `v*` tags (a ruleset; the signatures name the tag);
* compare a second clean build.

A checksum fetched alongside an executable detects accidental corruption but does not authenticate the publisher; the attestation does. Workflow ZIP downloads may need executable bits restored.

**Installer, cargo-binstall and Homebrew (added for 0.3.0; the installer and the tap were published with 0.3.1).**
* **`install.sh`** (served from GitHub Pages). It downloads `sleepy-mcp-<target>` and `SHA256SUMS` from the GitHub release (the latest, or an exact `--version`) and fails closed: nothing is installed on a missing manifest, a missing or malformed entry, a mismatch, a missing `sha256sum`/`shasum`, or a binary that does not report itself as `sleepy-mcp`. When `gh` (with `gh attestation`) or `cosign` (2.4 or later) is installed, it also downloads `sleepy-mcp-<target>.sigstore.json` and verifies the attestation before the binary first runs: signed by the release workflow of `jhammond045/sleepy-mcp` for a `v*` tag, or exactly the `--version` tag. A failed check or a missing bundle installs nothing. Without a verifier it installs on the checksum and prints one line saying the signature was not checked; `SLEEPY_MCP_VERIFY=require` makes that an error, `SLEEPY_MCP_VERIFY=skip` leaves the check out. It never downloads a verifier. It installs by an atomic rename into `~/.local/bin` (no sudo), prints nothing on stdout (its logo goes to stderr, and only to a terminal or for `--help`), and wraps its code in functions run from the last line, so a truncated download runs nothing. Verified with `tests/test_install.py` (a fake release on 127.0.0.1, fake `uname`, stand-ins for `gh` and `cosign` that check a fake bundle) under bash in POSIX mode, dash 0.5.12 and BusyBox 1.36.1 `ash` (binaries taken from Debian and Alpine images, run on Linux), and shellcheck. The exact `gh` and `cosign` commands the installer runs were checked against a real public GitHub build provenance bundle (another project's, as none of ours exists yet) with gh 2.106.0, cosign 3.1.7 and cosign 2.6.6, logged out. Not yet verified: a real macOS shell, and a bundle from this repository's workflow.
* **`cargo binstall sleepy-mcp`.** `[package.metadata.binstall]` in `Cargo.toml` points at the same release files (`pkg-fmt = "bin"`; Linux glibc targets get the musl build). cargo-binstall checks neither `SHA256SUMS` nor the attestations. Not exercised: it needs a published crate and release.
* **Homebrew.** `packaging/homebrew/sleepy-mcp.rb` is the template for the formula in the `jhammond045/homebrew-tap` tap (`brew install jhammond045/tap/sleepy-mcp`), with a `test` block. After each release, fill in the version and checksums and push the formula to the tap (`Formula/sleepy-mcp.rb`). See [its README](../packaging/homebrew/README.md).

What these do not meet from the requirements below: authenticity is checked only by `install.sh` with `gh` or `cosign` present, or by hand; cargo-binstall and Homebrew check integrity at most.

**Requirements for any installer (review finding I2).** Keep downloads out of install hooks. A wrapper resolves only its own exact-version platform dependency, verifies it against the signed release manifest, and fails closed when it is missing or mismatched. Before publishing, exercise:
* clean installs and skipped optional dependencies;
* argv and signal propagation;
* no stdout banners;
* wheel hashes, licenses and offline startup;
* `cargo install --locked` from the packaged crate (Cargo's include list ships the Rust sources, the license, the README, the changelog and the user docs; it omits the Python fallback, the tests and the review history).

## Residual risks at the first release

The security re-check (finding 15, [REVIEW-security-fixes-r2.md](history/REVIEW-security-fixes-r2.md)) confirmed these gaps. They are accepted for 0.3.0 and documented for users:
* **Authenticity depends on a verifier.** Every release file is attested, but `install.sh` verifies that only when `gh` or `cosign` is installed (otherwise `SHA256SUMS`, from the same release, detects corruption only), and cargo-binstall and Homebrew never do. What a valid signature does not cover is listed in [SECURITY.md](../SECURITY.md#verifying-a-release).
* **Windows is built, not tested.** The tag workflow produces a Windows artifact without any native Windows test run, and Windows lacks the cache and edit locks (see [COMPATIBILITY.md](COMPATIBILITY.md#platforms)).
* **macOS is gated.** The tag gate requires the native macOS tests. The round-2 tree passed them natively ([summary](COMPATIBILITY.md#macos-native-verification)); the release-preparation fixes are first exercised on macOS by CI.
* **Test dependencies.** Interop installs use `npm ci` with scripts disabled and integrity hashes for all 251 non-root lockfile packages. The Python SDK installs have no transitive hash lock.
* **No second build.** No clean rebuild has been compared, and the packaging tests above have not been written.

## npm proposal

Reserve the package name only after human review. A small `sleepy-mcp` package would expose a Node bin and depend on platform-specific optional packages at the exact same version. Each would contain one prebuilt executable and license. Select OS and architecture at runtime, support the Linux musl binary on both Linux libc families, and fail clearly when optional dependencies were skipped. Inherit stdio, cwd and environment, pass argv as an array, propagate status and test signal cleanup. Avoid postinstall downloads, shell interpolation and stdout banners. Document that a persistent Node wrapper costs RAM. A native install is preferable when memory is the primary concern. `npx sleepy-mcp` is a proposed interface only.

## PyPI proposal

Ship the existing fallback as a module with a thin console entry point, using Python 3.8-compatible packaging metadata. The entry point must pass `sys.argv` with its program name removed and preserve guard re-execution. Test wheel and sdist installation in fresh virtual environments. An alternative is platform wheels containing signed native executables with an exec-style shim where supported. Keep the portable fallback available, publish only after platform checks and verify wheel hashes. `uvx sleepy-mcp` is a proposed interface only.

## npm packages (built, not yet published)

This implements the npm proposal above, with one change: the Node launcher does not stay in front of sleepy-mcp. A server that an MCP client starts through `npx` costs Node processes, which sleepy-mcp exists to avoid, so no client config written by `setup` or `wrap` names Node or the npm package.

**Packages.** [npm/build.js](../npm/build.js) turns a release's files into six packages:
* `sleepy-mcp`: the `sleepy-mcp` bin, a Node launcher ([npm/bin/sleepy-mcp.js](../npm/bin/sleepy-mcp.js)), and `lib/release.json`, which holds each platform's package, file and SHA-256. It has `optionalDependencies` on the five platform packages at exactly its own version.
* `@jhammond045/sleepy-mcp-linux-x64`, `sleepy-mcp-linux-arm64`, `sleepy-mcp-darwin-arm64`, `sleepy-mcp-darwin-x64`, `sleepy-mcp-win32-x64`: one release executable each, with `os` and `cpu` set so npm installs only the one for the computer. They have no `libc` field: the Linux builds are static and run on glibc and musl.

No package has install scripts, so `--ignore-scripts`, pnpm and Yarn installs work. The build refuses a release in which any executable lacks exactly one valid `SHA256SUMS` entry, does not match it, or is not an executable for its target (ELF, Mach-O or PE header, and the CPU). It writes nothing in that case. The same release always builds byte-identical tarballs.

**The launcher** runs on every `sleepy-mcp` command from npm:
* **The copy.** It makes `~/.local/bin/sleepy-mcp` (`SLEEPY_MCP_INSTALL_DIR`), the file `install.sh` installs, this release's executable. When that file is missing or an older sleepy-mcp, it checks the packaged executable against `release.json` and stops on any mismatch, before anything is written or run. It then writes the copy through a temporary file and one atomic rename. No sudo; nothing else is written.
* **What it leaves alone.** It keeps a newer sleepy-mcp, with a note, and the same version built another way. It refuses to replace anything that does not report itself as sleepy-mcp, a link to an older one, or a directory.
* **Running the copy.** It runs the copy with the same arguments, environment, working directory and stdio. On Node 22.15+ and 23.11+ outside Windows, `process.execve` replaces the Node process, so none stays behind; otherwise it waits for a child process, forwards SIGINT, SIGTERM, SIGHUP, SIGQUIT and SIGUSR2, and exits with the child's status or signal. `SLEEPY_MCP_NPM_NO_EXEC=1` forces the child process.
* **What sleepy-mcp inherits.** It resets the two signals Node ignores (SIGPIPE, SIGXFSZ), which would otherwise stay ignored across `execve`. It writes its messages to stderr with raw writes and never opens Node's stdio streams, which would make the shared descriptors non-blocking.
* **Why a copy.** `setup` and `wrap` record the running executable, so a client config gets the stable copy, never a path in npx's cache or in a Node version manager's directory.

**Chain of checks.** The release workflow attests each executable and `SHA256SUMS`. The [npm workflow](../.github/workflows/npm.yml) verifies those attestations for the release workflow at exactly the tag ([npm/fetch-release.sh](../npm/fetch-release.sh)) before building. The build checks `SHA256SUMS` again and bakes the SHA-256 values into `sleepy-mcp`, and the packages are published with npm provenance for the npm workflow. The launcher checks the executable against the baked value before it copies it. The launcher does not verify Sigstore signatures itself; users can check the packages' provenance with `npm audit signatures` in a project that installs them.

**Publishing** is in its own workflow (see [RELEASING.md](RELEASING.md#npm)). A `build` job with read-only permissions checks, builds, packs, smoke-tests the Linux x64 package and runs `npm publish --dry-run`. A `publish` job does the same checks and build again, and stops unless the tarballs are byte-identical to the tested ones. Only that job has `id-token: write`, and only its last step gets the `NPM_TOKEN` secret. [npm/publish.js](../npm/publish.js) publishes the platform packages before `sleepy-mcp`, and a second run skips versions already on npm with the same files.

**Verified locally (2026-12-18).**
* **Test suite.** `tests/test_npm.py`, 21 tests, offline. The packages are built from fake releases, packed with `npm pack`, served by a fake registry on 127.0.0.1, and installed with `npm install -g` and `npx` into a temporary prefix with a temporary HOME. The release executable for Linux x86-64 was the prebuilt glibc build of 0.3.0; a shell script stood in for it for the pass-through checks.
* **What it checks.** `--version`, `setup --dry-run`, an MCP handshake through the launcher. `npx … setup --yes` and `wrap` write `~/.local/bin/sleepy-mcp` into `.mcp.json`. A changed executable (in the registry or after install) installs and runs nothing. A skipped optional dependency is explained. It also covers the install directory, updating, never downgrading, and the files it refuses to replace. Arguments, stdin and stdout bytes, the environment, the working directory, exit codes, signals and process-group Ctrl-C pass through, in both run modes. The descriptors stay blocking, the signal dispositions match a direct start, and no Node process remains after `execve`.
* **Publishing and the release checks.** `publish.js` runs in order, skips and stops on the fake registry, and never uploads. `fetch-release.sh` refuses bad bundles, checksums and tags with a stand-in `gh`.
* **Runtimes.** Node 26.13.1 with npm 12.2.3 and Python 3.14, and Node 24.24.0 with npm 11.21.3 and Python 3.8.20.
* **Against the real registry.** `npm publish --dry-run` passed for all six packages, without credentials.
* **Workflow.** actionlint 1.7.12 with shellcheck 0.12.0 is clean on the workflow, and shellcheck is clean on `fetch-release.sh`.

Not verified:
* macOS and Windows;
* Node older than 22.15, where the child process is the only mode (that mode was tested by forcing it on Linux);
* Yarn and pnpm;
* the workflow on GitHub (real release bundles, provenance, a real publish).

**Residual points.**
* **Updates.** The copy is updated only when the npm launcher runs. If `~/.local/bin` comes before npm's bin directory on `PATH`, `sleepy-mcp` runs the copy directly and never updates it (`npx sleepy-mcp@latest --version` does).
* **Uninstalling.** `npm uninstall -g sleepy-mcp` leaves the copy, so wrapped configs keep working.
* **Skipped optional dependencies.** npm 12 installs the platform package even with `--global --omit=optional`; project installs honor the flag.
* **Rosetta.** An x64 Node under Rosetta gets the Intel build.
* **Node during commands.** Node is still in front of interactive commands when `execve` is unavailable (Windows, older Node), and `npx` itself waits for the command to end.
