# Releasing

The maintainer's checklist. CI never publishes anything: every step that makes something public below is done by hand, in this order. Commands assume a clean checkout of `main` and the GitHub CLI (`gh`) logged in as the maintainer.

## Before the first release (once)

1. **Crate name.** `cargo search sleepy-mcp` must not show a crate named exactly `sleepy-mcp`. If it does, pick a new name everywhere before going further.
2. **crates.io token.** Create an API token on crates.io limited to *publish-new* and *publish-update* (and, after the first publish, to this crate), then `cargo login`.
3. **Repository settings that work while private:**
   * *Actions → General:* allow only GitHub-owned actions plus `dtolnay/rust-toolchain` and `astral-sh/setup-uv`; set the default workflow permissions to read-only; require approval for workflows from fork pull requests.
   * *Advanced Security:* enable Dependabot alerts and security updates. Version updates come from `.github/dependabot.yml` once it is on the default branch.
4. **Settings that GitHub Free offers only on public repositories** (with a paid plan, do them now; otherwise do them in the first minutes after making the repository public, before announcing it):
   * *Private vulnerability reporting* (Advanced Security → Private vulnerability reporting → Enable). [SECURITY.md](../SECURITY.md) tells reporters to use it.
   * *A ruleset for `main`:* require a pull request, require the CI checks to pass (the `test (…)`, `cross`, `msrv` and `sdk` jobs of `ci.yml`), block force pushes and deletion.
   * *A ruleset for tags `v*`:* only maintainers may create them; block updates and deletion.
