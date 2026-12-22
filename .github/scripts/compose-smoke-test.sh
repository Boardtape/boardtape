#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# The Compose smoke test (PRD-0001 S2 on a Docker Compose install): start
# deploy/compose/compose.yaml as an operator would, with the image CI built and
# the stand-in source (the SDK's fake source, e2e/harness/plugins/) in the
# plugin install directory, /data/plugins (ADR-0015). Then, through the API:
# set up, create the library on /library with a webhook player that sends to a
# test receiver (compose-smoke/receiver.py), add one stand-in recording, and
# check the published .m4a, its tags and its cover in ./library, and that the
# receiver got one correctly signed delivery naming them (PLY-1, PLY-3).
# Last, a local import through the import root that compose.yaml mounts
# read-only at /import (IMP-1 to IMP-5, CLI-6, CLI-8): `boardtape import-dir`
# run with `docker compose exec`, the Ingest routes' scan of the same mount,
# the imported file published, the original untouched, and a second run that
# queues nothing.
# The stack runs with compose.yaml's youtube profile, so the PO-token sidecar
# starts too, and the YouTube source's downloader report must find it at the
# address compose.yaml gives, with the version Boardtape is made for (OPS-6).
# Nothing reaches beyond the machine: the stand-in's addresses are
# https://fake.invalid/..., nothing asks the sidecar for a token, and the
# override keeps the sidecar on a network with no way out.
#
# Each check is a function, run in order at the bottom; a later check (an
# import root mounted into the container, say) is one more function there.
#
# Usage: compose-smoke-test.sh <image>   (from the repository root)
# SMOKE_PORT and SMOKE_RECEIVER_PORT choose the ports on 127.0.0.1.
set -euo pipefail

image="${1:?image required}"
root="$(pwd)"
here="$root/.github/scripts/compose-smoke"
[[ -f "$root/deploy/compose/compose.yaml" ]] || { echo "run from the repository root"; exit 2; }

work="$(mktemp -d)"
port="${SMOKE_PORT:-18010}"
base="http://127.0.0.1:$port"
cookies="$work/cookies.txt"

# What compose.yaml reads from .env, and the override's own variables.
export SMOKE_IMAGE="$image" SMOKE_DIR="$here"
export SMOKE_RECEIVER_PORT="${SMOKE_RECEIVER_PORT:-18011}"
# A new secret each run, which only the player and the receiver hold.
SMOKE_WEBHOOK_SECRET="$(od -An -N32 -tx1 /dev/urandom | tr -d " \n")"
export SMOKE_WEBHOOK_SECRET
export BT_DATA="$work/data" BT_LIBRARY="$work/library" BT_BIND=127.0.0.1 BT_PORT="$port"
export BT_IMPORT="$work/import"
PUID="$(id -u)"
PGID="$(id -g)"
export PUID PGID TZ=UTC
compose=(docker compose --project-name "boardtape-smoke-$$" --profile youtube
         -f "$root/deploy/compose/compose.yaml" -f "$here/compose.smoke.yaml")

# The stand-in recording (boardtape_sdk.testing.FakeSourceConfig's defaults).
item_url="https://fake.invalid/item/SyntheticC3"
item_title="Synthetic Artist - Closing Set"
item_artist="Synthetic Channel"
# The file to import, named as yt-dlp names a download, and one it skips.
import_file="Synthetic Channel/Synthetic Artist - Imported Set [SyntheticI7].m4a"
import_skipped="notes.txt"

cleanup() {
  local status=$?
  if [[ "$status" != 0 ]]; then
    echo "::group::compose logs"
    "${compose[@]}" logs --no-color 2>&1 || true
    echo "::endgroup::"
  fi
  "${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$work"
  exit "$status"
}
trap cleanup EXIT

fail() { echo "::error::$*"; exit 1; }
step() { echo "--- $*"; }

