#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Every non-merge commit in BASE..HEAD needs a DCO Signed-off-by trailer.
# Usage: check-dco.sh <base-sha-or-empty> <head-sha>
set -euo pipefail

base="${1:-}"
head="${2:?head sha required}"
if [[ -z "$base" || "$base" =~ ^0+$ ]]; then
  range="$head"            # new branch / first push: check all reachable commits
else
  range="$base..$head"
fi

# A plain assignment, not `< <(git rev-list ...)`: set -e does not see a process
# substitution's exit status, so a bad range would "check" zero commits and pass.
shas="$(git rev-list --no-merges "$range")"

fail=0
count=0
for sha in $shas; do
  count=$((count + 1))
  # Here-string, not a pipe: grep -q exiting early must not SIGPIPE git under pipefail.
  if ! grep -qE '^Signed-off-by: .+ <[^>]+@[^>]+>$' <<<"$(git log -1 --format=%B "$sha")"; then
    echo "::error::commit $(git log -1 --format='%h %s' "$sha") has no Signed-off-by trailer (git commit -s)"
    fail=1
  fi
done
echo "checked $count commit(s) in $range"
exit "$fail"
