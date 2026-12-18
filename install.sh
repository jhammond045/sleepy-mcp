#!/bin/sh
# sleepy-mcp installer. https://github.com/jhammond045/sleepy-mcp
#
#   curl -fsSL https://jhammond045.github.io/sleepy-mcp/install.sh | sh
#
# Or download it, read it, then run it:
#
#   curl -fsSLO https://jhammond045.github.io/sleepy-mcp/install.sh
#   less install.sh && sh install.sh
#
# What it does:
#   1. picks the prebuilt binary for this computer: Linux x86-64 or ARM64 (static, any libc),
#      macOS Apple silicon or Intel;
#   2. downloads it and SHA256SUMS from the GitHub release (the latest, or --version vX.Y.Z);
#   3. checks the binary's SHA-256 against SHA256SUMS and refuses to install on any mismatch;
#   4. if the GitHub CLI (gh) or cosign is installed, checks the binary's signature with it,
#      before running anything: its Sigstore bundle (FILE.sigstore.json, from the same release)
#      must show that the release workflow of jhammond045/sleepy-mcp built it for a v* tag (for
#      the tag --version names, when given). It refuses to install when the check fails, and
#      says so when there is nothing to check with. It never downloads a verifier;
#   5. puts it in ~/.local/bin (SLEEPY_MCP_INSTALL_DIR), replacing an older copy in one step.
#      No sudo, and nothing is written outside that directory (gh or cosign may update their own
#      Sigstore cache);
#   6. with a terminal, offers to run `sleepy-mcp setup`, which shows what it would change in
#      your MCP client configs and asks before changing anything.
#
# What the checks prove: the checksum, that the download arrived intact and matches the
# release's SHA256SUMS. On its own it does NOT prove who published the release: the checksum
# comes from the same place as the binary. The signature does: it is a GitHub artifact
# attestation, signed through Sigstore with a certificate issued only for the GitHub identity
# of the repository's release workflow, so it checks out only for a file that workflow built.
#
# Options:     --version vX.Y.Z   install that release instead of the latest
#              --no-setup         do not offer to run `sleepy-mcp setup`
#              --uninstall        remove the installed binary (configs and cache are kept)
#              --help
# Environment: SLEEPY_MCP_VERSION       same as --version
#              SLEEPY_MCP_INSTALL_DIR   where to install (default: ~/.local/bin)
#              SLEEPY_MCP_BASE_URL      releases location (default:
#                  https://github.com/jhammond045/sleepy-mcp/releases); a mirror must serve
#                  latest/download/FILE and download/vX.Y.Z/FILE. https only (plain http only
#                  for 127.0.0.1 and localhost).
#              SLEEPY_MCP_VERIFY        the signature check: auto (the default) checks it when gh
#                  or cosign is installed; require refuses to install without a passing check;
#                  skip relies on the checksum alone.
# Needs: uname, curl or wget, sha256sum or shasum, awk, mkdir, mktemp, chmod, mv, rm.
# The logo also uses stty and sleep when they are there. The signature check uses gh (with
# `gh attestation`) or else cosign 2.4 or later when one is installed; both need to reach
# Sigstore over the network.
#
# Everything below runs from main, called on the last line inside braces: a download that is
# cut short anywhere defines functions at most, and runs nothing (an unclosed { is a syntax
# error, so even a cut inside the last line runs nothing).

set -eu

