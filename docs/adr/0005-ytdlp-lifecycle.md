# ADR-0005: yt-dlp lifecycle and the PO-token sidecar

- **Status:** accepted (2026-12-04). The progress-parsing spike and the bgutil-flavour spike are pending.

## Context

YouTube changes often, and yt-dlp releases often in response. The prototype pinned yt-dlp, the bgutil PO-token plugin and Deno on a single host and checked them with `doctor`. Boardtape ships as an image to many hosts and must keep downloading between its own releases. It must also never let a stale manual override shadow a newer bundled yt-dlp.

## Decision

### Downloads run as subprocesses

Each download job runs yt-dlp as **one subprocess**, which gives crash isolation and real cancellation. Switching to a different yt-dlp version is then just running a different executable.

The argument list comes from `boardtape.builtin.source_youtube.argv.download_argv`. It only builds a list, but it refuses to build one with cookies configured unless the job's private copy (from `install_cookies`) exists: yt-dlp silently runs cookie-free when its cookie file is unreadable. It keeps the prototype's choices:

- the format chain `141/bestaudio[ext=m4a]/bestaudio`;
- `-x --audio-format m4a`;
- the `!is_live & live_status!=is_upcoming` match filter;
- the request sleeps;
- the PO-token extractor arguments;
- cookies only when configured, and never silently dropped.

