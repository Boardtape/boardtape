<!--
SPDX-FileCopyrightText: 2027 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Trial code of the browser audio spike (#648)

Kept for reference only. This branch is never merged, and nothing here is reviewed for use in the product. The report is `docs/spikes/2027-01-browser-audio.md` on `main`.

- `packages/server/src/boardtape/api/v1/trial_audio.py`: the trial route.
- `packages/server/src/boardtape/api/v1/trial_static/`: the test page. It plays into a gain of zero and captures what it plays.
- `generate.mjs`, `generate.sh`: make the synthetic recordings. Every second of the noise is made from its number, so a captured piece says where in the file it is from.
- `server.mjs`, `import.mjs`: a throwaway server with those recordings.
- `seek.mjs`, `hear.mjs`: where a seek lands. `requests.mjs`: what each browser asks for. `stop.mjs`: `window.stop()` in the framing page. `signout.mjs`: signing out while audio plays. `cost.mjs`, `job.mjs`, `probe.py`: memory, disk reads and a job's time.
- `ingress.py`: a stand-in for Home Assistant's two proxies. `app/`: the trial app for the development VM.