# The sleepy-mcp cat (artwork in assets/logo), on stderr. `print_banner --help` prints its first
# pose. Otherwise it moves for about 1.3 s, and only when stderr is a terminal that wants motion
# (TERM set and not dumb, CI and NO_COLOR unset, a window larger than the cat); anywhere else it
# prints nothing, so stdout and logs stay as they were. The subshell keeps its traps and variables
# to itself; the cursor is shown again on any exit, and Ctrl-C returns 130 to stop the installer.
print_banner() (
	moving=false
	if [ "${1-}" != --help ]; then
		[ -t 2 ] && [ -n "${TERM-}" ] && [ "$TERM" != dumb ] && [ -z "${CI+x}${NO_COLOR+x}" ] || exit 0
		size=$(stty size <&2 2>/dev/null) || size="0 0"
		rows=${size%% *}
		cols=${size##* }
		case "$rows$cols" in
		"" | *[!0-9]*) rows=0 cols=0 ;;
		*) ;;
		esac
		{ [ "$rows" -eq 0 ] || [ "$rows" -gt 9 ]; } && { [ "$cols" -eq 0 ] || [ "$cols" -gt 28 ]; } || exit 0
		moving=true
		trap 'printf "\033[?25h" >&2' EXIT
		trap 'exit 130' INT
		trap 'exit 143' TERM
		printf '\033[?25l' >&2
	fi
	# Two passes of eight poses at 80 ms each, then the first pose again (only that, for --help).
	pass=0
	while :; do
		pass=$((pass + 1))
		while IFS= read -r line; do
			if [ "$line" = --- ]; then
				[ "$moving" = true ] && [ "$pass" -le 2 ] || break 2
				# A sleep without fractions (or a signal) leaves the first pose standing.
				sleep 0.08 || {
					slept=$?
					[ "$slept" -le 128 ] || exit "$slept"
					break 2
				}
				printf '\033[9A\r' >&2
			elif [ "$moving" = true ]; then
				printf '%s\033[K\n' "$line" >&2
			else
				printf '%s\n' "$line" >&2
			fi
		done <<'SLEEPY_FRAMES'
                   Z
               z
            z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---
                    Z
                z
             z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---
                     Z
                 z
              z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  _     _  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---

                  z
               z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  .     .  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---

                   z
                z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  o     o  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---
                 Z
             z
          z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  .     .  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---
                  Z
              z
           z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  _     _  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---
                   Z
               z
            z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---
SLEEPY_FRAMES
	done
	if [ "$moving" = true ]; then
		printf '\033[?25h' >&2
		trap - EXIT
	fi
	printf '\n' >&2
)

say() {
	printf '%s\n' "$*" >&2
}

die() {
	say "sleepy-mcp install: $*"
	exit 1
}

usage() {
	cat >&2 <<'EOF'
Install sleepy-mcp from its GitHub release.

usage: sh install.sh [--version vX.Y.Z] [--no-setup] [--uninstall] [--help]

  --version vX.Y.Z   install that release instead of the latest (or SLEEPY_MCP_VERSION)
  --no-setup         do not offer to run `sleepy-mcp setup` afterwards
  --uninstall        remove the installed binary; client configs, cache and backups are kept
  --help             show this help

Installs to ~/.local/bin (SLEEPY_MCP_INSTALL_DIR). Downloads come from
https://github.com/jhammond045/sleepy-mcp/releases (SLEEPY_MCP_BASE_URL) and are checked
against the release's SHA256SUMS, which detects a corrupted download. When the GitHub CLI (gh)
or cosign is installed, the binary's signature is checked too, which proves that the release
workflow of jhammond045/sleepy-mcp built it. SLEEPY_MCP_VERIFY=require refuses to install
without that check; SLEEPY_MCP_VERIFY=skip leaves it out.
EOF
}

# The release target for this OS and CPU.
detect_target() {
	det_os=$(uname -s 2>/dev/null || echo unknown)
	det_arch=$(uname -m 2>/dev/null || echo unknown)
	case "$det_os" in
	Linux)
		case "$det_arch" in
		x86_64 | amd64) echo x86_64-unknown-linux-musl ;;
		aarch64 | arm64) echo aarch64-unknown-linux-musl ;;
		*) return 1 ;;
		esac
		;;
	Darwin)
		case "$det_arch" in
		arm64 | aarch64) echo aarch64-apple-darwin ;;
		x86_64)
			# A shell under Rosetta reports x86_64 on Apple silicon: take the native build.
			if [ "$(sysctl -n sysctl.proc_translated 2>/dev/null || echo 0)" = 1 ]; then
				echo aarch64-apple-darwin
			else
				echo x86_64-apple-darwin
			fi
			;;
		*) return 1 ;;
		esac
		;;
	*) return 1 ;;
	esac
}