5. **First CI run.** Push `main` and wait for `ci` to pass on Linux and macOS. This is the first macOS run of the release-preparation fixes; if a macOS job fails, compare it with the native report summarized in [COMPATIBILITY.md](COMPATIBILITY.md#macos-native-verification) before changing anything.
6. **Optional.** A `CODE_OF_CONDUCT.md` needs a private contact address for reports; add one if you want it (the Contributor Covenant is the usual choice).

## Each release

### 1. Prepare

```sh
# Bump the version in both launchers (they must agree; the release workflow checks the tag against both).
$EDITOR Cargo.toml                 # version = "X.Y.Z"
$EDITOR python/sleepy_mcp.py       # VERSION = "X.Y.Z"
cargo update --workspace           # records the new version in Cargo.lock, nothing else
cargo run --quiet -- --version && python3 python/sleepy_mcp.py --version
```

* In [CHANGELOG.md](../CHANGELOG.md), replace `unreleased` with the release date, and keep the entry short: what users get, what changed for them, known limitations.
* Run the test gate from [CONTRIBUTING.md](../CONTRIBUTING.md) (both launchers). For changes to caching or negotiation, also run the real-CLI matrix once.
* Check the crate contents and a dry-run publish:

  ```sh
  cargo package --list          # only src/, Cargo.*, LICENSE, README, CHANGELOG, SECURITY and docs/*.md
  cargo publish --dry-run
  ```

* Check the installer: `shellcheck -s sh install.sh` and `python3 tests/test_install.py` (both are in the test gate). The Pages workflow publishes `install.sh` from `main` to https://jhammond045.github.io/sleepy-mcp/install.sh, so a change to it goes live when it is merged, before any release.

* Commit, push, and wait for `ci` to pass.

### 2. Tag

```sh
git tag -a vX.Y.Z -m "sleepy-mcp X.Y.Z"      # or -s to sign the tag
git push origin vX.Y.Z
```

The [release workflow](../.github/workflows/release.yml) runs only for `v*` tag pushes. It:

1. **verifies** that the tag equals the version in `Cargo.toml` and in the Python launcher, and runs the unit tests and the conformance, protocol, security and differential suites for both launchers on Linux and macOS;
2. **builds** five executables with Rust 1.100.1 and `--locked`, each uploaded as a workflow artifact together with `LICENSE`:

   | Artifact | Platform |
   | --- | --- |
   | `sleepy-mcp-x86_64-unknown-linux-musl` | Linux x86-64, static |
   | `sleepy-mcp-aarch64-unknown-linux-musl` | Linux ARM64, static (cross-built, not run in CI) |
   | `sleepy-mcp-aarch64-apple-darwin` | macOS, Apple silicon |
   | `sleepy-mcp-x86_64-apple-darwin` | macOS, Intel |
   | `sleepy-mcp-x86_64-pc-windows-msvc.exe` | Windows x86-64, **experimental**, never run natively |

3. writes **`SHA256SUMS`** for the five executables in a separate job, as its own artifact.

It has read-only permissions and no secrets, and creates no release.

### 3. Download and verify

```sh
run=$(gh run list --workflow release.yml --json databaseId,headBranch,conclusion \
      --jq '[.[] | select(.headBranch == "vX.Y.Z" and .conclusion == "success")][0].databaseId')
gh run download "$run" --dir artifacts
mkdir release
cp artifacts/sleepy-mcp-*/sleepy-mcp-* artifacts/SHA256SUMS/SHA256SUMS release/
cd release
sha256sum -c SHA256SUMS                   # macOS: shasum -a 256 -c SHA256SUMS
chmod +x sleepy-mcp-*                     # workflow artifacts are zip files and drop the executable bit
./sleepy-mcp-x86_64-unknown-linux-musl --version   # the one for this machine
file sleepy-mcp-*-linux-musl              # "static" for both Linux builds
```

`SHA256SUMS` detects a corrupted download. It is not a signature: it comes from the same workflow run as the binaries.

### 4. GitHub release

Create it as a draft, check it, then publish it. From the `release` directory of step 3:

```sh
awk '/^## /{if (found) exit; if ($2 == "X.Y.Z") found=1} found' ../CHANGELOG.md > notes.md   # this version's entry
gh release create vX.Y.Z --draft --verify-tag --title "sleepy-mcp X.Y.Z" --notes-file notes.md \
  sleepy-mcp-x86_64-unknown-linux-musl sleepy-mcp-aarch64-unknown-linux-musl \
  sleepy-mcp-aarch64-apple-darwin sleepy-mcp-x86_64-apple-darwin \
  sleepy-mcp-x86_64-pc-windows-msvc.exe SHA256SUMS
gh release view vX.Y.Z --json assets --jq '.assets[].name'   # the six names above, exactly
```

Keep the asset names exactly as built: `install.sh`, the `cargo binstall` metadata in `Cargo.toml` and the Homebrew template all build URLs from `sleepy-mcp-<target>` and read `SHA256SUMS` in `sha256sum`'s format (`HASH  NAME`).

Add to the notes: how to install (`curl -fsSL https://jhammond045.github.io/sleepy-mcp/install.sh | sh`) and verify by hand (`sha256sum -c SHA256SUMS --ignore-missing`), that the binaries are not signed, that the Windows build is experimental, and the macOS notes below. Then publish the draft as a full release, not a prerelease:

```sh
gh release edit vX.Y.Z --draft=false --latest
```

The installer and `cargo binstall` without a version use `releases/latest/download/`, which GitHub serves only from the newest published release that is not a draft or a prerelease. Until then the installer reports `could not download .../SHA256SUMS: no network, or no such release`. A prerelease is installable only by version: `sh install.sh --version vX.Y.Z-rc.1`.

Then check the live path from a clean directory:

```sh
d=$(mktemp -d)
curl -fsSL https://jhammond045.github.io/sleepy-mcp/install.sh | SLEEPY_MCP_INSTALL_DIR="$d" sh -s -- --no-setup
"$d/sleepy-mcp" --version                  # sleepy-mcp X.Y.Z
rm -r "$d"
```

#### macOS notes

The executables are not notarized. What happens depends on how a file arrived:

* **curl, `install.sh`, `cargo binstall`, Homebrew:** these do not set the `com.apple.quarantine` attribute, so Gatekeeper does not check the file and it runs.
* **A web browser (or AirDrop, Mail, Messages):** the file is quarantined and macOS refuses to open it ("cannot be opened because the developer cannot be verified"). After checking its SHA-256, the user can clear the attribute: `xattr -d com.apple.quarantine ./sleepy-mcp-aarch64-apple-darwin`.
* **Apple silicon** runs only signed code, but an ad-hoc signature is enough, and the Rust toolchain's linker adds one. Before publishing, check on a Mac that it survived: `codesign -dv sleepy-mcp-aarch64-apple-darwin` should report `Signature=adhoc`, and the file should run after `chmod +x`.
* **Rosetta:** a shell running under Rosetta reports `x86_64`. `install.sh` detects that (`sysctl.proc_translated`) and installs the native Apple silicon build.

### 5. crates.io

From the tagged commit with a clean working tree:

```sh
git status --short                        # must be empty
cargo publish
cargo install --locked sleepy-mcp --root "$(mktemp -d)"   # then run its bin/sleepy-mcp --version
```

A published version cannot be replaced, only yanked (`cargo yank --version X.Y.Z`).

### 6. Make the repository public (first release only, last step)

Settings → General → Danger Zone → Change visibility → Public. Then, before announcing:

* finish step 4 of the first-release list (private vulnerability reporting, rulesets) if your plan did not allow it earlier;
* check that the README renders and its links work, the issue templates appear under *New issue*, and *Report a vulnerability* appears under *Security*;
* check that Dependabot has started (Insights → Dependency graph → Dependabot).

## Afterwards

* Dependabot proposes grouped updates weekly for the pinned actions and Cargo dependencies. Review them like any change: for an action, read the diff between the two pinned commits.
* The real-CLI matrix workflow (`harness.yml`) is a disabled draft. It runs only when the repository variable `SLEEPY_HARNESS_ENABLED` is `true`; validate it on a disposable runner before enabling its schedule.
* Before adding any publishing step to a workflow, read [DISTRIBUTION.md](DISTRIBUTION.md): sign or attest the artifacts first, and keep a publishing permission in its own job.