# curl as the signed-in administrator: a JSON body, the session cookie, and the
# answer's status on a last line of its own.
api() {
  local method="$1" path="$2" data="${3:-}"
  local args=(-sS -b "$cookies" -c "$cookies" -X "$method" -w '\n%{http_code}')
  [[ -z "$data" ]] || args+=(-H 'Content-Type: application/json' --data "$data")
  curl "${args[@]}" "$base$path"
}
# The body of an answer with the expected status, else a failure.
expect() {
  local want="$1"; shift
  local answer status
  answer="$(api "$@")"
  status="${answer##*$'\n'}"
  [[ "$status" == "$want" ]] || fail "$1 $2 answered $status, not $want: ${answer%$'\n'*}"
  printf '%s' "${answer%$'\n'*}"
}
# Run "$@" every second until it succeeds, for at most $1 seconds.
within() {
  local seconds="$1"; shift
  local _
  for _ in $(seq 1 "$seconds"); do
    if "$@"; then return 0; fi
    sleep 1
  done
  return 1
}

install_stand_in_source() {
  step "the stand-in source in the plugin install directory"
  # Created before the first up, owned by PUID:PGID, as compose.yaml says.
  mkdir -p "$BT_DATA" "$BT_LIBRARY"
  local plugins="$BT_DATA/plugins" module=boardtape_e2e_source
  local dist="$plugins/$module-0.dist-info"
  mkdir -m 700 "$plugins" "$dist"
  cp "$root/e2e/harness/plugins/$module.py" "$plugins/"
  printf 'Metadata-Version: 2.1\nName: boardtape-e2e-source\nVersion: 0\n' >"$dist/METADATA"
  printf '[boardtape.sources]\nfake = %s:StandInSource\n' "$module" >"$dist/entry_points.txt"
}

prepare_import_root() {
  step "the import root, with a synthetic .m4a written by the image's SDK"
  mkdir -p "$BT_IMPORT/Synthetic Channel"
  printf 'synthetic notes\n' >"$BT_IMPORT/$import_skipped"
  docker run --rm --user "$PUID:$PGID" --network none --read-only \
    -v "$BT_IMPORT:/out" --entrypoint python "$image" -I -c '
import sys
from boardtape_sdk.testing import synthetic_m4a
open("/out/" + sys.argv[1], "xb").write(synthetic_m4a(6000))
' "$import_file"
  import_sum="$(sha256sum "$BT_IMPORT/$import_file" 2>/dev/null || shasum -a 256 "$BT_IMPORT/$import_file")"
}

start_stack() {
  step "docker compose up"
  "${compose[@]}" up -d --quiet-pull
  healthy() { grep -q '"status":"ok"' <<<"$(curl -fsS "$base/api/v1/system/health" 2>/dev/null)"; }
  within 90 healthy || fail "Boardtape did not report healthy"
  receiving() { curl -fsS "http://127.0.0.1:$SMOKE_RECEIVER_PORT/deliveries" >/dev/null 2>&1; }
  within 30 receiving || fail "the receiver did not start"
}

set_up() {
  step "setup with the logged token"
  local token
  token="$("${compose[@]}" logs --no-color --no-log-prefix boardtape 2>&1 \
    | sed -n 's/^Boardtape setup token: \([A-Za-z0-9_-]*\)$/\1/p' | tail -n 1)"
  [[ "$token" =~ ^[A-Za-z0-9_-]+$ ]] || fail "serve did not print a setup token"
  # Setup signs the administrator in: the cookie jar keeps the session.
  expect 201 POST /api/v1/setup \
    "{\"token\": \"$token\", \"username\": \"smoke-admin\", \"password\": \"smoke-test-password\"}" >/dev/null
}

create_library() {
  step "the library on /library, its webhook player, and the stand-in source's instance"
  storage_id="$(expect 201 POST /api/v1/plugins/instances \
    '{"kind": "storage", "plugin": "local", "name": "Synthetic Sets", "config": {"root": "/library"}}' | jq -er .id)"
  player_id="$(expect 201 POST /api/v1/plugins/instances \
    "{\"kind\": \"player\", \"plugin\": \"webhook\", \"name\": \"Synthetic Receiver\",
      \"config\": {\"url\": \"http://receiver:8080/hooks/boardtape\"},
      \"secrets\": {\"secret\": \"$SMOKE_WEBHOOK_SECRET\"}}" | jq -er .id)"
  library_id="$(expect 201 POST /api/v1/libraries \
    "{\"name\": \"Synthetic Sets\", \"storage_instance_id\": $storage_id,
      \"player_instance_ids\": [$player_id]}" | jq -er .id)"
  # A third-party plugin never gets an instance by itself (SRC-9).
  expect 201 POST /api/v1/plugins/instances \
    '{"kind": "source", "plugin": "fake", "name": "Synthetic Source"}' >/dev/null
}