# Is there a terminal to ask on? (stdin is this script when it is piped into sh.)
have_tty() {
	(: </dev/tty) 2>/dev/null
}

# ask QUESTION DEFAULT(y|n): read a yes or no from the terminal.
ask() {
	printf '%s' "$1" >/dev/tty
	ask_answer=
	read -r ask_answer </dev/tty || ask_answer=n
	case "$ask_answer" in
	"") [ "$2" = y ] ;;
	y | Y | yes | Yes | YES) return 0 ;;
	*) return 1 ;;
	esac
}

# fetch URL FILE: download to FILE, following redirects only to the same scheme.
fetch() {
	fetch_scheme=${1%%://*}
	if command -v curl >/dev/null 2>&1; then
		curl -fsSL --connect-timeout 20 --retry 2 --proto "=$fetch_scheme" \
			--proto-redir "=$fetch_scheme" -o "$2" "$1"
	elif command -v wget >/dev/null 2>&1; then
		# GNU wget can refuse a redirect from https to http; BusyBox wget (Alpine) cannot.
		if [ "$fetch_scheme" = https ] && wget --help 2>&1 | grep -q -e --https-only; then
			wget -q -T 20 --https-only -O "$2" "$1"
		else
			wget -q -T 20 -O "$2" "$1"
		fi
	else
		die "need curl or wget to download"
	fi
}

sha256_tool() {
	if command -v sha256sum >/dev/null 2>&1; then
		echo sha256sum
	elif command -v shasum >/dev/null 2>&1; then
		echo shasum
	else
		return 1
	fi
}

# sha256 FILE: its SHA-256 in lowercase hex.
sha256() {
	if [ "$(sha256_tool)" = sha256sum ]; then
		sha256sum "$1" | awk '{ print $1 }'
	else
		shasum -a 256 "$1" | awk '{ print $1 }'
	fi
}

# cosign_bundle_flag: what this cosign needs to read the release's Sigstore bundles: the flag
# --new-bundle-format (cosign 2.4 to 2.x, which list it), nothing (3 and later, where it is the
# default and no longer listed), or it fails (older, which cannot read them).
cosign_bundle_flag() {
	cb_help=$(cosign verify-blob-attestation --help 2>&1) || return 1
	case "$cb_help" in
	*--new-bundle-format*) echo --new-bundle-format ;;
	*)
		cb_version=$(cosign version 2>/dev/null | awk '$1 == "GitVersion:" { print $2 }') || return 1
		case "$cb_version" in
		v[3-9].* | v[1-9][0-9]*) ;;
		*) return 1 ;;
		esac
		;;
	esac
}

# The tool that checks signatures here: gh if it has `gh attestation`, else a cosign that reads
# Sigstore bundles. Fails when there is neither.
pick_verifier() {
	if command -v gh >/dev/null 2>&1 &&
		GH_NO_UPDATE_NOTIFIER=1 gh attestation verify --help 2>&1 | grep -q -e --cert-identity-regex; then
		echo gh
	elif command -v cosign >/dev/null 2>&1 && cosign_bundle_flag >/dev/null; then
		echo cosign
	else
		return 1
	fi
}

