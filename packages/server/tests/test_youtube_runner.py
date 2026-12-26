# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The yt-dlp runner and the YouTube source, driven by a stand-in executable (4.4).

No test runs the real yt-dlp or contacts YouTube: ``make_stand_in`` writes a
``yt-dlp`` launcher for ``fixtures/ytdlp/stand_in.py``, which replays the
recorded stdout fixtures and does on disk what they say. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import sys
import time
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from typing import Any

import pytest
import yt_dlp
from pydantic import ValidationError

from boardtape.builtin.source_youtube import (
    DOWNLOAD_DIR,
    YouTubeConfig,
    YouTubeSource,
)
from boardtape.builtin.source_youtube.argv import (
    FORMAT_CHAIN,
    LATER_CHANNEL_DEPTH,
    LISTING_DEPTH,
    StdoutMarkers,
    discover_argv,
)
from boardtape.builtin.source_youtube.runner import (
    REDACTED,
    RunLimiter,
    RunResult,
    YtDlpRun,
    bytes_needed,
    check_free_space,
    failure,
)
from boardtape.pipeline.preview import MAX_LISTING_ITEMS
from boardtape_sdk import (
    HealthStatus,
    LiveStatus,
    PluginContext,
    PluginError,
    RateLimitPolicy,
    SourceItem,
    SourceKind,
    SourceRef,
)
from boardtape_sdk.testing import FakeJobContext, FakePluginContext
from boardtape_sdk.testing.contracts import SourcePluginContract

FIXTURES = Path(__file__).parent / "fixtures" / "ytdlp"
STAND_IN = FIXTURES / "stand_in.py"
POT_TOKEN = "SyntheticPoToken0123456789abcdef"
COOKIE_VALUE = "SyntheticCookieValue42"
#: No pacing between runs in tests.
FAST = RateLimitPolicy(requests_per_minute=60_000, min_interval_ms=0)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")


