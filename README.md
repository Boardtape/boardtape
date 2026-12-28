![A pixel-art concert: three musicians on a stage in front of a big screen, with a crowd holding up phones. Below it: "Your favorite rendition was performed live."](docs/assets/concert.png)

# Boardtape

**An open-source archiver for live performances:** DJ sets, concerts, festival streams and radio sessions.

Boardtape pulls recordings in from pluggable sources and matches them with setlists and chapter timings. It then publishes them into a clean library: each recording gets embedded chapters, a `.cue` sidecar, tags and artwork, and your media server is told to refresh.

> **Status: Phase 1, in progress. The release candidate `0.1.0rc4` is out: for testing, not yet for real use.**
> - Install it [inside Home Assistant](#home-assistant), with [Docker Compose](#docker-compose), with [Docker alone](#docker-without-compose) or [from PyPI](#from-pypi), then follow [First run](#first-run).
> - Paste a YouTube address on the Ingest screen, or [subscribe](#subscriptions) to a playlist or a channel, and Boardtape downloads each recording, gives it chapters from its tracklist, and publishes a tagged `.m4a` with a `.cue` file and a cover to your library folder. It then tells [Music Assistant or a webhook](#players) what changed.
> - Tracklists come from the recording itself, from a CUE file, or from 1001tracklists through [the bookmarklet](#tracklists-and-the-bookmarklet). The Settings screen sets up everything else without the API.
> - A database from `0.1.0a2` or `0.1.0a3`, and the data of the `0.1.0a3` Home Assistant app, are not kept: see [Upgrading from an alpha](#upgrading-from-an-alpha).
> - Keep an instance on a trusted network ([SECURITY.md](SECURITY.md)).
> - The plugin SDK is 0.x and unstable. Don't build plugins against it yet.
> - See [Versioning and stability](#versioning-and-stability), the [roadmap](docs/roadmap.md) and the [ADRs](docs/adr/).

## What it does

!["Every track becomes a chapter." The cover of Harbor Lights After-Hours Set beside a table that gives the start time, performer and title of its first seven tracks.](docs/assets/chapters.png)

- **Ingest.** Add single recordings by their address, or subscribe to YouTube playlists and channels.
  - YouTube is the first source, and works cookie-free. A fresh install has a YouTube source instance already. Paste an address on the Ingest screen, look at its preview, and add it, or subscribe to a playlist or a channel from its preview. The Settings screen lists the subscriptions; each can be run now, paused, resumed or deleted.
  - The bgutil provider sidecar supplies PO tokens when YouTube asks for them. Its Compose profile, `youtube`, starts it, and the Home Assistant app runs it inside the app. Without it, downloads go ahead without PO tokens.
  - The Settings screen's *Sources* section shows what the YouTube source downloads with: the versions of yt-dlp, Deno and the parts they use, whether the sidecar answers and whether its version fits, and whether cookies are configured. It is also where its cookies, its proxy and extra yt-dlp options are set.
  - *Update yt-dlp now*, in the same section, installs the newest yt-dlp release from the Python package index (pypi.org, over HTTPS) under the data directory, for every YouTube source, when YouTube has changed faster than Boardtape's image. It is used only once it has passed a self-test, and only while it is newer than the yt-dlp in the image; a newer image replaces it at startup. Boardtape never looks for a newer yt-dlp by itself. See [ADR-0005](docs/adr/0005-ytdlp-lifecycle.md#bundled-versions-and-the-override).
  - Files you already have can be imported: `.m4a` files named as yt-dlp names them, `Title [id].m4a`, in an import root (`imports.roots`). `boardtape import-dir DIRECTORY --library LIBRARY` reports what it would import and skip (`--dry-run`), then queues the rest; the Ingest screen does the same. The original files are only read.
  - Downloads check the library's free space before they start.
  - More sources come as plugins.
- **Enrich.** A recording gets its chapters from a tracklist.
  - A YouTube recording's own chapters, or the timestamps in its description, become a tracklist with no further request.
  - A 1001tracklists export, handed over by the bookmarklet, or a tracklist file in CUE format, dropped or pasted, is previewed row by row on the Ingest screen, and attached with one click. CSV files are not read yet.
  - The chapter editor on a performance's page corrects a tracklist. `w/` mashup rows are merged into one chapter, and rows whose timestamps can't be used are kept as `REM SKIPPED` lines in the CUE file, with the reason.
- **Publish.** Each recording gets embedded MP4 chapters, a CUE sidecar, normalized tags and a square JPEG cover, embedded in the file and beside it, written into a library layout you control.
  - Files only ever appear by atomic rename, and unchanged files are never rewritten.
  - A performance's page edits its details and artwork, checks and repairs its files, and deletes it to a trash that keeps it for 30 days. The Settings screen moves a library's files to a new layout, and checks them.
- **Deliver.** Notify Music Assistant, or anything with a webhook (Jellyfin, Plex, Navidrome, Home Assistant).
  - The Music Assistant player rescans only the library folder Boardtape publishes to. The webhook player sends signed JSON that a receiver can verify, or a request you design for a media server's refresh endpoint. See [Players](#players).
- **Follow and manage it.** The Activity screen shows each job as it runs, with its log, says why a job failed, and retries or cancels it. The Archive lists every performance. Settings, *Security*, changes the password, makes API keys for scripts, and shows the audit log of what each account did.
- **Run it your way.** As a Home Assistant app, in Docker, or from PyPI, on amd64 and arm64, with SQLite or PostgreSQL. Settings' *Diagnostics* section, and `boardtape doctor`, say what is wrong and what to do about it.

## How it's built

Boardtape is a small core, with everything that talks to the outside world behind a plugin interface. A plugin is a Python package that implements one of four protocols from `boardtape-sdk` and registers under the matching entry-point group: `boardtape.sources`, `boardtape.setlists`, `boardtape.storage` or `boardtape.players`. The first-party plugins register through the same entry points as anyone else's, each one only once it works. The server discovers every plugin when it starts, and quarantines one that fails to load instead of taking the server down. Third-party plugins are installed in `plugins` under the data directory, `/data/plugins` in the container ([ADR-0015](docs/adr/0015-plugin-install-directory.md)), which the server adds to the end of `sys.path` before discovery. `GET /api/v1/plugins`, and the Settings screen's *Plugins* section, list every plugin found, each with its state, such as *Failed to load*.

```mermaid
flowchart LR
    bm["Bookmarklet<br/>1001tracklists"] --> api
    api["Web UI · API · CLI"] --> jobs["Jobs and<br/>scheduler"] --> core

    subgraph core["Core pipeline"]
        direction TB
        probe["Probe (ffprobe)"] --> plan["Chapter planner"] --> rend["Renditions<br/>MP4 chapters · CUE<br/>tags · artwork"]
    end

    src{{"Source plugin<br/>YouTube"}} --> jobs
    jobs --> work[("Work directory<br/>working copies")]
    set{{"Setlist plugins<br/>1001tracklists · YouTube · manual"}} --> core
    core --> sto{{"Storage plugin<br/>local"}} --> lib[("Your library")]
    jobs --> ply{{"Player plugins<br/>Music Assistant · webhook"}} --> srv["Your media<br/>server"]
    api --- db[("Database<br/>SQLite or PostgreSQL")]
    jobs --- db
```

Hexagons are plugins, cylinders are storage (the database and folders on disk), and every shape in the diagram exists today. The database holds the performances, the settings and the jobs queue. Players are told by a job of their own, which a publish queues once its files are in place. Subscriptions are the scheduler's: it checks each one on its schedule and queues what is new. The full design is in [ADR-0001](docs/adr/0001-architecture.md).

## Install

There are four ways to install Boardtape, and each runs the same server. Inside Home Assistant, Home Assistant signs you in; the other three start with the same [first run](#first-run).

| Route | For | Pre-release to install |
|---|---|---|
| [Home Assistant](#home-assistant) | Home Assistant OS, beside Music Assistant | the app's `0.1.0rc4`, experimental |
| [Docker Compose](#docker-compose) | a home server or NAS with Docker | image `0.1.0rc4` |
| [Docker without Compose](#docker-without-compose) | Docker, with the container run your own way | image `0.1.0rc4` |
| [From PyPI](#from-pypi) | a machine without containers | package `boardtape==0.1.0rc4` |

The image is `ghcr.io/boardtape/boardtape`, for amd64 and arm64. Pin a version: there is no `:latest` until `0.1.0` ([Versioning and stability](#versioning-and-stability)).

### Home Assistant

Boardtape runs inside Home Assistant as the [Boardtape app](https://github.com/Boardtape/home-assistant-app), which Home Assistant builds on your machine from the published image. It needs Home Assistant 2026.12.0 or later. In short: open **Settings**, **Apps**, **Install app**, add `https://github.com/Boardtape/home-assistant-app` under **Repositories** in the menu at the top right, install **Boardtape**, start it, and open it from the sidebar. Home Assistant signs you in.

[![Open your Home Assistant and add the Boardtape app repository](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FBoardtape%2Fhome-assistant-app)

The button opens your own Home Assistant and offers to add the app's repository, with its address filled in.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/home-assistant-archive-dark.png">
  <img src="docs/assets/home-assistant-archive-light.png" alt="Boardtape open inside Home Assistant: the sidebar on the left, and the Archive with three published live sets.">
</picture>

The app's own page, [Boardtape for Home Assistant](https://github.com/Boardtape/home-assistant-app/blob/main/boardtape/DOCS.md), is written for Home Assistant users, and Home Assistant shows it in the app's **Documentation** tab: the install, the first library in `/media/boardtape`, Music Assistant, the bookmarklet, imports, the app's options, backups and updates. (Home Assistant called its apps *add-ons* until 2026.)

### Docker Compose

It needs Docker Compose v2, the `docker compose` command: `docker compose version` prints its version. Docker's own packages include it. On Ubuntu, the `docker.io` package does not, so install `docker-compose-v2` as well (`sudo apt install docker-compose-v2`).

The deployment is two files in [`deploy/compose`](deploy/compose/compose.yaml), `compose.yaml` and `.env.example`. Take them from the release you install, into a folder of their own, and run the rest there:

```bash
mkdir boardtape && cd boardtape
curl -fsSLO https://raw.githubusercontent.com/Boardtape/boardtape/v0.1.0rc4/deploy/compose/compose.yaml
curl -fsSLO https://raw.githubusercontent.com/Boardtape/boardtape/v0.1.0rc4/deploy/compose/.env.example
cp .env.example .env                    # pins BT_VERSION; set PUID/PGID
mkdir -p data library                   # create both bind mounts first ...
sudo chown 1000:1000 data library       # ... owned by your PUID:PGID from .env
docker compose --profile youtube up -d  # Boardtape, and the PO-token sidecar
docker compose logs boardtape           # the setup token, for the first run
```

Then open `http://127.0.0.1:8000/` on the same machine, and go on with [First run](#first-run). On SQLite, the default, the server creates and migrates its database when it starts; on PostgreSQL, run `docker compose run --rm boardtape boardtape migrate` first ([Configuration](#configuration), *Database*).

- **Version.** `.env.example` pins `BT_VERSION=0.1.0rc4`. Without a `.env`, Compose asks for `:latest`, which only exists once the first *stable* release is on GHCR (pre-releases never move it), so the pull fails.
- **Mounts.** The container runs as `PUID:PGID` on a read-only root filesystem. `/data` (database, `config.yaml`, the work directory) and `/library` (your published files) must both be mounted, and both must be writable by `PUID:PGID`. If `data/` or `library/` don't exist, Docker creates them owned by root. Boardtape then stops at startup with a one-line error that names the `uid:gid` to `chown` `data/` to. The image declares no volume for `/library`, so Docker never creates an anonymous one that `docker run --rm` or a prune would delete. The library goes in `/library`, which the first run offers.
- **The PO-token sidecar.** The `youtube` profile starts the bgutil PO-token sidecar beside Boardtape (`--profile` goes before `up`). The Compose file tells Boardtape where it is (`youtube.pot_base_url`, under [Configuration](#configuration)), so there is nothing else to set; the Settings screen's *Sources* section says whether it answers. Without the profile, downloads go ahead without PO tokens. A YouTube source that has a sidecar address of its own, set by hand for an earlier version, keeps it. The sidecar runs read-only with every capability dropped and publishes no port.
- **Import root.** `./import` (`BT_IMPORT` in `.env`) is mounted read-only at `/import`, the import root Compose sets. To import what is in it: `docker compose exec boardtape boardtape import-dir /import --library "My Library"`, or the Ingest screen. It only needs to be readable by `PUID:PGID`.
- **Port.** Compose publishes the port on `127.0.0.1` only (`BT_BIND` in `.env`), so other machines can't reach it until you [let them](#reaching-it-from-another-machine).
- **Health.** The image's health check reads `status` from `/api/v1/system/health`. `docker ps` shows the container `unhealthy` when that is not `ok`: the database does not answer, or the job worker or the scheduler is not running. The endpoint still answers `200` then, with `"status":"degraded"` and a word for each part, and `docker inspect` shows the status the check last read; the server log says why. Docker does not restart an unhealthy container, and a fresh instance waiting for setup counts as healthy.
- **No edits to the Compose file.** It is meant to be used as it is. `.env` sets only what the Compose file reads from it: the `BT_*` variables, `PUID`, `PGID`, `TZ` and `BGUTIL_IMAGE_TAG`. A `BOARDTAPE__*` variable put in `.env` does not reach the container. Put any other setting, such as PostgreSQL's `database.url`, in `config.yaml` in the data folder, which is `/data/config.yaml` in the container ([Configuration](#configuration)). Three keys have no effect there, because the Compose file always sets them itself, and the environment overrides `config.yaml`: `server.allowed_hosts` (use `BT_ALLOWED_HOSTS` in `.env`), `imports.roots` (always `/import`; `BT_IMPORT` in `.env` chooses the folder mounted there) and `youtube.pot_base_url` (always the sidecar's; a YouTube source can have an address of its own). The image can talk to PostgreSQL out of the box: it uses Debian's `libpq5` through psycopg's pure-Python implementation, and doesn't ship `psycopg-binary`.
- **Building locally.** In a clone of this repository, `docker compose -f compose.yaml -f compose.build.yaml up -d --build`, run in `deploy/compose`, builds the image from the checkout and tags it `boardtape:dev`.

### Docker without Compose

Run the image with the same protections the Compose file sets, and both folders mounted:

```bash
mkdir -p data library
sudo chown 1000:1000 data library
docker run -d --name boardtape --restart unless-stopped \
  --user 1000:1000 --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /tmp:rw,size=256m,noexec,nosuid,nodev \
  -p 127.0.0.1:8000:8000 \
  -v "$PWD/data:/data" -v "$PWD/library:/library" \
  ghcr.io/boardtape/boardtape:0.1.0rc4
docker logs boardtape                   # the setup token, for the first run
```

Settings go in as `BOARDTAPE__*` environment variables (`-e`), or in `data/config.yaml` ([Configuration](#configuration)). To import files, mount a folder read-only and name it in `BOARDTAPE__IMPORTS__ROOTS`, for example `-v "$PWD/import:/import:ro" -e BOARDTAPE__IMPORTS__ROOTS='["/import"]'`. For the PO-token sidecar, run [its image](https://github.com/Brainicism/bgutil-ytdlp-pot-provider), at the tag that `BGUTIL_IMAGE_TAG` in [`deploy/versions.env`](deploy/versions.env) names, on a network of its own that Boardtape joins; Compose does all of this for you:

```bash
docker network create boardtape
docker run -d --name pot --network boardtape --restart unless-stopped --init \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /tmp:rw,size=64m,noexec,nosuid,nodev \
  brainicism/bgutil-ytdlp-pot-provider:<BGUTIL_IMAGE_TAG>
```

Then add `--network boardtape -e BOARDTAPE__YOUTUBE__POT_BASE_URL=http://pot:4416` to Boardtape's `docker run`. On Docker's default network one container cannot reach another by name. Downloads work without the sidecar, without PO tokens.

### From PyPI

`boardtape` is on PyPI, with the web UI built in. A native install needs:

- Python 3.12 or later;
- `ffmpeg` and `ffprobe` on `PATH` (or named in `tools.ffmpeg` and `tools.ffprobe`, under [FFmpeg](#ffmpeg));
- [Deno](https://deno.com/) on `PATH`, which yt-dlp runs to answer YouTube's challenges. Without it, the YouTube source warns that it may find fewer formats, or none.

Install it as a tool of its own with [uv](https://docs.astral.sh/uv/) or [pipx](https://pipx.pypa.io/), naming the version, since installers skip pre-releases otherwise:

```bash
uv tool install boardtape==0.1.0rc4     # or: pipx install boardtape==0.1.0rc4
mkdir boardtape-home && cd boardtape-home
mkdir library                           # the folder the first library publishes to
boardtape serve
```

`boardtape serve` reads `config.yaml` from the folder it is started in, and keeps its data directory in `data` there; on SQLite it creates and migrates the database when it starts. It listens on `127.0.0.1:8000` and prints the setup token, for [First run](#first-run). The first run asks for the library's folder by its full path, and the folder must exist already: here, what `pwd` prints, followed by `/library`. Any other folder that Boardtape's user can write will do. Keep it running the way your system runs services, such as a systemd unit, always from the same folder or with `BOARDTAPE_CONFIG` and `BOARDTAPE__DATA_DIR` set. For PostgreSQL, install `"boardtape[postgres]==0.1.0rc4"` and run `boardtape migrate` before `serve`. The PO-token sidecar is looked for at `http://127.0.0.1:4416`, its address when it runs on the same computer (`youtube.pot_base_url`). It is optional: downloads work without it, without PO tokens. With Docker, `docker run -d --name pot --restart unless-stopped -p 127.0.0.1:4416:4416 brainicism/bgutil-ytdlp-pot-provider:<BGUTIL_IMAGE_TAG>` runs it there, at the tag in [`deploy/versions.env`](deploy/versions.env); [its project](https://github.com/Brainicism/bgutil-ytdlp-pot-provider) also says how to run it without Docker.

### Reaching it from another machine

With Compose, set `BT_BIND=0.0.0.0` in `.env`; with `docker run`, publish `-p 8000:8000`; from PyPI, set `server.host: 0.0.0.0` in `config.yaml`. Then tell Boardtape the name you use for it, because it refuses requests for any host name it doesn't know (see [Host names](#host-names)):

- by IP address (`http://192.168.1.20:8000`): nothing else to do, IP addresses are always accepted;
- by name (`http://nas.local:8000`): set `BT_BASE_URL=http://nas.local:8000` in `.env` (`server.base_url`), or list the names in `BT_ALLOWED_HOSTS=["nas.local"]` (`server.allowed_hosts`).

This is a release candidate: keep it on a network you trust. To expose it beyond your LAN, put a reverse proxy with TLS (Caddy, Traefik or nginx) in front of it, and set `server.base_url` to the public URL. The proxy must forward the original `Host` header. nginx rewrites it by default, so add `proxy_set_header Host $host;`.

### Memory

While it processes a recording, Boardtape runs `ffmpeg` and `ffprobe` beside the server. Their memory grows with the recording's length, not with its size, because both keep an entry for every AAC frame until they are done. With the image's ffmpeg, the step that writes the chapters needs at most about 20 MiB plus 150 bytes a frame. At 44.1 kHz that is about 45 MiB for a one-hour recording, 130 MiB for five hours and 240 MiB for ten; a 48 kHz recording has about 9% more frames. Reading a recording's length, in the probe job, needs less. Another build of ffmpeg, as on a native install, can need more: Ubuntu 24.04's starts about 40 to 55 MiB higher, at any length.

This is on top of what `boardtape serve` itself uses. With a memory limit, such as Docker's `--memory`, leave that much room for the longest recording you process. If the system stops `ffmpeg` or `ffprobe` because memory ran out, the probe or render job fails with a message that says so; the render job's says how much a recording that long needs. Give Boardtape more memory, then retry the job ([Troubleshooting](docs/troubleshooting.md#making-and-publishing-the-files)).

## First run

Inside Home Assistant there is no setup: Home Assistant signs you in, and the first library is made in Settings, *Libraries*, starting from `/media/boardtape` ([the app's page](https://github.com/Boardtape/home-assistant-app/blob/main/boardtape/DOCS.md#your-first-library)). Everywhere else:

1. **Find the setup token.** Until an administrator exists, `boardtape serve` prints a line `Boardtape setup token: ...` to its log when it starts (`docker compose logs boardtape`). The token is kept only in the server's memory: it works once, stops working after too many wrong tries, and a restart prints a new one.
2. **Open the setup page** on the computer Boardtape runs on, at the address the next log line gives: `http://localhost:8000/setup`, or under `server.base_url` if you set one. Setup is accepted only at a loopback name or address or at `server.base_url`'s host, never at another name or IP address. On a server with no browser, such as a NAS, either set `BT_BASE_URL` to the address you will use (an IP address will do, `http://192.168.1.20:8000`) before the first start, or reach the server's own loopback address through an SSH tunnel, `ssh -L 8000:127.0.0.1:8000 <server>`, and open `http://localhost:8000/setup` on your computer.
3. **Create the administrator:** the setup token, a username, and a password of at least 12 characters. You are signed in as that account from then on; Settings, *Security*, changes the password and makes API keys.
4. **Create the first library,** or skip it and make it later in Settings, *Libraries*. A library is a folder Boardtape publishes to: give its full path as the server sees it, `/library` in the container. The folder must exist and be writable, and Boardtape keeps a `.boardtape-library` marker file in it. A library's name and layout can be changed later; its folder cannot ([Moving a library's folder](#moving-a-librarys-folder)).

**Without the setup page,** `boardtape create-admin <username>` makes the first administrator from the command line and closes setup. **A lost password** is set again with `boardtape reset-password <username>`, which also ends that account's sessions. Both ask for the password twice, or read it from standard input with `--password-stdin`. With Compose, run them in the running container: `docker compose exec boardtape boardtape reset-password <username>`. Inside Home Assistant there is no password: Home Assistant signs you in. The app's own port has one, and a lost one is reset in Settings, *Security*, inside Home Assistant.

Then add a recording. While the Archive is empty, it lists the steps that fill it, each a link: **Create a library** while there is none, **Add a recording**, and, as an option, **Connect Music Assistant**.

Once your first sets are in, the Archive looks like this:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/archive-dark.png">
  <img src="docs/assets/archive-light.png" alt="The Archive in Boardtape's own web UI, with three published live sets: title, performer, date, duration and state.">
</picture>

## Adding a recording

1. On the **Ingest** screen, paste the address of a recording, choose the library, and choose **Preview**. Boardtape asks the source and shows the recording's title, uploader, duration and thumbnail, and whether the library has it already.
2. Choose **Add**. Boardtape queues its download, then probes, tags and publishes it. **Activity** follows each job, with its log; **Archive** lists the performance once it is in.
3. Open the performance from the Archive for its page: its details, its tracklist and chapters, its artwork, the state of its files, and its jobs. A change saved there is published again by itself, and the page links to that job.

A recording's own chapters, or the timestamps in its description, become its tracklist with nothing more to do. To attach a better one, see [Tracklists and the bookmarklet](#tracklists-and-the-bookmarklet).

Boardtape keeps one copy of each performance's source audio, as downloaded, in the work directory ([`work_dir`](#configuration)), so that a change to the tracklist or the details makes the published files again without a new download. It keeps that copy until the performance is purged, 30 days after it was deleted to the trash, when its files go with it. There is no time limit or size limit, so allow disk space for it beside the library.

## Subscriptions

A subscription checks a YouTube playlist or channel on a schedule, and adds each new recording it finds.

1. On the **Ingest** screen, paste the address of a playlist or a channel, choose the library, and choose **Preview**. The preview counts its items, how many the library has already, and how many are live or upcoming, which are left out.
2. Choose **Subscribe**, then:
   - **How often it is checked:** every hour, every six hours, every day, or on a cron expression;
   - **How far back to go:** new items only, the most recent so many, or everything it holds now;
   - and, if you like, only the items whose title contains some words, or all but those.
3. Choose **Subscribe**. Items it adds go through the same jobs as a single recording, in **Activity**.

Settings, *Subscriptions*, lists them with their last check. Each can be run now, paused, resumed or deleted; deleting one leaves the recordings it added, and their files, in the library. A subscription whose last three checks failed is marked *Needs attention*, and links to the check in Activity. To add every item of a playlist once, without a subscription, choose **Add** on its preview instead.

## Tracklists and the bookmarklet

A tracklist gives a set its chapters and its CUE sheet. Besides the recording's own chapters, Boardtape takes a 1001tracklists tracklist, through the bookmarklet, or a CUE file.

**Making the bookmarklet.** The bookmarklet is a bookmark that reads the 1001tracklists page you have open, in your own browser, and hands its tracklist to Boardtape's Ingest screen. Boardtape never contacts 1001tracklists itself.

1. Open Settings, *Bookmarklet*. Enter Boardtape's address as the browser that will use the bookmarklet reaches it, such as `http://192.168.1.20:8000` (a `127.0.0.1` address works on this computer only), and choose **Make bookmarklet**.
2. Drag **Send to Boardtape** to your browser's bookmarks bar, or copy its link into a new bookmark. The page says how for each browser. The bookmarklet holds the address and no password; make it again if the address changes.

Inside Home Assistant, the bookmarklet opens Boardtape's panel in Home Assistant, and the browser must be signed in to Home Assistant when you click it.

**Using it.**

1. On a tracklist's page on 1001tracklists.com, click **Send to Boardtape**. Boardtape's Ingest screen opens with the tracklist under *Attach a tracklist*, previewed row by row.
2. Choose the performance it belongs to, by its name or by the address of its recording, and attach it. The set is published again with its chapters and a CUE sheet.

If the tracklist does not arrive with the bookmarklet, for example because the browser blocked the new tab, the bookmarklet has also downloaded it as a `.json` file: drop that file on the Ingest screen, or choose it there. A CUE file, at most 2 MiB, is dropped or chosen the same way.

Once attached, a tracklist is corrected in the chapter editor on the performance's page.

## Players

A player tells your media server that Boardtape has published something, so that it picks up the new files. Settings, under *Players*, lists them, adds and changes them, and chooses the libraries each one serves. *Send test notification* there says whether one arrived and, if not, why.

Through the API, a player is a plugin instance (`POST /api/v1/plugins/instances`), a library names its players in `player_instance_ids` (`PATCH /api/v1/libraries/{id}`), and `POST /api/v1/plugins/instances/{id}/test-notification` sends a test notification and answers with its result.

When a publish changes a library's files, each of its players is told, by a *Notify players* job in Activity. The first change waits 15 seconds for more, so a burst of publications makes one notification per player, with every change in it. A publish that changed no file notifies no one. A player that says a retry may help is told again later; a failure shows on the job and on the performance's page, and leaves the published files as they are.

A player reaches only the address its instance is configured with, which is checked when the instance is saved, and never follows a redirect. Private addresses are allowed, since a media server at home is normally on one. So whoever can edit the settings can make the server send requests to any address on your local network.

### The Music Assistant player

The `music_assistant` player tells [Music Assistant](https://www.music-assistant.io/) to rescan the one library source that reads Boardtape's library folder, and no other. Music Assistant answers at once and scans in the background, skipping the files that did not change, so a new set shows up a moment after it is published. It needs Music Assistant 2.10 or later, and refuses an older version. It was run with 2.10.16 and 2.11.2, both as Home Assistant apps, and with 2.11.2 in containers too. The steps below are for 2.11.

1. **Add the folder to Music Assistant** as a music source: in Music Assistant's settings, open *Music*, choose *Add a music source*, search for *Local files* and add it. Choose *Music* as what to add, open the folder Boardtape publishes the library to, as Music Assistant sees it, and choose *Finish*. With *Music*, a set with a tracklist appears as an album with one track per entry, from the CUE sheet Boardtape writes beside it: you can see what is playing, jump to a track and skip. A set without a tracklist is one track. If you would rather have each set as one item with a chapter list, choose *Audiobooks*: sets are then listed under Audiobooks, not with your music.

   <img src="docs/assets/music-assistant-album.png" width="560" alt="Harbor Lights After-Hours Set as an album in Music Assistant: its cover, a Play button and ten tracks with their lengths. Tracks by other artists name them.">

   If Music Assistant runs on another machine, share the library folder over the network (SMB or NFS); read-only is enough. In Music Assistant's settings, open *System*, *Storage*, choose *Add network share*, and then pick the share's folder for *Local files* as above. Where Music Assistant runs in a container that may not mount shares, that page says so: mount the share on the host and map its folder into the container instead.

   Music Assistant 2.10 has other names for this step: add a *Filesystem (local disk)* music provider and type the folder's path, or, for a share, a *Filesystem (remote share)* or *Filesystem (NFS share)* provider, and leave the content type at *Music*. When 2.10 is updated to 2.11, it turns such a share into a *Local files* source with the same id, so the player keeps its library source.
2. **Create a token** in Music Assistant's own interface, signed in as an administrator: *Settings*, *Profile*, *Security*, *Long-lived access tokens*, *Create new token*. A Home Assistant token is not a Music Assistant token, although Home Assistant's profile has a page with the same name, and Music Assistant refuses it. Music Assistant's tokens expire after a year, whatever its interface says: the player's health check warns 30 days before, and says when it has expired.
3. **Create the player** in Settings, under *Players*, with Music Assistant's address as you open its interface, normally on port 8095, and the token. Through the API, that is:

   ```json
   {"kind": "player", "plugin": "music_assistant", "name": "Music Assistant",
    "config": {"url": "http://192.168.1.20:8095"},
    "secrets": {"token": "<your Music Assistant token>"}}
   ```

   When Boardtape runs as a Home Assistant app (`home_assistant.enabled`), it finds the Music Assistant app in the same Home Assistant, and the form starts with its address. `GET /api/v1/plugins/music-assistant/found` gives the same `url`, `http://172.30.32.1:8095`, which is how one app reaches another that uses the host's network. It needs no Home Assistant permission: it asks Music Assistant's `/info`, which answers without a token, and offers it only if it says it is a Home Assistant app. It finds nothing if Music Assistant is stopped, or set to listen on one address or on a port other than 8095; then use its address as above. The token is still needed. Outside Home Assistant the route looks nowhere and answers `"searched": false`.

4. **Choose the library source** on the player's page, which lists them once the player is saved, and save it. Then send a test notification: it rescans the source and says so. Through the API, `GET /api/v1/plugins/instances/{id}/library-sources` lists Music Assistant's file-based sources, each with its `id`, its `name` (with several folders, it ends with the folder's name in brackets), its `content_type` and the names of a few of its top-level folders, since Music Assistant does not say which path a source reads. Put the right one's `id` in `library_source` with `PATCH /api/v1/plugins/instances/{id}`, sending the whole `config`.

`timeout_seconds` (10 by default, at most 60) is how long to wait for each of Music Assistant's answers. A failed connection, a timeout and a busy Music Assistant are retried; a refused token, a token without administrator rights and a source that is gone are not, and the job says what to change.

**Correct titles and other details in Boardtape, not in Music Assistant.** Music Assistant keeps its own edits to a track or an album only until the file changes, and Boardtape changes the file whenever it republishes a set, for a new tracklist or new artwork, for example. Edit the performance's details in Boardtape, and a track's title in the chapter editor on its page, and the change reaches Music Assistant with the next rescan. Music Assistant 2.11 can show an album you have already opened with its old track titles for up to 15 minutes: *Refresh item* in the album's menu updates it at once.

**A set you rename can be listed twice in Music Assistant.** A new title, performer or date moves the set's files to a new folder. Music Assistant 2.11 adds the album at its new place but keeps the old one, with the same tracks, although the old folder is gone. Boardtape's library is correct: only Music Assistant's list is not. Another rescan and *Refresh item* do not remove the old album. Either of these does:

- **Change the set's tracklist in Boardtape,** for example a track's title in the chapter editor. The old album goes with the next rescan, and the tracks keep their place among your favourites. You can then change the title back.
- **Choose *Remove from library* in the old album's menu in Music Assistant,** then send a test notification from the player's page in Boardtape. Check the performer's name first, so that you remove the old album and not the new one. This also removes the tracks, because both albums share them, and the rescan adds them again as new ones: they are no longer among your favourites. No file is deleted.

### The webhook player

The `webhook` player sends one HTTP request per batch of changes, as signed JSON or as a request you design.

In Settings, *Players*, the *Webhook* link under *Add a player* opens a form with a field for each setting below: *Mode*, *Address* (`url`), *Method*, *Headers*, *Body*, *Secret* and *Time limit in seconds* (`timeout_seconds`). The examples are written as the body of `POST /api/v1/plugins/instances`. In the form, give each header a line of its own, as `name: value`; for Jellyfin, for example, `Authorization: MediaBrowser Token="${secret}"`. Put the token, key or password in *Secret*, never in another field.

**Signed JSON** is the default. It needs a `secret` of at least 16 characters, which your receiver also holds (`openssl rand -hex 32` makes a good one):

```json
{"kind": "player", "plugin": "webhook", "name": "My receiver",
 "config": {"url": "http://192.168.1.20:8080/boardtape"},
 "secrets": {"secret": "<your secret>"}}
```

Boardtape sends a `POST` with a JSON body like this, where `type` is `test` and `changes` is empty for a test notification:

```json
{"id": "4f1c...", "type": "publications.changed", "timestamp": 1797700000,
 "changes": [{"event": "publication.created", "publication_id": "12", "storage_id": "1",
              "paths": {"audio": "Artist/2026-03-01 Set/Set.m4a", "cue": "Artist/2026-03-01 Set/Set.cue"},
              "previous_paths": {}}]}
```

`event` is `publication.created`, `publication.updated`, `publication.moved` or `publication.deleted`. A performance moved to the library's trash sends `publication.deleted`, with its old paths in `previous_paths` and an empty `paths`. `paths` and `previous_paths` are paths inside the library. Three headers come with it: `Boardtape-Delivery` (the `id`), `Boardtape-Timestamp` (the `timestamp`, in Unix seconds) and `Boardtape-Signature`, which is `v1=` followed by the hex HMAC-SHA256 of the timestamp, a `.`, and the raw body, keyed with the secret. To accept a delivery, a receiver:

1. computes the HMAC over the body exactly as it received it, before parsing it, and compares it with the signature in constant time;
2. rejects a timestamp more than five minutes from its own clock;
3. rejects a delivery id it has already accepted in the last five minutes.

The first shows that the delivery came from your Boardtape and was not altered; the other two refuse one that someone captured and sent again. Every delivery has a new id, retries included. In Python:

```python
import hashlib, hmac, json, time

seen: dict[str, int] = {}


def accept(headers, body: bytes, secret: str) -> dict:
    timestamp = int(headers["Boardtape-Timestamp"])
    expected = (
        "v1="
        + hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    )
    if not hmac.compare_digest(expected, headers["Boardtape-Signature"]):
        raise ValueError("bad signature")
    if abs(time.time() - timestamp) > 300:
        raise ValueError("stale")
    delivery = headers["Boardtape-Delivery"]
    if delivery in seen:
        raise ValueError("replayed")
    seen[delivery] = timestamp  # forget entries older than five minutes
    return json.loads(body)
```

Answer with any `2xx` status. A timeout, a failed connection, `408`, `425`, `429` and any `5xx` may be retried, after `Retry-After` if you send one. A redirect or any other status is a failure that a retry would not fix.

**A templated request** (`"mode": "template"`) is for a media server with its own refresh endpoint. Set `method` (`GET`, `POST`, `PUT` or `PATCH`; `POST` by default), `url`, and optionally `headers` and `body`. In each, `${name}` is replaced by a variable: `${secret}`, `${count}` (the number of changes, 0 for a test), `${delivery_id}`, `${timestamp}` and `${payload}` (the signed mode's JSON body). Write `$$` for a literal `$`. Variables may appear in the URL's path and query, where their values are percent-encoded, but not in its host or port. Put a token or password in `secret`, which is stored encrypted, never in the URL or a header directly. A body is sent as `application/json` unless a `Content-Type` header says otherwise. Only the status of the answer is read.

- **Jellyfin**, with an API key from *Dashboard*, *API Keys* (under *Advanced* in the dashboard's menu, which a narrow window hides behind its menu button):

  ```json
  {"mode": "template", "method": "POST", "url": "http://192.168.1.20:8096/Library/Refresh",
   "headers": {"Authorization": "MediaBrowser Token=\"${secret}\""}}
  ```

- **Plex**, with your Plex token and the number of the library section that Boardtape publishes to (from `/library/sections`):

  ```json
  {"mode": "template", "method": "GET", "url": "http://192.168.1.20:32400/library/sections/3/refresh",
   "headers": {"X-Plex-Token": "${secret}"}}
  ```

- **Navidrome**, with an administrator's user name, and their password as the secret:

  ```json
  {"mode": "template", "method": "GET",
   "url": "http://192.168.1.20:4533/rest/startScan?u=admin&p=${secret}&v=1.16.1&c=boardtape&f=json"}
  ```

  Navidrome answers `200` even when the password is wrong, so a test notification reports it as delivered: check that a scan started.

`timeout_seconds` (10 by default, at most 60) is how long to wait for an answer in either mode.

## Backups

Back up two things: the data directory and the library folder. Inside Home Assistant, a Home Assistant backup that includes the app holds the data directory, and **Media** in the same backup holds the library ([the app's page](https://github.com/Boardtape/home-assistant-app/blob/main/boardtape/DOCS.md#backups)).

The data directory (`data_dir`, `/data` in the container, `data` beside `config.yaml` from PyPI) holds:

- the database, on SQLite: `boardtape.db`, with any `boardtape.db-wal` and `boardtape.db-shm` beside it, and the backups `serve` takes before a migration;
- `secrets.key`, which encrypts the secrets stored in the database, such as tokens and cookies; without it they cannot be read, and each has to be set again;
- `config.yaml`, in the container;
- `artwork/`, the covers you uploaded, of which Boardtape has no other copy;
- the tools and plugins installed there: `tools/`, from *Update yt-dlp now*, and `plugins/`;
- `work/`, the work directory, with each performance's working copy, unless `work_dir` points elsewhere.

On PostgreSQL the database is not in it: back it up with `pg_dump`, and the rest of the data directory as here. Keep `.env`, and any Docker secrets, too.

A copy of the whole data directory includes `secrets.key`, so anyone who has it can read every stored secret: keep it as private as the secrets themselves. To take one with Compose:

```bash
docker compose stop boardtape
sudo cp -a data "data-backup-$(date +%F)"
sudo cp -a library "library-backup-$(date +%F)"
docker compose start boardtape
```

`sudo` because the folders belong to `PUID:PGID`, and the data directory and database are readable by that user only. [Upgrades and backups](docs/database.md#backups) has an online backup of the SQLite database, which needs no stop, and the PostgreSQL commands.

**To restore,** stop Boardtape, put the data directory back whole at the same path, and the library folder if it was lost, then start the version that wrote the backup, or a newer one. With the work directory in the backup and the library in place, nothing needs repair: the performances, settings, secrets and library are as they were.

A backup that leaves out the work directory still restores everything else, and the published files still play. That is so inside Home Assistant, whose app backups leave out the downloaded audio, and for a `work_dir` on a disk you do not back up. Boardtape has lost the source audio it makes a set's files from, and gets it back when it needs it: the first change that publishes a restored set again, such as a new tracklist or new details, downloads the recording again from its source first, then publishes the change. Activity shows the download as an ordinary job. Only a set that is changed is downloaded, one at a time, so a restore starts no downloads by itself. A set whose source has gone, or that you imported from a folder, cannot be downloaded again: it needs attention with `pipeline.working_copy_missing` or the source's error, and you can import its file. **Republish** on a performance's page, after a library check found a file missing, asks first and offers **Download again**.

## Upgrading

0.x releases may change the database in any release ([Versioning and stability](#versioning-and-stability)). So for every upgrade:

1. Read [CHANGELOG.md](CHANGELOG.md) for every version between yours and the new one: it lists every step an upgrader must take.
2. Take a backup ([Backups](#backups)).
3. Replace the image or the package, and start Boardtape:
   - **Home Assistant:** Home Assistant offers each new version of the app; update it there.
   - **Docker Compose:** take `compose.yaml` and `.env.example` from the new release, with the two `curl` commands of [Docker Compose](#docker-compose) and the new version's tag in their addresses, and copy into your `.env` every line of `.env.example` that changed, `BT_VERSION` and `BGUTIL_IMAGE_TAG` included (a `.env` value wins over the Compose file's own default, so an old `BGUTIL_IMAGE_TAG` keeps the old sidecar). Then `docker compose pull` and `docker compose --profile youtube up -d`.
   - **Docker without Compose:** `docker pull` the new tag, remove the container, and run it again with the new tag.
   - **From PyPI:** `uv tool install boardtape==<version>`, which replaces the installed version, or `pipx install --force boardtape==<version>`, then start `boardtape serve` again.

On SQLite, `serve` migrates the database when it starts, after a backup beside it. On PostgreSQL, run `boardtape migrate` with the new version first (`docker compose run --rm boardtape boardtape migrate`): `serve` refuses to start while the database is behind. [Upgrades and backups](docs/database.md#upgrading) has the details, and [Going back to an older version](docs/database.md#going-back-to-an-older-version) the way back.

An upgrade from `0.1.0a1` works the same way: its database upgrades. Its Compose variables were renamed since: `BOARDTAPE_VERSION`, `BOARDTAPE_BIND` and the rest of an old `.env` are now `BT_VERSION`, `BT_BIND` and so on ([Configuration](#configuration)).

### Upgrading from an alpha

**An update from `0.1.0a2` or `0.1.0a3`, from the `0.1.0a3` Home Assistant app, or from a development build before `0.1.0b1` keeps none of its data.** It starts again from a backup and a new install. The database revisions were squashed before `0.1.0b1`, so Boardtape refuses an alpha's database: `serve`, `migrate`, `doctor` and the other commands say that it is from an alpha and cannot be upgraded, and change nothing. Only `0.1.0a1`'s database upgrades.

1. **Keep a backup** of the old data directory, or on PostgreSQL a `pg_dump` of the database. Inside Home Assistant, take a Home Assistant backup that includes the app before you update. Only the alpha that wrote it can open it.
2. **Install again.** Start the new version with a fresh data directory, or on PostgreSQL with an empty database and `boardtape migrate`. Inside Home Assistant, uninstall the app, which deletes its data, then install it again. Then set Boardtape up as new: the [first run](#first-run), the plugins and the library.
3. **To use the same library folder,** remove its marker file, `.boardtape-library`, at the top of the folder, once, before you create the library. Until then Boardtape refuses the folder, because the marker names the installation it belonged to. Your recordings stay where they are, but the new database does not know them, so the Archive does not list them.

[A database from an alpha](docs/database.md#a-database-from-an-alpha) and [Starting again with a library folder you already have](docs/database.md#starting-again-with-a-library-folder-you-already-have) have the details, and the app's page has the [same steps in Home Assistant's terms](https://github.com/Boardtape/home-assistant-app/blob/main/boardtape/DOCS.md#updates).

## Moving a library's folder

A library can be renamed, and its layout and players changed, in Settings, *Libraries*. Its folder cannot be changed: the library keeps the path the server sees. To move the files to another disk, move the folder, and keep that path:

1. Stop Boardtape.
2. Move the whole folder to the new disk, its hidden `.boardtape-library` marker and `.boardtape-trash` folder included.
3. With Docker, point the library's mount at the new place (`BT_LIBRARY` in `.env` for Compose, the `-v` option for `docker run`): inside the container it stays `/library`. From PyPI, mount the new disk at the folder's old path.
4. Start Boardtape, and choose **Check files** on the library in Settings, *Libraries*.

Do the same before any change to a mount: Boardtape stops writing to a library whose marker it cannot find, as when a network share is not mounted.

## Troubleshooting

[Troubleshooting](docs/troubleshooting.md) lists the error codes a job can end with, each with its cause and its fix, and the problems met at startup. For anything else, start with Settings, *Diagnostics*, or `boardtape doctor` ([Diagnostics](#diagnostics)), and the job's log in **Activity**.

## Configuration

Boot-time settings come from, lowest priority first: built-in defaults, `config.yaml`, Docker secrets, then `BOARDTAPE__*` environment variables. The Settings screen's *Diagnostics* section lists the ones in effect and where each came from; they are not changed there. Day-to-day settings live in the database: libraries, subscriptions, players and other plugin instances are edited on the Settings screen, or through the API.

- **`config.yaml`** is read from the working directory: `/data/config.yaml` in the container. Point `BOARDTAPE_CONFIG` at another file; a file named that way must exist. It must be a regular UTF-8 file of at most 1 MiB. Unknown keys are errors, so a typo like `databse:` stops startup instead of being ignored.
- **Environment variables** use `BOARDTAPE__SECTION__KEY`: `BOARDTAPE__DATABASE__URL` sets `database.url`, and `BOARDTAPE__DATA_DIR` sets `data_dir`. A list takes JSON: `BOARDTAPE__SERVER__ALLOWED_HOSTS='["nas.local"]'`. Empty values count as unset. The image sets `BOARDTAPE__DATA_DIR=/data`, `BOARDTAPE__SERVER__HOST=0.0.0.0` and `BOARDTAPE__SERVER__PORT=8000`, and these override `config.yaml`; publish a different host port rather than changing `server.port`. Besides `BOARDTAPE_CONFIG` and `BOARDTAPE_SECRETS_DIR`, two variables that only the test suite reads use a single underscore. Any other `BOARDTAPE_*` variable with a single underscore is a startup error, so a mistyped `BOARDTAPE_SERVER__PORT` isn't silently ignored; for a name that 0.1.0a1 read, the message gives its new name. The Compose variables in `.env` (`BT_VERSION`, `BT_BIND`, `BT_PORT`, `BT_BASE_URL`, `BT_ALLOWED_HOSTS`, `BT_DATA`, `BT_LIBRARY`, `BT_IMPORT`) are for Compose only, and the server never reads a `BT_*` name. Up to 0.1.0a1 they were called `BOARDTAPE_VERSION`, `BOARDTAPE_BIND` and so on: Compose ignores the old names, so rename them in an older `.env`.
- **Docker secrets** are files in `/run/secrets` named like the variable without its prefix, in any case: a secret named `database__url` sets `database.url`. Only files named after a setting are read, so the directory can be shared with other services' secrets. Such a file must be a readable regular file of at most 64 KiB, and must not be empty (or whitespace-only); anything else is a startup error. `BOARDTAPE_SECRETS_DIR` points at another directory, which must then exist.
- **Data directory:** `data_dir` (`/data` in the container) must be writable. Boardtape creates it with mode `0700` if it's missing, and a new SQLite database with mode `0600`, readable by the Boardtape user only; SQLite gives the database's `-wal` and `-shm` files the same mode. It doesn't change the mode of files and directories that already exist. If the data or database directory can't be created or written, `serve` stops with a one-line error that names the `uid:gid` to `chown` it to.
- **`work_dir`** is the jobs' work directory, on disk, so a download needs free disk space rather than memory. Besides each job's scratch space, it holds one copy of each performance's source audio, as downloaded, kept until the performance is purged, so that a republish needs no new download ([Adding a recording](#adding-a-recording)). It defaults to `work` in `data_dir` (`/data/work` in the container), and `serve` creates it with mode `0700` and checks that it can write there, as for `data_dir`. It is not the process's working directory, which is where `config.yaml` is read from.
- **`server.base_url`** is the instance's public URL, an absolute `http(s)` URL. Its host is always accepted (see [Host names](#host-names)). A browser's writes are accepted from its origin (see [Request limits](#request-limits)), and when it is `https` the session cookie is marked `Secure`.
- **`server.allowed_hosts`** lists more host names to accept: plain names or IP addresses, without scheme or port (`["nas.local"]`). From an environment variable or a secret, a JSON list or a comma-separated list both work. With Compose, set `BT_ALLOWED_HOSTS` in `.env` instead: it overrides `config.yaml`, even when it is empty.
- **`server.forwarded_allow_ips`** lists the reverse proxies whose `X-Forwarded-For` and `X-Forwarded-Proto` headers Boardtape believes: a comma-separated list of IP addresses and networks (`127.0.0.1,10.0.0.0/8`), or `*` for any sender. For a request from one of them, the client's address comes from `X-Forwarded-For` and the scheme from `X-Forwarded-Proto`. Unset, the default, both headers are ignored. List only your proxy: anyone on the list can claim to be any client.
- **`home_assistant.enabled`** turns on app mode, for the Home Assistant app; it is off by default, and a standalone install leaves it off. In app mode, a request that comes through Home Assistant's Ingress is served under its Ingress path, and Home Assistant's page may frame it. A request counts as one only when it comes from the Supervisor's address, `172.30.32.2`, with Home Assistant's headers; any other request has those headers removed. `server.forwarded_allow_ips` must be unset in app mode, and setting both stops startup with a configuration error.
- **`home_assistant.port`** (`BOARDTAPE__HOME_ASSISTANT__PORT`) is a port of the Home Assistant app's own, beside Ingress, for the bookmarklet and for API clients; it is unset, and off, by default, and needs `home_assistant.enabled`. Boardtape listens on it too, and serves everything there under `/boardtape/` with its own sign-in: Home Assistant's headers are never honoured, the host check is the full one (add a name such as `homeassistant.local` to `server.allowed_hosts`), and no page may frame it. The username and password used there are set in Settings, *Security*, inside Home Assistant, where a lost password is also reset. It must differ from `server.port`.
- **`imports.roots`** lists the import roots: absolute paths of folders that `boardtape import-dir` and the Ingest screen may import `.m4a` files from (`BOARDTAPE__IMPORTS__ROOTS='["/import"]'`, or comma-separated). Nothing outside them is read for an import, a symbolic link inside them is never followed, and nothing in them is changed. Empty, the default, local import is off. Compose always sets it to `/import`, whatever `config.yaml` says.
- **`log.format`** (`BOARDTAPE__LOG__FORMAT`) chooses the form of the server's log: `text`, the default, or `json`, one JSON object per line, for a log collector. Any other value stops startup. See [Logs](#logs).
- **`youtube.pot_base_url`** (`BOARDTAPE__YOUTUBE__POT_BASE_URL`) is where the PO-token sidecar answers, for every YouTube source that has no sidecar address of its own: `http://127.0.0.1:4416` by default, for a sidecar on the same computer. Compose always sets it to `http://pot:4416`, whatever `config.yaml` says.
- **`web.dist`** serves the web UI from a directory instead of the copy built into the package, such as `web/dist` after `pnpm --dir web build`. A relative path is relative to the working directory. The directory must hold an `index.html`; if it doesn't, Boardtape logs an error and serves its placeholder page, and the API keeps working.
- **API docs:** the interactive docs at `/api/docs` are off by default, because the page loads Swagger UI from a CDN. Turn them on with `server.api_docs: true`; the page then loads a pinned Swagger UI (5.36.0) with Subresource Integrity checks. The OpenAPI schema at `/api/v1/openapi.json` is always served.
- **Database:** SQLite at `<data_dir>/boardtape.db` by default. For PostgreSQL, install `boardtape[postgres]` and set `database.url` to `postgresql+psycopg://user:password@host/dbname`. Unless the URL sets its own, Boardtape connects to PostgreSQL with a 10-second connect timeout and TCP keepalives, so an unreachable or silently dropped server fails instead of hanging. For debugging, `database.echo: true` logs every SQL statement the server runs, with its parameter values hidden, since they can hold a password.
- **Migrations:** `boardtape migrate` creates or upgrades the database (`docker compose exec boardtape boardtape migrate` in the container). It prints which database it's working on, and hides any password in the URL, the query string included. `boardtape migrate --check` reports drift between models and migrations; `boardtape migrate --down -1` steps back one revision, and `--down` refuses a target that would drop every table. On SQLite `serve` migrates at startup, after a backup beside the database (it keeps the newest three); on PostgreSQL it refuses to start until `boardtape migrate` has run. Both refuse a database written by a newer Boardtape. Back up first, and see [Database](docs/database.md) for upgrades, backups and concurrent runs.

### Logs

`boardtape serve` writes its log to standard output, one line per event: its own lines, the web server's (each request included), the jobs' and the plugins'. As `text`, a line is the time in UTC, the level, the logger, the job's id for a job's event, and the message:

```text
2026-01-02T03:04:05.678Z INFO boardtape.jobs.job.7 job=7: Fake job 7, run 1: step 1 of 1.
```

Set `log.format` to `json` for the same event as an object:

```json
{"time": "2026-01-02T03:04:05.678Z", "level": "INFO", "logger": "boardtape.jobs.job.7", "job_id": 7, "message": "Fake job 7, run 1: step 1 of 1."}
```

`time`, `level` (`DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`), `logger` and `message` are always there; `job_id`, `exception` (a traceback) and `stack` only where they apply. In `text`, a traceback follows its message on the same line, and line breaks and other control characters are written as escapes such as `\n`. Passwords, keys, tokens and the secrets Boardtape knows are replaced with `[redacted]` in both, in a request's query string too.

A job that fails writes one line from the logger `boardtape.jobs.failure`, with its id, its kind, its error's code and its message, at `ERROR` once it has failed for good and at `WARNING` for an attempt that will be retried, so an alert can match it:

```text
2026-01-02T03:04:05.678Z ERROR boardtape.jobs.failure job=7: job 7 (development.fake) failed: development.fake_failure: The fake job failed on run 1, as it was asked to.
```

What `serve` prints for a person, such as the setup token at the first start or an error that stops it, is plain text on standard error in either format. `docker compose logs` shows both streams, so a collector that expects only JSON should read standard output alone. The other commands print plain text and are not affected by `log.format`.

### Diagnostics

The Settings screen's *Diagnostics* section reports how the installation is doing. It begins with its verdict in one sentence, such as *1 check failed, with 2 warnings*, then names each failed check and each warning with what to do about it. The whole report follows: the versions of Boardtape, its SDK, Python and the tools it runs, the database and its migrations, the data directory and each library (whether it can be reached, and its free space), the worker and the scheduler, and each plugin instance's last health check. *Copy the report* copies the same report for a bug report, with passwords, keys, tokens and the secrets Boardtape knows removed. Something that is not set up says what sets it up.

`boardtape doctor` prints the same report, and exits 0 when every required check and every integration that is switched on passes, warnings included, and 1 otherwise. An integration that is switched off is listed as off. It changes nothing: no settings, no migration, no job, no download, and it runs no plugin's health check. The worker and the scheduler run in `boardtape serve`, so `doctor` asks its health route on this machine for them. When no server answers, they are *not known*, which does not count as a failure: exit 0 does not mean the server is running. The report's *Worker* and *Scheduler* rows say whether one answered. In the Compose stack:

```bash
docker compose exec boardtape boardtape doctor
```

The API gives the report, to administrators, with `GET /api/v1/system/diagnostics`.

### FFmpeg

Boardtape's media code runs `ffmpeg` and `ffprobe`, found on `PATH`; the image has both in `/usr/local/bin`. To use other copies, set `tools.ffmpeg` and `tools.ffprobe` to their names or full paths (`BOARDTAPE__TOOLS__FFMPEG` and `BOARDTAPE__TOOLS__FFPROBE` in the environment). Up to 0.1.0a1 these were `BOARDTAPE_FFMPEG` and `BOARDTAPE_FFPROBE`; the old names are now a startup error that gives the new ones. If a tool can't be found or started, the error names the setting.

### Host names

Boardtape only answers requests whose `Host` header it recognises. It accepts:

- `localhost` and any `*.localhost` name;
- any IP address, such as `127.0.0.1`, `[::1]` or `192.168.1.20`;
- the host of `server.base_url`;
- the names in `server.allowed_hosts`.

Any other name gets a `400`, and so does a request with more than one `Host` header. This check is always on. It stops DNS rebinding, where a web page you visit points its own domain at your instance's address and then reads it from your browser. So if you reach Boardtape by a name on your LAN (`nas.local`), set `server.base_url` or `server.allowed_hosts` (with Compose, `BT_BASE_URL` or `BT_ALLOWED_HOSTS` in `.env`). A reverse proxy must forward the original `Host` header; if yours rewrites it, set `server.base_url`.

### Request limits

- **Cross-site requests.** Requests that may change something (`POST`, `PUT`, `PATCH`, `DELETE`) get a `403` when the browser says they come from another site:
  - an `Origin` other than `server.base_url`'s origin, the request's own host and port, or an entry of `cors.allowed_origins` (`Origin: null` is refused too);
  - a `Sec-Fetch-Site` other than `same-origin` or `none` (so `same-site` is refused), unless the `Origin` is a configured CORS origin.

  Scripts and API clients that send neither header pass this check. Bodies sent as `text/plain` or `application/x-www-form-urlencoded`, which another site's page can send without a CORS preflight, get a `415`: send JSON.
- **Body size.** A request body over 1 MiB gets a `413`. The two tracklist routes of Ingest, `POST /api/v1/libraries/{library_id}/ingest/tracklists` and its `/preview`, accept up to 3 MiB, enough for a 2 MiB tracklist. The artwork upload, `PUT /api/v1/performances/{id}/artwork`, accepts an image of up to 10 MiB.
- **Headers and connections.** The server is uvicorn with the h11 HTTP parser, and WebSockets off. Request headers over 64 KiB get a `400`. A client gets 15 seconds to send a request's headers, counted from connecting or from the first byte of each keep-alive request. Idle keep-alive connections close after 5 seconds. Beyond 200 concurrent connections, requests get a `503`. On shutdown, running requests get 10 seconds to finish.
- `HEAD` works on every `GET` route.
- Every error has the same JSON body: a stable `code` (such as `request.host_not_allowed`), a `message`, a `hint` where there is something to do, `retryable`, and the `fields` a validation error is about. A `500` never includes a traceback.

These limits protect a LAN instance from a stray client. They aren't meant to face the internet on their own: put a reverse proxy with TLS in front for that.

## Versioning and stability

- **Versions** follow [PEP 440](https://peps.python.org/pep-0440/), with the same number for the `boardtape` and `boardtape-sdk` packages, the Git tag (`v0.1.0a1`) and the image.
- **0.x promises nothing.** Until 1.0, any release may break the plugin SDK, the configuration, the HTTP API and the database. [CHANGELOG.md](CHANGELOG.md) lists what changed; back up before you upgrade ([Upgrades and backups](docs/database.md)).
- **Pre-releases** carry a suffix: `a` (alpha: incomplete, for trying out), `b` (beta: feature-complete for its version, still being tested) and `rc` (release candidate). Installers skip them unless you ask for one by version (`boardtape==0.1.0a1`).
- **Builds from `main`** carry the next version with a `.devN` suffix, such as `0.1.0rc2.dev0`, never a released number.
- **The Home Assistant app** takes the version of the Boardtape release it is built on.
- **Image tags** on `ghcr.io/boardtape/boardtape`:

  | Tag | Points at |
  |---|---|
  | `:<version>`, for example `:0.1.0a1` | that release, built from its tag |
  | `:<version>-ytdlp<YYYYMMDD>` | a weekly rebuild of the highest stable release with a newer yt-dlp (see [Releasing](docs/releasing.md#latest-and-the-weekly-rebuild)) |
  | `:latest` | the newest build of the highest stable release |

  Pre-releases never get `:latest` or weekly rebuilds. There is no `:latest` until `0.1.0`, so pin a version.
- **Python:** 3.12 or later. CI tests 3.12 and 3.15. The image runs Python 3.12.

## Command alias

Only the `boardtape` command is installed. If you want a shorter name, add a shell alias:

```bash
alias bt=boardtape
```

## Repository layout

| Path | Contents |
|---|---|
| `packages/sdk` | `boardtape-sdk`: plugin protocols, models and pure helpers (text cleaning, storage keys) |
| `packages/server` | `boardtape`: API, jobs, renditions, storage, CLI and the first-party plugins |
| `web/` | React + TypeScript + Vite UI |
| `clients/bookmarklet` | the 1001tracklists exporter and its hand-off to the UI |
| `deploy/` | Dockerfile, Compose files, pinned tool versions |
| `docs/` | plain Markdown docs and architecture decision records |

## Development

You need [uv](https://docs.astral.sh/uv/) 0.13.12 (pinned by `required-version` in `pyproject.toml`) and [pnpm](https://pnpm.io/) (the version in `web/package.json`'s `packageManager`), plus `ffmpeg` and `ffprobe` for the media tests. Node ≥ 22 runs the bookmarklet tests.

corepack installs the pinned pnpm. Node 22–24 bundle it, so `corepack enable` is enough. Node ≥ 25 no longer ships corepack: run `npm i -g corepack` first.

1. Install the dependencies and run the Python tests:

   ```bash
   uv sync
   uv run pytest
   ```

2. Run the checks:

   ```bash
   uv run ruff check && uv run ruff format --check
   uv run pyright
   uv run reuse lint
   ```

3. Check, test and build the web UI:

   ```bash
   pnpm --dir web install
   pnpm --dir web typecheck && pnpm --dir web lint && pnpm --dir web test
   pnpm --dir web build
   ```

4. Test and build the bookmarklet:

   ```bash
   node --test 'clients/bookmarklet/test/*.test.mjs'
   node clients/bookmarklet/build.mjs --template packages/server/src/boardtape/bookmarklet.txt
   ```

   Quote the glob: Node 24 treats a bare directory as a module, not a test folder. From inside `clients/bookmarklet`, `pnpm test` or `npm test` does the same. The second command gives the server its copy, which *Settings*, *Bookmarklet* makes a link from; the package and the image have it built in. To make a link without a server, use `node clients/bookmarklet/build.mjs --base http://127.0.0.1:8000`, where `--base` is the origin of the Boardtape instance the bookmarklet hands off to: it writes `clients/bookmarklet/dist/bookmarklet.txt`.

5. Run the server (API, placeholder UI, health check):

   ```bash
   uv run boardtape migrate   # creates the SQLite database, data/boardtape.db
   uv run boardtape serve
   ```

   Then open `http://127.0.0.1:8000/api/v1/system/health`.

6. Work on the UI with hot reload. Keep the server running, and in another terminal start the Vite dev server, which proxies `/api` to `127.0.0.1:8000`:

   ```bash
   pnpm --dir web dev
   ```

The bookmarklet's hand-off opens the Ingest screen, which reads the tracklist it hands over and shows its preview.

## Licence

Boardtape is free software, licensed under the **GNU Affero General Public License v3.0 or later** (`AGPL-3.0-or-later`). See [LICENSE](LICENSE) and [NOTICE](NOTICE).

The plugin SDK in [`packages/sdk`](packages/sdk) (`boardtape-sdk`) is the exception: it is licensed under the **Apache License 2.0** (`Apache-2.0`), so its own licence places no copyleft terms on a plugin ([ADR-0014](docs/adr/0014-sdk-licence.md)). See [its LICENSE](packages/sdk/LICENSE) and [NOTICE](packages/sdk/NOTICE).

What that means in practice:

- **Network users get the source (AGPL §13).** If you run a modified Boardtape as a service that other people use over a network, you must offer them the source of your modified version.
- **Plugins run in the Boardtape process.** A plugin loaded through the entry-point groups becomes part of the running program, so it must be AGPL-compatible.
- **Your media and metadata stay yours.** The licence covers the software, not the recordings or setlists it manages.

The web UI's bundled third-party licence notices are served at `/licenses.md`, and ship in the wheel and the image.

The project follows the [REUSE](https://reuse.software/) specification: every file states its licence, and `reuse lint` checks that in CI.

## Responsible use

Boardtape is for archiving recordings you have the right to keep. It does not circumvent DRM.

- Account cookies are never required. You can add them to a YouTube source, as a `cookies.txt` file, once you have accepted a notice about what they do. They are stored encrypted, are never shown again, and reach yt-dlp only as a private file in the job's own folder. Only use them for recordings you are otherwise authorized to archive.
- 1001tracklists is only ever read from your own browser, through the bookmarklet.
- Each download runs yt-dlp as a subprocess with a minimal environment, so no Boardtape settings and no proxy variables of the server's own reach it. Its argument builder's `extra_args` escape hatch refuses options that run programs, write outside the job's folder, print to its output or send traffic to other hosts. A proxy is set per YouTube source (`http`, `https` or `socks5`), and its password is stored encrypted and never appears in yt-dlp's arguments. The proxy's address, user name and password are also sent to the PO-token sidecar, so that it can use the same proxy: reach a sidecar on another machine over `https`, or over a network you trust. See [ADR-0005](docs/adr/0005-ytdlp-lifecycle.md#downloads-run-as-subprocesses).

## Contributing

Start with [CONTRIBUTING.md](CONTRIBUTING.md). Every commit needs a [DCO](https://developercertificate.org/) sign-off (`git commit -s`). Report security issues as described in [SECURITY.md](SECURITY.md).
