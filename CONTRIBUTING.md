# Contributing

Thanks for helping. Bug reports, compatibility reports (a client or server you tried) and pull requests are all welcome. For a suspected vulnerability, do not open an issue: follow [SECURITY.md](SECURITY.md).

## The two launchers

sleepy-mcp ships as a Rust binary (`src/`, depending only on `serde_json` and `libc`) and a single-file Python fallback (`python/sleepy_mcp.py`, standard library only, Python 3.8+). They must behave identically and share one cache format. One set of Python test suites drives both: without `SLEEPY_MCP_BIN` they run the Python launcher, with it the Rust binary. A change to behavior goes into both launchers in the same pull request, with a test that fails before the change.

## Build

```sh
cargo build --locked                     # debug
cargo build --release --locked           # optimized, stripped
```

Rust 1.85 is the minimum supported version (`rust-version` in `Cargo.toml`). The Python launcher needs no build.

## Test gate

Every pull request must pass these, which is what CI runs on Linux and macOS with Python 3.8 and the latest Python:

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
cargo build --release --locked
export SLEEPY_MCP_BIN="$PWD/target/release/sleepy-mcp"   # with CARGO_TARGET_DIR set, use that directory
for launcher in python rust; do
  if [ "$launcher" = python ]; then bin=""; else bin="$SLEEPY_MCP_BIN"; fi
  SLEEPY_MCP_BIN="$bin" python3 tests/test_conformance.py
  SLEEPY_MCP_BIN="$bin" python3 tests/test_protocol.py
  SLEEPY_MCP_BIN="$bin" python3 tests/test_security.py
  SLEEPY_MCP_BIN="$bin" python3 tests/test_setup.py
  SLEEPY_MCP_BIN="$bin" python3 tests/test_logo.py
  SLEEPY_MCP_BIN="$bin" python3 tests/stress.py
done
python3 tests/differential.py            # needs SLEEPY_MCP_BIN: compares the two launchers
python3 tests/test_install.py            # install.sh against a fake release on 127.0.0.1
shellcheck -s sh install.sh
cargo package --list --allow-dirty       # what would go to crates.io
```

The suites use private temporary homes, caches and fake servers (`tests/peer.py`, `tests/fake_server.py`). They need no network beyond 127.0.0.1 and no credentials, and never read your real client configs. `test_setup.py` drives `setup`, `status` and `unwrap --all` against made-up configs for every supported client, with a fake `ps` (one test reads the real process list and signals only the process it started); `test_install.py` serves fake per-target executables and `SHA256SUMS` from a local HTTP server, with fake `uname` and `sysctl`. `SLEEPY_INSTALL_SH=/path/to/dash` runs the installer under another shell. `test_logo.py` runs `setup`, `status`, help and serve mode on a private pseudo-terminal: the cat's exact bytes, its timing, the terminal restored after a key or a signal, and no logo anywhere else. `test_security.py` takes a few minutes with the Python launcher.

### Optional suites

* **SDK interoperability** (needs network once for setup): see [tests/interop/README.md](tests/interop/README.md). It runs the official TypeScript and Python SDKs and several real servers through each launcher.
* **Real CLI matrix** (Linux only, opt-in): see [tests/harness/README.md](tests/harness/README.md). It runs Claude Code, Codex, Gemini CLI and pi against a loopback mock model inside bubblewrap sandboxes with private namespaces, and counts real server starts. Install the CLI versions pinned in `tests/harness/versions.json`. For a quick check of a change that touches caching or negotiation:

  ```sh
  python3 -B tests/harness/run.py --harness claude,codex,gemini,pi --server everything,dual --repeat 1
  ```

  Expected starts (cold / warm / warm with a call): 1/0/1 for every row except Gemini CLI with `everything`, which is 1/1/1.

## Code style

* **Rust:** `rustfmt` defaults and no clippy warnings. No new dependencies without a strong reason; the binary's size and memory are the product. Keep `unsafe` to the libc calls that need it.
* **Python:** standard library only, Python 3.8 syntax and APIs (check with `python3 -c "import ast; ast.parse(open('python/sleepy_mcp.py').read(), feature_version=(3, 8))"`), and the same structure and names as the Rust code where practical, so the two can be compared side by side.
* **Tests:** name the finding or behavior a test protects. Never weaken an existing test to make a change pass; fix the change, or explain in the pull request why the test was wrong.
* **The logo:** the artwork's source is `assets/logo/frames.txt`. `src/logo.rs`, the Python launcher's `FRAMES` and `install.sh`'s heredoc each embed a copy (nothing reads `assets/` at run time), and `tests/test_logo.py` fails when a copy drifts.
* **Docs:** user-visible behavior changes update the [usage reference](docs/USAGE.md), [CHANGELOG.md](CHANGELOG.md) and, for a new gap, [KNOWN-LIMITATIONS.md](docs/KNOWN-LIMITATIONS.md). When stating evidence, say whether it was run ("verified") or concluded from code ("reasoned").

## No secrets

Never commit, paste or attach real credentials, tokens, account names, private tool listings, or unredacted host configs and logs. sleepy-mcp's cache and the harness's run directories hold server output in plain text; keep them private. Replace real values with synthetic ones in tests, issues and pull requests.

## Pull requests

Keep a pull request to one change. Describe what changed and why, how you tested it (which suites, which launcher, which OS), and any behavior a user could notice. The [template](.github/pull_request_template.md) has a checklist.
