# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub's private vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability**. Do not open a public issue, discussion or pull request for a suspected vulnerability.

Include the launcher (Rust binary or Python script) and its `--version`, the operating system, the host (client) and server involved, and the smallest command, config or wire trace that reproduces the problem. Replace real credentials, account names and private listings with synthetic values. The maintainer will acknowledge the report, agree on a fix and a disclosure date with you, and credit you unless you prefer otherwise.

Maintainer note: private vulnerability reporting must be enabled in the repository settings (Settings → Code security) before the repository is published.

## Supported versions

Only the latest 0.3.x release receives fixes. 0.3.0 is the first public release.

## Verifying a release

**What is signed.** The six files of every GitHub release from 0.3.0 on: the five executables (`sleepy-mcp-<target>`) and `SHA256SUMS`. Each has a [GitHub artifact attestation](https://docs.github.com/en/actions/security-guides/using-artifact-attestations-to-establish-provenance-for-builds): an [SLSA build provenance](https://slsa.dev/spec/v1.0/provenance) statement naming the file's SHA-256, signed through [Sigstore](https://www.sigstore.dev/)'s public-good instance by the [release workflow](.github/workflows/release.yml) while it ran for the release's tag. There is no long-lived signing key: Sigstore's certificate authority (Fulcio) issues a short-lived certificate for the workflow run's GitHub OIDC token, and the signature is recorded in Sigstore's public transparency log (Rekor). The release carries one Sigstore bundle per file (`<file>.sigstore.json`: signature, certificate and log proof), and the same attestations are stored in the repository.

**How to verify.** `install.sh` does it on its own when the GitHub CLI (`gh`) or `cosign` is installed, before it runs the downloaded file. It never downloads a verifier: without one it installs on the checksum alone and says so in one line. `SLEEPY_MCP_VERIFY=require` makes it refuse to install without a passing check, `SLEEPY_MCP_VERIFY=skip` leaves the check out. By hand, beside the downloaded file and its bundle:

```sh
gh attestation verify sleepy-mcp-x86_64-unknown-linux-musl \
  --bundle sleepy-mcp-x86_64-unknown-linux-musl.sigstore.json --repo jhammond045/sleepy-mcp \
  --cert-identity https://github.com/jhammond045/sleepy-mcp/.github/workflows/release.yml@refs/tags/vX.Y.Z

cosign verify-blob-attestation --bundle sleepy-mcp-x86_64-unknown-linux-musl.sigstore.json \
  --type https://slsa.dev/provenance/v1 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity https://github.com/jhammond045/sleepy-mcp/.github/workflows/release.yml@refs/tags/vX.Y.Z \
  sleepy-mcp-x86_64-unknown-linux-musl       # cosign 2.4 to 2.x: add --new-bundle-format
```

Both need network access to fetch Sigstore's trust root, and neither needs a login. `gh attestation verify FILE --repo jhammond045/sleepy-mcp` without `--bundle` checks the attestations stored in the repository instead. `--repo` alone accepts anything this repository's workflows signed; `--cert-identity` as above narrows it to the release workflow at one tag. The installer requires the release workflow at a `v*` tag, and the exact tag when `--version` names one. `SHA256SUMS` is signed too, so a verified `SHA256SUMS` vouches for every file it lists.

**What the trust rests on.** Sigstore's public-good certificate authority and transparency log, GitHub's Actions OIDC issuer (`https://token.actions.githubusercontent.com`), and the identity in the certificate: the workflow file `.github/workflows/release.yml` of `jhammond045/sleepy-mcp`, run for a `v*` tag on a GitHub-hosted runner. A repository ruleset lets only maintainers create `v*` tags and forbids moving or deleting them, so the tag in a valid signature names one commit.

**What it does not protect against.**

* **A compromised maintainer account or tagged source.** Whoever can push a `v*` tag gets valid signatures for whatever that commit builds. The attestation proves where and from what a file was built, not that the code is benign.
* **Compromised build inputs or infrastructure:** a dependency in `Cargo.lock`, the Rust toolchain, a pinned action, GitHub Actions or its runners, or Sigstore itself.
* **An older genuine release served as the latest.** Without `--version`, the installer accepts a signature for any `v*` tag, so an attacker who controls the download could serve an older signed release. The installer prints the version it installed; pin `--version` to rule this out.
* **A renamed or re-registered repository or owner** when checking offline with `--bundle`: the names are compared with the ones recorded at signing. Checking without `--bundle` asks GitHub for the repository that has the name now.
* **Downloads whose signature nobody checks.** `install.sh` without `gh` or `cosign` (it checks the checksum only), `cargo binstall`, the Homebrew formula and manual downloads check no signature unless you run the commands above. `install.sh` itself is served from GitHub Pages over HTTPS and is not signed: read it before running it if that matters to you. The crates.io package is built from source on your machine and is not covered.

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
* **A signature is checked only where a verifier runs.** Releases are signed (see [Verifying a release](#verifying-a-release)), but `install.sh` checks the signature only when `gh` or `cosign` is installed, and `cargo binstall` and Homebrew never do (see [docs/DISTRIBUTION.md](docs/DISTRIBUTION.md)).
