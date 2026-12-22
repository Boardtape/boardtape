<!--
SPDX-FileCopyrightText: 2026 The Boardtape contributors
SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Spike: how the Home Assistant app runs

- **Date:** 2026-12-21
- **Issue:** [#304](https://github.com/Boardtape/boardtape/issues/304), work package 7.15 of the [Phase 1 implementation plan](../plans/phase1-implementation-plan.md#m7-settings-and-diagnostics)
- **Informs:** [ADR-0030](../adr/0030-home-assistant-app-runtime.md); PRD-0001 [HA-1 to HA-4 and HA-6](../prd/0001-phase1-v0.1.md)
- **Tested against:** Home Assistant OS 18.4, Supervisor 2026.12.4, Core 2026.12.2, on the [development VM](../development/home-assistant-dev-vm.md), amd64, restored by the product owner from its `ready` snapshot. Boardtape's published image `ghcr.io/boardtape/boardtape:0.1.0a3` (index `sha256:7ea2fa92…`), and the sidecar image `brainicism/bgutil-ytdlp-pot-provider:2.0.2-deno` (index `sha256:addc1371…`), the pin in `deploy/versions.env`.

## Questions

1. **Folders.** The image runs as user 1000. Can it write the `/data` folder and the media folder the Supervisor mounts? If not, what makes it able to, and at what cost to the controls [SECURITY.md](../../SECURITY.md) lists under *Deployment*?
2. **The PO-token sidecar (HA-6).** Does it work inside the app, and as an app of its own? For each: how Boardtape reaches it, who else can reach it, what it costs in memory and image size, how it is updated, and what Boardtape would have to redistribute.

## Pass criteria

From the plan's 7.15 row: each option is tried on the development VM. An option passes when, in the app, the server starts, an administrator is created, a library is made in the media folder, and a synthetic recording is imported and published into it. For the sidecar, when Boardtape's container gets an answer from its `/ping`.

## Method

Every test app was a throwaway local app in `/local_apps`, built on the VM by the Supervisor from a small Dockerfile `FROM` the published `0.1.0a3` image, pinned by digest. That is how work package 7.9 is to build the real app ("from the published image, never from this repository's Dockerfile"), and each built in under a minute, where a build of the whole Dockerfile on the VM takes 17 minutes. None of these files is in the repository.

Each Boardtape test app had `ingress: true`, `ingress_port: 8000`, `init: false`, the `media` folder mapped read and write, and three environment variables: `BOARDTAPE__HOME_ASSISTANT__ENABLED=true`, `BOARDTAPE__IMPORTS__ROOTS=["/media/boardtape-test"]`, and the folder its library was to use, a different one per app. A check script ran in the container beside the server, as the server's own user, and printed to the app's log:

- its own `/proc/self/status` (user, groups, capabilities, `NoNewPrivs`, seccomp), its AppArmor profile, PID 1's user, and how `/`, `/data` and `/media` are mounted;
- the owner and mode of every file in `/data`, and whether it could write `/data`, `/media` and the library folder;
- then, once the server's health route answered: `boardtape create-admin` with a random password (kept in `/data`, never printed), a sign-in through the API on `127.0.0.1`, a local storage instance and a library on the library folder, and `boardtape import-dir` of one synthetic file. The file is a copy of the dev VM's generated *Synthetic Live Set 003* (sine tones, made-up names), renamed `Synthetic Live Set 003 [BTcheck0001].m4a` so that its name carries an identifier;
- the jobs' states, and the owner and mode of every file published into the library;
- the container's memory, from its cgroup.

The sidecar's `/ping` was asked from the same script, and with `curl` from the Terminal & SSH app, which stands for any other app on the Supervisor's network. No PO token was asked for: minting one contacts Google, and checks here make no YouTube request. Memory was read with `ha apps stats` after three minutes idle.

The VM was reached over SSH through the Mac Mini host, on port 22 of the Terminal & SSH app (`core-ssh`). Port 22222, the Home Assistant OS host's own SSH, refused connections. Nothing was run on the host beyond the jump.

## Results: folders

### What the Supervisor gives an app

Measured in every test app:

| | Value |
|---|---|
| `/data` | `root:root`, mode `0755`, bind-mounted from `/supervisor/apps/data/<slug>`. `/data/options.json` is `root:root 0600`, rewritten by the Supervisor before each start |
| `/media` | `root:root 0755`, the whole shared media folder (`/supervisor/media`) |
| Root filesystem | read and write |
| Capabilities | Docker's default bounding set, `00000000a80425fb`: `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `FSETID`, `KILL`, `SETGID`, `SETUID`, `SETPCAP`, `NET_BIND_SERVICE`, `NET_RAW`, `SYS_CHROOT`, `MKNOD`, `AUDIT_WRITE`, `SETFCAP` |
| `NoNewPrivs` | 0 |
| Seccomp | 0, no filter |
| AppArmor | `docker-default (enforce)` |
| Container user | the image's `USER`; `config.yaml` has no key for it |

The Supervisor's app configuration has no key that sets the container's user, the owner or mode of `/data`, a read-only root filesystem, dropped capabilities or `no-new-privileges` ([app configuration](https://github.com/home-assistant/developers.home-assistant/blob/master/docs/apps/configuration.md); the schema in the Supervisor's [`apps/validate.py`](https://github.com/home-assistant/supervisor/blob/main/supervisor/apps/validate.py)). `map` chooses a folder type, its path and whether it is read-only; `privileged` only adds capabilities; `/data` is always mapped and writable. So nothing the Supervisor offers changes the result of option A below. Home Assistant's own documentation says an app runs as root by default and suggests running as root or fixing permissions at start ([2020 Supervisor update](https://github.com/home-assistant/developers.home-assistant/blob/master/blog/2020-10-29-supervisor-update.md)).

### A. The published image as it is (user 1000)

The server did not start. Its last line:

```
error: data directory /data is not writable by uid:gid 1000:1000 (owner 0:0); chown it to 1000:1000 (PUID:PGID in Docker)
```

The app's state was `error`. The check script could not write `/data` or `/media`.

### B. Root throughout

`USER root`, and an entrypoint that creates the library folder if it is missing and runs `boardtape serve` as root.

- Passes: the server started, migrated a new database, and the import ran through `pipeline.import`, `probe`, `plan`, `render` and `publish`, all `succeeded`.
- The server had every capability in the default set, `CAP_DAC_OVERRIDE` included, and could write anywhere in `/media` and on the root filesystem.
- Everything it wrote is root's: `/data/boardtape.db` `0600`, `/data/work` `0700`, the library's marker and the published `.m4a` `0644`. `/data` itself stayed `0755`: the server makes its data directory `0700` only when it creates it.
- Memory: 128 MiB after the import, 249 MiB at its peak.

### C. A root entrypoint that prepares the folders, then runs everything as 1000

`USER root`, and `ENTRYPOINT ["tini", "--", "sh", "/opt/check/entry.sh"]`. The script, as root:

1. `chown 1000:1000 /data`, `chmod 0700 /data`;
2. gives every entry under `/data` that is not `1000:1000` to `1000:1000` (`find -xdev … -exec chown -h`), and removes group and other bits from every entry that has any (`chmod go-rwx`);
3. creates the library folder if it is missing (`0755`) and gives it to `1000:1000` if it is not already; nothing else in `/media` is touched;
4. then `exec setpriv --reuid=1000 --regid=1000 --clear-groups --inh-caps=-all --bounding-set=-all --no-new-privs -- boardtape serve`.

`setpriv` is util-linux's (2.38.1), already in the image: nothing was added. It needs no setuid bit, only the `SETUID` and `SETGID` capabilities that the container has while it is root.

- Passes: the same five jobs `succeeded`.
- The server, and the check script started the same way: user and group 1000, no supplementary groups, every capability set empty, the bounding set included, `NoNewPrivs` 1. It could write `/data` and its library folder, and **could not write `/media`** (`EACCES`).
- Everything it wrote is `1000:1000`: `/data` `0700`, the database `0600`, the library's files `0644`, which Music Assistant, running as root, can read.
- `/data/options.json` became `1000:1000 0600` through step 2.
- Memory: 132 MiB after the import, 251 MiB at its peak; 101 MiB idle.

With `tini -g` in place of `tini` (variant E's last build), PID 1 was `tini` as root and the only root process; it passed the stop signal to the server and the sidecar, and `ha apps stop` returned in 0.75 s.

### Backup and restore (HA-4), with option C

1. `ha backups new --app local_bt_drop`, a partial backup of the app alone, while it ran (the Supervisor's default `backup: hot`).
2. `ha apps uninstall`, which deletes the app's `/data`.
3. `ha backups restore <slug> --app local_bt_drop --homeassistant=false`, then start.

The restored app started, the old administrator signed in with the old password, and the library and its published file were there. The backup's archive holds every entry with its owner (`1000/1000`) and mode (`0600` files, `0700` directories). **After the restore, every file in `/data` was `0644`**, `secrets.key` and the database included, still owned by 1000; directories kept their modes. Step 2 of option C's entrypoint put them back to `0600` at the next start. Without it, the server's own check would not notice: it sets modes only on what it creates.

The backup was taken from a running app with a SQLite database in WAL mode: the archive holds `boardtape.db`, `boardtape.db-wal` and `boardtape.db-shm`. It restored cleanly here, with no writes going on during the backup.

### An update between the two (HA-5)

The same app was updated twice through `ha apps update`, by changing its version in `config.yaml`: from option C to option B (0.0.2) and back to option C (0.0.3). Both updates kept the database, the administrator and the library. In the root run, the Supervisor's `options.json` was `root:root` again; the next start under option C gave it back to 1000 and tightened the modes left by the restore, and the server started.

## Results: the PO-token sidecar

### D. As an app of its own

Two ways, both local apps with `init: true` and no ports:

- **D1**, a Dockerfile of one line, `FROM brainicism/bgutil-ytdlp-pot-provider:2.0.2-deno@sha256:addc…`, built on the VM in 18 s;
- **D2**, `image: brainicism/bgutil-ytdlp-pot-provider` and `version: "2.0.2-deno"` in `config.yaml`, with no Dockerfile. The Supervisor pulled upstream's image by that tag. Its `image` key takes a name and appends the app's version as the tag, so it cannot pin a digest.

Both started (`Started POT server (v2.0.2) on address 0.0.0.0:4416`), and:

- Boardtape's test app reached it by its app host name, `http://local-bt-pot:4416/ping`, answered `{"version":"2.0.2"}`. A local app's host name is `local-` and its slug with `_` as `-`; an app from a repository gets the repository's hash in its place (`d5369777-music-assistant` on this VM), the same for every app in one repository. That was not tried with a repository, only with local apps.
- **Terminal & SSH reached it too,** at the same address. Any app on the Supervisor's network, and Home Assistant Core, can ask it for tokens. Upstream warns that the server is unauthenticated and that an exposed one risks remote code execution (ADR-0005).
- Memory: 81 MiB idle (155 MiB in the first seconds after the start).

### E. Inside the app

Option C, plus the sidecar's `/app` folder copied from its image (`COPY --from=…@sha256:addc… --chown=0:0 /app /app`), started by the entrypoint before it drops to 1000:

```
setpriv --reuid=1993 --regid=1993 --clear-groups --inh-caps=-all --bounding-set=-all --no-new-privs -- \
  env HOME=/tmp DENO_DIR=/app/.cache/deno … sh -c 'while :; do deno run --allow-env --allow-net \
  --allow-ffi=/app/node_modules --allow-read=/app/node_modules /app/src/main.ts --host 127.0.0.1; sleep 5; done' &
```

- Passes: `Started POT server (v2.0.2) on address 127.0.0.1:4416`, and the server's container got `{"version":"2.0.2"}` from `http://127.0.0.1:4416/ping`. That is the YouTube source's default sidecar address, so a source would need no setting. The import passed as in option C.
- **Terminal & SSH could not connect** to `local-bt-dropot:4416` (connection refused): the sidecar listens on the container's loopback only.
- The sidecar ran as uid 1993 with no capabilities, and **could not list `/data`** (`0700`, the server's).
- First with the sidecar image's own Deno (2.9.5) copied to `/opt/bgutil/deno`; then with Boardtape's own Deno (2.9.9, `/usr/local/bin/deno`) and no second copy. Both started and answered `/ping`. Neither minted a token, so whether 2.9.9 runs the token code as 2.9.5 does is not shown.
- Memory: 190 MiB idle for the whole app, against 101 MiB for option C alone: the sidecar costs about 85 MiB either way.
- Image: the sidecar adds its `node_modules` and source, 19.0 MiB compressed (125 MB unpacked), and with its own Deno a further 40.8 MiB. Its image is 88.3 MiB compressed in all, of which 28.4 MiB is its Debian base, which option E does not need.
- The restart loop was not exercised: the sidecar was never killed.

### What the sidecar's image holds

Read from the image, `2.0.2-deno`, amd64 and arm64 alike:

- the server, `GPL-3.0-only`;
- 169 npm packages in `/app/node_modules`. Their declared licences: MIT (155), ISC (10), BSD-2-Clause (6), BSD-3-Clause (5), Apache-2.0 (3), MIT-0 (2), CC0-1.0, BlueOak-1.0.0, 0BSD, `(MIT OR WTFPL)`, `(BSD-2-Clause OR MIT OR Apache-2.0)` and `(Apache-2.0 AND BSD-3-Clause)` (one each);
- `canvas`, 53 MB, a native module that bundles its own shared libraries: cairo, GLib and GIO, FreeType, fontconfig, FriBidi, gdk-pixbuf, giflib, libffi and others. These carry licences of their own (LGPL among them) that the npm field does not show.

Boardtape's image already ships the bgutil *plugin* and its `GPL-3.0` licence, and Deno with its notices. It does not ship the server, its npm packages or `canvas`'s libraries.

## Not run

- A real PO token, or any YouTube request.
- The sidecar's restart loop, and what happens to its process when only the server exits.
- An install from an app repository, so the repository-hash host name of option D, a build on arm64, and the app's real update path from a published version.
- A full Home Assistant backup with the media folder, and its restore: whether the library's files come back owned by 1000.
- A library in a folder under `/media` other than the one the entrypoint prepares. By option C's design the server cannot write one that is root's.
- A backup taken while the server is writing.
- The app's UI through Ingress: no browser was used, so the panel was not opened. The server listened on port 8000 as user 1000, as earlier checks did as root.

## Seen on the way

- After `ha apps stop`, every Boardtape test app showed the state `error`, though its log ended `Finished server process` and the stop took under a second. The sidecar app (option D) did the same. It looks like the exit status after `SIGTERM`; it was not looked into. Work package 7.9 should check what a stopped app shows.
- The test apps used `0.1.0a3`. Nothing about the folders depends on the release. The YouTube source's default sidecar address, `http://127.0.0.1:4416`, is the same in `0.1.0a3` and on `main`, where it is also the default of the boot-time setting `youtube.pot_base_url`.
