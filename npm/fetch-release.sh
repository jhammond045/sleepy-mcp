#!/usr/bin/env bash
# Downloads a published sleepy-mcp GitHub release and checks it the way docs/RELEASING.md does, for
# .github/workflows/npm.yml: the twelve files (five executables, SHA256SUMS, and a Sigstore bundle
# for each of those six), SHA256SUMS against the executables, and every file's attestation: made by
# this repository's release workflow for exactly this tag, on a GitHub-hosted runner. Any failure
# stops here, before npm/build.js sees the files.
#
#   bash npm/fetch-release.sh vX.Y.Z DIR
#
# Needs bash, gh (GH_TOKEN set), sha256sum, awk, and GITHUB_REPOSITORY (owner/name).
set -euo pipefail

tag=${1:?usage: fetch-release.sh vX.Y.Z DIR}
dir=${2:?usage: fetch-release.sh vX.Y.Z DIR}
repo=${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is not set}
if ! [[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]]; then
	echo "not a release tag: $tag" >&2
	exit 1
fi

mkdir -p "$dir"
gh release download "$tag" --repo "$repo" --dir "$dir" --pattern 'sleepy-mcp-*' --pattern 'SHA256SUMS*'
cd "$dir"
ls -l
if [ "$(find . -type f | wc -l)" -ne 12 ]; then
	echo "expected 12 files in the $tag release" >&2
	exit 1
fi
sha256sum --check --strict SHA256SUMS

executables=()
while read -r f; do
	executables+=("$f")
done < <(awk '{ sub(/^\*/, "", $2); print $2 }' SHA256SUMS)
if [ "${#executables[@]}" -ne 5 ]; then
	echo "expected 5 executables in SHA256SUMS" >&2
	exit 1
fi
signer="https://github.com/$repo/.github/workflows/release.yml@refs/tags/$tag"
for f in SHA256SUMS "${executables[@]}"; do
	gh attestation verify "$f" --bundle "$f.sigstore.json" --repo "$repo" --cert-identity "$signer" \
		--source-ref "refs/tags/$tag" --deny-self-hosted-runners </dev/null
	echo "verified $f"
done
