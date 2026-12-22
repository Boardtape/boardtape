#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# A download larger than memory (PRD-0001 PERF-5, ADR-0016): the image, in a
# container whose memory is capped below the size of the recording, with no
# swap, runs scripts/measure_performance.py. That script starts a boardtape
# serve of its own with a stand-in source, whose download writes a generated
# recording into the job's work directory, and waits for the publication with
# its chapters and CUE sheet. The work directory and the library are on disk
# (/data), not on the tmpfs /tmp, whose pages count against the cap. A part of
# Boardtape that held the recording in memory would take the container past
# its cap, and the kernel would kill it. Nothing reaches the network.
# Usage: larger-than-memory.sh <image>
set -euo pipefail

image="${1:?image required}"
root="$(cd "$(dirname "$0")/../.." && pwd)"
# 384 MiB of memory, and 4 hours of 320 kb/s AAC, about 551 MiB: larger than
# the cap by over 40 per cent. The recording is shaped to test its size, not
# its length. The chapter step's ffmpeg (renditions/mp4_chapters.py) holds an
# amount that grows with the number of AAC frames, about 17.6 MiB and 131
# bytes a frame, and not with the bytes: 210 MiB for 10 hours, whatever the
# bitrate, but about 99 MiB for these 4 hours. At 128 kb/s a recording larger
# than the cap would be 10 hours long, and the frames, not the download, would
# fill the cap: with boardtape serve beside it, on amd64 it did. The figures:
# https://github.com/Boardtape/boardtape/pull/422#issuecomment-7963204940
memory_mib=384
minutes=240
bitrate_kbps=320

fail() { echo "::error::$*"; exit 1; }

# The recording is this check's input, not Boardtape's work. It is made in a
# container of its own, without the cap: ffmpeg writes it at memory speed, and
# on a runner's slow disk what was left of it to write filled the cap before
# Boardtape had started. The capped run reads it from a read-only mount, and
# everything Boardtape does to it, from the download on, is inside the cap.
input="$(mktemp -d)"
trap 'rm -rf "$input"' EXIT
chmod 0777 "$input"
docker run --rm --network none \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs "/tmp:rw,size=64m,noexec,nosuid,nodev" \
  -v "$input:/input" \
  -v "$root/scripts/measure_performance.py:/opt/measure_performance.py:ro" \
  --entrypoint python "$image" -I /opt/measure_performance.py \
  --make-recording /input --minutes "$minutes" --bitrate "$bitrate_kbps" \
  || fail "making the recording exited $?"

status=0
out="$(docker run --rm --network none \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs "/tmp:rw,size=64m,noexec,nosuid,nodev" \
  --memory "${memory_mib}m" --memory-swap "${memory_mib}m" \
  -v "$input:/input:ro" \
  -v "$root/scripts/measure_performance.py:/opt/measure_performance.py:ro" \
  --entrypoint sh "$image" -euc '
    memory_mib="$1"
    limit="$(cat /sys/fs/cgroup/memory.max)"
    [ "$limit" = "$((memory_mib * 1024 * 1024))" ] || { echo "memory.max is $limit"; exit 1; }
    mkdir -p /data/measure /data/library
    # What fills the cap, sampled every half second from memory.stat: anon is
    # what the processes hold, file the page cache, file_dirty and
    # file_writeback the part of it not yet on disk, which the kernel cannot
    # free at once. Two samples are kept: the one with the most anon, and the
    # one with the most memory in use. Both go to the log, on success too, so
    # that a passing run can be set beside a failing one. With the most anon
    # go the seconds since the start and the processes holding most (VmRSS,
    # with their command lines), from /proc, as the image has no ps.
    cg=/sys/fs/cgroup
    started="$(date +%s)"
    processes() {
      for proc in /proc/[0-9]*; do
        rss="$(awk "/^VmRSS:/ { print int(\$2 / 1024) }" "$proc/status" 2>/dev/null || true)"
        [ -n "$rss" ] || continue
        echo "  $rss MiB, $(tr "\\000" " " < "$proc/cmdline" 2>/dev/null | cut -c1-90)"
      done | sort -n -r | head -n 8
    }
    sample() {
      most_anon=0 most_used=0
      while :; do
        used="$(cat "$cg/memory.current")"
        stat="$(awk "\$1 ~ /^(anon|file|file_dirty|file_writeback|kernel|sock|shmem)\$/ { printf \"%s %d MiB, \", \$1, \$2 / 1048576 }" "$cg/memory.stat")"
        anon="$(awk "\$1 == \"anon\" { print \$2 }" "$cg/memory.stat")"
        if [ "$anon" -gt "$most_anon" ]; then
          most_anon="$anon"
          { echo "most anon, $(( $(date +%s) - started )) s in: in use $((used / 1048576)) MiB: $stat"; processes; } > /tmp/most-anon
        fi
        if [ "$used" -gt "$most_used" ]; then
          most_used="$used"
          echo "most in use: in use $((used / 1048576)) MiB: $stat" > /tmp/most-used
        fi
        sleep 0.5
      done
    }
    report() {
      cat /tmp/most-anon /tmp/most-used 2>/dev/null || true
      echo "memory.peak: $(cat "$cg/memory.peak" 2>/dev/null || echo unknown)"
      echo "memory.events:"; cat "$cg/memory.events"
    }
    sample & sampler=$!
    # If the run fails, what the cap did: memory.events counts the kills by the
    # kernel (oom_kill), and memory.peak is the most the container used.
    python -I /opt/measure_performance.py --library /data/library --work-dir /data/measure \
      --recording /input/recording.m4a --chapters 30 --settle 0 --samples 1 --timeout 1200 \
      --json --keep --verbose || {
      ran=$?
      kill "$sampler"
      report
      exit "$ran"
    }
    kill "$sampler"
    report
    # The published audio, still there with --keep, is larger than the cap.
    find /data/library -name "*.m4a" -exec stat -c "published %s %n" {} +
    # And the cap bites: a process that reads the recording into memory is
    # killed by the kernel (status 137).
    audio="$(find /data/library -name "*.m4a" | head -n 1)"
    killed=0
    python -I -c "import sys; open(sys.argv[1], \"rb\").read()" "$audio" || killed=$?
    [ "$killed" = 137 ] || { echo "reading the recording into memory exited $killed, not 137"; exit 1; }
    echo "reading it into memory instead was killed, as it should be"
  ' sh "$memory_mib" 2>&1)" || status=$?
echo "$out"
[[ "$status" == 0 ]] || fail "the run in $memory_mib MiB exited $status (137 is the kernel's kill)"
size="$(sed -n 's/^published \([0-9]*\) .*/\1/p' <<<"$out" | sort -n | tail -n 1)"
[[ -n "$size" ]] || fail "no published .m4a"
(( size > memory_mib * 1024 * 1024 )) \
  || fail "the published recording is $size bytes, not larger than $memory_mib MiB"
echo "a $((size / 1024 / 1024)) MiB recording was downloaded and published in $memory_mib MiB of memory"
