# ADR-0005: yt-dlp lifecycle and the PO-token sidecar

- **Status:** accepted (2026-12-04). The progress-parsing and bgutil-flavour spikes are done (2026-12-05).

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
- put secrets in the job log: `--print-traffic`, `--dump-pages`, `--verbose`, whose debug log holds each media URL with its PO token (`pot=`), and `--download-sections` and `--hls-prefer-ffmpeg`, which hand the download to ffmpeg, whose log names its input (the media URL) at the level the job keeps (`--no-quiet`). The plugin's own `verbose` setting stays, as a switch for debugging. yt-dlp can still choose ffmpeg itself (its native HLS downloader falls back to it for streams it can't handle), so the Phase 1 job log redacts `pot=` values in every line it keeps;
- rewrite yt-dlp's internal fields, which can move files anywhere: `--parse-metadata`, `--replace-in-metadata`, `--metadata-from-title`;
- undo what the job relies on: `--no-match-filters` (drops the filter that skips live streams and premieres) and `--encoding` (the builder passes `--encoding utf-8`, which the progress parser reads, whatever the host's locale).

Long options must be spelled out: an abbreviation is checked against the yt-dlp that Boardtape imports, but resolved again by the `yt-dlp` that runs, which on a bare-metal install may be another version.

`--match-filters` is allowed, but not as given. yt-dlp downloads a video that passes *any* of its `--match-filters`, so a user's filter next to the builder's would let a live stream through. `split_match_filters` takes each one out of `extra_args`, and `match_filter_args` writes it back as `!is_live & live_status!=is_upcoming & <filter>`: within one filter, `&` means all of them. Each filter's syntax must parse (yt-dlp's `match_str`): a bad regular expression or a comparison of the wrong type (`duration~=5`) still fails only at download time. `-` (yt-dlp's prompt on stdin) and an empty filter are refused. `--break-match-filters` values are checked the same way and kept as given: they stop the download and can't let a live stream through.

`--extractor-args` is allowed only for the `youtube` and `youtubetab` keys (`ALLOWED_EXTRACTOR_ARG_KEYS`). Within them, `DENIED_EXTRACTOR_ARGS` refuses `youtube:innertube_host`, which would send every API call to another host, `youtube:pot_trace` and `youtube:jsc_trace`, which write PO-token and challenge-solver debug output into the job log, and `youtube:getpot_bgutil_baseurl`, the bgutil plugin's deprecated sidecar URL. Every `youtubepot-*`, `youtubejsc-*`, `youtube-ejs` and `generic` key is refused, so the PO-token sidecar's URL can only be set through the plugin's `pot_base_url` setting, which must be a plain http(s) URL (a host, an optional port and path; no query, fragment, whitespace or control characters): it goes into an `--extractor-args` value, where `;` and `,` would start another argument or value, and bgutil appends its own paths (`/ping`) to it.

`test_youtube_extra_args_audit.py` lists every yt-dlp option and every `youtube` extractor argument, read by yt-dlp or by an installed plugin, as reviewed. A yt-dlp upgrade that adds one fails CI until someone decides whether to deny it. The weekly rebuild runs it, with the other YouTube tests, against the yt-dlp it has just locked, so a rebuild can't ship an option nobody has reviewed either.

**PO tokens come from the HTTP sidecar only.** The builder disables the bgutil plugin's *script* providers.

**yt-dlp gets a minimal environment.** The job runs it with `subprocess_env()`: `PATH`, `LANG`/`LC_ALL`/`TZ`, and `HOME` and the `XDG_*` directories inside the job workdir. No `BOARDTAPE*` variable reaches it (the database URL can hold a password), and no proxy variable does either.

**Proxies aren't supported yet.** `--proxy`, `--geo-verification-proxy` and `--cn-verification-proxy` are in `DENIED_OPTIONS`, because they would send cookie-carrying requests through an arbitrary host. A dedicated, validated proxy setting is an open item in [ADR-0006](0006-open-interface-decisions.md#deployment-contract).

**`info.json` holds cookie values.** yt-dlp writes them into `<id>.info.json`, and no yt-dlp option stops it. So the Phase 1 job must run `scrub_info_json()` (`source_youtube/infojson.py`) on every `*.info.json` before it reads, stores, logs or publishes the file. Boardtape never embeds `info.json` in a media file: the builder passes `--no-embed-info-json`, and `--embed-info-json` is refused in `extra_args`. yt-dlp loads plugins from `HOME` and `XDG_CONFIG_HOME` even with `--ignore-config`, which is why both point into the workdir. `--no-plugin-dirs` is deliberately not used, because it would also disable the bundled bgutil plugin.

It changes three things:

- **Dedupe moves to the database,** so there's no `--download-archive`.
- **Files land in the job workdir, named by ID.** Layout templates decide library paths later.
- **The thumbnail is written, not embedded.** The rendition pipeline normalises artwork.

**Progress** is requested as JSON lines, using `--progress-template "download:[boardtape:progress:<token>] %(progress)j"`. Final file paths come from `--print "after_move:[boardtape:file:<token>] %(filepath)s"`. The token is random and new for each job (`StdoutMarkers`), because yt-dlp's log can carry text from the video (see the progress spike below).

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
| bgutil yt-dlp plugin | exact `==` pin in `packages/server/pyproject.toml`, and `uv.lock`; the version in the URL of the `# licence text:` comment above its licence's `COPY` in the Dockerfile | `2.0.2` |
| bgutil sidecar image | `BGUTIL_IMAGE_TAG` in `deploy/versions.env`; copies in `deploy/compose/.env.example` and the `compose.yaml` default | the exact `brainicism/bgutil-ytdlp-pot-provider` tag (the `-deno` flavour, see the spike below) and the digest of its multi-arch index: `2.0.2-deno@sha256:addc…` |
| Deno | the `denoland/deno:bin-<version>@sha256:…` stage in `deploy/docker/Dockerfile`; the version in the URL of the `# licence text:` comment above its licence's `COPY` | `2.9.9` |
| uv | the `ghcr.io/astral-sh/uv` stage in the Dockerfile, and `[tool.uv] required-version` in `pyproject.toml`; a copy in `constraints.uv` in `renovate.json`, the uv Renovate runs to update `uv.lock`; the packages' `[build-system]` `uv_build` range must admit it | `0.13.12` (`uv_build>=0.13.12,<0.14`) |
| FFmpeg | the Dockerfile's `ADD --checksum=<commit> https://github.com/FFmpeg/FFmpeg.git#<tag>` line (built from source, see "Image size") | `n9.1` |
| BuildKit | the Dockerfile's `# syntax=` line; `driver-opts` of every `docker/setup-buildx-action` step; the `sbom` generator in `image.yml` | `docker/dockerfile:1.29.0`, `moby/buildkit:v0.35.1`, `docker/buildkit-syft-scanner:1.13.0`, each with its digest |

`scripts/check_pins.py` runs in CI lint and before every release. It checks that:

- the plugin's pyproject pin equals its `uv.lock` version;
- the sidecar image is pinned as an exact `-deno` release, `X.Y.Z-deno@sha256:`, and its major version matches the plugin's (the plugin/server protocol);
- `compose/.env.example` and the `compose.yaml` default carry the `versions.env` tag and digest;
- `required-version` equals the Dockerfile's uv tag and `constraints.uv` in `renovate.json`, and each package's `uv_build` range admits it;
- every external image in the Dockerfile (`FROM`, `COPY --from=`, `RUN --mount=…,from=`) is `tag@sha256:` pinned, and the build, ffmpeg and runtime stages share one python image;
- the FFmpeg `ADD` line has a full commit checksum and an `nX.Y[.Z]` tag (the form Renovate's custom manager bumps);
- the Deno and bgutil plugin licence texts, kept in `deploy/docker/licenses/`, have the sha256 the Dockerfile gives beside each one's URL, and the URLs name the pinned Deno and plugin versions.
- the Dockerfile's `# syntax=` frontend, every workflow's `moby/buildkit` image and the SBOM scanner are pinned as `tag@sha256:`;
- every `ubuntu-*` runner label in the workflows is the same.

Renovate bumps the plugin (pyproject pin, lockfile and licence URL) and the sidecar image (tag and digest, all three copies) together, in one "bgutil PO-token provider" PR. It bumps uv's three copies in one "uv" PR. Renovate waits three days after a PyPI or npm release before proposing it (`minimumReleaseAge`), the same cooldown as the weekly rebuild. `lockFileMaintenance` also refreshes yt-dlp-ejs. The Dockerfile's base images, Deno included, are pinned by digest and tracked by Renovate's dockerfile manager. Other groups:

- **BuildKit:** the Dockerfile's `# syntax=docker/dockerfile:…` frontend, the `moby/buildkit` image set through `setup-buildx-action`'s `driver-opts`, and the SBOM scanner `docker/buildkit-syft-scanner`. All three are pinned as `tag@sha256:`, which `check_pins.py` checks. They move in one "BuildKit" PR.
- **Node.js:** a new major moves the Dockerfile's web stage and `actions/setup-node` together, only after approval on the Dependency Dashboard.
- **PostgreSQL:** a new major of CI's Postgres also waits for Dashboard approval.
- **Runner OS:** Renovate doesn't bump the `ubuntu-*` runner labels. They move by hand, all at once, and `check_pins.py` checks they agree.

A custom regex manager bumps the FFmpeg source tag and its commit together, and another moves the Deno licence URL with the Deno image in one "Deno" PR. Renovate can't refresh the licence texts: when upstream changes one (Deno's copyright year, say; the plugin's is the verbatim GPL-3.0), CI's lint job fails on the pull request (`scripts/licence_texts.py --check`) and a maintainer runs `scripts/licence_texts.py` on the Renovate branch and commits the result. A Deno bump also needs new third-party notices: `scripts/check_pins.py` fails on the Renovate branch until a maintainer runs `scripts/deno_notices.py` there and commits the result.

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
3. Write a parser for `[boardtape:progress:<token>]` and `[boardtape:file:<token>]` lines, and test it against those fixtures.
4. Cancel mid-download and mid-post-processing, and inspect what's left on disk.

**Pass criteria:**

- the parser handles every captured fixture, including missing `total_bytes` (use `total_bytes_estimate`) and fragment counters;
- the stage mapping is documented;
- cancellation leaves only `.partial` files, which the job cleans up.

**Outcome (2026-12-05): done. The parser and the stage mapping pass; the cancellation criterion failed, and four rules for the Phase 1 job replace it.**

*Setup.* yt-dlp 2026.11.23 ran in the published `0.1.0a1` arm64 image, on an Apple silicon host, with the bgutil sidecar on the same Docker network. The arguments came from `prepare_download` and the environment from `subprocess_env`, as a download job will build them. The test video was *Big Buck Bunny* from the Blender Foundation (10 minutes, CC BY 3.0). `scripts/spikes/ytdlp_capture.py` recorded every stdout and stderr line with its time, and `scripts/spikes/ytdlp_fixture.py` turned four recordings into fixtures in `packages/server/tests/fixtures/ytdlp/`. The fixtures keep stdout only and replace the video ID with `BTspike0001`. The recordings predate the marker tokens (below), `--encoding utf-8` and the combined match filter (none of which changes what yt-dlp printed here: the container's locale was UTF-8 and no `extra_args` filter was given), so `ytdlp_fixture.py` writes the fixed test token into every marker; re-running it on the recordings gives the committed fixtures byte for byte. They keep every progress line of the shorter runs, and 39 of the HLS run's 962.

| Run | What happened |
|---|---|
| Default format chain, one file over HTTPS | 51 progress lines in 1.7 s. `total_bytes` is always there. `speed` and `eta` are `null` on the first line and again where each ~10 MB HTTP chunk starts (`speed` on 13 of 51 lines); `eta` is `null` on `finished` too. |
| HLS audio (format 234, forced), 123 fragments | 962 progress lines in 2.3 s. No `total_bytes` until `finished`. `total_bytes_estimate` climbs from 1 KiB to 7.9 MB within the first fragment, overshoots to 16.3 MB at the second (the file is 10.35 MB), swings between 10.2 and 13.6 MB until the 13th, then settles; `fragment_index` climbs steadily to `fragment_count`, which is 123 from the first line. |
| Post-processing | No progress lines at all. The log names each step: `[FixupM4a]`, `[ExtractAudio]` (a remux after HLS, a transcode for Opus), `[Metadata]`, `[MoveFiles]`. |
| SIGTERM during the download, during the Opus transcode, and SIGTERM then SIGKILL | yt-dlp dies from the SIGTERM at once (return code -15: neither Python nor yt-dlp installs a SIGTERM handler, so the default action kills it with no cleanup) and leaves everything behind. In the two SIGTERM-only runs it was gone well within the 10 s grace. The third run sent SIGKILL 1 ms after SIGTERM, so it did not test the grace; yt-dlp had already died from the SIGTERM. The rest of its process group (ffmpeg) got the same SIGTERM; the capture script didn't wait for it then. It does now, but that version has not been run against YouTube. |

*The parser.* `boardtape.builtin.source_youtube.progress.parse_line` turns each stdout line into a `Progress`, a `FileDone` or a `LogLine`, and never raises. It handles every fixture and the edge cases in `test_youtube_progress.py`: no `total_bytes` (it uses `total_bytes_estimate`), fragment counters, `null`, negative, non-finite and oversized numbers, malformed JSON, and lines over 64 Ki characters. Its `LineReader` splits the raw stream on `\n`, `\r\n` and a lone `\r` (`--wait-for-video` redraws its countdown with `\r` only), across chunk boundaries, and bounds a line to 64 Ki characters while it is still arriving. For a fragmented download its fraction comes from the fragment counters, not the byte estimate, so it never jumps backwards within a download. (A job that downloads several files, through an `extra_args` format such as `a+b`, starts again from 0 for each.)

*Marker tokens* (found in review). yt-dlp's stdout can carry text from the video: when the match filter skips a live stream, it prints the raw title, line breaks included. A title could therefore start a line with `[boardtape:file] /any/path`, and yt-dlp would exit 0. So each job now makes its own `StdoutMarkers`, a random 128-bit token in both prefixes (`[boardtape:file:<token>] `), and parses its output with the same object. A marker line without that token is plain log text.

*Stage mapping* (documented in the module): `resolving` for the extractors and `[info]`; `waiting` for `[download] Sleeping …` and `[wait]` (`--wait-for-video`); `downloading` for `[download]`, the downloaders (`[hlsnative]`, `[dashsegments]`, `[ffmpeg]`) and the progress lines; `post-processing` for the post-processors (`[ExtractAudio]`, `[Fixup…]`, `[Metadata]` and the like). `[ThumbnailsConvertor]` and `[MoveFiles]` set no stage: the thumbnail is converted *before* the download, and the files are moved after the post-processors. Only the download has a fraction; post-processing is an indeterminate step that ends with the file line. A test checks the module's post-processor and downloader names against the installed yt-dlp.

*What a cancelled job leaves.* Not only `.partial` files, so the pass criterion as written fails, and the job needs rules instead:

- `<id>.info.json` sits in the workdir itself: yt-dlp writes it before the download starts.
- `.home/` holds Deno's 85 MB cache (below), and with cookies configured the workdir holds the job's copy, `.cookies.txt`.
- `.partial/` holds the thumbnail, then `<id>.m4a.part` during the download. During the Opus transcode it holds the source `<id>.webm` and a **truncated `<id>.m4a`**, a name that looks finished. (The directory was listed as soon as yt-dlp exited, while ffmpeg, which got the same SIGTERM, may still have been finalising that file. Either way it holds only part of the set.)

Rules for Phase 1:

1. Cancel by signalling yt-dlp's whole process group (start it in a new session; SIGTERM, then SIGKILL after the grace period), and touch the workdir only once every process in the group has exited: ffmpeg may still be writing after yt-dlp has died.
2. Only the file line with the job's own token says a download finished, and only for the expected file in the job's workdir, which must be a regular file. The presence of a file says nothing.
3. A job cancelled or failed before that line deletes its whole workdir, and any retry of it, including one after the server itself crashed (when nothing deleted anything), starts from an empty workdir. After that line, a retry reuses the workdir only if the hash recorded after the download still matches. Resuming a single `.part` file isn't worth the risk of building on a truncated one (ADR-0006, "Retries after an interrupted job").
4. Progress is coalesced before it is written: an HLS download printed 962 lines in 2.3 s. The plugin reports every parsed line through `progress()`, and the core coalesces and writes at its own pace (ADR-0006, "Progress").

*Other findings.* The audio format and Deno's cache are open items in ADR-0006:

- **PO tokens weren't needed, without cookies.** With yt-dlp 2026.11.23, the default clients (`tv_samsung`, `visionos`) downloaded without asking the sidecar for a token. With cookies, yt-dlp's defaults become `tv_samsung`, `web_embedded` and `web` (for a Premium account, which format 141 needs, `web_creator`, `tv_samsung` and `web`), and the `web` clients do ask for tokens; that path was not run. Forcing the `web` or `mweb` client, the plugin fetched a token from the sidecar in 0.34–0.39 s, but YouTube served those clients SABR-only formats, so nothing downloadable. On 2026-12-05 the sidecar was therefore not on the download path. It stays: YouTube moves clients in and out of PO-token enforcement often.
- **The format chain picks surround sound.** `bestaudio[ext=m4a]` chose format 258 (AAC 5.1, 388 kbit/s, 31 MB for 10 minutes) over 140 (stereo AAC, 129 kbit/s). AC-3 and E-AC-3 formats also have the `m4a` extension.
- **Deno's cache costs 85 MB per job.** The image sets `DENO_DIR=/data/.cache/deno`, but `subprocess_env` passes no `DENO_DIR` and points `HOME` and `XDG_CACHE_HOME` into the workdir, so Deno builds a fresh cache there on every run, including an 85 MB `node_compat_bin/node`.
- yt-dlp prints `WARNING: Unknown codec iamf.001.001.Opus` on stderr on every run with the default clients. It's harmless, so the job shouldn't turn every stderr warning into a user-facing warning.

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

**Preliminary evidence (2026-12-04, not the spike).** Docker Hub publishes each release three ways: `2.0.2`, `2.0.2-node` and `2.0.2-deno`. It also publishes moving `node`, `deno` and `latest` tags, and `sha-*` builds. Until the spike decided, the bare `2.0.2` tag was pinned **provisionally**, with its index digest: `BGUTIL_IMAGE_TAG="2.0.2@sha256:d7d34108b76e52c7d3b575fe9e797e4bf41c1b2a08f80c5292eff6f851ce8472"`.

**Outcome (2026-12-05): pin `2.0.2-deno`.**

The bare `2.0.2` tag, `2.0.2-node`, `node` and `latest` are the same image (index `sha256:d7d3…`). `2.0.2-deno` and `deno` are the other (index `sha256:addc…`). Both have amd64 and arm64 images, and both are rebuilt only when upstream releases (2.0.2 on 2026-10-07, all flavours the same day), so their security update cadence is the same. Their Debian bases weren't equally fresh at that release, though: the Deno image's was from 2026-08-03, the Node image's from 2026-10-05.

Measured on an Apple M5 (Docker 29.10.1, arm64, three runs each, except the token through the plugin: one run each). Each container ran with the Compose hardening: read-only root, `/tmp` tmpfs, every capability dropped, `no-new-privileges`, `init`.

| | Node (`2.0.2`, `2.0.2-node`) | Deno (`2.0.2-deno`) |
|---|---|---|
| Base | Debian 12 (bookworm), Node 26.10.0 | Debian 13 (trixie), Deno 2.9.5 |
| Compressed size, arm64 / amd64 | 117 / 104 MB | 105 / 93 MB |
| Unpacked size, arm64 / amd64 | 537 / 471 MB | 430 / 376 MB |
| Start to first `/ping` | 0.6–1.0 s | 0.6–0.9 s |
| Memory, idle → after two tokens | 165–207 → 174–216 MiB | 130–132 → 144–149 MiB |
| First `/get_pot` (then cached) | 0.37–0.47 s (0.02 s) | 0.49–0.60 s (0.02 s) |
| Token through the yt-dlp plugin (`mweb`), from yt-dlp's log, one run each; not comparable with the row above | 0.35 s | 0.34 s |
| Runs read-only | yes, no errors | yes, no errors (Deno's cache writes to its `DENO_DIR`, in the image, fail silently) |
| Runs as | `node` | `deno`, with `--allow-env --allow-net --allow-ffi=/app/node_modules --allow-read=/app/node_modules` |

We chose the Deno flavour because:

- it's smaller and uses about 15–35 % less memory, which matters on a Raspberry Pi;
- its base is the current Debian release (13), not the previous one;
- it starts as fast as the Node flavour, and serves cached tokens and tokens through the plugin as fast. Its first token is about 0.1 s slower, once per container;
- Deno's permissions refuse writes and subprocesses and limit reads to `node_modules`. Upstream warns that the server is unauthenticated and that an exposed one risks remote code execution, so this is worth having. It's defence in depth only: `--allow-ffi` lets native code step outside Deno's sandbox;
- Boardtape already ships Deno for yt-dlp's challenge solver, so there's one JavaScript runtime to follow.

Against it: upstream's default (`latest`) is the Node flavour, so the Deno one probably has fewer users. If it breaks, switching back is a one-line pin change.

`BGUTIL_IMAGE_TAG` is now `2.0.2-deno@sha256:addc137188b8f2be54b17bb0a919a3847cd417d143162e74d2fe9b410e586bcd` in all three places. Renovate's Docker versioning treats `-deno` as part of the tag's compatibility, so it proposes only later `-deno` tags.

*Not measured:* the amd64 images at runtime. The spike host has no amd64 emulation, so the start, memory and token numbers are arm64 only (the sizes cover both). The amd64 manifests exist for both flavours, and the release workflow builds and smoke-tests Boardtape's own image on amd64.
