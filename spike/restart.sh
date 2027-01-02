#!/bin/bash
# Restart the trial server on the same data; stops only the one the state file names.
S=$1; kill "$(python3 -c "import json;print(json.load(open('$S/state.json'))['pid'])")"; sleep 3
nohup node "$(dirname "$0")/server.mjs" "$S/state.json" "$S/share" > "$S/server.log" 2>&1 &
for i in $(seq 40); do grep -q ready "$S/server.log" && break; sleep 0.5; done; cat "$S/server.log"
