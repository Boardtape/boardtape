# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Multi-stage: web build, ffmpeg build, uv sync --frozen -> slim runtime (+deno).
# Build from the repository root:
#   docker build -f deploy/docker/Dockerfile -t boardtape:dev .
# Optional build args (image.yml sets them for published images):
#   BOARDTAPE_REVISION      git commit, recorded in the OCI labels and in
#                            /opt/boardtape/bundled-versions.json
#   BOARDTAPE_IMAGE_VERSION image tag, for the org.opencontainers.image.version label
#   BOARDTAPE_CREATED       RFC 3339 build time (CI derives it from SOURCE_DATE_EPOCH,
#                            the tagged commit's time), for ...image.created
#   DEBIAN_UPGRADE=1         apt-get upgrade the runtime stage (the weekly rebuild
#                            only; see the runtime stage)
#
# Base images and the syntax directive's frontend image (line 1) are pinned as
# tag@digest and bumped by Renovate's dockerfile manager, which is the single
# source of truth for them (Deno included; scripts/check_pins.py fails on an
# unpinned FROM or # syntax=). The uv tag must equal
# [tool.uv] required-version in /pyproject.toml (check_pins.py; Renovate bumps
# both in one PR). The licence ADDs below name the same Deno and bgutil plugin
# versions as their pins (check_pins.py; Renovate bumps each with its pin).

# ---------------------------------------------------------------- web UI and bookmarklet
FROM node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS web
# pnpm comes from web/package.json's "packageManager" field, through corepack.
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0
WORKDIR /src/web
COPY web/package.json web/pnpm-lock.yaml ./
RUN corepack enable && corepack install
RUN pnpm install --frozen-lockfile
COPY web/ ./
RUN pnpm build
# The bookmarklet with its placeholder, which the server fills in (it has no Node).
COPY clients/bookmarklet/ /src/clients/bookmarklet/
RUN node /src/clients/bookmarklet/build.mjs --template /src/bookmarklet.txt

FROM denoland/deno:bin-2.9.10@sha256:dcadea25f8b10026c9242f00d966e51563ef3adaee5d25cc9d2ae416835980c6 AS deno
FROM ghcr.io/astral-sh/uv:0.13.12@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb AS uv

