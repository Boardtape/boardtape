#!/bin/bash
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
# generate.sh <folder>: the long synthetic recordings.
set -euo pipefail
cd "$(dirname "$0")"; out=$1; mkdir -p "$out"
g() { node generate.mjs "$1" | ffmpeg -v error -y -f s16le -ar 44100 -ac 2 -i - -c:a aac -b:a "$2" "${@:4}" "$out/$3"; echo "$3"; }
g 3600 128k "Synthetic One Hour [synthonehr1].m4a" -movflags +faststart & a=$!
g 7200 128k "Synthetic Two Hours [synthtwohr1].m4a" -movflags +faststart & b=$!
g 10800 256k "Synthetic Three Hours [synththreh1].m4a" -movflags +faststart & c=$!
g 10800 128k "Synthetic Three Hours Index Last [synththreh2].m4a" & d=$!
wait $a && wait $b && wait $c && wait $d
