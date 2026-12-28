#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Says what a pull request or merge-queue group changes, for ci.yml's `changes`
# job. Writes two answers to $GITHUB_OUTPUT:
#
#   code   anything but prose changed: every job runs
#   tests  code or docs/webhook-player.md changed: the server tests run
#
# So a docs/webhook-player.md change with no code runs the server tests and skips the rest,
# the browser tests included. A push to main is `false` for both: see below.
# Otherwise any doubt counts as code: an unknown event, a missing base, a failed
# diff or an empty one.
#
# The prose list is deliberately short. Files that a test, a build or a lint
# step reads are not on it, even though they are Markdown: docs/webhook-player.md (only
# server tests read it: they run its webhook receiver and check its player
# examples), DESIGN.md (scripts/sync_brand.py), the package READMEs (the
# wheels), THIRD_PARTY_LICENSES.md (the image and a server test).
set -euo pipefail

answer() {
  {
    echo "code=$1"
    echo "tests=$2"
  } >> "$GITHUB_OUTPUT"
  echo "code=$1 tests=$2: $3"
  exit 0
}

case "${EVENT:-}" in
  pull_request) base="HEAD^1" ;; # refs/pull/N/merge: its first parent is the base
  merge_group) base="${MQ_BASE:-}" ;;
  # The merge queue already tested this exact commit. ci.yml still runs the
  # jobs that refresh main's caches, which every pull request reads.
  push) answer false false "a push to main was tested in the merge queue" ;;
  *) answer true true "event ${EVENT:-unknown} always runs everything" ;;
esac
[ -n "$base" ] || answer true true "no base commit"

# --no-renames lists a moved file's old path too: code moved into docs/ is code.
files=$(git diff --no-renames --name-only "$base" HEAD) || answer true true "the diff failed"
[ -n "$files" ] || answer true true "the diff is empty"

webhook=false
while IFS= read -r file; do
  case "$file" in
    docs/webhook-player.md) webhook=true ;; # before docs/*, which would match it
    docs/* | .github/ISSUE_TEMPLATE/* | AGENTS.md | CHANGELOG.md | CLAUDE.md | CODE_OF_CONDUCT.md | CONTRIBUTING.md | PRODUCT.md | README.md | SECURITY.md) ;;
    *) answer true true "$file is not prose-only" ;;
  esac
done <<< "$files"
[ "$webhook" = false ] || answer false true "only prose and docs/webhook-player.md changed"
answer false false "only prose changed"