# ---------------------------------------------------------------- ffmpeg
# FFmpeg from upstream source with its native codecs, formats and filters only
# (an LGPL-2.1-or-later build, no external codec libraries): about 22 MB in
# place of Debian's ffmpeg package and its ~400 MB of dependencies. Boardtape
# needs ffprobe JSON, the native AAC encoder (yt-dlp transcodes Opus/WebM to
# m4a), the ipod muxer with ffmetadata chapters and WebP -> JPEG thumbnails;
# lavfi stays for diagnostics. The smoke test checks these components. zlib
# (PNG, compressed MP4 headers) and OpenSSL (https inputs) are the base image's
# own libraries, which the runtime stage shares; the binaries find libav* in
# /usr/local/lib through their RUNPATH. An external codec (an MP3 encoder,
# say) would be added here and in THIRD_PARTY_LICENSES.md. Renovate bumps the
# tag and its commit (verified by BuildKit) together; check_pins.py checks the form.
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS ffmpeg
RUN apt-get update \
 && apt-get install --yes --no-install-recommends build-essential nasm pkg-config libssl-dev zlib1g-dev \
 && rm -rf /var/lib/apt/lists/*
ADD --checksum=74e4393595cf2b5857f0da925c4e0dd74ea306e5 https://github.com/FFmpeg/FFmpeg.git#n9.1 /src/ffmpeg
WORKDIR /src/ffmpeg
RUN ./configure --prefix=/usr/local --enable-shared --disable-static --enable-rpath \
      --disable-autodetect --enable-zlib --enable-openssl --enable-iconv \
      --disable-debug --disable-doc --disable-ffplay \
      --disable-indevs --enable-indev=lavfi --disable-outdevs \
 && make -j"$(nproc)" \
 && make install DESTDIR=/out \
 && rm -rf /out/usr/local/include /out/usr/local/share /out/usr/local/lib/pkgconfig \
 && find /out/usr/local/lib -name '*.so' -delete \
 && find /out/usr/local -type f -exec strip --strip-unneeded {} + \
 && mkdir /out/licenses \
 && cp LICENSE.md COPYING.LGPLv2.1 /out/licenses/

# ---------------------------------------------------------------- python env
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS build
COPY --from=uv /uv /usr/local/bin/uv
# binutils only for `strip`, below; this stage is not shipped.
RUN apt-get update \
 && apt-get install --yes --no-install-recommends binutils \
 && rm -rf /var/lib/apt/lists/*
# Bytecode is compiled at build time on purpose: the root filesystem is
# read-only, so Python could never cache it at runtime (and every yt-dlp
# subprocess would recompile).
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/boardtape/venv
WORKDIR /src
# Dependencies first, for layer caching. The postgres extra ships the psycopg
# driver, so the same image can point at PostgreSQL (ADR-0001). The image leaves
# out psycopg-binary (its wheel vendors libpq, OpenSSL, Kerberos, OpenLDAP and
# others without their licence texts): psycopg's pure-Python implementation
# loads Debian's libpq5 instead, installed in the runtime stage with its
# /usr/share/doc copyright file. Both syncs need the flag.
COPY pyproject.toml uv.lock ./
COPY packages/sdk/pyproject.toml packages/sdk/README.md packages/sdk/LICENSE packages/sdk/NOTICE packages/sdk/
COPY packages/server/pyproject.toml packages/server/README.md packages/server/LICENSE packages/server/NOTICE packages/server/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package boardtape --extra postgres --no-install-package psycopg-binary \
      --no-install-workspace
COPY packages/ packages/
COPY --from=web /src/web/dist packages/server/src/boardtape/web
COPY --from=web /src/bookmarklet.txt packages/server/src/boardtape/bookmarklet.txt
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package boardtape --extra postgres --no-install-package psycopg-binary \
      --no-editable
# Wheels ship their extension modules with debug symbols (~40 MB here). Strip
# them the way Debian's dh_strip does; the auditwheel-vendored *.libs are left
# alone (patchelf-edited, and strip can corrupt them).
RUN find /opt/boardtape/venv -name '*.so' -type f -not -path '*.libs/*' \
      -exec strip --strip-unneeded --remove-section=.comment --remove-section=.note {} + \
 && /opt/boardtape/venv/bin/python - <<'PY'
# Every stripped module must still load. Skipped: test-only modules, and PIL's
# Tk binding (no Tk in the image, stripped or not).
import ctypes, importlib, pathlib, sysconfig
site = pathlib.Path(sysconfig.get_paths()["purelib"])
for so in sorted(site.rglob("*.so")):
    parts = so.relative_to(site).parts
    if any(p.endswith(".libs") or p in {"tests", "SelfTest"} for p in parts) or so.name.startswith("_imagingtk."):
        continue
    try:
        importlib.import_module(".".join(parts[:-1] + (so.name.split(".")[0],)))
    except ImportError as exc:
        if "module export function" not in str(exc):
            raise
        ctypes.CDLL(str(so))  # a plain C library that the package loads through ctypes/cffi
PY
COPY --from=deno /deno /usr/local/bin/deno
COPY --from=ffmpeg /out/usr/local/ /usr/local/
COPY LICENSE NOTICE THIRD_PARTY_LICENSES.md /opt/boardtape/licenses/
COPY --from=ffmpeg /out/licenses/ /opt/boardtape/licenses/ffmpeg/
# Deno's binary image and the bgutil plugin's wheel carry no licence text, so
# the repository keeps both: a build does not depend on GitHub's raw file
# server, which answers 503 now and then. Each "licence text" comment is read by
# scripts/check_pins.py and scripts/licence_texts.py, and its URL by Renovate:
# the version follows its pin (the deno stage's tag; the plugin's == pin). When
# the text changes (Deno's copyright year, say), CI's lint job fails on the pull
# request until scripts/licence_texts.py is run and the result committed. The
# directories come first: COPY --chmod would apply 644 to them too.
RUN mkdir -p /opt/boardtape/licenses/deno /opt/boardtape/licenses/bgutil-ytdlp-pot-provider \
    /opt/boardtape/licenses/python-wheels
# licence text: https://raw.githubusercontent.com/denoland/deno/v2.9.10/LICENSE.md sha256:f62497fffecc0852960c8d3e6934b9db86d16396e9b604072e923892cae3a588
COPY --chmod=644 deploy/docker/licenses/deno-LICENSE.md /opt/boardtape/licenses/deno/LICENSE.md
# The notices of what is linked into deno (V8, ICU, libc++, Rust crates...),
# generated by scripts/deno_notices.py for the deno stage's version.
COPY --chmod=644 deploy/docker/licenses/deno-third-party-notices.txt /opt/boardtape/licenses/deno/THIRD_PARTY_NOTICES.txt
# The notices of what some wheels compile in (OpenSSL, libffi, libuv, Rust
# crates...), written by scripts/wheel_notices.py for the versions in uv.lock.
COPY --chmod=644 deploy/docker/licenses/python-wheel-notices.txt /opt/boardtape/licenses/python-wheels/THIRD_PARTY_NOTICES.txt
# licence text: https://raw.githubusercontent.com/Brainicism/bgutil-ytdlp-pot-provider/2.0.2/LICENSE sha256:3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986
COPY --chmod=644 deploy/docker/licenses/bgutil-LICENSE /opt/boardtape/licenses/bgutil-ytdlp-pot-provider/LICENSE
# Nothing under /opt may be writable by the runtime user (whatever its uid):
# uv leaves a world-writable venv/.lock behind.
RUN chmod -R u=rwX,go=rX /opt/boardtape
# Record what this image bundles (yt-dlp lifecycle, ADR-0005). The revision
# comes last: a build arg, it changes only this layer.
ARG BOARDTAPE_REVISION=unknown
RUN BOARDTAPE_REVISION="$BOARDTAPE_REVISION" /opt/boardtape/venv/bin/python - <<'PY' > /opt/boardtape/bundled-versions.json
import importlib.metadata as md
import json
import os
import platform
import subprocess
def version(*cmd, word):
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.split()[word]
deno = version("/usr/local/bin/deno", "--version", word=1)
ffmpeg = version("/usr/local/bin/ffmpeg", "-hide_banner", "-version", word=2)
print(json.dumps({
    "boardtape": md.version("boardtape"),
    "boardtape-sdk": md.version("boardtape-sdk"),
    "revision": os.environ["BOARDTAPE_REVISION"],
    "python": platform.python_version(),
    "yt-dlp": md.version("yt-dlp"),
    "yt-dlp-ejs": md.version("yt-dlp-ejs"),
    "bgutil-ytdlp-pot-provider": md.version("bgutil-ytdlp-pot-provider"),
    "deno": deno,
    "ffmpeg": ffmpeg,
}, indent=2))
PY

# ---------------------------------------------------------------- runtime
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS runtime
# libpq5: PostgreSQL's client library for psycopg (see the build stage). The
# base image's dpkg configuration keeps /usr/share/doc/*/copyright, which is
# where the licence texts of these packages and their dependencies ship.
#
# Debian security fixes: the base image is pinned by digest and Renovate
# refreshes the digest (a new image, and so a new release, picks them up).
# Release builds stay at what that digest ships, so a tag rebuilt later gets
# the same packages. The weekly yt-dlp rebuild of a released tag (which already
# differs from the release by its yt-dlp) sets DEBIAN_UPGRADE=1 to apply the
# fixes published since, without waiting for the next release. That covers
# Debian's packages (OpenSSL, glibc, zlib, ...), not the python.org build in
# /usr/local, which only a new digest updates.
#
# No setuid/setgid binaries: the container never needs privilege changes
# (Compose also sets no-new-privileges), so su, mount, passwd and friends lose
# the bits.
ARG DEBIAN_UPGRADE=0
RUN apt-get update \
 && if [ "$DEBIAN_UPGRADE" = 1 ]; then apt-get upgrade --yes --no-install-recommends; fi \
 && apt-get install --yes --no-install-recommends tini ca-certificates libpq5 \
 && rm -rf /var/lib/apt/lists/* /var/log/apt /var/log/dpkg.log \
 && find / -xdev -perm /6000 -type f -exec chmod a-s {} +
COPY --from=deno /deno /usr/local/bin/deno
COPY --from=ffmpeg /out/usr/local/ /usr/local/
COPY --from=build /opt/boardtape /opt/boardtape
# 1000:1000 matches the compose defaults (PUID/PGID); any other PUID:PGID works
# too, because nothing below depends on the passwd entry.
RUN groupadd --system --gid 1000 boardtape \
 && useradd --system --uid 1000 --gid 1000 --home-dir /data --no-create-home boardtape \
 && mkdir -p /data /library \
 && chown boardtape:boardtape /data /library \
 && install -d -m 0555 /opt/boardtape/deno
# HOME and the caches point into /data, the only writable state on the
# read-only root filesystem, whatever uid the container runs as. DENO_DIR is
# the exception: an empty, read-only directory, which download jobs share
# because no job can write it (ADR-0016). Deno, as yt-dlp runs it, needs
# nothing in it.
ENV PATH=/opt/boardtape/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/data \
    XDG_CACHE_HOME=/data/.cache \
    DENO_DIR=/opt/boardtape/deno \
    BOARDTAPE__DATA_DIR=/data \
    BOARDTAPE__SERVER__HOST=0.0.0.0 \
    BOARDTAPE__SERVER__PORT=8000
USER boardtape
WORKDIR /data
EXPOSE 8000
# /data only. Without a mount, `docker run --read-only` still gets a writable
# /data (an anonymous volume, kept across `docker compose up` recreates), so a
# quick try works. /library is the user's archive: an anonymous volume there
# would silently hold published media until a `docker rm -v` or a prune deleted
# it, so an unmounted /library stays on the read-only root filesystem and
# publishing fails loudly instead.
VOLUME ["/data"]
# Healthy only when health's `status` is "ok" (OPS-3): a degraded server (the
# database unreachable, the worker or the scheduler not running) answers 200
# too, so the body decides. Unhealthy prints the status, which `docker inspect`
# keeps. The address is an IP literal, which the Host guard always accepts, and
# health is open before setup. Only the image's Python, no curl or jq.
# -I (isolated): the working directory is /data, which is writable, so a plain
# `python -c` would import a planted /data/urllib before the standard library's.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD ["python", "-I", "-c", "import json, os, sys, urllib.request as u; s = json.load(u.urlopen('http://127.0.0.1:%s/api/v1/system/health' % os.environ.get('BOARDTAPE__SERVER__PORT', '8000'), timeout=3)).get('status'); sys.exit(0 if s == 'ok' else 'health status: %r' % (s,))"]
ENTRYPOINT ["tini", "--"]
CMD ["boardtape", "serve"]
# OCI labels last, so a new revision or version changes only metadata layers.
# image.yml also sets them as annotations on each manifest and on the index.
ARG BOARDTAPE_REVISION=unknown
ARG BOARDTAPE_IMAGE_VERSION=dev
ARG BOARDTAPE_CREATED=""
LABEL org.opencontainers.image.title="Boardtape" \
      org.opencontainers.image.description="Open-source archiver for live performances: DJ sets, concerts, festival streams" \
      org.opencontainers.image.source="https://github.com/Boardtape/boardtape" \
      org.opencontainers.image.url="https://github.com/Boardtape/boardtape" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later" \
      org.opencontainers.image.version="${BOARDTAPE_IMAGE_VERSION}" \
      org.opencontainers.image.revision="${BOARDTAPE_REVISION}" \
      org.opencontainers.image.created="${BOARDTAPE_CREATED}"
