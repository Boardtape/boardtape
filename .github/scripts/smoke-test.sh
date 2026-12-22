#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Phase 0 container smoke test: start the image hardened as Compose runs it
# (read-only root, no capabilities, no-new-privileges, a noexec /tmp), wait for
# /api/v1/system/health and check that it reports the database, the worker and
# the scheduler working, check that the image's health check fails on a
# degraded body and that the container becomes healthy, check that a fresh
# instance sends everything to setup
# and that the setup token in the log creates the administrator, check that
# every command runs in the container as on a native install and that path
# errors are described as mounts, check that the bundled UI and its third-party licence
# notices (/licenses.md, Vite's build.license) are served, that the database
# files are private and old environment names refused, that the image has
# no setuid/setgid files, nothing outside /data writable by the runtime user
# and only /data as a volume, that bundled-versions.json records what it should,
# that the bundled yt-dlp and bgutil plugin load without network access (the
# weekly rebuild ships a yt-dlp nobody reviewed; ADR-0005), that psycopg runs on
# Debian's libpq5, and that the image's trimmed ffmpeg build still has what
# Boardtape and yt-dlp use.
# Usage: smoke-test.sh <image>
set -euo pipefail

image="${1:?image required}"
name="boardtape-smoke-$$"
port="${SMOKE_PORT:-18000}"

cleanup() {
  local status=$?
  if [[ "$status" != 0 ]]; then
    echo "::group::container logs ($name)"
    docker logs "$name" 2>&1 || true
    echo "::endgroup::"
  fi
  # -v: also remove the anonymous /data volume.
  docker rm -fv "$name" >/dev/null 2>&1 || true
  exit "$status"
}
trap cleanup EXIT

fail() { echo "::error::$*"; exit 1; }

# The same hardening as deploy/compose/compose.yaml.
hardening=(--read-only --cap-drop ALL --security-opt no-new-privileges:true
           --tmpfs "/tmp:rw,size=256m,noexec,nosuid,nodev")
docker run -d --name "$name" "${hardening[@]}" -p "127.0.0.1:$port:8000" "$image" >/dev/null

body=""
for _ in $(seq 1 60); do
  state="$(docker inspect --format '{{.State.Status}}' "$name")"
  [[ "$state" == running ]] || fail "container is $state before becoming healthy"
  if body="$(curl -fsS "http://127.0.0.1:$port/api/v1/system/health" 2>/dev/null)"; then
    break
  fi
  body=""
  sleep 1
done
echo "health: ${body:-<none>}"
[[ "$body" == *'"status":"ok"'* ]] || fail "health check failed"
# OPS-3: the database answers, and serve runs the worker and the scheduler.
for part in '"database":"ok"' '"worker":"running"' '"scheduler":"running"'; do
  [[ "$body" == *"$part"* ]] || fail "health lacks $part"
done

# First-run setup (SETUP-1, SETUP-2): a fresh image has no administrator, so
# pages redirect to the setup page, which the UI serves, the API answers 503,
# and serve has printed the one-time setup token to its log.
base="http://127.0.0.1:$port"
for page in / /ingest; do
  answer="$(curl -sS -o /dev/null -w '%{http_code} %{redirect_url}' "$base$page")"
  [[ "$answer" == "307 $base/setup" ]] || fail "before setup, GET $page answered '$answer', not a redirect to /setup"
done
setup_page="$(curl -fsS "$base/setup")" || fail "GET /setup failed"
[[ "$setup_page" == *"<title>Boardtape</title>"* ]] || fail "UI not served at /setup"
[[ "$setup_page" == *'<script src="/cut-opener.js">'* ]] || fail "/setup does not load /cut-opener.js"
pending="$(curl -sS -w ' %{http_code}' "$base/api/v1/libraries")"
[[ "$pending" == *'"code":"setup.required"'*' 503' ]] || fail "before setup, the API answered $pending"
curl -fsS "$base/api/v1/setup" >/dev/null || fail "GET /api/v1/setup failed"
token="$(docker logs "$name" 2>&1 | sed -n 's/^Boardtape setup token: \([A-Za-z0-9_-]*\)$/\1/p')"
[[ "$token" =~ ^[A-Za-z0-9_-]+$ ]] || fail "serve did not print one setup token"
cookies="$(mktemp)"
created="$(curl -sS -c "$cookies" -w ' %{http_code}' -H 'Content-Type: application/json' \
  -d "{\"token\": \"$token\", \"username\": \"smoke-admin\", \"password\": \"smoke-test-password\"}" \
  "$base/api/v1/setup")"
