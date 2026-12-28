<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Measuring performance: PERF-3 and PERF-4

This page is for testers of the release candidate `0.1.0rc4` who have a Raspberry Pi 5 or other arm64 hardware. Two of Boardtape's targets have not yet been measured on a Raspberry Pi ([PRD-0001](prd/0001-phase1-v0.1.md#103-performance-and-reliability), section 11.2, check 4):

- **PERF-3:** on a Raspberry Pi 5 with the library on a USB disk, processing a two-hour recording, from finished download to published files, takes under one minute.
- **PERF-4:** an idle instance uses under 300 MiB of memory.

`scripts/measure_performance.py` measures both and prints figures to report, so that every tester's figures are comparable. It needs a terminal, unlike the rest of Boardtape, and about ten minutes.

## What it does

It starts a Boardtape instance of its own, with a temporary data directory, on `127.0.0.1` only. It does not touch any other Boardtape on the machine, and it contacts nothing on the network.

1. It makes a two-hour recording of noise with `ffmpeg`, in the format YouTube usually gives (AAC, stereo, 128 kb/s), about 115 MB.
2. It sets the instance up, creates a library in a new folder inside the one you name, and hands in a synthetic tracklist of 30 timed rows for the recording. The recording comes from a stand-in source, installed in the instance's plugin directory, which copies the file as a download would.
3. It waits until the recording is published, with its chapters, its CUE file and its cover, and reads from its jobs how long the processing took: from the end of the download to the end of the publication.
4. It measures the instance's memory while it is idle, once after it starts and once after the processing: the resident memory of `boardtape serve` and every process it started, at its highest over ten seconds, after thirty seconds with no job running. The larger of the two readings is compared with the target. The script's instance runs no PO-token sidecar, so the figure does not include one. With Compose the sidecar is a container of its own, and is not counted. In the Home Assistant app it runs inside the app ([ADR-0030](adr/0030-home-assistant-app-runtime.md)), where PERF-4 counts it: this script does not measure the app.
5. It stops the instance and removes its data directory, the recording and the folder it published into.

## Running it with Docker

On a Raspberry Pi 5 running Raspberry Pi OS (64-bit), or any other Linux machine with Docker:

1. Make a folder on the USB disk for the script to publish into. Use your disk's mount point in place of `/mnt/usb`:

   ```bash
   mkdir -p /mnt/usb/boardtape-measure
   ```

2. Download the script from the release you are testing:

   ```bash
   curl -fsSLO https://raw.githubusercontent.com/Boardtape/boardtape/v0.1.0rc4/scripts/measure_performance.py
   ```

3. Run it in that release's image, which has the Python, Boardtape and `ffmpeg` it needs.

   The command was run on 2026-12-26, with `0.1.0rc2`, on two machines: an amd64 one with Linux Mint 22.3 and Docker 29.1.3, and an arm64 one, an Apple silicon Mac with Docker Desktop. On both, a folder on the internal disk stood in for the USB disk. Nobody has yet run it on a Raspberry Pi: if it fails on yours, say so in your report.

   ```bash
   docker run --rm --init --user "$(id -u):$(id -g)" \
     -v "$PWD/measure_performance.py:/measure.py:ro" \
     -v /mnt/usb/boardtape-measure:/library \
     --entrypoint python ghcr.io/boardtape/boardtape:0.1.0rc4 /measure.py --library /library
   ```

The instance's data directory and the generated recording are in the container's own temporary folder, which is wherever Docker keeps its data: usually the SD card or the SSD the system runs from. That is where an installed Boardtape keeps its data directory too.

### On Home Assistant OS

Home Assistant OS has no terminal of its own. The community's *Advanced SSH & Web Terminal* app can run `docker`, but only with its *Protection mode* turned off.

**Before you start:** turning *Protection mode* off gives that app full control of the system: of Home Assistant, of every other app and of the machine's files. Whether to do it is your own choice. Turn it back on as soon as you have your figures.

Steps 2 to 7 were tried on 2026-12-26, with `0.1.0rc2` and version 24.2.1 of that app, on Home Assistant OS 18.4 in an amd64 virtual machine. That machine has no USB disk, so the folder was in `/media` on its own disk. Nobody has yet tried step 1, or any of the steps on a Raspberry Pi.

