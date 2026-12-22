#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Says whether a pull request or merge-queue group changes anything but prose,
# for ci.yml's `changes` job: writes `code=true` or `code=false` to
# $GITHUB_OUTPUT. A push to main is `false`: see below. Otherwise any doubt
# counts as code: an unknown event, a missing base, a
# failed diff or an empty one.
#
# The prose-only list is deliberately short. Files that a test, a build or a
# lint step reads are not on it, even though they are Markdown: README.md (a
# test runs its webhook receiver), DESIGN.md (scripts/sync_brand.py), the
# package READMEs (the wheels), THIRD_PARTY_LICENSES.md (the image and a
# server test).
set -euo pipefail

answer() {
  echo "code=$1" >> "$GITHUB_OUTPUT"
  echo "code=$1: $2"
  exit 0
}

case "${EVENT:-}" in
  pull_request) base="HEAD^1" ;; # refs/pull/N/merge: its first parent is the base
  merge_group) base="${MQ_BASE:-}" ;;
  # The merge queue already tested this exact commit. ci.yml still runs the
  # jobs that refresh main's caches, which every pull request reads.
  push) answer false "a push to main was tested in the merge queue" ;;
  *) answer true "event ${EVENT:-unknown} always runs everything" ;;
esac
[ -n "$base" ] || answer true "no base commit"

files=$(git diff --name-only "$base" HEAD) || answer true "the diff failed"
[ -n "$files" ] || answer true "the diff is empty"

while IFS= read -r file; do
  case "$file" in
    docs/* | AGENTS.md | CHANGELOG.md | CLAUDE.md | CODE_OF_CONDUCT.md | CONTRIBUTING.md | PRODUCT.md | SECURITY.md) ;;
    *) answer true "$file is not prose-only" ;;
  esac
done <<< "$files"
answer false "only prose changed"