[[ "$created" == *'"role":"admin"'*' 201' ]] || fail "setup with the logged token answered $created"
gone="$(curl -s -o /dev/null -w '%{http_code}' "$base/api/v1/setup")"
[[ "$gone" == 404 ]] || fail "after setup, GET /api/v1/setup answered $gone, not 404"
after="$(curl -fsS "$base/api/v1/system/health")" || fail "health failed after setup"
[[ "$after" == *'"status":"ok"'* ]] || fail "after setup, health answered $after"

# The bookmarklet is built into the image, and made for an address (CFG-7).
made="$(curl -sS -b "$cookies" -w ' %{http_code}' "$base/api/v1/bookmarklet?origin=https://bt.example")"
[[ "$made" == *'"opens":"https://bt.example/ingest"'*'javascript:'*'%22https%3A%2F%2Fbt.example%22'*' 200' ]] \
  || fail "GET /api/v1/bookmarklet answered ${made:0:300}"

# Every command in the container (PRD-0001 CLI-1, CLI-8), run through docker
# exec beside the running server, with the outcomes that
# packages/server/tests/test_cli_every_command.py checks on a native install.
# import-dir imports a file in compose-smoke-test.sh. `cli STATUS TEXT ARGS...`
# runs `boardtape ARGS...` with standard input from $input, and checks its exit
# status and that its output holds TEXT.
exec_options=(-i)
cli() {
  local want="$1" text="$2" status=0 out
  shift 2
  out="$(printf '%s' "${input:-}" | docker exec "${exec_options[@]}" "$name" boardtape "$@" 2>&1)" \
    || status=$?
  [[ "$status" == "$want" ]] || fail "boardtape $* exited $status, not $want: $out"
  [[ "$out" == *"$text"* ]] || fail "boardtape $*: no '$text' in: $out"
  printf 'boardtape %s: exit %s, %s\n' "$*" "$status" "$(awk 'NF { $1 = $1; print; exit }' <<<"$out")"
  cli_output="$out"
}
commands=(serve migrate version create-admin reset-password import-dir doctor)
cli 0 "Usage: boardtape" --help
for command in "${commands[@]}"; do
  [[ "$cli_output" == *" $command "* ]] || fail "boardtape --help does not list $command"
done
[[ "$cli_output" != *completion* ]] || fail "boardtape --help offers shell completion"
# Help reads no settings: it works when they cannot be read, and the command
# itself then fails in one line.
exec_options=(-i -e BOARDTAPE__SERVER__PORT=not-a-port)
for command in "${commands[@]}"; do
  cli 0 "Usage: boardtape $command" "$command" --help
  [[ "$cli_output" != *completion* ]] || fail "boardtape $command --help offers shell completion"
done
cli 1 "error: invalid configuration: server.port:" migrate
[[ "$cli_output" != *$'\n'* ]] || fail "an invalid configuration took more than one line"
exec_options=(-i)
cli 2 "No such command 'not-a-command'" not-a-command
cli 2 "No such option: --not-an-option" migrate --not-an-option
cli 2 "Invalid value for '--port'" serve --port 70000
cli 0 "boardtape " version
cli 0 "to revision" migrate
cli 0 "Database models match the migrations" migrate --check
cli 0 "Worker            running" doctor
input=$'second-admin-password\n' cli 1 "error: an administrator already exists" \
  create-admin second-admin --password-stdin
