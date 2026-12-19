# ADR-0016: The download job: proxy, audio format, caches, workdir and retries

- **Status:** accepted (2026-12-16). Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)).
- **Deciders:** the Boardtape maintainers.
- **Serves:** [PRD-0001](../prd/0001-phase1-v0.1.md) SRC-5, SRC-6, PERF-5, PUB-11.
- **Deadline:** before Phase 1 ships `source_youtube`. After that, people download with it, and work around what it lacks.
- **Origin:** split from [ADR-0006](0006-open-interface-decisions.md) ("Deployment contract; Library safety", proposed 2026-12-04). The problems, options and recommendations below are carried over unchanged.

## Context

The Phase 0 spikes and reviews left five questions about how a download job runs. They are decided together because each changes what the same job does on disk and on the network. The job workdir item carries its own, later deadline.

## Problem, options and recommendation

- **Proxy support.** `--proxy` and the other proxy options are refused in `extra_args`, because they would send cookie-carrying requests through an arbitrary host, and proxy environment variables don't reach yt-dlp. Operators behind a proxy can't download at all. Recommendation: a dedicated `source_youtube` setting, validated as an `http(s)`/`socks5` URL, and shown as such in Settings. *Deadline:* before Phase 1 ships `source_youtube`.
- **Job workdir.** `/tmp` is a 256 MiB tmpfs in the Compose file: held in RAM, which a Raspberry Pi can't spare, and too small for a 3-hour download. Recommendation: `/data/work`. *Deadline:* before Phase 1 publishes files.
- **Audio format.** The progress spike (ADR-0005) found that `bestaudio[ext=m4a]`, the format chain's second choice, picks AAC 5.1 (format 258, three times the size of the stereo stream) when YouTube offers it. AC-3 and E-AC-3 formats also have the `m4a` extension. Options: keep the chain; prefer stereo AAC (`141/bestaudio[ext=m4a][acodec^=mp4a][audio_channels<=?2]/bestaudio[ext=m4a]/bestaudio`; the `?` also admits a format whose channel count YouTube doesn't report); make the channel count a plugin setting. Recommendation: prefer stereo AAC, and keep the last two choices as fallbacks. *Deadline:* before Phase 1 ships `source_youtube`.
- **Deno's cache.** The image sets `DENO_DIR=/data/.cache/deno`, but `subprocess_env` passes no `DENO_DIR` and points `HOME` and `XDG_CACHE_HOME` into the job's workdir. So Deno, which yt-dlp runs to solve YouTube's challenges, builds a fresh cache there for every job, including an 85 MB `node_compat_bin/node` (ADR-0005, progress spike). Options: a read-only cache built into the image; a shared `DENO_DIR` under `/data/.cache/deno`, which every job writes, so one job could leave cache entries that a later job runs (the per-job cache isolates jobs from each other); keep the per-job cache. The cache can't go under `/tmp`: Compose mounts it `noexec`, and `node_compat_bin/node` is executed. Recommendation: a cache built into the image, if Deno then needs no writes; otherwise the shared `DENO_DIR`. The bgutil spike shows Deno tolerating a read-only `DENO_DIR` for its code cache (those writes fail silently), but not `node_compat_bin/node`, which yt-dlp's Deno writes and then runs; check that before choosing. *Deadline:* before Phase 1 ships `source_youtube`.
- **Retries after an interrupted job.** Tagging and remuxing replace the job's copy only through a temp file and a rename, so a killed job never leaves a half-tagged file, but the download itself (yt-dlp's `--continue`) and any step that never reached its rename can leave partial or stale files in the workdir, and a retry would build on them. Options: discard the workdir on every retry; or record the file's hash after the download and check it before reuse. Recommendation: a job cancelled or failed before yt-dlp printed its file line always starts again from an empty workdir; after that line, a retry reuses the workdir only if the hash recorded after the download still matches. The progress spike (ADR-0005) shows why: a job cancelled during the Opus-to-AAC transcode left a partial `<id>.m4a` (truncated, or still being finalised by ffmpeg when the workdir was listed) under a finished-looking name. *Deadline:* before Phase 1 ships `source_youtube`.

## Decision

Accepted on 2026-12-16 by the product owner, @aegenes, who is also the project's engineering lead, in a [comment on #30](https://github.com/Boardtape/boardtape/issues/30#issuecomment-7783424777):

> Accepted as recommended

The recommendation above is the decision.

## Consequences

All five land before Phase 1 ships `source_youtube`: the proxy setting in Settings (work package 7.3, SRC-5); the job workdir under `/data/work` (1.5, PERF-5); the stereo-first format chain (4.4, SRC-6); and the retry rule (4.5, PUB-11). For Deno's cache, work package 4.4 first checks whether Deno runs with a read-only cache built into the image, and uses it if so; otherwise it uses the shared `DENO_DIR` under `/data/.cache/deno`. The check's result is recorded in this ADR.

## The Deno cache check (2026-12-19)

Run during the M4 exit download, on the image built from `main` at c5f616f (linux/arm64, Deno 2.9.8, yt-dlp 2026.12.12), with one real, cookie-free YouTube extraction per run and no PO-token sidecar. Each run used a fresh `HOME`, so yt-dlp had no cached challenge result and ran Deno every time.

- yt-dlp runs Deno as `deno run --ext=js --no-code-cache --no-prompt --no-remote --no-lock --node-modules-dir=none --no-config --no-npm --cached-only -`, with the challenge solver read from its Python package. Deno loads nothing from its cache.
- With a per-job cache, as before this change, Deno writes about 170 KB: two SQLite analysis caches and `node_compat_bin/node`. In Deno 2.9.8 that file is a symlink to the `deno` binary, not the 85 MB copy that the ADR-0005 progress spike saw.
- On a read-only root filesystem, with the container run as Compose runs it (uid 1000, `read_only`, `cap_drop: ALL`), Deno solved the challenge both with a `DENO_DIR` that Deno had filled at image build time and was then made read-only, and with an empty read-only `DENO_DIR`. Neither run logged a warning, and nothing was written. A first attempt on a macOS bind mount did not count: that mount ignored the directory's read-only mode.

**Result:** Deno runs with a read-only cache built into the image, so that is what jobs use. Because Deno needs nothing in it, the image's cache is an empty directory, `/opt/boardtape/deno`, owned by root with mode 0555, and `DENO_DIR` names it. `subprocess_env` passes `DENO_DIR` to the yt-dlp subprocess only when it names a directory the server cannot write. A writable `DENO_DIR`, for example one set outside the image, is not passed, and the job keeps its own cache under its `HOME`, so no job can leave cache entries that a later job runs. The shared `DENO_DIR` under `/data/.cache/deno` is not used.