add_item() {
  step "preview and confirm $item_url"
  local preview_id performance_id
  preview_id="$(expect 202 POST "/api/v1/libraries/$library_id/ingest/previews" \
    "{\"url\": \"$item_url\"}" | jq -er .id)"
  ready() {
    expect 200 GET "/api/v1/libraries/$library_id/ingest/previews/$preview_id" | jq -e '.can_confirm' >/dev/null
  }
  within 60 ready || fail "the preview never became confirmable"
  performance_id="$(expect 200 POST "/api/v1/libraries/$library_id/ingest/previews/$preview_id/confirm" \
    | jq -er '.performances[0].performance_id')"
  step "performance $performance_id: waiting for the pipeline to publish it"
  published() {
    [[ "$(expect 200 GET "/api/v1/performances/$performance_id" | jq -r .state)" == published ]]
  }
  within 120 published || fail "performance $performance_id was not published"
}

check_published_files() {
  step "the published files in ./library"
  # Every visible file, by its path there; staging files are hidden.
  local files
  files="$(cd "$BT_LIBRARY" && find . -type f -not -path '*/.*' | sed 's|^\./||' | sort)"
  echo "$files"
  audio="$(grep '\.m4a$' <<<"$files" || true)"
  [[ -n "$audio" && "$(wc -l <<<"$audio")" -eq 1 ]] || fail "expected one .m4a, found: ${audio:-none}"
  cover="${audio%.m4a}.jpg"
  grep -qxF "$cover" <<<"$files" || fail "no cover beside $audio"
  [[ "$(head -c 2 "$BT_LIBRARY/$cover" | od -An -tx1 | tr -d ' \n')" == ffd8 ]] || fail "$cover is not a JPEG"
  # Readable by the operator on the host: written as PUID:PGID.
  [[ "$(stat -c %u "$BT_LIBRARY/$audio" 2>/dev/null || stat -f %u "$BT_LIBRARY/$audio")" == "$PUID" ]] \
    || fail "$audio is not owned by PUID $PUID"
  local tags
  tags="$("${compose[@]}" exec -T boardtape ffprobe -v error -show_format -of json "/library/$audio" \
    | jq -c '.format.tags | with_entries(.key |= ascii_downcase)')"
  echo "tags: $tags"
  jq -e --arg title "$item_title" --arg artist "$item_artist" \
    '.title == $title and .artist == $artist and .date == "2026-03-03"' <<<"$tags" >/dev/null \
    || fail "the .m4a's tags are not the item's"
}

check_delivery() {
  step "the webhook delivery (the notify job waits 15 s first)"
  local deliveries
  delivered() {
    deliveries="$(curl -fsS "http://127.0.0.1:$SMOKE_RECEIVER_PORT/deliveries")" \
      && jq -e '.accepted | length > 0' <<<"$deliveries" >/dev/null
  }
  within 60 delivered || fail "no delivery was accepted: ${deliveries:-<none>}"
  echo "$deliveries"
  jq -e '.rejected == []' <<<"$deliveries" >/dev/null || fail "the receiver rejected a delivery"
  jq -e --arg storage "$storage_id" --arg audio "$audio" --arg cover "$cover" '
    .accepted | length == 1
    and .[0].type == "publications.changed"
    and (.[0].changes | length == 1)
    and .[0].changes[0].event == "publication.created"
    and .[0].changes[0].storage_id == $storage
    and .[0].changes[0].paths.audio == $audio
    and .[0].changes[0].paths.cover == $cover
  ' <<<"$deliveries" >/dev/null || fail "the delivery does not describe the published files"
}

check_plugin_directory() {
  step "the plugin install directory passes ADR-0024's check"
  if "${compose[@]}" logs --no-color boardtape 2>&1 | grep -F "Others can write the plugin install directory"; then
    fail "serve warned about the plugin install directory"
  fi
}