# verify_signature FILE BUNDLE TOOL TAG: does the Sigstore bundle show that the release workflow
# of jhammond045/sleepy-mcp built FILE for the tag TAG (for any v* tag when TAG is empty)? Checked
# with TOOL (gh or cosign), which says why not. GH_HOST is set because the signer is on
# github.com, whatever host gh is set up for.
verify_signature() {
	if [ -n "$4" ]; then
		vs_exact=true
		vs_identity=https://github.com/jhammond045/sleepy-mcp/.github/workflows/release.yml@refs/tags/$4
	else
		vs_exact=false
		vs_identity='^https://github\.com/jhammond045/sleepy-mcp/\.github/workflows/release\.yml@refs/tags/v[0-9]'
	fi
	if [ "$3" = gh ]; then
		if [ "$vs_exact" = true ]; then vs_flag=--cert-identity; else vs_flag=--cert-identity-regex; fi
		GH_HOST=github.com GH_NO_UPDATE_NOTIFIER=1 GH_PROMPT_DISABLED=1 \
			gh attestation verify "$1" --bundle "$2" --repo jhammond045/sleepy-mcp "$vs_flag" "$vs_identity"
	else
		if [ "$vs_exact" = true ]; then vs_flag=--certificate-identity; else vs_flag=--certificate-identity-regexp; fi
		vs_format=$(cosign_bundle_flag) || return 1
		cosign verify-blob-attestation --bundle "$2" ${vs_format:+"$vs_format"} \
			--type https://slsa.dev/provenance/v1 \
			--certificate-oidc-issuer https://token.actions.githubusercontent.com \
			"$vs_flag" "$vs_identity" "$1"
	fi
}

install_dir() {
	if [ -n "${SLEEPY_MCP_INSTALL_DIR:-}" ]; then
		idir=$SLEEPY_MCP_INSTALL_DIR
	elif [ -n "${HOME:-}" ]; then
		idir=$HOME/.local/bin
	else
		die "HOME is not set; set SLEEPY_MCP_INSTALL_DIR to an absolute directory"
	fi
	case "$idir" in
	/*) ;;
	*) die "the install directory must be an absolute path: $idir" ;;
	esac
	echo "$idir"
}

path_hint() {
	case ":${PATH:-}:" in
	*":$1:"*) return 0 ;;
	*) ;;
	esac
	say ""
	say "$1 is not on your PATH. To run sleepy-mcp by name, add it and open a new terminal:"
	case "${SHELL:-}" in
	*/zsh) say "  echo 'export PATH=\"$1:\$PATH\"' >> ~/.zshrc" ;;
	*/bash) say "  echo 'export PATH=\"$1:\$PATH\"' >> ~/.bashrc" ;;
	*/fish) say "  fish_add_path $1" ;;
	*) say "  echo 'export PATH=\"$1:\$PATH\"' >> ~/.profile" ;;
	esac
	say "(Configs that setup writes name the full path, so your agents find it either way.)"
}

uninstall() {
	un_dest=$1/sleepy-mcp
	if [ ! -e "$un_dest" ] && [ ! -L "$un_dest" ]; then
		say "Nothing to remove: $un_dest does not exist."
		return 0
	fi
	[ ! -d "$un_dest" ] || die "$un_dest is a directory; not touching it"
	# Client configs whose entries run this very file (status reports their launcher as
	# "current": the command resolves to it, links included) would fail to start their servers
	# without it. Entries that run sleepy-mcp from somewhere else are not affected.
	un_wrapped=0
	if [ -x "$un_dest" ] && un_status=$("$un_dest" status --json 2>/dev/null); then
		case "$un_status" in
		*'"state":"current"'*) un_wrapped=1 ;;
		*'"state":"wrapped"'* | *'"state":"stale"'* | *'"state":"custom"'*)
			say "Some MCP client configs start sleepy-mcp from another path, not $un_dest; removing it does not affect them."
			;;
		*) ;;
		esac
	fi
	if [ "$un_wrapped" = 1 ]; then
		say "Some MCP client configs still start their servers through sleepy-mcp."
		if ! have_tty; then
			die "kept $un_dest. Run \`$un_dest unwrap --all\` first to restore those configs (or remove the file yourself)."
		fi
		if ask "Run \`sleepy-mcp unwrap --all\` first to restore them? [Y/n] " y; then
			"$un_dest" unwrap --all </dev/tty ||
				die "kept $un_dest: unwrap --all did not finish cleanly (see above)."
		elif ! ask "Remove sleepy-mcp anyway? Those servers will fail to start. [y/N] " n; then
			say "Kept $un_dest."
			return 0
		fi
	fi
	rm -f "$un_dest"
	say "Removed $un_dest."
	say "Kept: the cache (~/.cache/sleepy-mcp) and any .bak backups beside your client configs; delete them by hand if you like."
}

