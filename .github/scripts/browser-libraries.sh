#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Lists the Ubuntu packages that Playwright's install-deps would install or
# upgrade for one browser engine, for ci.yml's e2e and browser-libraries jobs:
# writes `packages=<names separated by spaces>` to $GITHUB_OUTPUT, empty when
# nothing is missing. .github/actions/apt-packages then installs them from
# cached package files.
#
# `playwright install-deps --dry-run` simulates its own apt-get install against
# the package index already on the runner, so run it after a step that ran
# apt-get update (the ffmpeg step). It prints "Missing system dependencies (N):"
# and one indented name a line, and exits 1; or "All system dependencies are
# installed." and exits 0. Anything else fails this script, rather than
# installing a partial list.
set -euo pipefail
engine="${1:?usage: browser-libraries.sh ENGINE}"
status=0
out=$(pnpm --dir e2e exec playwright install-deps --dry-run "$engine" 2>&1) || status=$?
printf '%s\n' "$out"
if [[ $status -eq 0 ]] && grep -qx "All system dependencies are installed." <<< "$out"; then
  echo "packages=" >> "$GITHUB_OUTPUT"
  exit 0
fi
count=$(sed -n 's/^Missing system dependencies (\([0-9]*\)):$/\1/p' <<< "$out")
names=$(sed -n 's/^  \([a-z0-9][a-z0-9+.-]*\)$/\1/p' <<< "$out")
listed=$(grep -c . <<< "$names" || true)
if [[ $status -ne 1 || -z "$count" || "$listed" -ne "$count" ]]; then
  echo "::error::playwright install-deps --dry-run $engine gave no list of missing packages (exit $status)"
  exit 1
fi
echo "packages=$(tr '\n' ' ' <<< "$names")" >> "$GITHUB_OUTPUT"
echo "$count packages for $engine"
