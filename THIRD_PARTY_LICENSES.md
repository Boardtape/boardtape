# Third-party licences

Boardtape depends on, and the container image bundles, third-party software under its own licences. This page summarises that software. The authoritative licence texts ship with each component. In the image:

- Python packages: their `*.dist-info/` directories in `/opt/boardtape/venv/`;
- Python itself: `/usr/local/lib/python3.12/LICENSE.txt`;
- Debian packages (tini, libpq5 and the libraries it uses, and the base system): `/usr/share/doc/<package>/copyright`;
- FFmpeg, Deno and the bgutil plugin (whose wheel carries no licence file): `/opt/boardtape/licenses/ffmpeg/`, `/opt/boardtape/licenses/deno/` and `/opt/boardtape/licenses/bgutil-ytdlp-pot-provider/`, next to Boardtape's own `LICENSE`, `NOTICE` and this file. The Deno and bgutil texts are fetched from the pinned version's tag and checksum-pinned.

## Bundled in the container image

| Component | Licence | Notes |
|---|---|---|
| Python | PSF-2.0 | runtime |
| FFmpeg / ffprobe (built from source, see below) | LGPL-2.1-or-later | chapter remux, probing, yt-dlp audio extraction |
| Deno | MIT (plus the components it links, see below) | JavaScript runtime that yt-dlp uses to solve YouTube challenges |
| yt-dlp | Unlicense | downloader, run as a subprocess |
| yt-dlp-ejs | Unlicense AND MIT AND ISC | challenge-solver scripts for yt-dlp; bundles astring (MIT) and meriyah (ISC) |
| certifi | MPL-2.0 | Mozilla's CA certificate bundle, used by yt-dlp and HTTPX; shipped unmodified, source on PyPI |
| psycopg (pure-Python implementation) | LGPL-3.0-only | PostgreSQL driver (`postgres` extra) |
| libpq5 (Debian package) | PostgreSQL | PostgreSQL client library that psycopg loads; replaceable |
| bgutil-ytdlp-pot-provider (plugin) | GPL-3.0 (PyPI classifier "GPLv3") | PO token provider plugin for yt-dlp |
| mutagen | GPL-2.0-or-later | audio tagging |
| Pillow | MIT-CMU (HPND) | artwork normalization |

### FFmpeg build

The image does not use a distribution's FFmpeg. `deploy/docker/Dockerfile` builds it from the upstream source:

- **Source:** the FFmpeg release tag on `https://github.com/FFmpeg/FFmpeg.git` (the official mirror of `git.ffmpeg.org`) that the Dockerfile's `ADD` line names. BuildKit verifies that the tag resolves to the commit given in `--checksum` and fails the build otherwise. Renovate bumps the tag and commit together. The image's `/opt/boardtape/bundled-versions.json` records the version (`"ffmpeg"`).
- **Configuration:** the `./configure` line in the same Dockerfile. It uses FFmpeg's native codecs, formats and filters only. There is no `--enable-gpl`, `--enable-version3` or `--enable-nonfree`, and no external codec library, so configure selects "LGPL version 2.1 or later" (`ffmpeg -L` prints it).
- **Linked system libraries:** zlib (Zlib licence) and OpenSSL 3 (Apache-2.0), which `ffmpeg` links dynamically from the Debian base image. `--disable-autodetect` keeps anything else out.
- **Licence texts:** FFmpeg's `LICENSE.md` and `COPYING.LGPLv2.1` ship in `/opt/boardtape/licenses/ffmpeg/`.

The corresponding source is the pinned upstream commit plus that Dockerfile. FFmpeg's shared libraries (`libav*`, `libsw*`) are installed in `/usr/local/lib` and can be replaced.

### Deno

The image copies the `deno` binary unchanged from the official `denoland/deno:bin-<version>` image named in the Dockerfile. That image ships no licence file, so the Dockerfile adds Deno's own `LICENSE.md` (MIT) from the same release tag. The binary also statically links code under other licences, whose notices neither upstream image nor this one ships:

- **V8**, through the `v8` crate (`denoland/rusty_v8`) at the version in Deno's `Cargo.lock` for that tag. That crate's source carries the notices: V8's in `v8/` (BSD-3-Clause), ICU's in `third_party/icu/` (Unicode licence), and LLVM's libc++, libc++abi and libunwind in `third_party/` (Apache-2.0 WITH LLVM-exception), among other `third_party/` components.
- **Rust crates**, listed with their versions in Deno's `Cargo.lock` for that tag; each crate's licence text is in its source on crates.io, and most are MIT and/or Apache-2.0.

### PostgreSQL driver

The image installs psycopg **without** `psycopg-binary`: psycopg's pure-Python implementation loads Debian's `libpq5` package, whose copyright file, and those of the libraries it uses (OpenSSL, MIT Kerberos, OpenLDAP, Cyrus SASL), ship in `/usr/share/doc/`. `pip install "boardtape[postgres]"` outside the image installs `psycopg[binary]` from PyPI instead; that wheel vendors its own copies of libpq, OpenSSL, MIT Kerberos, OpenLDAP, Cyrus SASL, libxcrypt and keyutils.

## Python dependencies

The main runtime dependencies. The list is not exhaustive: their own dependencies are not all listed.

| Package | Licence |
|---|---|
| FastAPI, Starlette, Uvicorn, Typer, HTTPX | BSD-3-Clause / MIT |
| Pydantic, pydantic-settings | MIT |
| SQLAlchemy, Alembic, aiosqlite | MIT |
| psycopg (optional `postgres` extra) | LGPL-3.0-only |
| certifi (through yt-dlp and HTTPX) | MPL-2.0 |
| cronsim | BSD-3-Clause |
| cryptography | Apache-2.0 OR BSD-3-Clause |
| pwdlib, argon2-cffi | MIT |
| websockets | BSD-3-Clause |
| python-multipart | Apache-2.0 |

`uv.lock` pins the exact versions.

## Run alongside Boardtape (not bundled)

| Component | Licence | Notes |
|---|---|---|
| `brainicism/bgutil-ytdlp-pot-provider` server image | GPL-3.0 | optional Compose sidecar (`youtube` profile) |

## Web UI

The UI's npm dependencies (React, Vite and others) are permissively licensed (MIT and similar). `web/pnpm-lock.yaml` pins their versions.