main() {
	version=${SLEEPY_MCP_VERSION:-}
	setup=1
	remove=0
	while [ $# -gt 0 ]; do
		case "$1" in
		--version)
			[ $# -ge 2 ] || die "--version needs a value such as v0.3.0"
			version=$2
			shift
			;;
		--version=*) version=${1#--version=} ;;
		--no-setup) setup=0 ;;
		--uninstall) remove=1 ;;
		-h | --help)
			print_banner --help
			usage
			return 0
			;;
		*)
			usage
			say ""
			say "sleepy-mcp install: unknown option: $1"
			exit 2
			;;
		esac
		shift
	done
	# Ctrl-C while the cat moves stops the installer too. This shell waits for the banner (a no-op
	# INT handler, not the default action) so the cursor is back before the prompt returns.
	trap : INT
	banner=0
	print_banner || banner=$?
	trap - INT
	[ "$banner" = 0 ] || exit "$banner"
	dir=$(install_dir) || exit 1
	if [ "$remove" = 1 ]; then
		uninstall "$dir"
		return 0
	fi

	base=${SLEEPY_MCP_BASE_URL:-https://github.com/jhammond045/sleepy-mcp/releases}
	base=${base%/}
	case "$base" in
	https://*) ;;
	http://127.0.0.1:* | http://127.0.0.1/* | http://localhost:* | http://localhost/* | http://\[::1\]:*) ;;
	*) die "SLEEPY_MCP_BASE_URL must use https (plain http is accepted only for 127.0.0.1 and localhost)" ;;
	esac
	if [ -n "$version" ]; then
		case "$version" in
		v*) ;;
		*) version=v$version ;;
		esac
		case "$version" in
		*[!A-Za-z0-9.+-]*) die "not a release version: $version (expected vX.Y.Z)" ;;
		v[0-9]*.[0-9]*.[0-9]*) ;;
		*) die "not a release version: $version (expected vX.Y.Z)" ;;
		esac
		from=$base/download/$version
	else
		from=$base/latest/download
	fi
	verify=${SLEEPY_MCP_VERIFY:-auto}
	case "$verify" in
	auto | require | skip) ;;
	*) die "SLEEPY_MCP_VERIFY must be auto, require or skip, not: $verify" ;;
	esac

	target=$(detect_target) || die "no prebuilt binary for $(uname -s 2>/dev/null) $(uname -m 2>/dev/null). Build it from source with \`cargo install --locked sleepy-mcp\`, or use the single-file Python launcher (python/sleepy_mcp.py in the repository)."
	sha256_tool >/dev/null || die "need sha256sum or shasum to verify the download; nothing was installed"
	verifier=
	if [ "$verify" != skip ]; then
		verifier=$(pick_verifier) || verifier=
		[ -n "$verifier" ] || [ "$verify" != require ] ||
			die "SLEEPY_MCP_VERIFY=require, but there is nothing here to check the signature with: install the GitHub CLI (gh) or cosign (2.4 or later). Nothing was installed."
	fi
	asset=sleepy-mcp-$target
	dest=$dir/sleepy-mcp
	[ ! -d "$dest" ] || die "$dest is a directory; not touching it"

	mkdir -p "$dir" || die "cannot create $dir"
	# The downloads stay in the install directory, so the final rename is atomic. The signature
	# bundle gets a directory of its own, as gh wants its name to end in .json.
	sums=$(mktemp "$dir/.sleepy-mcp-sums.XXXXXX") || die "cannot write in $dir"
	tmp=$(mktemp "$dir/.sleepy-mcp-new.XXXXXX") || {
		rm -f "$sums"
		die "cannot write in $dir"
	}
	sigdir=
	trap 'rm -f "$sums" "$tmp"; [ -z "$sigdir" ] || rm -rf "$sigdir"' EXIT
	trap 'rm -f "$sums" "$tmp"; [ -z "$sigdir" ] || rm -rf "$sigdir"; exit 130' INT TERM HUP

	say "Downloading $asset ($from)"
	fetch "$from/SHA256SUMS" "$sums" ||
		die "could not download $from/SHA256SUMS: no network, or no such release. Nothing was installed."
	expected=$(awk -v f="$asset" '$2 == f || $2 == ("*" f) { print $1 }' "$sums")
	case "$expected" in
	"") die "SHA256SUMS has no entry for $asset. Nothing was installed." ;;
	*[!0-9a-f]*) die "SHA256SUMS has no single valid entry for $asset. Nothing was installed." ;;
	*) ;;
	esac
	[ "${#expected}" -eq 64 ] || die "SHA256SUMS has no single valid entry for $asset. Nothing was installed."
	fetch "$from/$asset" "$tmp" ||
		die "could not download $from/$asset. Nothing was installed."
	actual=$(sha256 "$tmp")
	[ "$actual" = "$expected" ] ||
		die "checksum mismatch for $asset (expected $expected, got $actual). Nothing was installed. Try again; if it happens again, please report it."
	# The signature, before the binary runs for the first time (--version below).
	if [ -n "$verifier" ]; then
		sigdir=$(mktemp -d "$dir/.sleepy-mcp-sig.XXXXXX") || {
			sigdir=
			die "cannot write in $dir"
		}
		fetch "$from/$asset.sigstore.json" "$sigdir/$asset.sigstore.json" ||
			die "could not download $from/$asset.sigstore.json, the signature of $asset, so it cannot be checked. Nothing was installed."
		if sig_out=$(verify_signature "$tmp" "$sigdir/$asset.sigstore.json" "$verifier" "$version" 2>&1); then
			signed="and $verifier verified its signature: the release workflow of jhammond045/sleepy-mcp built it for ${version:-a release tag}."
		else
			say "$sig_out"
			die "$verifier could not verify the signature of $asset (above): either it was not built by the release workflow of jhammond045/sleepy-mcp for ${version:-a release tag}, or $verifier could not reach Sigstore. Nothing was installed. If you have network access and it fails again, do not install this file by hand; please report it."
		fi
	fi
	chmod 755 "$tmp"
	got=$("$tmp" --version 2>/dev/null) || die "the downloaded binary does not run here. Nothing was installed."
	case "$got" in
	"sleepy-mcp "*) ;;
	*) die "the downloaded binary did not identify itself as sleepy-mcp. Nothing was installed." ;;
	esac
	mv -f "$tmp" "$dest" || die "cannot replace $dest"
	rm -f "$sums"
	[ -z "$sigdir" ] || rm -rf "$sigdir"
	trap - EXIT INT TERM HUP

	say "Installed $got to $dest"
	if [ -n "$verifier" ]; then
		say "Its SHA-256 matches the release's SHA256SUMS, $signed"
	elif [ "$verify" = skip ]; then
		say "Signature not checked (SLEEPY_MCP_VERIFY=skip): the SHA-256 match detects a corrupted download, but does not prove who published the release."
	else
		say "Signature not checked (no gh or cosign here): the SHA-256 match detects a corrupted download, but does not prove who published the release. Install the GitHub CLI (gh) or cosign and run this again to check it."
	fi
	path_hint "$dir"
	say ""
	if [ "$setup" = 0 ]; then
		say "Next: run \`$dest setup\` to put your MCP servers behind sleepy-mcp."
	elif ! have_tty; then
		say "Next: run \`$dest setup\` in a terminal to put your MCP servers behind sleepy-mcp."
	elif ask "Run \`sleepy-mcp setup\` now? It shows what it would change and asks first. [Y/n] " y; then
		exec "$dest" setup </dev/tty
	else
		say "Run it later: $dest setup"
	fi
}

{ main "$@"; }
