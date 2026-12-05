#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Write the source of the FFmpeg the image builds, for the GitHub Release: the
# LGPL-2.1 "corresponding source" (THIRD_PARTY_LICENSES.md). Reads the release tag
# and commit from deploy/docker/Dockerfile's ADD line (the form check_pins.py
# enforces), clones that tag, checks it is that commit, and writes
#   <out>/ffmpeg-<tag>-source.tar.xz  (git archive of the commit, reproducible)
#   <out>/ffmpeg-<tag>-source.tar.xz.sha256
# The build configuration is the Dockerfile itself, in the release's own source.
#
#   ffmpeg-source.sh <Dockerfile> <out-dir>
#   ffmpeg-source.sh --print-pin <Dockerfile>     # "<tag> <commit>", no network
set -euo pipefail

pin() {
  local line
  line="$(grep -E '^ADD --checksum=[0-9a-f]{40} https://github\.com/FFmpeg/FFmpeg\.git#n[0-9]+\.[0-9]+(\.[0-9]+)? ' "$1")" \
    || { echo "no FFmpeg ADD line in $1" >&2; return 1; }
  [[ "$(wc -l <<<"$line")" -eq 1 ]] || { echo "more than one FFmpeg ADD line in $1" >&2; return 1; }
  [[ "$line" =~ --checksum=([0-9a-f]{40})\ https://github\.com/FFmpeg/FFmpeg\.git#(n[0-9.]+)\  ]]
  echo "${BASH_REMATCH[2]} ${BASH_REMATCH[1]}"
}

if [[ "${1:-}" == --print-pin ]]; then
  pin "$2"
  exit
fi

[[ $# -eq 2 ]] || { echo "usage: $0 <Dockerfile> <out-dir>" >&2; exit 2; }
read -r tag commit < <(pin "$1")
out="$2"
mkdir -p "$out"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

git -c advice.detachedHead=false clone --quiet --depth 1 --branch "$tag" \
  https://github.com/FFmpeg/FFmpeg.git "$work/ffmpeg"
actual="$(git -C "$work/ffmpeg" rev-parse 'HEAD^{commit}')"
[[ "$actual" == "$commit" ]] || { echo "FFmpeg $tag is $actual, the Dockerfile pins $commit" >&2; exit 1; }

name="ffmpeg-$tag-source.tar.xz"
git -C "$work/ffmpeg" archive --format=tar --prefix="ffmpeg-$tag/" "$commit" | xz -9 -T1 >"$out/$name"
(cd "$out" && sha256sum "$name" >"$name.sha256")
echo "wrote $out/$name ($(du -h "$out/$name" | cut -f1)) for $tag @ $commit"