def make_stand_in(directory: Path) -> Path:
    """A ``yt-dlp`` that runs the stand-in, recording into ``directory``."""
    directory.mkdir(parents=True, exist_ok=True)
    launcher = directory / "yt-dlp"
    command = " ".join(
        shlex.quote(part) for part in (sys.executable, "-I", str(STAND_IN), str(directory))
    )
    launcher.write_text(f'#!/bin/sh\nexec {command} "$@"\n', encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


def make_youtube(
    bin_dir: Path, context: PluginContext | None = None, **config: Any
) -> YouTubeSource:
    source = YouTubeSource(YouTubeConfig(**config), context or FakePluginContext())
    source.ytdlp = make_stand_in(bin_dir)
    source.rate_limit = FAST
    source.grace = 2.0
    return source


def runs(bin_dir: Path) -> list[dict[str, Any]]:
    path = bin_dir / "runs.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def children(bin_dir: Path) -> list[int]:
    path = bin_dir / "children"
    return [int(n) for n in path.read_text().split()] if path.exists() else []


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def group_gone(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    return False


def item(video_id: str, url: str | None = None, **fields: Any) -> SourceItem:
    return SourceItem(
        ref=SourceRef(source="youtube", kind=SourceKind.ITEM, id=video_id, url=url), **fields
    )


async def until(predicate: Callable[[], bool], seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.02)


@pytest.fixture
def bin_dir(tmp_path: Path) -> Path:
    return tmp_path / "bin"


@pytest.fixture
def ctx(tmp_path: Path) -> FakeJobContext:
    workdir = tmp_path / "job"
    workdir.mkdir()
    return FakeJobContext(workdir=workdir)


@pytest.fixture
def youtube(bin_dir: Path) -> YouTubeSource:
    return make_youtube(bin_dir)


# ---- the source contract (plan rule 9) ------------------------------------------------


class TestYouTubeSourceContract(SourcePluginContract):
    #: A cursor only says how deep to read: the list does not end at its item (ADR-0031).
    honours_cursor = False

    async def make_source(self, tmp_path: Path, context: PluginContext) -> YouTubeSource:
        return make_youtube(tmp_path / "bin", context)

    def source_urls(self) -> tuple[str, ...]:
        return (
            "https://www.youtube.com/playlist?list=PLsynthetic01",
            "https://youtu.be/BTsingle001",
            "https://www.youtube.com/@synthetic-dj/streams",
        )

    def foreign_urls(self) -> tuple[str, ...]:
        return (
            *super().foreign_urls(),
            "https://vimeo.example.invalid/123",
            "https://example.invalid/watch?v=BTsingle001",
        )

    def unavailable_items(self) -> tuple[SourceItem, ...]:
        return (item("BTgone00001"),)


# ---- downloads --------------------------------------------------------------------------


async def test_a_download_replays_the_recording(
    youtube: YouTubeSource, ctx: FakeJobContext, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO, logger="boardtape.test")
    media = await youtube.download(item("BTsingle001"), ctx)

    target = ctx.workdir / DOWNLOAD_DIR
    assert media.path == target / "BTsingle001.m4a"
    assert media.thumbnail_path == target / "BTsingle001.jpg"
    assert sorted(p.name for p in target.iterdir()) == [
        "BTsingle001.info.json",
        "BTsingle001.jpg",
        "BTsingle001.m4a",
    ], "HOME, the partial files and the cookie copy are removed"
    assert media.format_id == "258" and media.codec == "mp4a.40.2"
    assert media.bitrate_kbps == 129.5
    assert media.metadata is not None
    assert media.metadata.id == "BTsingle001"
    assert media.metadata.title == "Synthetic Artist - Synthetic Set"
    assert [c.title for c in media.metadata.chapters] == ["Opening", "Closing"]
    assert COOKIE_VALUE not in (target / "BTsingle001.info.json").read_text()

    fractions = [e.fraction for e in ctx.progress_events if e.fraction is not None]
    assert fractions == sorted(fractions) and fractions[-1] == 1.0
    stages = [e.stage for e in ctx.progress_events]
    assert stages.index("resolving") < stages.index("downloading") < stages.index("post-processing")
    assert not ctx.warnings, "yt-dlp's warnings stay in the job log"


async def test_an_hls_download_reports_fragments(youtube: YouTubeSource, ctx: FakeJobContext):
    media = await youtube.download(item("BThlsfrag01"), ctx)
    assert media.path.is_file() and media.format_id == "234"
    fractions = [
        e.fraction
        for e in ctx.progress_events
        if e.stage == "downloading" and e.fraction is not None
    ]
    assert fractions[-1] == 1.0
    assert fractions == sorted(fractions), "the fraction never goes backwards"


async def test_nothing_secret_reaches_the_job_log(
    youtube: YouTubeSource, ctx: FakeJobContext, caplog: pytest.LogCaptureFixture
):
    """SRC-4: PO tokens and cookie values are redacted from every line kept."""
    caplog.set_level(logging.DEBUG, logger="boardtape.test")
    await youtube.download(item("BTsingle001"), ctx)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "yt-dlp: [download] Destination" in text
    assert POT_TOKEN not in text and COOKIE_VALUE not in text
    assert f"pot={REDACTED}" in text and f"Cookie: {REDACTED}" in text


async def test_yt_dlp_runs_in_its_own_group_with_a_minimal_environment(
    youtube: YouTubeSource,
    ctx: FakeJobContext,
    bin_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", "postgresql://user:secret@db/boardtape")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("PYTHONPATH", "/somewhere/else")
    await youtube.download(item("BTsingle001", url="https://evil.invalid/BTsingle001"), ctx)

    (run,) = runs(bin_dir)
    target = ctx.workdir / DOWNLOAD_DIR
    assert run["sid"] == run["pid"] == run["pgid"], "a new session and process group"
    assert run["cwd"] == str(target)
    assert set(run["env"]) <= {
        "PATH",
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "LANG",
        "LC_ALL",
        "TZ",
        "LC_CTYPE",  # macOS's /bin/sh may set it; yt-dlp never gets it from the server
        "PWD",
        "SHLVL",
        "_",
        "__CF_USER_TEXT_ENCODING",
    }
    assert run["env"]["HOME"] == str(target / ".home")
    argv = run["argv"]
    # SRC-2: the URL is rebuilt from the id, never the item's own url.
    assert argv[argv.index("--") + 1 :] == ["https://www.youtube.com/watch?v=BTsingle001"]
    assert argv[argv.index("-f") + 1] == FORMAT_CHAIN
    assert group_gone(run["pgid"])


async def test_a_download_starts_from_an_empty_directory(
    youtube: YouTubeSource, ctx: FakeJobContext
):
    """Rule 3: whatever an earlier attempt left (a crash deleted nothing) goes first."""
    target = ctx.workdir / DOWNLOAD_DIR
    (target / ".partial").mkdir(parents=True)
    (target / ".partial" / "BTsingle001.m4a.part").write_bytes(b"stale")
    (target / "BTsingle001.webm").write_bytes(b"stale")
    media = await youtube.download(item("BTsingle001"), ctx)
    assert not (target / "BTsingle001.webm").exists()
    assert media.path.read_bytes() != b"stale"


async def test_only_the_tokened_file_line_for_the_expected_file_counts(
    youtube: YouTubeSource, ctx: FakeJobContext
):
    """Rule 2: a file line with another token is text; one naming another file fails."""
    with pytest.raises(PluginError) as info:
        await youtube.download(item("BTforged001"), ctx)
    assert info.value.code == "youtube.unexpected_file"
    assert list(ctx.workdir.iterdir()) == [], "a failed download leaves nothing"


async def test_a_skipped_live_stream_is_not_a_download(youtube: YouTubeSource, ctx: FakeJobContext):
    with pytest.raises(PluginError) as info:
        await youtube.download(item("BTliveskip1"), ctx)
    assert info.value.code == "youtube.live_or_upcoming" and not info.value.retryable
    assert list(ctx.workdir.iterdir()) == []


async def test_a_failed_download_is_retryable_and_says_why(
    youtube: YouTubeSource, ctx: FakeJobContext
):
    with pytest.raises(PluginError) as info:
        await youtube.download(item("BTerror0001"), ctx)
    assert info.value.code == "youtube.ytdlp_failed" and info.value.retryable
    assert "HTTP Error 403" in info.value.message
    assert list(ctx.workdir.iterdir()) == []


async def test_too_little_free_space_fails_before_yt_dlp_runs(
    youtube: YouTubeSource, ctx: FakeJobContext, bin_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    """PERF-6: the check runs first, and the error gives the figures."""
    monkeypatch.setattr(
        "boardtape.builtin.source_youtube.runner.shutil.disk_usage",
        lambda path: (10 * 2**30, 10 * 2**30 - 100 * 2**20, 100 * 2**20),
    )
    with pytest.raises(PluginError) as info:
        await youtube.download(item("BTsingle001", provider_data={"duration": 3600}), ctx)
    assert info.value.code == "youtube.not_enough_space"
    assert "100.0 MiB free" in info.value.message and "needs about 530.7 MiB" in info.value.message
    assert runs(bin_dir) == []


def test_free_space_needed():
    assert bytes_needed(3600) == 3600 * 40_000 * 2 + 256 * 2**20
    assert bytes_needed(None) == bytes_needed(3 * 3600) == bytes_needed(float("nan"))
    check_free_space(Path("/"), 10, usage=lambda path: (100, 0, 100))
    with pytest.raises(PluginError, match="has 9 bytes free"):
        check_free_space(Path("/"), 10, usage=lambda path: (100, 91, 9))


# ---- cancellation (rule 1, rule 3) ------------------------------------------------------


async def _cancel_once(
    youtube: YouTubeSource, ctx: FakeJobContext, bin_dir: Path, video_id: str, ready: str
) -> dict[str, Any]:
    task = asyncio.create_task(youtube.download(item(video_id), ctx))
    await until(lambda: any(ready in str(p) for p in ctx.workdir.rglob("*")))
    await until(lambda: len(children(bin_dir)) == 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    (run,) = runs(bin_dir)
    return run


async def test_cancelling_mid_download_stops_the_group_and_cleans_up(
    youtube: YouTubeSource, ctx: FakeJobContext, bin_dir: Path
):
    run = await _cancel_once(youtube, ctx, bin_dir, "BTcanceldl1", ".m4a.part")
    assert gone(run["pid"]) and all(gone(pid) for pid in children(bin_dir))
    assert group_gone(run["pgid"])
    assert list(ctx.workdir.iterdir()) == [], "rule 3: a cancelled job deletes its files"


async def test_cancelling_mid_post_processing_removes_the_truncated_file(
    youtube: YouTubeSource, ctx: FakeJobContext, bin_dir: Path
):
    """The spike's case: a truncated ``<id>.m4a`` with a finished-looking name."""
    run = await _cancel_once(youtube, ctx, bin_dir, "BTcancelpp1", "BTcancelpp1.m4a")
    assert group_gone(run["pgid"])
    assert list(ctx.workdir.iterdir()) == []


async def test_a_group_that_ignores_sigterm_is_killed_after_the_grace(
    youtube: YouTubeSource, ctx: FakeJobContext, bin_dir: Path
):
    youtube.grace = 0.3
    started = time.monotonic()
    run = await _cancel_once(youtube, ctx, bin_dir, "BTstubborn1", ".m4a.part")
    assert time.monotonic() - started >= 0.3
    assert group_gone(run["pgid"]) and all(gone(pid) for pid in children(bin_dir))
    assert list(ctx.workdir.iterdir()) == []


async def test_a_finished_run_waits_for_the_rest_of_its_group(
    youtube: YouTubeSource, ctx: FakeJobContext, bin_dir: Path
):
    """Rule 1: ffmpeg may outlive yt-dlp; the files are touched once it is gone.

    The child sleeps for ten minutes: the run must stop it, not wait it out,
    whatever the Python version (``Process.wait()`` on 3.12 waits for the pipes).
    """
    youtube.grace = 0.3
    started = time.monotonic()
    media = await youtube.download(item("BTstray0001"), ctx)
    assert time.monotonic() - started < 60, "the child was waited out, not stopped"
    (run,) = runs(bin_dir)
    (child,) = children(bin_dir)
    assert gone(child) and group_gone(run["pgid"])
    assert media.path.is_file()


async def test_a_cancelled_job_left_by_a_crash_is_retried_from_scratch(
    youtube: YouTubeSource, ctx: FakeJobContext, bin_dir: Path
):
    await _cancel_once(youtube, ctx, bin_dir, "BTcanceldl1", ".m4a.part")
    media = await youtube.download(item("BTsingle001"), ctx)
    assert media.path.is_file()


async def test_the_runner_reports_a_missing_executable(tmp_path: Path, ctx: FakeJobContext):
    run = YtDlpRun(
        tmp_path / "no-such-yt-dlp",
        ["--version"],
        workdir=tmp_path / "run",
        markers=StdoutMarkers.new(),
        ctx=ctx,
    )
    with pytest.raises(PluginError) as info:
        async with run:
            pass
    assert info.value.code == "youtube.ytdlp_missing"


# ---- discover and metadata ---------------------------------------------------------------


async def test_discover_lists_videos_once_with_their_details(
    youtube: YouTubeSource, ctx: FakeJobContext
):
    ref = youtube.claims("https://www.youtube.com/playlist?list=PLsynthetic01")
    assert ref is not None
    items = [i async for i in youtube.discover(ref, ctx)]
    assert [i.ref.id for i in items] == ["BTlist00004", "BTlist00003", "BTlist00002", "BTlist00001"]
    four, three, two, one = items
    assert four.live_status == LiveStatus.NONE and four.provider_data == {"duration": 7200.0}
    assert two.live_status == LiveStatus.UPCOMING
    assert one.live_status == LiveStatus.UNKNOWN and one.published_at is None
    assert three.published_at is not None and three.published_at.isoformat().startswith(
        "2026-01-04"
    )
    assert all(i.cursor == i.ref.id for i in items)
    assert list(ctx.workdir.iterdir()) == [], "the listing's own directory is removed"


def depth_asked(run: dict[str, Any]) -> str:
    """What the run's ``--playlist-items`` was: how deep yt-dlp was asked to read."""
    argv = run["argv"]
    assert argv.count("--playlist-items") == 1
    return argv[argv.index("--playlist-items") + 1]


@pytest.mark.parametrize(
    ("url", "cursor", "depth"),
    [
        ("https://www.youtube.com/playlist?list=PLsynthetic01", None, "1:5001"),
        # New items may be at the bottom of a playlist: it is read as deep every time.
        ("https://www.youtube.com/playlist?list=PLsynthetic01", "BTlist00003", "1:5001"),
        ("https://www.youtube.com/@synthetic-dj", None, "1:5001"),
        # A later check of a channel reads the top of each tab.
        ("https://www.youtube.com/@synthetic-dj", "BTlist00003", "1:100"),
        ("https://www.youtube.com/@synthetic-dj/streams", "BTlist00003", "1:100"),
    ],
)
async def test_discover_asks_yt_dlp_for_a_depth_and_never_stops_at_the_cursor(
    youtube: YouTubeSource,
    ctx: FakeJobContext,
    bin_dir: Path,
    url: str,
    cursor: str | None,
    depth: str,
):
    """ADR-0031 decisions 6 and 9: the cursor chooses the depth, and nothing else."""
    ref = youtube.claims(url)
    assert ref is not None
    items = [i async for i in youtube.discover(ref, ctx, cursor=cursor)]
    assert [i.ref.id for i in items] == ["BTlist00004", "BTlist00003", "BTlist00002", "BTlist00001"]
    (run,) = runs(bin_dir)
    assert depth_asked(run) == depth


def test_the_listing_depth_is_one_more_than_the_core_looks_at():
    """So that a listing of more than 5,000 items still says that there were more."""
    assert LISTING_DEPTH == MAX_LISTING_ITEMS + 1
    assert LATER_CHANNEL_DEPTH == 100
    with pytest.raises(ValueError, match="at least one item"):
        discover_argv(
            "https://www.youtube.com/playlist?list=PLsynthetic01",
            Path("/synthetic/work"),
            markers=StdoutMarkers.new(),
            depth=0,
        )


async def test_stopping_a_listing_stops_yt_dlp(
    youtube: YouTubeSource, ctx: FakeJobContext, bin_dir: Path
):
    youtube.grace = 0.5
    ref = youtube.claims("https://www.youtube.com/playlist?list=PLslowlist01")
    assert ref is not None
    listing = youtube.discover(ref, ctx)
    assert isinstance(listing, AsyncGenerator)
    first = await anext(listing)
    assert first.ref.id == "BTlist00004"
    await listing.aclose()
    (run,) = runs(bin_dir)
    assert group_gone(run["pgid"])
    assert list(ctx.workdir.iterdir()) == []


async def test_a_missing_playlist_is_unavailable(youtube: YouTubeSource, ctx: FakeJobContext):
    ref = SourceRef(source="youtube", kind=SourceKind.PLAYLIST, id="PLgone")
    with pytest.raises(PluginError) as info:
        [i async for i in youtube.discover(ref, ctx)]
    assert info.value.code == "source.unavailable"


async def test_discover_of_an_item_runs_nothing(
    youtube: YouTubeSource, ctx: FakeJobContext, bin_dir: Path
):
    ref = youtube.claims("https://www.youtube.com/watch?v=BTsingle001")
    assert ref is not None
    assert [i.ref async for i in youtube.discover(ref, ctx)] == [ref]
    assert [i async for i in youtube.discover(ref, ctx, cursor="BTsingle001")] == []
    assert runs(bin_dir) == []


async def test_metadata_reads_a_scrubbed_info_json(
    youtube: YouTubeSource, ctx: FakeJobContext, bin_dir: Path
):
    meta = await youtube.metadata(item("BTsingle001"), ctx)
    assert meta.id == "BTsingle001" and meta.duration_ms == 600_000
    assert COOKIE_VALUE not in meta.model_dump_json()
    assert list(ctx.workdir.iterdir()) == []
    (run,) = runs(bin_dir)
    assert "--skip-download" in run["argv"]


@pytest.mark.parametrize(
    "ref",
    [
        SourceRef(source="other", kind=SourceKind.ITEM, id="BTsingle001"),
        SourceRef(source="youtube", kind=SourceKind.ITEM, id="BTshort"),
        SourceRef(source="youtube", kind=SourceKind.ITEM, id="BTsingle001\n--exec"),
        SourceRef(source="youtube", kind=SourceKind.PLAYLIST, id="PLsynthetic01"),
    ],
    ids=repr,
)
async def test_download_refuses_refs_it_did_not_make(
    youtube: YouTubeSource, ctx: FakeJobContext, bin_dir: Path, ref: SourceRef
):
    with pytest.raises(PluginError) as info:
        await youtube.download(SourceItem(ref=ref), ctx)
    assert info.value.code == "youtube.invalid_ref"
    assert runs(bin_dir) == []


@pytest.mark.parametrize("channel_id", ["UCshort", "@Upper", "c/..", "@x\n--exec"])
async def test_discover_refuses_channel_ids_claims_never_makes(
    youtube: YouTubeSource, ctx: FakeJobContext, channel_id: str
):
    ref = SourceRef(source="youtube", kind=SourceKind.CHANNEL, id=channel_id)
    with pytest.raises(PluginError, match="not a YouTube channel"):
        [i async for i in youtube.discover(ref, ctx)]


# ---- configuration and health ------------------------------------------------------------


def test_config_is_checked_like_the_argument_builder():
    YouTubeConfig(pot_base_url="http://pot:4416", extra_args=("--limit-rate", "1M"))
    with pytest.raises(ValidationError, match="not allowed"):
        YouTubeConfig(extra_args=("--exec", "touch /tmp/x"))
    with pytest.raises(ValidationError, match="pot_base_url"):
        YouTubeConfig(pot_base_url="http://pot:4416/?x=1")
    with pytest.raises(ValidationError):
        YouTubeConfig(cookies_file="/tmp/cookies.txt")  # type: ignore[call-arg]


async def test_without_yt_dlp_the_source_says_so(ctx: FakeJobContext):
    source = YouTubeSource(YouTubeConfig(), FakePluginContext())
    source.ytdlp = None
    health = await source.health()
    assert health.status == HealthStatus.FAIL and "yt-dlp" in (health.message or "")
    with pytest.raises(PluginError) as info:
        await source.download(item("BTsingle001"), ctx)
    assert info.value.code == "youtube.ytdlp_missing"


# ---- the pieces ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "https://r1.googlevideo.invalid/videoplayback?id=1&pot=abc-_123&x=2",
            f"https://r1.googlevideo.invalid/videoplayback?id=1&pot={REDACTED}&x=2",
        ),
        (
            "https://manifest.googlevideo.invalid/api/manifest/hls/pot/abc123/file/index.m3u8",
            f"https://manifest.googlevideo.invalid/api/manifest/hls/pot/{REDACTED}/file/index.m3u8",
        ),
        ("[debug] Cookie: SID=x; HSID=y", f"[debug] Cookie: {REDACTED}"),
        ('{"Authorization": "SAPISIDHASH 1_abc"}', f'{{"Authorization": "{REDACTED}'),
        ("Set-Cookie: a=b", f"Set-Cookie: {REDACTED}"),
        ("spot=1 depot/2 teapot=3", "spot=1 depot/2 teapot=3"),
    ],
)
def test_redact(line: str, expected: str):
    from boardtape.builtin.source_youtube.runner import redact

    assert redact(line) == expected


def test_failure_codes():
    def result(*errors: str) -> RunResult:
        r = RunResult(returncode=1)
        r.errors.extend(errors)
        return r

    unavailable = failure(result("ERROR: [youtube] x: Private video. Sign in"), "download x")
    assert unavailable.code == "source.unavailable" and not unavailable.retryable
    bot = failure(result("ERROR: [youtube] x: Sign in to confirm you're not a bot"), "download x")
    assert bot.code == "youtube.sign_in_required"
    # The section of Settings the hint names is Sources (web/src/router/routes.ts).
    assert bot.hint is not None and "in Settings, Sources," in bot.hint
    limited = failure(result("ERROR: unable to download: HTTP Error 429"), "download x")
    assert limited.code == "plugin.rate_limited" and limited.retryable
    plain = failure(RunResult(returncode=2), "download x")
    assert plain.code == "youtube.ytdlp_failed" and "exit status 2" in plain.message


def test_the_format_chain_prefers_stereo_aac():
    """SRC-6: AAC 5.1 (258) and E-AC-3 lose to stereo AAC (140); Opus is the last resort."""
    ydl = yt_dlp.YoutubeDL({"quiet": True})
    select = ydl.build_format_selector(FORMAT_CHAIN)

    def pick(*formats: dict[str, Any]) -> str:
        ctx = {"formats": list(formats), "has_merged_format": False, "incomplete_formats": False}
        return next(iter(select(ctx)))["format_id"]

    surround = {"format_id": "258", "ext": "m4a", "acodec": "mp4a.40.2", "vcodec": "none"}
    surround |= {"audio_channels": 6, "abr": 384}
    eac3 = {"format_id": "328", "ext": "m4a", "acodec": "ec-3", "vcodec": "none"}
    eac3 |= {"audio_channels": 6, "abr": 384}
    stereo = {"format_id": "140", "ext": "m4a", "acodec": "mp4a.40.2", "vcodec": "none"}
    stereo |= {"audio_channels": 2, "abr": 129}
    opus = {"format_id": "251", "ext": "webm", "acodec": "opus", "vcodec": "none", "abr": 160}
    assert pick(opus, stereo, eac3, surround) == "140"
    assert pick(opus, {**stereo, "audio_channels": None}, surround) == "140"
    assert pick(opus, surround) == "258"
    assert pick(opus) == "251"


async def test_the_limiter_spaces_runs_and_counts_downloads():
    now = [0.0]
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    policy = RateLimitPolicy(requests_per_minute=20, min_interval_ms=1000)
    limiter = RunLimiter(lambda: policy, clock=lambda: now[0], sleep=sleep)
    for _ in range(3):
        async with limiter.run():
            pass
    assert slept == [3.0, 3.0], "20 a minute: one every 3 s"

    fast = RunLimiter(lambda: FAST)
    order: list[str] = []
    first_in = asyncio.Event()
    release = asyncio.Event()

    async def first() -> None:
        async with fast.run(download=True):
            order.append("first in")
            first_in.set()
            await release.wait()
            order.append("first out")

    async def second() -> None:
        await first_in.wait()
        async with fast.run(download=True):
            order.append("second in")

    tasks = [asyncio.create_task(first()), asyncio.create_task(second())]
    await first_in.wait()
    await asyncio.sleep(0.05)
    assert order == ["first in"], "SRC-7: one download at a time by default"
    release.set()
    await asyncio.gather(*tasks)
    assert order == ["first in", "first out", "second in"]