check_sidecar() {
  step "the youtube profile's PO-token sidecar, as the YouTube source's downloader report sees it"
  local youtube_id downloader want
  # The default YouTube instance (SRC-9), which reads compose.yaml's address.
  youtube_id="$(expect 200 GET "/api/v1/plugins/instances?kind=source" \
    | jq -er '[.items[] | select(.plugin == "youtube")] | if length == 1 then .[0].id else error("not one YouTube instance") end')" \
    || fail "there is not one YouTube source instance"
  # Asks the sidecar's /ping at http://pot:4416; runs yt-dlp and Deno for their versions.
  downloader="$(expect 200 GET "/api/v1/plugins/instances/$youtube_id/downloader")"
  echo "$downloader" | jq -c '.items[] | {id, status, version}'
  # The version compose.yaml's default tag names: X.Y.Z of X.Y.Z-deno@sha256:...
  want="$(sed -n 's/^BGUTIL_IMAGE_TAG="\([0-9][0-9.]*\)-.*/\1/p' "$root/deploy/versions.env")"
  [[ -n "$want" ]] || fail "no BGUTIL_IMAGE_TAG in deploy/versions.env"
  jq -e --arg want "$want" '
    [.items[] | select(.id == "pot-sidecar")]
    | length == 1 and .[0].status == "ok" and .[0].version == $want
  ' <<<"$downloader" >/dev/null || fail "the PO-token sidecar is not found, or not version $want"
}

import_dir() {
  step "the Ingest routes see /import, and its dry run"
  expect 200 GET /api/v1/ingest/import-roots | jq -e '.roots == [{"path": "/import"}]' >/dev/null \
    || fail "the import root is not /import"
  local scanned
  scanned="$(expect 200 POST "/api/v1/libraries/$library_id/ingest/imports/scan" '{"root": "/import"}')"
  echo "$scanned"
  jq -e --arg file "$import_file" --arg skipped "$import_skipped" '
    (.accepted | map(.path)) == [$file]
    and (.skipped | map([.path, .reason])) == [[$skipped, "unsupported_type"]]
  ' <<<"$scanned" >/dev/null || fail "the scan of /import is not what it holds"

  step "boardtape import-dir /import, through docker compose exec"
  local output job_id performance_id
  output="$("${compose[@]}" exec -T boardtape boardtape import-dir /import --library "Synthetic Sets")" \
    || fail "import-dir failed: $output"
  echo "$output"
  grep -qF "Importing 1 file:" <<<"$output" || fail "import-dir did not accept the file"
  grep -qF "One is running at http://127.0.0.1:8000" <<<"$output" \
    || fail "import-dir did not find the running server"
  job_id="$(sed -n 's/^  job \([0-9]*\): .*$/\1/p' <<<"$output")"
  [[ "$job_id" =~ ^[0-9]+$ ]] || fail "import-dir printed no job id"
  performance_id="$(expect 200 GET "/api/v1/jobs/$job_id" | jq -er .performance_id)"
  step "performance $performance_id: waiting for the imported file to be published"
  imported() {
    [[ "$(expect 200 GET "/api/v1/performances/$performance_id" | jq -r .state)" == published ]]
  }
  within 120 imported || fail "the imported performance $performance_id was not published"
  local files
  files="$(cd "$BT_LIBRARY" && find . -type f -name '*.m4a' -not -path '*/.*' | sed 's|^\./||' | sort)"
  echo "$files"
  grep -q 'Synthetic Artist - Imported Set\.m4a$' <<<"$files" || fail "the imported file is not in ./library"
  local now
  now="$(sha256sum "$BT_IMPORT/$import_file" 2>/dev/null || shasum -a 256 "$BT_IMPORT/$import_file")"
  [[ "$now" == "$import_sum" ]] || fail "the original in ./import changed"

  step "import-dir again queues nothing (IMP-5)"
  output="$("${compose[@]}" exec -T boardtape boardtape import-dir /import --library "Synthetic Sets")" \
    || fail "the second import-dir failed: $output"
  echo "$output"
  grep -qF "Nothing to queue." <<<"$output" || fail "the second import-dir queued something"
}

install_stand_in_source
prepare_import_root
start_stack
set_up
create_library
add_item
check_published_files
check_delivery
check_plugin_directory
check_sidecar
import_dir

echo "compose smoke test passed"
