# Releasing

The maintainer's checklist. CI never publishes anything: a tag makes the release workflow build, sign and attach everything to a **draft** release, and every step that makes something public below is done by hand, in this order. Commands assume a clean checkout of `main` and the GitHub CLI (`gh`) logged in as the maintainer.

## Before the first release (once)

1. **Crate name.** `cargo search sleepy-mcp` must not show a crate named exactly `sleepy-mcp`. If it does, pick a new name everywhere before going further.
2. **crates.io token.** Create an API token on crates.io limited to *publish-new* and *publish-update* (and, after the first publish, to this crate), then `cargo login`.
3. **Repository settings that work while private:**
   * *Actions → General:* allow only GitHub-owned actions plus `dtolnay/rust-toolchain` and `astral-sh/setup-uv`; set the default workflow permissions to read-only; require approval for workflows from fork pull requests. Signing needs nothing more: `actions/attest-build-provenance` (and the `actions/attest` it wraps) is GitHub-owned, no secret is involved, and the release workflow grants `id-token: write`, `attestations: write` and `contents: write` per job, which a read-only default does not block.
   * *Advanced Security:* enable Dependabot alerts and security updates. Version updates come from `.github/dependabot.yml` once it is on the default branch.
4. **Settings that GitHub Free offers only on public repositories** (with a paid plan, do them now; otherwise do them in the first minutes after making the repository public, before announcing it):
   * *Private vulnerability reporting* (Advanced Security → Private vulnerability reporting → Enable). [SECURITY.md](../SECURITY.md) tells reporters to use it.
   * *A ruleset for `main`:* require a pull request, require the CI checks to pass (the `test (…)`, `cross`, `msrv` and `sdk` jobs of `ci.yml`), block force pushes and deletion.
   * *A ruleset for tags `v*`:* only maintainers may create them; block updates and deletion. The signatures name the tag, and this ruleset is what makes "built for `vX.Y.Z`" mean one commit. It also means a pushed tag is final: see [what to do when a tag run fails](#when-a-tag-run-fails).
   * *Optional, release immutability* (Settings → General, *Releases*): once a release is published, its files and tag cannot change, and GitHub adds its own release attestation (`gh release verify vX.Y.Z`). Drafts stay editable, so the steps below work the same with it.
5. **The repository must be public before the first tag (and before a signing rehearsal).** On GitHub Free, artifact attestations work only in public repositories, so in a private one the `attest` job fails. Do the checks of [step 6](#6-first-release-only-check-the-public-repository) first if it is still private.
6. **First CI run.** Push `main` and wait for `ci` to pass on Linux and macOS. This is the first macOS run of the release-preparation fixes; if a macOS job fails, compare it with the native report summarized in [COMPATIBILITY.md](COMPATIBILITY.md#macos-native-verification) before changing anything.
7. **Optional.** A `CODE_OF_CONDUCT.md` needs a private contact address for reports; add one if you want it (the Contributor Covenant is the usual choice).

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
* Rehearse the release workflow on `main`, because a pushed tag cannot be taken back:

  ```sh
  gh workflow run release.yml --ref main -f attest=true
  gh run list --workflow release.yml --limit 1      # then: gh run watch RUN_ID
  ```

  This dry run runs the gate's tests, builds the five executables, writes `SHA256SUMS`, and signs and verifies each file like a tag run. It never creates a release. Its attestations name `refs/heads/main`, so the installer and the commands in step 3 reject them. Without `-f attest=true` it signs nothing.

### 2. Tag

```sh
git tag -a vX.Y.Z -m "sleepy-mcp X.Y.Z"      # or -s to sign the tag
git push origin vX.Y.Z
```

The [release workflow](../.github/workflows/release.yml) runs for tags `v*.*.*`. It:

1. **verifies** that the tag equals the version in `Cargo.toml` and in the Python launcher, and runs the unit tests and the conformance, protocol, security and differential suites for both launchers on Linux and macOS;
2. **builds** five executables with Rust 1.100.1 and `--locked`, each uploaded as a workflow artifact together with `LICENSE`:

   | Artifact | Platform |
   | --- | --- |
   | `sleepy-mcp-x86_64-unknown-linux-musl` | Linux x86-64, static |
   | `sleepy-mcp-aarch64-unknown-linux-musl` | Linux ARM64, static (cross-built, not run in CI) |
   | `sleepy-mcp-aarch64-apple-darwin` | macOS, Apple silicon |
   | `sleepy-mcp-x86_64-apple-darwin` | macOS, Intel |
   | `sleepy-mcp-x86_64-pc-windows-msvc.exe` | Windows x86-64, **experimental**, never run natively |

3. writes **`SHA256SUMS`** for the five executables in a separate job;
4. **attests** each of those six files in its own step with `actions/attest-build-provenance`: an [SLSA build provenance](https://slsa.dev/spec/v1.0/provenance) statement, signed through Sigstore's public-good instance with a short-lived certificate issued for this run's GitHub OIDC identity (no key, no secret). The certificate names the repository, the workflow file, the tag and the commit. The job keeps one Sigstore bundle per file (`FILE.sigstore.json`), checks each with `gh attestation verify`, and the attestations are also stored in the repository. Only this job may request an OIDC token and write attestations;
5. **creates a draft release** `vX.Y.Z`: it checks the checksums and every signature again, the tag against `Cargo.toml`, takes the notes from this version's `CHANGELOG.md` entry, adds install and verification instructions, and uploads twelve files: the five executables, `SHA256SUMS`, and a `.sigstore.json` bundle for each of those six. A version with a hyphen (`X.Y.Z-rc.1`) becomes a prerelease. Only this job may write repository contents, and it refuses to run if a release for the tag exists (draft or published).

Neither of the last two jobs runs code from the repository. Nothing is published: the draft is visible only to maintainers until step 4.

#### When a tag run fails

The tag ruleset blocks moving or deleting a `v*` tag, so a tag is final once pushed:

* **A transient failure** (a runner, the network, Sigstore): re-run the failed jobs, `gh run rerun RUN_ID --failed`. A re-run uses the same commit and artifacts and signs again.
* **A bug in the workflow or the code:** a re-run uses the workflow and code of the tagged commit, so it fails again. Fix it on `main` and release `X.Y.(Z+1)`; leave the broken tag without a release and say so in the next changelog entry.
* **A wrong draft:** delete it with `gh release delete vX.Y.Z` (never `--cleanup-tag`, which would try to delete the tag) and re-run the `release` job of the same run. A published release is never replaced.

### 3. Verify the draft

From a clean directory, with the draft's files (drafts can be downloaded only by maintainers):

```sh
mkdir release && cd release
gh release download vX.Y.Z                # twelve files
ls | wc -l                                # 12
sha256sum -c SHA256SUMS                   # macOS: shasum -a 256 -c SHA256SUMS
id=https://github.com/jhammond045/sleepy-mcp/.github/workflows/release.yml@refs/tags/vX.Y.Z
for f in SHA256SUMS $(awk '{print $2}' SHA256SUMS); do
  gh attestation verify "$f" --bundle "$f.sigstore.json" --repo jhammond045/sleepy-mcp \
    --cert-identity "$id" --source-ref refs/tags/vX.Y.Z --deny-self-hosted-runners \
    || echo "NOT VERIFIED: $f"
done
gh attestation verify sleepy-mcp-x86_64-unknown-linux-musl --repo jhammond045/sleepy-mcp   # online, from the repository's attestations
chmod +x $(awk '{print $2}' SHA256SUMS)   # downloads drop the executable bit
./sleepy-mcp-x86_64-unknown-linux-musl --version   # the one for this machine
file sleepy-mcp-*-linux-musl              # "static" for both Linux builds
```

Every `gh attestation verify` must succeed with no `NOT VERIFIED` line. `--bundle` checks against the downloaded bundle, `--cert-identity` requires the release workflow of this repository at this tag, and `--source-ref` the tag itself. The command needs network access to Sigstore's trust root and no login. With `cosign` (2.4 or later; add `--new-bundle-format` before 3.0) the same check is:

```sh
cosign verify-blob-attestation --bundle sleepy-mcp-x86_64-unknown-linux-musl.sigstore.json \
  --type https://slsa.dev/provenance/v1 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity "$id" sleepy-mcp-x86_64-unknown-linux-musl
```

`SHA256SUMS` on its own detects a corrupted download; it comes from the same run as the binaries. The attestations are what tie each file to this repository's workflow at this tag.

### 4. Publish the release

Read the draft's notes (`gh release view vX.Y.Z`): this version's changelog entry (its heading must carry the release date, not `unreleased`), then the install and verification lines the workflow added. Edit them with `gh release edit vX.Y.Z --notes-file notes.md` if needed, and check the macOS notes below.

Keep the asset names exactly as built: `install.sh`, the `cargo binstall` metadata in `Cargo.toml` and the Homebrew template all build URLs from `sleepy-mcp-<target>` and read `SHA256SUMS` in `sha256sum`'s format (`HASH  NAME`), and the installer fetches `sleepy-mcp-<target>.sigstore.json` beside the binary. Then publish the draft as a full release, not a prerelease:

```sh
gh release edit vX.Y.Z --draft=false --latest
```

The installer and `cargo binstall` without a version use `releases/latest/download/`, which GitHub serves only from the newest published release that is not a draft or a prerelease. Until then the installer reports `could not download .../SHA256SUMS: no network, or no such release`. A prerelease is installable only by version: `sh install.sh --version vX.Y.Z-rc.1`.

Then check the live path from a clean directory. With `gh` or `cosign` installed, `SLEEPY_MCP_VERIFY=require` makes the installer check the signature, and fail if it cannot:

```sh
d=$(mktemp -d)
curl -fsSL https://jhammond045.github.io/sleepy-mcp/install.sh | SLEEPY_MCP_VERIFY=require SLEEPY_MCP_INSTALL_DIR="$d" sh -s -- --no-setup
"$d/sleepy-mcp" --version                  # sleepy-mcp X.Y.Z
rm -r "$d"
```

The installer should say that `gh` (or `cosign`) verified the signature.

#### macOS notes

The executables are not notarized. What happens depends on how a file arrived:

* **curl, `install.sh`, `cargo binstall`, Homebrew:** these do not set the `com.apple.quarantine` attribute, so Gatekeeper does not check the file and it runs.
* **A web browser (or AirDrop, Mail, Messages):** the file is quarantined and macOS refuses to open it ("cannot be opened because the developer cannot be verified"). After checking its SHA-256 or its attestation, the user can clear the attribute: `xattr -d com.apple.quarantine ./sleepy-mcp-aarch64-apple-darwin`.
* **Apple silicon** runs only signed code, but an ad-hoc signature is enough, and the Rust toolchain's linker adds one (this is Apple code signing, unrelated to the Sigstore attestations). Before publishing, check on a Mac that it survived: `codesign -dv sleepy-mcp-aarch64-apple-darwin` should report `Signature=adhoc`, and the file should run after `chmod +x`.
* **Rosetta:** a shell running under Rosetta reports `x86_64`. `install.sh` detects that (`sysctl.proc_translated`) and installs the native Apple silicon build.

### 5. crates.io

From the tagged commit with a clean working tree:

```sh
git status --short                        # must be empty
cargo publish
cargo install --locked sleepy-mcp --root "$(mktemp -d)"   # then run its bin/sleepy-mcp --version
```

A published version cannot be replaced, only yanked (`cargo yank --version X.Y.Z`).

### 6. First release only: check the public repository

The repository must already be public when the tag is pushed ([before the first release](#before-the-first-release-once), item 5); if it is not, make it public first (Settings → General → Danger Zone → Change visibility → Public). Before announcing:

* finish step 4 of the first-release list (private vulnerability reporting, rulesets) if your plan did not allow it earlier;
* check that the README renders and its links work, the issue templates appear under *New issue*, and *Report a vulnerability* appears under *Security*;
* check that Dependabot has started (Insights → Dependency graph → Dependabot).

## Afterwards

* Dependabot proposes grouped updates weekly for the pinned actions and Cargo dependencies. Review them like any change: for an action, read the diff between the two pinned commits. For `actions/attest-build-provenance`, that includes the `actions/attest` commit it pins inside; rehearse a signing change with `gh workflow run release.yml --ref main -f attest=true` before the next tag.
* The real-CLI matrix workflow (`harness.yml`) is a disabled draft. It runs only when the repository variable `SLEEPY_HARNESS_ENABLED` is `true`; validate it on a disposable runner before enabling its schedule.
* Before adding any publishing step to a workflow (a registry, a tap), read [DISTRIBUTION.md](DISTRIBUTION.md): put it in its own job after `attest`, with only the permission it needs, and publish only files that job has verified.

## npm

`npm install -g sleepy-mcp` and `npx sleepy-mcp setup` install six packages built from a release's own files: `sleepy-mcp` (the Node launcher in [npm/](../npm/)) and `@jhammond045/sleepy-mcp-linux-x64`, `sleepy-mcp-linux-arm64`, `sleepy-mcp-darwin-arm64`, `sleepy-mcp-darwin-x64` and `sleepy-mcp-win32-x64` (one executable each). The [npm workflow](../.github/workflows/npm.yml) publishes them when a GitHub release is **published**. It is the exception to "CI never publishes anything" above: publishing the draft in step 4 also puts that version on npm a few minutes later; a prerelease goes to the `next` dist-tag, not `latest`. Both of its jobs download the published release and check it like step 3 (`SHA256SUMS`, and every attestation for the release workflow at exactly that tag) before building. Only the second job can publish, and only tarballs byte-identical to the ones the first job tested.

### Before the first npm release (once)

1. **npm account** with two-factor authentication. On 2026-12-18 the registry had no package `sleepy-mcp`, no `@jhammond045/sleepy-mcp-*` packages. The `@jhammond045` scope is the owner's npm username or organization.
2. **The `@jhammond045` scope.** It exists when the npm username is `jhammond045`, or create an organization with that name (npmjs.com → *Add Organization*, free plan for public packages). Usernames and organization names share one namespace, so only one of the two can exist. The scope keeps anyone else from publishing the platform package names.
3. **A granular access token** (npmjs.com → *Access Tokens* → *Generate New Token*): *Read and write* on packages, for all packages (the first publish creates them; afterwards narrow it to `sleepy-mcp` and the `@jhammond045` scope), no organization permissions. CI cannot answer a two-factor prompt, so if npm offers it, allow the token to publish without one. npm limits how long a token that can publish lives (90 days at most when this was written): note when to renew it.
4. **The repository secret `NPM_TOKEN`:** `gh secret set NPM_TOKEN` and paste the token. The workflow passes it to its last step only. Nothing else is needed in *Actions → General*: it uses only `actions/checkout` and `actions/setup-node`, which are GitHub-owned.

### Each release

After step 4, follow the run, then check what npm serves:

```sh
gh run list --workflow npm.yml --limit 1          # then: gh run watch RUN_ID
npm view sleepy-mcp@X.Y.Z optionalDependencies dist-tags dist.attestations
d=$(mktemp -d)
HOME="$d" npx --yes sleepy-mcp@X.Y.Z --version    # sleepy-mcp X.Y.Z, and it installs $d/.local/bin/sleepy-mcp
cmp "$d/.local/bin/sleepy-mcp" path/to/release/sleepy-mcp-x86_64-unknown-linux-musl   # Linux x86-64: the file checked in step 3
rm -rf "$d"
```

When the run fails:

* **Before anything was published** (the checks, the build, the smoke test or the dry run): fix the cause and run it again by hand, `gh workflow run npm.yml --ref main -f tag=vX.Y.Z`. Run by hand, the packaging (`npm/`) comes from the branch you name and the executables from the release, checked the same way. This is also how to publish a release whose tag predates `npm/`.
* **The tarballs differ between the two jobs** (a new Node or npm between them): run it again.
* **Part of it was published** (npm or the network failed in between): run it again. Versions already on npm with the same files are skipped, and a version on npm with different files stops the run.
* A published npm version cannot be replaced. `npm deprecate sleepy-mcp@X.Y.Z "reason"` warns everyone who installs it; `npm unpublish` works only for 72 hours and the version number can never be used again.

The workflow has not run on GitHub yet: actionlint and shellcheck check it, and `python3 tests/test_npm.py` builds, packs and installs the packages offline against a fake registry. Its first real run is the first release published after it lands.
