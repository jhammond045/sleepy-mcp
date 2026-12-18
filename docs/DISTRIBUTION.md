# Distribution plan

**Verified locally.** Cargo builds the CLI from this checkout, and `cargo package` builds the packaged crate from its own file list. The Linux x86-64 and ARM64 musl artifacts were cross-targeted with stable Rust. Only x86-64 was executed. Cargo installation used an isolated root. There is no published package or release from this work. The release procedure is in [RELEASING.md](RELEASING.md).

**Reasoned proposal.** The draft tag workflow is built as follows. It has read-only repository permissions and no release step.
* **Gate.** It runs nothing until the tag matches the version of both launchers and the tests pass natively on Linux and macOS.
* **Build.** It then compiles five targets with a pinned Rust toolchain and `--locked`, and places each executable with the license in a workflow artifact.
* **Manifest.** A separate job downloads those artifacts and writes one `SHA256SUMS` manifest.
* **Actions.** All actions are pinned to commit SHAs and checkouts keep no credentials.

Before publication, the remaining steps are:
* review the package name and version;
* add native Windows tests (Windows is experimental);
* confirm executable names;
* protect `v*` tags;
* sign the manifest or attest each binary against repository, commit and workflow identity;
* compare a second clean build;
* keep any publishing permission in a job separate from builds and tests.

An unsigned checksum fetched alongside an executable detects accidental corruption but does not authenticate the publisher. Workflow ZIP downloads may need executable bits restored.

**Installer, cargo-binstall and Homebrew (added for 0.3.0, nothing published).**
* **`install.sh`** (served from GitHub Pages). It downloads `sleepy-mcp-<target>` and `SHA256SUMS` from the GitHub release (the latest, or an exact `--version`) and fails closed: nothing is installed on a missing manifest, a missing or malformed entry, a mismatch, a missing `sha256sum`/`shasum`, or a binary that does not report itself as `sleepy-mcp`. It installs by an atomic rename into `~/.local/bin` (no sudo), prints nothing on stdout (its logo goes to stderr, and only to a terminal or for `--help`), and wraps its code in functions run from the last line, so a truncated download runs nothing. Verified with `tests/test_install.py` (a fake release on 127.0.0.1, fake `uname`) under bash in POSIX mode, dash 0.5.12 and BusyBox 1.36.1 `ash` (binaries taken from Debian and Alpine images, run on Linux), and shellcheck. Not yet verified: a real macOS shell.
* **`cargo binstall sleepy-mcp`.** `[package.metadata.binstall]` in `Cargo.toml` points at the same release files (`pkg-fmt = "bin"`; Linux glibc targets get the musl build). cargo-binstall does not check `SHA256SUMS`. Not exercised: it needs a published crate and release.
* **Homebrew.** `packaging/homebrew/sleepy-mcp.rb` is a formula template for a tap, with a `test` block; no tap exists. See [its README](../packaging/homebrew/README.md).

What these do not meet from the requirements below: the manifest is not signed, so a download is checked for integrity, not authenticity.

**Requirements for any installer (review finding I2).** Keep downloads out of install hooks. A wrapper resolves only its own exact-version platform dependency, verifies it against the signed release manifest, and fails closed when it is missing or mismatched. Before publishing, exercise:
* clean installs and skipped optional dependencies;
* argv and signal propagation;
* no stdout banners;
* wheel hashes, licenses and offline startup;
* `cargo install --locked` from the packaged crate (Cargo's include list ships the Rust sources, the license, the README, the changelog and the user docs; it omits the Python fallback, the tests and the review history).

## Residual risks at the first release

The security re-check (finding 15, [REVIEW-security-fixes-r2.md](history/REVIEW-security-fixes-r2.md)) confirmed these gaps. They are accepted for 0.3.0 and documented for users:
* **No authenticity.** Nothing is signed or attested. `SHA256SUMS` detects corruption only, including in `install.sh`, which fetches it from the same release as the executable.
* **Windows is built, not tested.** The tag workflow produces a Windows artifact without any native Windows test run, and Windows lacks the cache and edit locks (see [COMPATIBILITY.md](COMPATIBILITY.md#platforms)).
* **macOS is gated.** The tag gate requires the native macOS tests. The round-2 tree passed them natively ([summary](COMPATIBILITY.md#macos-native-verification)); the release-preparation fixes are first exercised on macOS by CI.
* **Test dependencies.** Interop installs use `npm ci` with scripts disabled and integrity hashes for all 251 non-root lockfile packages. The Python SDK installs have no transitive hash lock.
* **No second build.** No clean rebuild has been compared, and the packaging tests above have not been written.

## npm proposal

Reserve the package name only after human review. A small `sleepy-mcp` package would expose a Node bin and depend on platform-specific optional packages at the exact same version. Each would contain one prebuilt executable and license. Select OS and architecture at runtime, support the Linux musl binary on both Linux libc families, and fail clearly when optional dependencies were skipped. Inherit stdio, cwd and environment, pass argv as an array, propagate status and test signal cleanup. Avoid postinstall downloads, shell interpolation and stdout banners. Document that a persistent Node wrapper costs RAM. A native install is preferable when memory is the primary concern. `npx sleepy-mcp` is a proposed interface only.

## PyPI proposal

Ship the existing fallback as a module with a thin console entry point, using Python 3.8-compatible packaging metadata. The entry point must pass `sys.argv` with its program name removed and preserve guard re-execution. Test wheel and sdist installation in fresh virtual environments. An alternative is platform wheels containing signed native executables with an exec-style shim where supported. Keep the portable fallback available, publish only after platform checks and verify wheel hashes. `uvx sleepy-mcp` is a proposed interface only.
