# ADR-0016: The download job: proxy, audio format, caches, workdir and retries

- **Status:** proposed (2026-12-15). Not yet decided. Approver: the engineering lead and the product owner ([escalation rule](../process.md#escalation)).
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

Not yet decided. Until it is, [PRD-0001](../prd/0001-phase1-v0.1.md) assumes the recommendation above. Record the outcome here, with the date, and set the status to accepted, or to rejected with the reason.

## Consequences

To be written with the decision. The code must change before Phase 1 ships `source_youtube`.
