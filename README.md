![Boardtape: a pixel-art cassette labelled "Boardtape, side A, C-90, live archive" between audio waveforms, above the tagline "Own your live sets. Not nameless MP3s."](docs/assets/readme-hero.png)

# Boardtape

**An open-source archive for live performances:** DJ sets, concerts, festival streams and radio sessions.

Boardtape pulls recordings in from pluggable sources and matches them with setlists and chapter timings. It then publishes them into a clean library: each recording gets embedded chapters, a `.cue` sidecar, tags and artwork, and your media server is told to refresh.

> **Status: Phase 1, in progress. The first beta, `0.1.0b1`, is feature-complete for 0.1: for testing, not yet for real use.**
> - One path works end to end: paste a YouTube address on the Ingest screen, and Boardtape downloads it, tags it and publishes an `.m4a` with its cover to a library folder. First-run setup, sign-in, API keys, and the Ingest, Activity and Archive screens work.
> - Subscriptions to YouTube playlists and channels are offered on the Ingest screen and listed on the Settings screen. The Settings screen also creates and changes libraries, moves their files to a new layout, and checks them. `.m4a` files you already have can be imported. A YouTube recording's own chapters, or the timestamps in its description, become its chapters. A publish tells the library's players what changed: the webhook player and the Music Assistant player work, and are set up on the Settings screen; see [Players](#players). A tracklist from the bookmarklet, or a CUE file, attached on the Ingest screen, gives a set its chapters and a CUE sheet, and the chapter editor on a performance's page corrects them. That page also edits a set's details, checks and repairs its files, and deletes it to a trash that keeps it for 30 days.
> - The Settings screen sets up everything else without the API: libraries, players, the YouTube source, plugins, the bookmarklet, passwords and API keys, with a diagnostics report. Boardtape works inside Home Assistant, through the [Home Assistant app](https://github.com/Boardtape/home-assistant-app), which is experimental and released separately.
> - A database from `0.1.0a2` or `0.1.0a3` isn't kept: start with a fresh data directory ([what to do](docs/database.md#a-database-from-an-alpha)). To keep your library folder, remove its `.boardtape-library` file once ([how](docs/database.md#starting-again-with-a-library-folder-you-already-have)).
> - Keep an instance on a trusted network.
> - The plugin SDK is 0.x and unstable. Don't build plugins against it yet.
> - See [Versioning and stability](#versioning-and-stability), the [roadmap](docs/roadmap.md) and the [ADRs](docs/adr/).

## What it will do

- **Ingest.** Subscribe to YouTube playlists and channels, or add single URLs.
  - YouTube is the first source, and works today, cookie-free. A fresh install has a YouTube source instance already. Add a single URL, or subscribe to a playlist or a channel from its preview on the Ingest screen. The Settings screen lists the subscriptions; each can be run now, paused, resumed or deleted.
  - The bgutil provider sidecar supplies PO tokens when YouTube asks for them, and its Compose profile, `youtube`, starts it. In the Compose stack the YouTube source looks for it there, with nothing to set; without it, downloads go ahead without PO tokens. Downloads worked without it in the `0.1.0a2` release checks.
  - The Settings screen's *Sources* section shows what the YouTube source downloads with: the versions of yt-dlp, Deno and the parts they use, whether the sidecar answers and whether its version fits, and whether cookies are configured. It is also where its cookies, its proxy and extra yt-dlp options are set.
  - *Update yt-dlp now*, in the same section, installs the newest yt-dlp release from the Python package index (pypi.org, over HTTPS) under the data directory, for every YouTube source, when YouTube has changed faster than Boardtape's image. It is used only once it has passed a self-test, and only while it is newer than the yt-dlp in the image; a newer image replaces it at startup. Boardtape never looks for a newer yt-dlp by itself. See [ADR-0005](docs/adr/0005-ytdlp-lifecycle.md#bundled-versions-and-the-override).
  - Files you already have can be imported: `.m4a` files named as yt-dlp names them, `Title [id].m4a`, in an import root (`imports.roots`). `boardtape import-dir DIRECTORY --library LIBRARY` reports what it would import and skip (`--dry-run`), then queues the rest; the Ingest screen does the same. The original files are only read.
  - More sources come as plugins.
- **Enrich.** Import setlists through the bookmarklet's 1001tracklists export or a CUE/JSON/CSV file. YouTube chapters and description timestamps are used too.
  - Today a YouTube recording's own chapters, or the timestamps in its description, become a tracklist with no further request. A 1001tracklists export, handed over by the bookmarklet, or a tracklist file in CUE format, dropped or pasted, is previewed row by row on the Ingest screen, and attached with one click. CSV files are not read yet.
  - `w/` mashup rows are merged into one chapter.
  - Rows whose timestamps can't be used are kept as `REM SKIPPED` lines in the CUE file, with the reason.
- **Publish.** Each recording gets embedded MP4 chapters, a CUE sidecar, normalized tags and cover art, written into a library layout you control.
  - Files only ever appear by atomic rename.
  - Unchanged files are never rewritten.
- **Deliver.** Notify Music Assistant, or anything with a webhook (Jellyfin, Plex, Navidrome, Home Assistant).
  - Both work today. The Music Assistant player rescans only the library folder Boardtape publishes to. The webhook player sends signed JSON that a receiver can verify, or a request you design for a media server's refresh endpoint. See [Players](#players).

## How it's built

Boardtape is a small core, with everything that talks to the outside world behind a plugin interface. A plugin is a Python package that implements one of four protocols from `boardtape-sdk` and registers under the matching entry-point group: `boardtape.sources`, `boardtape.setlists`, `boardtape.storage` or `boardtape.players`. The first-party plugins register through the same entry points as anyone else's, each one only once it works. The server discovers every plugin when it starts, and quarantines one that fails to load instead of taking the server down. Third-party plugins are installed in `plugins` under the data directory, `/data/plugins` in the container ([ADR-0015](docs/adr/0015-plugin-install-directory.md)), which the server adds to the end of `sys.path` before discovery. `GET /api/v1/plugins` lists the plugins that loaded; the Settings screen does not show them yet.

```mermaid
flowchart LR
    api["Web UI · API · CLI"] --> jobs["Jobs and<br/>scheduler"] --> core

    subgraph core["Core pipeline"]
        direction TB
        probe["Probe (ffprobe)"] --> plan["Chapter planner"] --> rend["Renditions<br/>MP4 chapters · CUE<br/>tags · artwork"]
    end

    src{{"Source plugin<br/>YouTube"}} --> jobs
    set{{"Setlist plugins<br/>1001tracklists · YouTube · manual"}} --> core
    core --> sto{{"Storage plugin<br/>local"}} --> lib[("Your library")]
    sto --> ply{{"Player plugins<br/>Music Assistant · webhook"}} --> srv["Your media<br/>server"]
```

Hexagons are plugins, and every shape in the diagram exists today. The full design is in [ADR-0001](docs/adr/0001-architecture.md).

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

## Run with Docker Compose

The deployment is in [`deploy/compose`](deploy/compose/compose.yaml):

```bash
cd deploy/compose
cp .env.example .env                    # pins BT_VERSION; set PUID/PGID
mkdir -p data library                   # create both bind mounts first ...
sudo chown 1000:1000 data library       # ... owned by your PUID:PGID from .env
docker compose up -d
docker compose exec boardtape boardtape migrate   # create the database
```

Then open `http://127.0.0.1:8000/` on the same machine.

- **Version.** `.env.example` pins `BT_VERSION=0.1.0b1`. Without a `.env`, Compose asks for `:latest`, which only exists once the first *stable* release is on GHCR (pre-releases never move it), so the pull fails. See [Versioning and stability](#versioning-and-stability).
- **Mounts.** The container runs as `PUID:PGID` on a read-only root filesystem. `/data` (database, `config.yaml`) and `/library` (your published files) must both be mounted, and both must be writable by `PUID:PGID`. If `data/` or `library/` don't exist, Docker creates them owned by root. Boardtape then stops at startup with a one-line error that names the `uid:gid` to `chown` `data/` to. If you run the image without Compose, mount both yourself (`-v`). The image declares no volume for `/library`, so Docker never creates an anonymous one that `docker run --rm` or a prune would delete.
- **Import root.** `./import` (`BT_IMPORT` in `.env`) is mounted read-only at `/import`, the import root Compose sets. To import what is in it: `docker compose exec boardtape boardtape import-dir /import --library "My Library"`, or the Ingest screen. It only needs to be readable by `PUID:PGID`.
- **Port.** Compose publishes the port on `127.0.0.1` only (`BT_BIND` in `.env`), so other machines can't reach it.
- **Health.** The image's health check reads `status` from `/api/v1/system/health`. `docker ps` shows the container `unhealthy` when that is not `ok`: the database does not answer, or the job worker or the scheduler is not running. The endpoint still answers `200` then, with `"status":"degraded"` and a word for each part, and `docker inspect` shows the status the check last read; the server log says why. Docker does not restart an unhealthy container, and a fresh instance waiting for setup counts as healthy.
- **Building locally.** `docker compose -f compose.yaml -f compose.build.yaml up -d --build` builds the image from this checkout and tags it `boardtape:dev`.

**Reaching it from another machine.** Set `BT_BIND=0.0.0.0` in `.env`. Then tell Boardtape the name you use for it, because it refuses requests for any host name it doesn't know (see [Host names](#host-names)):

- by IP address (`http://192.168.1.20:8000`): nothing else to do, IP addresses are always accepted;
- by name (`http://nas.local:8000`): set `BT_BASE_URL=http://nas.local:8000` in `.env`, or list the names in `BT_ALLOWED_HOSTS=["nas.local"]`.

First-run setup is accepted only at a loopback name or address, or at `server.base_url`'s host, and makes the account you sign in with. This is a beta: keep it on a network you trust. To expose it beyond your LAN, put a reverse proxy with TLS (Caddy, Traefik or nginx) in front of it, and set `server.base_url` to the public URL. The proxy must forward the original `Host` header. nginx rewrites it by default, so add `proxy_set_header Host $host;`.

The `youtube` profile starts the bgutil PO-token sidecar too (`--profile` goes before `up`):

```bash
docker compose --profile youtube up -d
```

The Compose file tells Boardtape where the sidecar is (`youtube.pot_base_url`, under [Configuration](#configuration)), so there is nothing else to set; the Settings screen's *Sources* section says whether it answers. A YouTube source that has a sidecar address of its own, set by hand for an earlier version, keeps it. The sidecar runs read-only with every capability dropped and publishes no port.

The image can talk to PostgreSQL out of the box. It uses Debian's `libpq5` through psycopg's pure-Python implementation, and doesn't ship `psycopg-binary`.

Back up before every upgrade, and read [Upgrades and backups](docs/database.md) first: 0.x releases may change the database. If you start with a fresh data directory and keep the library folder, [remove its `.boardtape-library` file once](docs/database.md#starting-again-with-a-library-folder-you-already-have), before you create the library again.

## Configuration

Boot-time settings come from, lowest priority first: built-in defaults, `config.yaml`, Docker secrets, then `BOARDTAPE__*` environment variables. The Settings screen's *Diagnostics* section lists the ones in effect and where each came from; they are not changed there. Day-to-day settings live in the database: libraries, subscriptions, players and other plugin instances are edited on the Settings screen, or through the API.

- **`config.yaml`** is read from the working directory: `/data/config.yaml` in the container. Point `BOARDTAPE_CONFIG` at another file; a file named that way must exist. It must be a regular UTF-8 file of at most 1 MiB. Unknown keys are errors, so a typo like `databse:` stops startup instead of being ignored.
- **Environment variables** use `BOARDTAPE__SECTION__KEY`: `BOARDTAPE__DATABASE__URL` sets `database.url`, and `BOARDTAPE__DATA_DIR` sets `data_dir`. A list takes JSON: `BOARDTAPE__SERVER__ALLOWED_HOSTS='["nas.local"]'`. Empty values count as unset. The image sets `BOARDTAPE__DATA_DIR=/data`, `BOARDTAPE__SERVER__HOST=0.0.0.0` and `BOARDTAPE__SERVER__PORT=8000`, and these override `config.yaml`; publish a different host port rather than changing `server.port`. Besides `BOARDTAPE_CONFIG` and `BOARDTAPE_SECRETS_DIR`, two variables that only the test suite reads use a single underscore. Any other `BOARDTAPE_*` variable with a single underscore is a startup error, so a mistyped `BOARDTAPE_SERVER__PORT` isn't silently ignored; for a name that 0.1.0a1 read, the message gives its new name. The Compose variables in `.env` (`BT_VERSION`, `BT_BIND`, `BT_PORT`, `BT_BASE_URL`, `BT_ALLOWED_HOSTS`, `BT_DATA`, `BT_LIBRARY`, `BT_IMPORT`) are for Compose only, and the server never reads a `BT_*` name. Up to 0.1.0a1 they were called `BOARDTAPE_VERSION`, `BOARDTAPE_BIND` and so on: Compose ignores the old names, so rename them in an older `.env`.
- **Docker secrets** are files in `/run/secrets` named like the variable without its prefix, in any case: a secret named `database__url` sets `database.url`. Only files named after a setting are read, so the directory can be shared with other services' secrets. Such a file must be a readable regular file of at most 64 KiB, and must not be empty (or whitespace-only); anything else is a startup error. `BOARDTAPE_SECRETS_DIR` points at another directory, which must then exist.
- **Data directory:** `data_dir` (`/data` in the container) must be writable. Boardtape creates it with mode `0700` if it's missing, and a new SQLite database with mode `0600`, readable by the Boardtape user only; SQLite gives the database's `-wal` and `-shm` files the same mode. It doesn't change the mode of files and directories that already exist. If the data or database directory can't be created or written, `serve` stops with a one-line error that names the `uid:gid` to `chown` it to.
- **`work_dir`** is the jobs' work directory: scratch space for downloads, on disk, so a download needs free disk space rather than memory. It defaults to `work` in `data_dir` (`/data/work` in the container), and `serve` creates it with mode `0700` and checks that it can write there, as for `data_dir`. It is not the process's working directory, which is where `config.yaml` is read from.
- **`server.base_url`** is the instance's public URL, an absolute `http(s)` URL. Its host is always accepted (see [Host names](#host-names)). A browser's writes are accepted from its origin (see [Request limits](#request-limits)), and when it is `https` the session cookie is marked `Secure`.
- **`server.allowed_hosts`** lists more host names to accept: plain names or IP addresses, without scheme or port (`["nas.local"]`). From an environment variable or a secret, a JSON list or a comma-separated list both work.
- **`server.forwarded_allow_ips`** lists the reverse proxies whose `X-Forwarded-For` and `X-Forwarded-Proto` headers Boardtape believes: a comma-separated list of IP addresses and networks (`127.0.0.1,10.0.0.0/8`), or `*` for any sender. For a request from one of them, the client's address comes from `X-Forwarded-For` and the scheme from `X-Forwarded-Proto`. Unset, the default, both headers are ignored. List only your proxy: anyone on the list can claim to be any client.
- **`home_assistant.enabled`** turns on app mode, for the Home Assistant app; it is off by default, and a standalone install leaves it off. In app mode, a request that comes through Home Assistant's Ingress is served under its Ingress path, and Home Assistant's page may frame it. A request counts as one only when it comes from the Supervisor's address, `172.30.32.2`, with Home Assistant's headers; any other request has those headers removed. `server.forwarded_allow_ips` must be unset in app mode, and setting both stops startup with a configuration error.
- **`home_assistant.port`** (`BOARDTAPE__HOME_ASSISTANT__PORT`) is a port of the Home Assistant app's own, beside Ingress, for the bookmarklet and for API clients; it is unset, and off, by default, and needs `home_assistant.enabled`. Boardtape listens on it too, and serves everything there under `/boardtape/` with its own sign-in: Home Assistant's headers are never honoured, the host check is the full one (add a name such as `homeassistant.local` to `server.allowed_hosts`), and no page may frame it. The username and password used there are set in Settings, *Security*, inside Home Assistant. It must differ from `server.port`.
- **`imports.roots`** lists the import roots: absolute paths of folders that `boardtape import-dir` and the Ingest screen may import `.m4a` files from (`BOARDTAPE__IMPORTS__ROOTS='["/import"]'`, or comma-separated). Nothing outside them is read for an import, a symbolic link inside them is never followed, and nothing in them is changed. Empty, the default, local import is off. Compose sets it to `/import`.
- **`log.format`** (`BOARDTAPE__LOG__FORMAT`) chooses the form of the server's log: `text`, the default, or `json`, one JSON object per line, for a log collector. Any other value stops startup. See [Logs](#logs).
- **`youtube.pot_base_url`** (`BOARDTAPE__YOUTUBE__POT_BASE_URL`) is where the PO-token sidecar answers, for every YouTube source that has no sidecar address of its own: `http://127.0.0.1:4416` by default, for a sidecar on the same computer. Compose sets it to `http://pot:4416`.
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

The Settings screen's *Diagnostics* section reports how the installation is doing: the versions of Boardtape, its SDK, Python and the tools it runs, the database and its migrations, the data directory and each library (whether it can be reached, and its free space), the worker and the scheduler, and each plugin instance's last health check. *Copy as text* copies the same report for a bug report, with passwords, keys, tokens and the secrets Boardtape knows removed. Something that is not set up says what sets it up.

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

Any other name gets a `400`, and so does a request with more than one `Host` header. This check is always on. It stops DNS rebinding, where a web page you visit points its own domain at your instance's address and then reads it from your browser. So if you reach Boardtape by a name on your LAN (`nas.local`), set `server.base_url` or `server.allowed_hosts`. A reverse proxy must forward the original `Host` header; if yours rewrites it, set `server.base_url`.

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

## Players

A player tells your media server that Boardtape has published something, so that it picks up the new files. Settings, under *Players*, lists them, adds and changes them, and chooses the libraries each one serves. *Send test notification* there says whether one arrived and, if not, why.

Through the API, a player is a plugin instance (`POST /api/v1/plugins/instances`), a library names its players in `player_instance_ids` (`PATCH /api/v1/libraries/{id}`), and `POST /api/v1/plugins/instances/{id}/test-notification` sends a test notification and answers with its result.

When a publish changes a library's files, each of its players is told, by a *Notify players* job in Activity. The first change waits 15 seconds for more, so a burst of publications makes one notification per player, with every change in it. A publish that changed no file notifies no one. A player that says a retry may help is told again later; a failure shows on the job and on the performance's page, and leaves the published files as they are.

A player reaches only the address its instance is configured with, which is checked when the instance is saved, and never follows a redirect. Private addresses are allowed, since a media server at home is normally on one. So whoever can edit the settings can make the server send requests to any address on your local network.

### The Music Assistant player

The `music_assistant` player tells [Music Assistant](https://www.music-assistant.io/) to rescan the one library source that reads Boardtape's library folder, and no other. Music Assistant answers at once and scans in the background, skipping the files that did not change, so a new set shows up a moment after it is published. Boardtape was checked with Music Assistant 2.10, and refuses an older version.

1. **Add the folder to Music Assistant** as a library source: in Music Assistant's settings, add a *Filesystem* music provider whose path is the folder Boardtape publishes the library to, as Music Assistant sees it. Leave its content type at *Music*. There, a set with a tracklist appears as an album with one track per entry, from the CUE sheet Boardtape writes beside it: you can see what is playing, jump to a track and skip. A set without a tracklist is one track. If you would rather have each set as one item with a chapter list, choose *Audiobooks*: sets are then listed under Audiobooks, not with your music.
2. **Create a token** in Music Assistant's own interface, signed in as an administrator: *Profile*, *Security*, *Long-lived access tokens*. A Home Assistant token is not a Music Assistant token, although Home Assistant's profile has a page with the same name, and Music Assistant refuses it. Music Assistant's tokens expire after a year, whatever its interface says: the player's health check warns 30 days before, and says when it has expired.
3. **Create the player** in Settings, under *Players*, with Music Assistant's address as you open its interface, normally on port 8095, and the token. Through the API, that is:

   ```json
   {"kind": "player", "plugin": "music_assistant", "name": "Music Assistant",
    "config": {"url": "http://192.168.1.20:8095"},
    "secrets": {"token": "<your Music Assistant token>"}}
   ```

   When Boardtape runs as a Home Assistant app (`home_assistant.enabled`), it finds the Music Assistant app in the same Home Assistant, and the form starts with its address. `GET /api/v1/plugins/music-assistant/found` gives the same `url`, `http://172.30.32.1:8095`, which is how one app reaches another that uses the host's network. It needs no Home Assistant permission: it asks Music Assistant's `/info`, which answers without a token, and offers it only if it says it is a Home Assistant app. It finds nothing if Music Assistant is stopped, or set to listen on one address or on a port other than 8095; then use its address as above. The token is still needed. Outside Home Assistant the route looks nowhere and answers `"searched": false`.

4. **Choose the library source** on the player's page, which lists them once the player is saved, and save it. Then send a test notification: it rescans the source and says so. Through the API, `GET /api/v1/plugins/instances/{id}/library-sources` lists Music Assistant's file-based sources, each with its `id`, its `name` (with several folders, it ends with the folder's name in brackets), its `content_type` and the names of a few of its top-level folders, since Music Assistant does not say which path a source reads. Put the right one's `id` in `library_source` with `PATCH /api/v1/plugins/instances/{id}`, sending the whole `config`.

`timeout_seconds` (10 by default, at most 60) is how long to wait for each of Music Assistant's answers. A failed connection, a timeout and a busy Music Assistant are retried; a refused token, a token without administrator rights and a source that is gone are not, and the job says what to change.

**Correct titles and other details in Boardtape, not in Music Assistant.** Music Assistant keeps its own edits to a track or an album only until the file changes, and Boardtape changes the file whenever it republishes a set, for a new tracklist or new artwork, for example. Edit the performance in Boardtape, and the change reaches Music Assistant with the next rescan.

### The webhook player

The `webhook` player sends one HTTP request per batch of changes, as signed JSON or as a request you design.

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

`event` is `publication.created`, `publication.updated` or `publication.moved` (`publication.deleted` is defined too, but nothing sends it yet); `paths` and `previous_paths` are paths inside the library. Three headers come with it: `Boardtape-Delivery` (the `id`), `Boardtape-Timestamp` (the `timestamp`, in Unix seconds) and `Boardtape-Signature`, which is `v1=` followed by the hex HMAC-SHA256 of the timestamp, a `.`, and the raw body, keyed with the secret. To accept a delivery, a receiver:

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

- **Jellyfin**, with an API key from *Dashboard*, *API Keys*:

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

## Versioning and stability

- **Versions** follow [PEP 440](https://peps.python.org/pep-0440/), with the same number for the `boardtape` and `boardtape-sdk` packages, the Git tag (`v0.1.0a1`) and the image.
- **0.x promises nothing.** Until 1.0, any release may break the plugin SDK, the configuration, the HTTP API and the database. [CHANGELOG.md](CHANGELOG.md) lists what changed; back up before you upgrade ([Upgrades and backups](docs/database.md)).
- **Pre-releases** carry a suffix: `a` (alpha: incomplete, for trying out), `b` (beta: feature-complete for its version, still being tested) and `rc` (release candidate). Installers skip them unless you ask for one by version (`boardtape==0.1.0a1`).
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