input=$'nobody-password-0123\n' cli 1 "error: no user named 'nobody'" \
  reset-password nobody --password-stdin
# The setup session ends with the new password, in the running server.
input=$'smoke-new-password\n' cli 0 "Set a new password for 'smoke-admin' and ended 1 session." \
  reset-password smoke-admin --password-stdin
ended="$(curl -s -o /dev/null -b "$cookies" -w '%{http_code}' "$base/api/v1/libraries")"
[[ "$ended" == 401 ]] || fail "after reset-password, the old session answered $ended, not 401"
signed_in="$(curl -s -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' \
  -d '{"username": "smoke-admin", "password": "smoke-new-password"}' "$base/api/v1/auth/sign-in")"
[[ "$signed_in" == 204 ]] || fail "sign-in with the new password answered $signed_in, not 204"
cli 1 "error: No import root is set up" import-dir /data --library "Synthetic Sets"
rm -f "$cookies"

# Paths as the container sees them, described as mounts (CLI-8): a /data the
# user cannot write names PUID:PGID, and a bind-mounted config.yaml whose host
# file is missing (Docker makes a directory, as a tmpfs mount does here) says so.
mount_check() {
  local text="$1" status=0 out
  shift
  out="$(docker run --rm --network none "${hardening[@]}" "$@" "$image" boardtape migrate 2>&1)" \
    || status=$?
  [[ "$status" == 1 && "$out" == "error: $text" ]] \
    || fail "migrate with $* exited $status, and did not say 'error: $text': $out"
  echo "migrate with $*: $out"
}
mount_check "database directory /data is not writable by uid:gid 4242:4242 (owner 1000:1000); chown it to 4242:4242 (PUID:PGID in Docker)" \
  --user 4242:4242
mount_check "invalid configuration: /data/config.yaml is a directory; it must be a regular file (Docker creates a directory when a bind-mounted file is missing on the host)" \
  --mount type=tmpfs,destination=/data/config.yaml

# Set up: the UI itself, at /.
home="$(curl -fsS "http://127.0.0.1:$port/")" || fail "GET / failed"
[[ "$home" == *"<title>Boardtape</title>"* ]] || fail "UI not served at /"
# The first script cuts the bookmarklet's opener link (ADR-0004).
[[ "$home" == *'<script src="/cut-opener.js">'* ]] || fail "/ does not load /cut-opener.js"
cut="$(curl -fsS "http://127.0.0.1:$port/cut-opener.js")" || fail "GET /cut-opener.js failed"
[[ "$cut" == *"window.opener = null;"* ]] || fail "/cut-opener.js does not cut window.opener"
ingest_status="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/ingest")"
[[ "$ingest_status" == 200 ]] || fail "/ingest returned $ingest_status"
# The licence notices of the bundled JavaScript dependencies (React is MIT).
notices="$(curl -fsS "http://127.0.0.1:$port/licenses.md")" || fail "GET /licenses.md failed"
[[ "$notices" == *"## react "*"MIT"* ]] || fail "/licenses.md lacks React's licence notice"

# Private files (SEC-9, ADR-0017): the database serve created, and SQLite's
# -wal and -shm files beside it, are readable by the Boardtape user only; the
# jobs' work directory (work_dir, ADR-0016) is created 0700.
modes="$(docker exec "$name" sh -c 'stat -c "%a %n" /data/boardtape.db* /data/work')" \
  || fail "cannot stat the database files and /data/work"
echo "$modes"
[[ "$modes" == *" /data/boardtape.db"$'\n'* ]] || fail "no /data/boardtape.db"
while read -r mode path; do
  want=600
  [[ "$path" == /data/work ]] && want=700
  [[ "$mode" == "$want" ]] || fail "$path has mode $mode, expected $want"
done <<<"$modes"

