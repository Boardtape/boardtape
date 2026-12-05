#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Print the highest *released* stable tag, or nothing if there is none. Stable
# is an allowlist: v<release>[.postN] in normalised PEP 440 form (release.yml
# only releases normalised tags), so pre-, dev- and non-version tags never
# qualify. Released means both:
#   - the tagged commit is an ancestor of origin/main (release.yml's own check),
#     so a stray tag on a branch never counts; and
#   - $IMAGE:<version> exists, so a tag whose release failed before its image
#     was pushed never counts.
# Candidates are tried from the highest down. "not found" from the registry
# skips a tag; any other registry error (network, auth) fails the script rather
# than fall back to an older tag, so :latest is never moved backwards by a
# transient error.
#
# Needs the tags and origin/main fetched (actions/checkout with fetch-depth: 0)
# and, for a private package, `docker login ghcr.io`.
# Environment: IMAGE (default ghcr.io/<lowercased GITHUB_REPOSITORY_OWNER>/boardtape),
# MAIN_REF (default origin/main).
# Shared by weekly-rebuild.yml and latest.yml, which only moves :latest to it.
set -euo pipefail

if [[ -z "${IMAGE:-}" ]]; then
  owner="${GITHUB_REPOSITORY_OWNER:?set IMAGE or GITHUB_REPOSITORY_OWNER}"
  IMAGE="ghcr.io/${owner,,}/boardtape"
fi
main="${MAIN_REF:-origin/main}"
git rev-parse --verify --quiet "$main^{commit}" >/dev/null \
  || { echo "latest-stable-tag: $main is not fetched" >&2; exit 2; }

# Version sort: numeric fields, then a .postN after its release.
candidates="$(
  git tag --list 'v*' \
    | { grep -E '^v[0-9]+(\.[0-9]+)*(\.post[0-9]+)?$' || true; } \
    | awk '{ v = substr($0, 2); post = -1
             if (match(v, /\.post[0-9]+$/)) { post = substr(v, RSTART + 5); v = substr(v, 1, RSTART - 1) }
             n = split(v, f, "."); key = ""
             for (i = 1; i <= 8; i++) key = key sprintf("%012d.", i <= n ? f[i] : 0)
             printf "%s%012d %s\n", key, post + 1, $0 }' \
    | sort -r | sed 's/^[^ ]* //'
)"

for tag in $candidates; do
  if ! git merge-base --is-ancestor "$tag^{commit}" "$main"; then
    echo "latest-stable-tag: skipping $tag, not on $main" >&2
    continue
  fi
  if out="$(docker buildx imagetools inspect "$IMAGE:${tag#v}" 2>&1 >/dev/null)"; then
    echo "$tag"
    exit 0
  fi
  if [[ "$out" == *": not found"* ]]; then
    echo "latest-stable-tag: skipping $tag, no image $IMAGE:${tag#v}" >&2
    continue
  fi
  echo "latest-stable-tag: cannot check $IMAGE:${tag#v}: $out" >&2
  exit 1
done
