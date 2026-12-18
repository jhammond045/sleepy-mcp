# Homebrew formula (template)

`sleepy-mcp.rb` is the template for the formula in the `jhammond045/homebrew-tap` tap
(`brew install jhammond045/tap/sleepy-mcp`). It is not in homebrew-core. The crate's `include`
list keeps this directory out of the crates.io package. The published formula has no `version`
line (Homebrew reads it from the URL) and a two-line header comment instead of this template's.

The formula installs the release's prebuilt executable as is: the same files `install.sh` and
`cargo binstall` download (`sleepy-mcp-<target>`, no archive). It picks the file with
`on_macos`/`on_linux` and `on_arm`/`on_intel`; Linux gets the static musl build.

## Fill it in for a release

After the release is published (see [docs/RELEASING.md](../../docs/RELEASING.md)), fill in the
version and the four checksums from that release's `SHA256SUMS`:

```sh
version=0.3.1   # without the v
curl -fsSLO "https://github.com/jhammond045/sleepy-mcp/releases/download/v$version/SHA256SUMS"
sum() { awk -v f="sleepy-mcp-$1" '$2 == f { print $1 }' SHA256SUMS; }
sed -e "s/@VERSION@/$version/g" \
    -e "s/@SHA256_AARCH64_APPLE_DARWIN@/$(sum aarch64-apple-darwin)/" \
    -e "s/@SHA256_X86_64_APPLE_DARWIN@/$(sum x86_64-apple-darwin)/" \
    -e "s/@SHA256_AARCH64_UNKNOWN_LINUX_MUSL@/$(sum aarch64-unknown-linux-musl)/" \
    -e "s/@SHA256_X86_64_UNKNOWN_LINUX_MUSL@/$(sum x86_64-unknown-linux-musl)/" \
    packaging/homebrew/sleepy-mcp.rb > sleepy-mcp.rb
grep -c '@' sleepy-mcp.rb   # 0: every placeholder is filled
```

## Try it in a local tap

```sh
brew tap-new --no-git "$USER/local"
cp sleepy-mcp.rb "$(brew --repository "$USER/local")/Formula/"
brew install "$USER/local/sleepy-mcp"
brew test "$USER/local/sleepy-mcp"
brew audit --strict "$USER/local/sleepy-mcp"
brew uninstall sleepy-mcp && brew untap "$USER/local"
```

To publish, put the filled-in file in a tap repository named `homebrew-tap` (for example
`jhammond045/homebrew-tap`, as `Formula/sleepy-mcp.rb`). Users then run
`brew install jhammond045/tap/sleepy-mcp`. Update the version and checksums for every release.

## The launcher path

`setup` and `wrap` write the launcher's path into client configs. On Linux the running
executable resolves to Homebrew's versioned Cellar path, which `brew upgrade` deletes, so the
formula's caveats tell users to run `sleepy-mcp setup --launcher $(brew --prefix)/opt/sleepy-mcp/bin/sleepy-mcp`.
On macOS the path as invoked is kept, so running `sleepy-mcp setup` from the PATH already writes
the stable `$(brew --prefix)/bin/sleepy-mcp`. Passing `--launcher` is harmless there.

## macOS Gatekeeper

Homebrew does not quarantine what it downloads, so the executable runs (it is not code-signed or notarized by Apple). A copy
downloaded with a web browser instead is quarantined; see the macOS notes in
[docs/RELEASING.md](../../docs/RELEASING.md).