# Environment names (ADR-0019): a name 0.1.0a1 read is refused with its new
# name, and Compose's BT_* names are never read. `migrate` loads the settings
# as serve does, and exits.
settings_check() {
  docker run --rm --network none "${hardening[@]}" "$@" "$image" boardtape migrate
}
for pair in BOARDTAPE_FFMPEG=BOARDTAPE__TOOLS__FFMPEG BOARDTAPE_DATA=BT_DATA; do
  old="${pair%%=*}" new="${pair#*=}"
  status=0
  out="$(settings_check -e "$old=/usr/local/bin/ffmpeg" 2>&1)" || status=$?
  [[ "$status" != 0 ]] || fail "$old was accepted"
  [[ "$out" == *"$old (renamed to $new"* ]] || fail "$old: no hint to rename it to $new: $out"
done
settings_check -e BT_PORT=9000 -e BT_DATA=/elsewhere >/dev/null \
  || fail "BT_* variables in the container stopped the server"

bundled="$(docker exec "$name" cat /opt/boardtape/bundled-versions.json)" || fail "no bundled-versions.json"
echo "$bundled"
for key in boardtape boardtape-sdk revision python yt-dlp yt-dlp-ejs bgutil-ytdlp-pot-provider deno ffmpeg; do
  [[ "$bundled" == *"\"$key\": \""* ]] || fail "bundled-versions.json has no $key"
done
volumes="$(docker image inspect --format '{{json .Config.Volumes}}' "$image")"
[[ "$volumes" == '{"/data":{}}' ]] || fail "image volumes are $volumes, expected only /data"
# Licence texts that ship outside the venv, readable by the runtime user.
for f in LICENSE NOTICE THIRD_PARTY_LICENSES.md ffmpeg/LICENSE.md deno/LICENSE.md \
         deno/THIRD_PARTY_NOTICES.txt bgutil-ytdlp-pot-provider/LICENSE \
         python-wheels/THIRD_PARTY_NOTICES.txt; do
  docker exec "$name" test -r "/opt/boardtape/licenses/$f" || fail "licence text $f missing or unreadable"
done
ffprobe_version="$(docker exec "$name" ffprobe -version)" || fail "ffprobe failed"
sed -n 1p <<<"$ffprobe_version"

# File modes, checked on a writable root (a read-only one would hide them),
# as the image's own user: no setuid/setgid file anywhere, and nothing the
# runtime user may write outside /data and the scratch directories.
docker run --rm --network none --entrypoint "" "$image" sh -euc '
  # find exits 1 on the unreadable directories (/root, ...); its output is what counts.
  suid="$(find / -xdev -type f -perm /6000 2>/dev/null || true)"
  [ -z "$suid" ] || { echo "setuid/setgid files:"; echo "$suid"; exit 1; }
  writable="$(find /opt /usr /etc -xdev -writable ! -type l 2>/dev/null || true)"
  [ -z "$writable" ] || { echo "writable by $(id -un):"; echo "$writable"; exit 1; }
  echo "no setuid/setgid files; nothing writable outside /data"
' || fail "file mode check failed"

# yt-dlp and the PO-token plugin, in a throwaway container with no network.
offline=(docker run --rm --network none "${hardening[@]}" --entrypoint "" "$image")
"${offline[@]}" yt-dlp --version || fail "yt-dlp --version failed"
"${offline[@]}" python -c '
import importlib.metadata as md
import yt_dlp
import yt_dlp_plugins.extractor.getpot_bgutil
import yt_dlp_plugins.extractor.getpot_bgutil_http
import yt_dlp_plugins.extractor.getpot_bgutil_script
print("bgutil-ytdlp-pot-provider", md.version("bgutil-ytdlp-pot-provider"), "imports ok")
' || fail "bgutil plugin import failed"

# PostgreSQL driver: psycopg's pure-Python implementation on Debian's libpq5
# (no psycopg-binary, whose wheel vendors libraries without their licences).
"${offline[@]}" python -I -c '
import psycopg
impl = psycopg.pq.__impl__
print("psycopg", psycopg.__version__, "impl", impl, "libpq", psycopg.pq.version())
assert impl == "python", impl
' || fail "psycopg does not load libpq5 through its pure-Python implementation"
"${offline[@]}" sh -c '! ls -d /opt/boardtape/venv/lib/python*/site-packages/psycopg_binary* 2>/dev/null' \
  || fail "psycopg-binary is installed"