1. Add the USB disk to Home Assistant: **Settings → System → Storage → Add storage**, with **Local disk** as the type, `usb` as the name and **Media** as the usage. This needs Home Assistant 2026.11 or later, and a disk that is already formatted ([Local disk storage](https://www.home-assistant.io/common-tasks/os/#local-disk-storage)). The disk is then the folder `/media/usb`.
2. Install *Advanced SSH & Web Terminal* from **Settings → Apps → Install app** if you do not have it. It does not start until it has a password or a key for SSH, even if you only use its terminal in the browser: on its **Configuration** tab, open **ssh**, set a password of its own or add your public key under **authorized_keys**, and save. To keep SSH itself closed, empty the port under **Network** and save that too.
3. On its **Info** tab, turn **Protection mode** off. Then start the app, or restart it if it was running.
4. Choose **Open Web UI**, and make a folder on the USB disk with the script in it:

   ```bash
   mkdir -p /media/usb/boardtape-measure
   cd /media/usb/boardtape-measure
   curl -fsSLO https://raw.githubusercontent.com/Boardtape/boardtape/v0.1.0rc4/scripts/measure_performance.py
   ```

5. Run the script. Docker looks for folders on the system itself, not in the terminal app, and there `/media` is `/mnt/data/supervisor/media`. With the command for other Linux machines above, it stops at `read-only file system`.

   ```bash
   HOST_FOLDER=/mnt/data/supervisor/media/usb/boardtape-measure
   docker run --rm --init --user "$(id -u):$(id -g)" \
     -v "$HOST_FOLDER/measure_performance.py:/measure.py:ro" \
     -v "$HOST_FOLDER:/library" \
     --entrypoint python ghcr.io/boardtape/boardtape:0.1.0rc4 /measure.py --library /library
   ```

6. When the script has finished, copy its report. Then remove the folder and the image:

   ```bash
   cd && rm -r /media/usb/boardtape-measure
   docker rmi ghcr.io/boardtape/boardtape:0.1.0rc4
   ```

7. On the app's **Info** tab, turn **Protection mode** on again and restart the app, or uninstall it if you installed it only for this.

Please say in your report whether the steps worked as written, step 1 above all, and what you had to do differently.

## Running it from a checkout

With the server installed in the checkout (`uv sync`) and `ffmpeg` and `ffprobe` on `PATH`:

```bash
uv run python scripts/measure_performance.py --library /mnt/usb/boardtape-measure
```

On macOS the memory figure is not comparable with Linux's, because macOS compresses the memory of an idle process; measure PERF-4 on Linux.

`--help` lists the options: among them `--work-dir`, for the data directory and the recording, `--minutes`, for a shorter recording, `--bitrate`, for its AAC bitrate (128 kb/s by default), `--json`, which prints the figures as JSON as well, and `--make-recording` and `--recording`, to make the recording once and process it in another run, as CI's check of a download larger than memory does.

With a distribution's `ffmpeg` 6.1, such as Ubuntu 24.04's, `--bitrate` above about 192 kb/s gives less than asked: on the script's noise, about 222 kb/s for 256 or 320. The `ffmpeg` 9.1 in the Boardtape image gives what it is asked for, and the default of 128 kb/s is unaffected.

## What to report

The script ends with a block like this one; the figures here are made up:

```text
Boardtape performance measurement (PRD-0001 PERF-3, PERF-4)
  Boardtape 0.1.0rc4, Python 3.12.13, Linux aarch64
  Machine: Raspberry Pi 5 Model B Rev 1.0, 4 CPUs, 7.9 GiB memory
  Library: /library (ext4 on /dev/sda1)
  Work directory: /tmp/boardtape-measure-0a1b2c3d (overlay on overlay)

PERF-3  Processing a 2:00:00 recording (116 MB, 30 chapters), from finished download to published files:
        21.4 s; target under 60 s: meets the target
        probe 0.6 s, plan 0.2 s, render 15.1 s, publish 4.9 s, waiting between steps 0.6 s
        published 3 files, 116 MB: .cue, .jpg, .m4a
PERF-4  Memory of the idle instance:
        151 MiB after start, 164 MiB after processing; target under 300 MiB: meets the target
```

Send everything from *Boardtape performance measurement* to the last figure where your invitation asks, with:

- the USB disk: its make and model, and whether it is a hard disk or an SSD, and on USB 2 or USB 3;
- what the system runs from: SD card, SSD or other;
- whether you ran it on Raspberry Pi OS, on Home Assistant OS, or on another system.

If it fails, it says why on its last line and exits with code 1. Run it again with `--verbose`, which also prints the instance's log, and send that too.