`extra_args` (an admin's escape hatch) is parsed with yt-dlp's own option parser. It may hold options only: no URLs, no bare `--`, and no option left without its value. Any option in `DENIED_OPTIONS` is refused, however it's spelled (alias, short cluster, `--opt=value` or abbreviation). That covers options that:

- run programs or load code (`--exec`, `--plugin-dirs`, `--compat-options` …);
- read config or input files, or write files outside the workdir;
- change or drop the configured cookies, or embed the unscrubbed `info.json` in the output (`--embed-info-json`);
- send traffic to other hosts or weaken TLS: proxies, SponsorBlock, a forced or other extractor;
- print to stdout, where they could forge Boardtape's marker lines: `--print`/`-O`, `--progress-template`, `--get-*`, `--dump-json`, `--list-*`;
- put secrets in the job log: `--print-traffic`, `--dump-pages`;
- rewrite yt-dlp's internal fields, which can move files anywhere: `--parse-metadata`, `--replace-in-metadata`, `--metadata-from-title`.

`--extractor-args` is allowed only for the `youtube` and `youtubetab` keys (`ALLOWED_EXTRACTOR_ARG_KEYS`). Within them, `DENIED_EXTRACTOR_ARGS` refuses `youtube:innertube_host`, which would send every API call to another host, and `youtube:pot_trace` and `youtube:jsc_trace`, which write PO-token and challenge-solver debug output into the job log. Every `youtubepot-*`, `youtubejsc-*`, `youtube-ejs` and `generic` key is refused, so the PO-token sidecar's URL can only be set through the plugin's `pot_base_url` setting.

`test_youtube_extra_args_audit.py` lists every yt-dlp option and `youtube` extractor argument as reviewed. A yt-dlp upgrade that adds one fails CI until someone decides whether to deny it. The weekly rebuild runs it, with the other YouTube tests, against the yt-dlp it has just locked, so a rebuild can't ship an option nobody has reviewed either.

**PO tokens come from the HTTP sidecar only.** The builder disables the bgutil plugin's *script* providers.

**yt-dlp gets a minimal environment.** The job runs it with `subprocess_env()`: `PATH`, `LANG`/`LC_ALL`/`TZ`, and `HOME` and the `XDG_*` directories inside the job workdir. No `BOARDTAPE*` variable reaches it (the database URL can hold a password), and no proxy variable does either.

**Proxies aren't supported yet.** `--proxy`, `--geo-verification-proxy` and `--cn-verification-proxy` are in `DENIED_OPTIONS`, because they would send cookie-carrying requests through an arbitrary host. A dedicated, validated proxy setting is an open item in [ADR-0006](0006-open-interface-decisions.md#deployment-contract).

**`info.json` holds cookie values.** yt-dlp writes them into `<id>.info.json`, and no yt-dlp option stops it. So the Phase 1 job must run `scrub_info_json()` (`source_youtube/infojson.py`) on every `*.info.json` before it reads, stores, logs or publishes the file. Boardtape never embeds `info.json` in a media file: the builder passes `--no-embed-info-json`, and `--embed-info-json` is refused in `extra_args`. yt-dlp loads plugins from `HOME` and `XDG_CONFIG_HOME` even with `--ignore-config`, which is why both point into the workdir. `--no-plugin-dirs` is deliberately not used, because it would also disable the bundled bgutil plugin.

It changes three things:

- **Dedupe moves to the database,** so there's no `--download-archive`.
- **Files land in the job workdir, named by ID.** Layout templates decide library paths later.
- **The thumbnail is written, not embedded.** The rendition pipeline normalises artwork.

**Progress** is requested as JSON lines, using `--progress-template "download:[boardtape:progress] %(progress)j"`. Final file paths come from `--print after_move:[boardtape:file] %(filepath)s`.

### Bundled versions and the override

**What's bundled.** Every image records what it bundles in `/opt/boardtape/bundled-versions.json`: the Boardtape and SDK versions, the source revision, Python, yt-dlp, yt-dlp-ejs, the bgutil plugin, Deno and ffmpeg. `weekly-rebuild.yml` takes the highest *released* stable tag: on `main`, with its `:<version>` image on GHCR. It re-locks yt-dlp and yt-dlp-ejs once, with a three-day cooldown: only files uploaded at least three days earlier count, so a brand-new (or hijacked) release has time to be noticed. The cutoff is absolute, and uv records it in `uv.lock`. The release's own lock is kept when it already has something newer than the cutoff, or when the yt-dlp floor in `pyproject.toml` is newer than the cutoff. Then it runs the release's YouTube tests, the option audit above included, against the new lock; a failure stops the rebuild, and the published image stays. The rebuild also applies the Debian updates published since the release (`DEBIAN_UPGRADE=1`); release images don't, so they stay reproducible. The rebuild builds both architectures from that one lock, with no cache (they must report the same bundled versions). It smoke-tests them (including `yt-dlp --version` and an offline import of the bgutil plugin), pushes `:<version>-ytdlp<date>` and moves `:latest` to it. `:latest` only ever points at the highest released stable tag; see [Releasing](../releasing.md#latest-and-the-weekly-rebuild).

**The opt-in override (Phase 1).** *Update yt-dlp now* installs a newer yt-dlp under `/data/tools/yt-dlp/<version>/`, together with the same-major bgutil plugin.

- It must pass `--version` and a no-network plugin import self-test before it can be used.
- It is used only if it's **strictly newer** than the bundled version (PEP 440 comparison) and passed its self-test.
- A newer image supersedes it: the override is deactivated and deleted, one previous generation is kept for rollback, and the change is audited.

**Diagnostics.** They report:

- the effective yt-dlp and why it was chosen;
- yt-dlp-ejs and Deno;
- the plugin version against the sidecar's `/ping` version: **fail** on a major mismatch, **warn** on a minor one;
- whether the PO server is reachable.

### Pins

Each pin has one home, and every copy of it is checked:

| Pin | Where | Value |
|---|---|---|
| yt-dlp | floor in `packages/server/pyproject.toml`, exact version in `uv.lock` | `yt-dlp[default]>=…` |
| bgutil yt-dlp plugin | exact `==` pin in `packages/server/pyproject.toml`, and `uv.lock`; the version in the URL of its licence `ADD` in the Dockerfile | `2.0.2` |
| bgutil sidecar image | `BGUTIL_IMAGE_TAG` in `deploy/versions.env`; copies in `deploy/compose/.env.example` and the `compose.yaml` default | the exact `brainicism/bgutil-ytdlp-pot-provider` tag and the digest of its multi-arch index: `2.0.2@sha256:d7d3…` |
| Deno | the `denoland/deno:bin-<version>@sha256:…` stage in `deploy/docker/Dockerfile`; the version in the URL of its licence `ADD` | `2.9.8` |
| uv | the `ghcr.io/astral-sh/uv` stage in the Dockerfile, and `[tool.uv] required-version` in `pyproject.toml`; the packages' `[build-system]` `uv_build` range must admit it | `0.13.12` (`uv_build>=0.13.12,<0.14`) |
| FFmpeg | the Dockerfile's `ADD --checksum=<commit> https://github.com/FFmpeg/FFmpeg.git#<tag>` line (built from source, see "Image size") | `n9.1` |
| BuildKit | the Dockerfile's `# syntax=` line; `driver-opts` of every `docker/setup-buildx-action` step; the `sbom` generator in `image.yml` | `docker/dockerfile:1.29.0`, `moby/buildkit:v0.35.1`, `docker/buildkit-syft-scanner:1.13.0`, each with its digest |

`scripts/check_pins.py` runs in CI lint and before every release. It checks that:

- the plugin's pyproject pin equals its `uv.lock` version;
- the sidecar image is pinned as `tag@sha256:`, and its tag's major version matches the plugin's (the plugin/server protocol);
- `compose/.env.example` and the `compose.yaml` default carry the `versions.env` tag and digest;
- `required-version` equals the Dockerfile's uv tag, and each package's `uv_build` range admits it;
- every external image in the Dockerfile (`FROM`, `COPY --from=`, `RUN --mount=…,from=`) is `tag@sha256:` pinned, and the build, ffmpeg and runtime stages share one python image;
- the FFmpeg `ADD` line has a full commit checksum and an `nX.Y[.Z]` tag (the form Renovate's custom manager bumps);
- the Deno and bgutil plugin licence `ADD`s have sha256 checksums and name the pinned Deno and plugin versions.
- the Dockerfile's `# syntax=` frontend, every workflow's `moby/buildkit` image and the SBOM scanner are pinned as `tag@sha256:`;
- every `ubuntu-*` runner label in the workflows is the same.

Renovate bumps the plugin (pyproject pin, lockfile and licence URL) and the sidecar image (tag and digest, all three copies) together, in one "bgutil PO-token provider" PR. It bumps uv's three copies in one "uv" PR. Renovate waits three days after a PyPI or npm release before proposing it (`minimumReleaseAge`), the same cooldown as the weekly rebuild. `lockFileMaintenance` also refreshes yt-dlp-ejs. The Dockerfile's base images, Deno included, are pinned by digest and tracked by Renovate's dockerfile manager. Other groups:

- **BuildKit:** the Dockerfile's `# syntax=docker/dockerfile:…` frontend, the `moby/buildkit` image set through `setup-buildx-action`'s `driver-opts`, and the SBOM scanner `docker/buildkit-syft-scanner`. All three are pinned as `tag@sha256:`, which `check_pins.py` checks. They move in one "BuildKit" PR.
- **Node.js:** a new major moves the Dockerfile's web stage and `actions/setup-node` together, only after approval on the Dependency Dashboard.
- **PostgreSQL:** a new major of CI's Postgres also waits for Dashboard approval.
- **Runner OS:** Renovate doesn't bump the `ubuntu-*` runner labels. They move by hand, all at once, and `check_pins.py` checks they agree.

A custom regex manager bumps the FFmpeg source tag and its commit together, and another moves the Deno licence URL with the Deno image in one "Deno" PR. Renovate can't recompute the licence checksums: when upstream changes a text (Deno's copyright year, say; the plugin's is the verbatim GPL-3.0), the build fails on the checksum and a maintainer updates it by hand on the Renovate branch. A Deno bump also needs new third-party notices: `scripts/check_pins.py` fails on the Renovate branch until a maintainer runs `scripts/deno_notices.py` there and commits the result.

**Image size.** The Dockerfile builds FFmpeg from the upstream release tag, with native codecs, formats and filters only (LGPL-2.1-or-later; see THIRD_PARTY_LICENSES.md). That covers what Boardtape and yt-dlp use: ffprobe JSON, the AAC encoder for Opus/WebM to m4a, the ipod muxer with ffmetadata chapters, and WebP to JPEG thumbnails. The smoke test checks these components. The build also strips debug symbols from the wheels' extension modules. Measured on linux/arm64, the unpacked image went from 861 MB (301 MB compressed) to 444 MB (147 MB compressed). Debian's `ffmpeg` package and its libraries were 399 MB. The FFmpeg build is 22 MB, and the venv went from 210 MB to 169 MB. Deno (86 MB) is unchanged. Rejected alternatives:

- `python:3.12-slim-trixie` with Debian's `ffmpeg`: the package's layer is 421 MB, larger than on bookworm.
- Installing only Debian's `libav*` packages: 142 MB, and there is no `ffmpeg` binary without them.
- `mwader/static-ffmpeg`: 228 MB for its two static binaries (GPL-3.0-or-later, about 60 bundled libraries).
- Removing bytecode: the read-only root filesystem means Python could never cache it.

The base stays `python:3.12-slim-bookworm`. With ffmpeg no longer from Debian, trixie would save only about 6 MB, so moving to trixie is a separate decision.

## Consequences

- **Cookies stay optional.** They are opt-in per instance and come with a written risk notice. A configured cookie file that's missing or unreadable is an error. It never silently falls back to cookie-free mode.
- **CI never downloads from YouTube.** The argv builder and the progress parser are tested against recorded or synthetic output.

## Phase 0 spike: progress parsing

**Question.** Can a JSON-lines progress template on yt-dlp's stdout give a reliable fraction, speed and ETA across:

- a single-format audio download;
- a fragmented (DASH/HLS) download;
- the post-processing steps (extract audio, metadata, thumbnail conversion), which emit no download progress?

How should stages be reported, and how does cancellation (SIGTERM, then SIGKILL) leave the workdir?

**Method.**

1. Run the pinned yt-dlp on a developer machine against a short, freely licensed test video. CI never does this.
2. Capture raw stdout and stderr to fixtures.
3. Write a parser for `[boardtape:progress]` and `[boardtape:file]` lines, and test it against those fixtures.
4. Cancel mid-download and mid-post-processing, and inspect what's left on disk.

**Pass criteria:**

- the parser handles every captured fixture, including missing `total_bytes` (use `total_bytes_estimate`) and fragment counters;
- the stage mapping is documented;
- cancellation leaves only `.partial` files, which the job cleans up.

**Outcome:** _pending._

## Phase 0 spike: bgutil image flavour

**Question.** Which flavour of the sidecar image should be pinned? Is the bare tag (for example `2.0.2`) the same image as `-node`? How do the Node and Deno flavours compare in:

- image size;
- memory use;
- startup and token-generation time;
- arm64 availability;
- security update cadence?

**Method.**

1. Compare manifest digests of the bare and `-node` tags.
2. Run each flavour on amd64 and arm64.
3. Time `/ping` and the first PO-token generation from the yt-dlp plugin.
4. Record size and RSS.

**Pass criteria:**

- one flavour is chosen;
- `BGUTIL_IMAGE_TAG` in `deploy/versions.env`, `deploy/compose/.env.example` and the `compose.yaml` default is pinned to an exact tag of that flavour and its multi-arch index digest;
- the reasoning is recorded here.

**Preliminary evidence (2026-12-04, not the spike).** Docker Hub publishes each release three ways: `2.0.2`, `2.0.2-node` and `2.0.2-deno`. It also publishes moving `node`, `deno` and `latest` tags, and `sha-*` builds. Until the spike decides, the bare `2.0.2` tag is pinned **provisionally**, with its index digest: `BGUTIL_IMAGE_TAG="2.0.2@sha256:d7d34108b76e52c7d3b575fe9e797e4bf41c1b2a08f80c5292eff6f851ce8472"`.

**Outcome:** _pending._
