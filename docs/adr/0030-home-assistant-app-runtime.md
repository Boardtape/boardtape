<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# ADR-0030: How the Home Assistant app runs: a root start that prepares the folders, and the sidecar inside

- **Status:** accepted (2026-12-22). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)): the app's container starts as root, which changes a control that [SECURITY.md](../../SECURITY.md) lists under *Deployment*; the app would redistribute software under licences Boardtape does not ship today; and the folder a library can live in is something users see.
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) HA-1, HA-2, HA-3, HA-4 and HA-6, for issue [#304](https://github.com/Boardtape/boardtape/issues/304) (work package 7.15). Work package 7.9 builds it.
- **Informed by:** the [spike on how the Home Assistant app runs](../spikes/2026-12-home-assistant-app-runtime.md), on the development VM, 2026-12-21.

One decision per ADR. See [How Boardtape plans work](../process.md#3-technical-decisions). Once accepted, an ADR changes only in its status line and for corrections of fact.

## Context

Work package 7.9 packages Boardtape as a Home Assistant app, in a repository of its own, built from the published image. Two things about how it runs are open.

**The folders.** The image runs as user 1000 (the Dockerfile's `USER boardtape`; Compose's `PUID:PGID`). The Supervisor mounts the app's `/data` as `root:root 0755` and the shared media folder as `root:root 0755`, and its app configuration has no key that sets the container's user or the folders' owner. On the development VM the published image, unchanged, does not start: "data directory /data is not writable by uid:gid 1000:1000 (owner 0:0)". Every earlier check there ran the server as root ([spike, folders](../spikes/2026-12-home-assistant-app-runtime.md#results-folders)).

What the Supervisor gives every app, measured: a writable root filesystem, Docker's default capabilities (`CHOWN`, `DAC_OVERRIDE`, `SETUID`, `SETGID` and ten others), no `no-new-privileges`, no seccomp filter, and AppArmor's `docker-default` profile. Apart from the AppArmor profile, none of that can be changed by the app's configuration. The Supervisor loads a profile of the app's own from an `apparmor.txt` beside `config.yaml`, and `apparmor: false` in `config.yaml` turns AppArmor off; this ADR does neither. (Corrected on 2026-12-25: this paragraph and decision 12 said that the AppArmor profile could not be changed either.) So in the app, *SECURITY.md*'s *Deployment* controls (non-root, read-only root filesystem, every capability dropped, `no-new-privileges`) cannot all hold at the container's level, whatever this ADR chooses. Compose is not affected.

Other decisions bound the choice:

- [ADR-0016](0016-download-job-environment.md): download jobs share an empty `DENO_DIR` because no job can write it, and `read_only_deno_dir` passes it only when the server cannot write it. A server running as root, with `DAC_OVERRIDE`, can write it, so every job would build its own Deno cache again (85 MB a job, as ADR-0005's spike measured).
- [ADR-0024](0024-plugin-directory-writers.md): `/data` must stay owned by the server's user or root, and not writable by others.
- [ADR-0005](0005-ytdlp-lifecycle.md): the sidecar image is pinned as `X.Y.Z-deno@sha256:…`, in `deploy/versions.env`, and its major version must match the PO-token plugin's. The sidecar is unauthenticated; upstream warns that an exposed one risks remote code execution.
- [ADR-0028](0028-plugin-outbound-hosts.md): the YouTube source declares the sidecar's host, from `pot_base_url`.
- [ADR-0029](0029-ingress-prefix-header.md): the app requires Home Assistant 2026.12.0.

**The PO-token sidecar.** HA-6 asks that the sidecar, when needed, is installed and connected without the user entering an address, and leaves inside-or-separate to engineering. The YouTube source's default address is `http://127.0.0.1:4416`.

## Options

### Folders

- **A. The published image as it is.** Fails: the server cannot write `/data`, and nothing in the Supervisor's configuration changes that. Tried; it does not start.
- **B. Root throughout.** `USER root` and `boardtape serve` as root. Tried; passes. The server, and every plugin and yt-dlp job it runs, has Docker's default capabilities and can write all of the shared media folder, which other apps' files live in (Music Assistant's, Frigate's, a user's own), and the image's own files on the writable root filesystem. ADR-0016's shared `DENO_DIR` stops being used. Simplest to build.
- **C. A root entrypoint that prepares the folders, then runs everything as 1000** (chosen). Tried; passes, through a backup and restore and through updates in both directions. The server runs as 1000 with no capabilities at all and `no-new-privileges`, set by util-linux's `setpriv`, which the image already has; it can write `/data`, its library folder and `/tmp`, and not the rest of `/media`. PID 1 (`tini`) stays root, and holds the default capabilities, for the life of the container: it only starts the entrypoint, forwards signals and reaps processes. The cost is a script of about twenty lines that runs as root at every start, with its own tests, and a library confined to the folder that script prepares.
- **D. Something the Supervisor offers.** There is nothing: no user, owner or mode key; `map` sets only a folder's type, path and read-only flag; `privileged` only adds capabilities. Home Assistant's documentation tells non-root apps to fix permissions at start, as option C does. Checked in the documentation and the Supervisor's schema; option A is what it gives.
- *Not tried:* making the folders writable by everyone from a root entrypoint (it needs the root start of C and gives every process in the container write access); and a root server that runs only its download jobs as 1000 (a change to the server, and plugins would still run as root).

### The sidecar

- **E. Inside the app** (chosen). The sidecar's `/app` folder, copied from its pinned image, run by the entrypoint with Boardtape's own Deno, on `127.0.0.1:4416`, as a user of its own with no capabilities. Tried; passes. The YouTube source's default address reaches it, so there is nothing to install or enter. No other app can reach it: tried from Terminal & SSH, which was refused. It cannot read `/data`. It is updated with the app, so its major version always matches the plugin's. The app always uses about 85 MiB more memory (190 MiB idle, against 101 MiB without it), and its image grows by 19.0 MiB compressed. Boardtape becomes the distributor of the sidecar: its `GPL-3.0-only` server, 169 npm packages, and the native libraries that its `canvas` module bundles (cairo, GLib, FreeType and others, LGPL among them), with their licences and the GPL's source offer. Two processes in one container need a small supervisor; the test used a shell loop that restarts the sidecar, which was not exercised.
- **F. An app of its own, from upstream's image.** `image: brainicism/bgutil-ytdlp-pot-provider` and the app version `2.0.2-deno`. Tried; passes. Boardtape redistributes nothing, as with Compose today. But the Supervisor pulls by tag and cannot pin a digest, against ADR-0005; the user installs and updates a second app, and an update to one and not the other can break the major-version match (ADR-0005 then fails the job); and every app on the Supervisor's network, and Home Assistant Core, can ask it for tokens, which Terminal & SSH did. Boardtape finds it by its host name, the repository's hash and its slug, which is the same prefix as Boardtape's own host name; that was tried with local apps only. Memory is the same as E.
- **G. An app of its own, from an image Boardtape publishes** (`FROM` upstream's image by digest). Pinned as ADR-0005 wants, but Boardtape redistributes all of option E's content and more (upstream's Debian base), and keeps F's second install, drift and exposure. Tried only as a local build of the same image (D1 in the spike), which behaves as F.
- **H. No sidecar, or an address the user enters.** HA-6 rules it out.

## Decision

Accepted on 2026-12-22 by the product owner, @aegenes, in a [comment on #379](https://github.com/Boardtape/boardtape/issues/379#issuecomment-7932712610):

> Decision: ADR-0030 accepted as recommended.
>
> I approve the root start of decisions 1 to 7, and the change it makes to `SECURITY.md`'s *Deployment* control for the Home Assistant app (decision 12). I approve `/media/boardtape` as the one library folder for v0.1; 7.9 checks that a full Home Assistant restore of the media folder leaves the library writable, and raises it in its pull request if not. I approve the sidecar inside the app, always on, and the licences it brings: the sidecar's GPL-3.0-only server with its source offer, its npm packages' licences, and the licences of the libraries that `canvas` bundles.

Options C and E. The decisions below are the decision.

### The image

1. **The app's image is built in the app repository, `FROM` Boardtape's published image pinned by digest.** It adds only the entrypoint of decisions 2 to 7, the sidecar of decision 8, and `USER root`. The published image, its user and Compose do not change.

### The start, as root

2. **`ENTRYPOINT ["tini", "-g", "--", <entrypoint>]`, and `init: false` in `config.yaml`.** `tini` is PID 1, as root, and passes signals to the whole process group, so a stop reaches the server and the sidecar.
3. **`/data`:** owned `1000:1000`, mode `0700`. Every entry under it (on the same file system, links not followed) that is not `1000:1000` is given to `1000:1000`, and every entry that has a group or other permission bit loses it. This repairs a restore, which gives files back `0644` (measured), and anything a root process left, the Supervisor's `options.json` included, which the server can then read.
4. **The library folder, `/media/boardtape`:** created `0755` if it is missing, and given to `1000:1000` if it is not already. Nothing else in `/media` is touched. It is the folder the first-library step offers (HA-3). A library in a folder elsewhere under `/media` that the server cannot write fails when it is created, because the storage plugin cannot write the library's marker there (LIB-3). That failure was not tried on the development VM; 7.9 checks that its message names the folder.
5. **Nothing else runs as root.** The entrypoint stops the app, with a message in its log, if any step fails.
6. **The server is started with** `setpriv --reuid=1000 --regid=1000 --clear-groups --inh-caps=-all --bounding-set=-all --no-new-privs -- boardtape serve`: user and group 1000, no supplementary groups, every capability set empty, the bounding set included, and `no-new-privileges`.
7. **A test in the app repository** runs the image with `/data` and `/media` owned by root, and with files in `/data` owned by root and `0644`, and checks the owners and modes after the start, the server's user, capabilities and `NoNewPrivs`, and that the server cannot write `/media`.

### The sidecar

8. **The sidecar runs inside the app.** Its `/app` folder is copied, owned by root and read-only to it, from `brainicism/bgutil-ytdlp-pot-provider` at the tag and digest in `deploy/versions.env`, which the app repository's pin check keeps equal, and Renovate bumps with the plugin. It runs with Boardtape's own Deno and the permissions upstream's image gives it (`--allow-env --allow-net --allow-ffi=/app/node_modules --allow-read=/app/node_modules`), listening on `127.0.0.1:4416` only, as a user of its own (1993, its user in upstream's image) with the same `setpriv` options as decision 6. It is started before the server, restarted when it exits, and stopped with the app. If a PO token cannot be minted with Boardtape's Deno, 7.9 copies the sidecar image's own Deno beside it (40.8 MiB compressed), as this decision allows, and says so in its pull request.
9. **The YouTube source reaches it at its default address,** `http://127.0.0.1:4416`, the default of `youtube.pot_base_url`, so the app sets nothing and the user enters nothing. The source declares that host (ADR-0028).
10. **It is always on,** whether or not a YouTube source is used; the app has no option to turn it off.
11. **The app ships the sidecar's licences:** upstream's `LICENSE`, the licence of every npm package in `/app/node_modules`, the notices of the libraries that `canvas` bundles, and the GPL-3.0 offer of the server's source at the pinned release. A check in the app repository fails when a package or library in the image has no licence file there.

### What *SECURITY.md* says

12. **Its *Deployment* item says, for the Home Assistant app,** that the container starts as root only to prepare `/data` and `/media/boardtape`; that the server and the sidecar then run without root, capabilities or new privileges; that the root filesystem is writable and the container keeps Docker's default capabilities, because the Supervisor offers no setting for them; that it keeps AppArmor's default profile, because the app ships none of its own; and that the sidecar listens on the container's loopback only. 7.9 writes it, or 8.4 if 7.9 has merged before it.

## Consequences

- **The app runs as the standalone image does, from the server's point of view:** user 1000, its own folders, the shared `DENO_DIR` of ADR-0016 in use, `/data` as ADR-0024 requires (`0700`, the server's). Plugins and yt-dlp jobs cannot write the shared media folder outside Boardtape's library.
- **One root step at every start,** which a bug could turn into a way to change the owner of something else. It touches only `/data` and the top of `/media/boardtape`, does not follow links, and is tested in the app repository.
- **One library folder.** A user who wants the library in another folder of `/media`, made by another app or by Samba, cannot use it in v0.1.
- **The sidecar costs every app user about 85 MiB of memory and 19 MiB of download,** including those who never use YouTube. On a 2 GB Raspberry Pi with Music Assistant beside it that is noticeable but not decisive; an option to turn it off would be a change request.
- **Boardtape becomes a distributor of the sidecar and its dependencies,** with licence work that 7.9 and the release checks carry. Should that prove too much, option F is the fallback, and costs a second install.
- **Not decided here, for 7.9:** whether the app's backup is `hot` (the Supervisor's default; the spike's restore was clean, with no writes during the backup) or `cold`, which stops the app for the backup and so never catches the database between two writes; and why a stopped test app showed the state `error`.
- **Not tried, for 7.9's check:** the restart of the sidecar, a PO token minted with Boardtape's Deno, an install from the app repository (so option F's host name and the arm64 image), and a full Home Assistant backup and restore of the media folder.
- **A condition of the decision:** 7.9 checks that a full Home Assistant restore of the media folder leaves the library writable, and raises it in its pull request if not. If such a restore gives the library's files back to root, the server cannot rename or trash them, and decision 4 would have to give the whole library folder to 1000.
- **Worth revisiting** if the Supervisor gains a setting for the container's user or its capabilities, or if PO tokens stop being needed, when the sidecar could go.