"${offline[@]}" test -r /usr/share/doc/libpq5/copyright || fail "libpq5 copyright file missing"

# ffmpeg is built with native components only (deploy/docker/Dockerfile): the
# AAC encoder (yt-dlp's Opus -> m4a), Opus/WebM input, WebP -> JPEG thumbnails,
# and Boardtape's chapter remux into the ipod muxer, read back with ffprobe.
"${offline[@]}" sh -euc '
  for want in "encoders aac" "encoders mjpeg" "decoders opus" "decoders webp" "decoders mp3" \
              "muxers ipod" "demuxers matroska,webm" "demuxers ffmetadata"; do
    set -- $want
    ffmpeg -hide_banner "-$1" 2>/dev/null | grep -Eq " $2( |$)" || { echo "ffmpeg lacks $1: $2"; exit 1; }
  done
  cd /tmp
  ff() { ffmpeg -nostdin -hide_banner -loglevel error -y "$@"; }
  ff -f lavfi -i sine=duration=2 -c:a aac -f ipod file:a.m4a
  printf ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1000\ntitle=one\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=1000\nEND=2000\ntitle=two\n" >c.ffmeta
  ff -i file:a.m4a -i file:c.ffmeta -map 0:a -map_metadata 0 -map_chapters 1 -codec copy -f ipod file:b.m4a
  chapters="$(ffprobe -v error -show_chapters -of csv=p=0 file:b.m4a | wc -l)"
  [ "$chapters" -eq 2 ] || { echo "expected 2 chapters, got $chapters"; exit 1; }
  echo "ffmpeg components and chapter remux ok"
' || fail "ffmpeg check failed"
# The image's HEALTHCHECK (OPS-3): health answers 200 even when degraded, so the
# command must read `status`. Run the image's own command against a stand-in
# server in the container that answers a degraded body, then wait for Docker to
# call the real server healthy (within the start period, Docker 25 and later
# check every 5 s; older engines wait one interval, 30 s).
check="$(docker image inspect --format '{{json .Config.Healthcheck.Test}}' "$image")"
[[ "$check" == '["CMD","python","-I","-c",'* ]] || fail "unexpected health check: $check"
code="$(docker image inspect --format '{{index .Config.Healthcheck.Test 4}}' "$image")"
docker exec -d "$name" python -I -c '
import http.server as h
BODY = b"{\"status\":\"degraded\",\"version\":\"0.0.0\",\"database\":\"unreachable\",\"worker\":\"running\",\"scheduler\":\"running\"}"
class Degraded(h.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)
    def log_message(self, *args):
        pass
h.HTTPServer(("127.0.0.1", 18999), Degraded).serve_forever()
'
stand_in=""
for _ in $(seq 1 20); do
  status=0
  stand_in="$(docker exec -e BOARDTAPE__SERVER__PORT=18999 "$name" python -I -c "$code" 2>&1)" || status=$?
  [[ "$stand_in" == *"Connection refused"* ]] || break
  sleep 0.5
done
echo "health check on a degraded body: exit $status, $stand_in"
[[ "$status" == 1 && "$stand_in" == *"health status: 'degraded'"* ]] \
  || fail "the health check did not fail on a degraded body"
docker exec "$name" python -I -c "$code" || fail "the health check failed against the server"
health=""
for _ in $(seq 1 90); do
  health="$(docker inspect --format '{{.State.Health.Status}}' "$name")"
  [[ "$health" == starting ]] || break
  sleep 1
done
[[ "$health" == healthy ]] \
  || fail "container is $health: $(docker inspect --format '{{json .State.Health.Log}}' "$name")"
echo "container is healthy"

echo "smoke test passed"
