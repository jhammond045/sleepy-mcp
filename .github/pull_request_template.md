## What and why

<!-- What does this change, and what problem does it solve? Link an issue if there is one. -->

## How it was tested

<!-- Which suites, which launcher(s), which OS and Python version. For caching or negotiation changes, the harness rows you ran. -->

## Checklist

- [ ] Behavior changes are made in **both** launchers (`src/` and `python/sleepy_mcp.py`), with a test that failed before the change.
- [ ] `cargo fmt --check`, `cargo clippy --locked --all-targets -- -D warnings` and `cargo test --locked` pass.
- [ ] `test_conformance.py`, `test_protocol.py`, `test_security.py` and `stress.py` pass for the Python launcher and with `SLEEPY_MCP_BIN` for the Rust binary; `differential.py` passes.
- [ ] No existing test was weakened.
- [ ] User-visible changes are in `CHANGELOG.md` and the docs (`docs/USAGE.md`, and `docs/KNOWN-LIMITATIONS.md` for a new gap).
- [ ] No secrets, real account names, private listings or unredacted logs in code, tests, docs or this description.
