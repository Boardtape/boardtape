# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""yt-dlp flags asserted by the prototype's sync-script tests, now on a pure builder."""

import os
import stat
from pathlib import Path
from typing import Any

import pytest

from boardtape.builtin.source_youtube.argv import (
    COMPOSE_POT_BASE_URL,
    DEFAULT_POT_BASE_URL,
    FORMAT_CHAIN,
    DownloadOptions,
    StdoutMarkers,
    cookie_copy_path,
    download_argv,
    install_cookies,
    match_filter_args,
    prepare_download,
    split_match_filters,
)
from boardtape_sdk import PluginError

MARKERS = StdoutMarkers.new()

URL = "https://www.youtube.com/watch?v=SyntheticA1"
WORK = Path("/work/job-1")


def _value_after(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def test_required_flags():
    argv = download_argv(URL, WORK, markers=MARKERS)
    for flag in (
        "--ignore-config",
        "--embed-metadata",
        "--write-info-json",
        "--write-thumbnail",
        "--no-overwrites",
        "--continue",
        "--no-playlist",
        "--newline",
        "--no-quiet",
    ):
        assert flag in argv
    assert (
        _value_after(argv, "-f")
        == "141/bestaudio[ext=m4a][acodec^=mp4a][audio_channels<=?2]/bestaudio[ext=m4a]/bestaudio"
        == FORMAT_CHAIN
    )
    assert _value_after(argv, "--audio-format") == "m4a"
    assert _value_after(argv, "--audio-quality") == "256K"
    assert _value_after(argv, "--convert-thumbnails") == "jpg"
    assert _value_after(argv, "--match-filters") == "!is_live & live_status!=is_upcoming"
    assert (
        _value_after(argv, "--extractor-args")
        == "youtubepot-bgutilhttp:base_url=http://127.0.0.1:4416"
    )
    assert f"home:{WORK}" in argv and f"temp:{WORK / '.partial'}" in argv
    assert _value_after(argv, "--progress-template") == (
        f"download:[boardtape:progress:{MARKERS.token}] %(progress)j"
    )
    assert (
        _value_after(argv, "--print") == f"after_move:[boardtape:file:{MARKERS.token}] %(filepath)s"
    )
    assert (_value_after(argv, "--sleep-requests"), _value_after(argv, "--sleep-interval")) == (
        "1",
        "5",
    )
    assert _value_after(argv, "--max-sleep-interval") == "15"
    assert argv[-2:] == ["--", URL]


def test_never_embeds_thumbnail_or_uses_archive():
    argv = download_argv(URL, WORK, markers=MARKERS)
    assert "--embed-thumbnail" not in argv  # artwork is normalised by the rendition pipeline
    assert "--download-archive" not in argv  # dedupe lives in the database
    assert "--simulate" not in argv and "--max-downloads" not in argv


def _metadata_pp(argv: list[str]) -> Any:
    import yt_dlp

    pps = yt_dlp.parse_options(argv).ydl_opts.get("postprocessors") or []
    return next(pp for pp in pps if pp["key"] == "FFmpegMetadata")


def test_never_embeds_the_source_chapters():
    """The working copy carries no chapters: a tracklist brings them (PUB-1, #188)."""
    argv = download_argv(URL, WORK, markers=MARKERS)
    assert "--no-embed-chapters" in argv
    assert "--embed-chapters" not in argv
    assert _metadata_pp(argv)["add_chapters"] is False
    assert _metadata_pp(argv)["add_metadata"] is True


def test_embed_metadata_alone_would_embed_the_chapters():
    """Sanity check: yt-dlp's --embed-metadata embeds the chapters unless told not to."""
    argv = download_argv(URL, WORK, markers=MARKERS)
    argv.remove("--no-embed-chapters")
    assert _metadata_pp(argv)["add_chapters"] is True


def test_cookie_free_by_default():
    argv = download_argv(URL, WORK, markers=MARKERS)
    assert "--cookies" not in argv
    # format chain unchanged: yt-dlp falls back from 141 on its own
    assert _value_after(argv, "-f") == FORMAT_CHAIN


def test_cookie_mode_passes_the_job_copy_once(tmp_path: Path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n")
    workdir = tmp_path / "job"
    options = DownloadOptions(cookies=cookies)
    copy = install_cookies(options, workdir)
    argv = download_argv(URL, workdir, options, cookie_file=copy, markers=MARKERS)
    assert _value_after(argv, "--cookies") == str(cookie_copy_path(workdir))
    assert str(cookies) not in argv  # yt-dlp never touches the operator's file
    assert argv.count("--cookies") == 1


def test_cookies_configured_but_not_installed_never_build_argv(tmp_path: Path):
    """yt-dlp ignores an unreadable cookie file: that would be a silent cookie-free run."""
    options = DownloadOptions(cookies=tmp_path / "cookies.txt")
    workdir = tmp_path / "job"
    with pytest.raises(PluginError, match="not installed") as err:
        download_argv(URL, workdir, options, markers=MARKERS)
    assert err.value.code == "youtube.cookies_invalid"
    with pytest.raises(PluginError, match="missing") as err:
        download_argv(URL, workdir, options, cookie_file=cookie_copy_path(workdir), markers=MARKERS)
    assert err.value.code == "youtube.cookies_invalid"


def test_cookie_file_must_be_the_job_copy(tmp_path: Path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n")
    with pytest.raises(ValueError, match="job's copy"):
        download_argv(
            URL,
            tmp_path / "job",
            DownloadOptions(cookies=cookies),
            cookie_file=cookies,
            markers=MARKERS,
        )
    with pytest.raises(ValueError, match="no cookies are configured"):
        download_argv(
            URL, tmp_path / "job", cookie_file=cookie_copy_path(tmp_path / "job"), markers=MARKERS
        )


# Ported from the prototype's sync-script tests: a configured cookies file that is
# missing, empty or unreadable stops the job; it never silently runs cookie-free.


@pytest.fixture
def cookies(tmp_path: Path) -> Path:
    path = tmp_path / "secrets" / "cookies.txt"
    path.parent.mkdir()
    path.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tX\ty\n")
    return path


def test_configured_but_missing_cookies_fail(tmp_path: Path, cookies: Path):
    cookies.unlink()
    with pytest.raises(PluginError, match="does not exist") as err:
        prepare_download(URL, tmp_path / "job", DownloadOptions(cookies=cookies), markers=MARKERS)
    assert err.value.code == "youtube.cookies_invalid"
    assert err.value.hint and "cookie-free" in err.value.hint
    assert not cookie_copy_path(tmp_path / "job").exists()


def test_configured_but_empty_cookies_fail(tmp_path: Path, cookies: Path):
    cookies.write_text("")
    with pytest.raises(PluginError, match="is empty") as err:
        install_cookies(DownloadOptions(cookies=cookies), tmp_path / "job")
    assert err.value.code == "youtube.cookies_invalid"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_unreadable_cookies_fail(tmp_path: Path, cookies: Path):
    cookies.chmod(0)
    try:
        with pytest.raises(PluginError, match="not readable") as err:
            install_cookies(DownloadOptions(cookies=cookies), tmp_path / "job")
        assert err.value.code == "youtube.cookies_invalid"
    finally:
        cookies.chmod(0o600)


def test_directory_as_cookies_fails(tmp_path: Path):
    with pytest.raises(PluginError, match="not a file"):
        install_cookies(DownloadOptions(cookies=tmp_path), tmp_path / "job")


def test_read_only_cookies_are_copied_private(tmp_path: Path, cookies: Path):
    """A read-only secret mount works: yt-dlp rewrites the job's 0600 copy instead."""
    cookies.chmod(0o444)
    cookies.parent.chmod(0o555)
    try:
        workdir = tmp_path / "job"
        argv = prepare_download(URL, workdir, DownloadOptions(cookies=cookies), markers=MARKERS)
        copy = Path(_value_after(argv, "--cookies"))
        assert copy == cookie_copy_path(workdir) and copy.parent == workdir
        assert copy.read_bytes() == cookies.read_bytes()
        assert stat.S_IMODE(copy.stat().st_mode) == 0o600
        # a retry in the same workdir replaces the copy
        copy.write_text("stale")
        install_cookies(DownloadOptions(cookies=cookies), workdir)
        assert copy.read_bytes() == cookies.read_bytes()
    finally:
        cookies.parent.chmod(0o755)


def test_cookie_free_needs_no_file(tmp_path: Path):
    assert install_cookies(DownloadOptions(), tmp_path / "job") is None
    assert "--cookies" not in prepare_download(URL, tmp_path / "job", markers=MARKERS)


def test_pot_default_and_compose_value():
    assert DownloadOptions().pot_base_url == DEFAULT_POT_BASE_URL == "http://127.0.0.1:4416"
    argv = download_argv(
        URL, WORK, DownloadOptions(pot_base_url=COMPOSE_POT_BASE_URL), markers=MARKERS
    )
    assert "youtubepot-bgutilhttp:base_url=http://pot:4416" in argv


def test_simulate_verbose_and_extra_args():
    argv = download_argv(
        URL,
        WORK,
        DownloadOptions(
            simulate=True,
            verbose=True,
            pot_base_url="http://pot:4416/",
            extra_args=("--geo-bypass", "--retries", "3"),
        ),
        markers=MARKERS,
    )
    assert "--simulate" in argv and "--verbose" in argv
    assert "youtubepot-bgutilhttp:base_url=http://pot:4416" in argv
    assert argv[-5:] == ["--geo-bypass", "--retries", "3", "--", URL]


# ---- gaps found by mutation testing ---------------------------------------------


def test_a_symlinked_cookie_copy_is_refused(tmp_path: Path, cookies: Path):
    """The copy must be the job's own file, not a link to the operator's (or any) file."""
    workdir = tmp_path / "job"
    options = DownloadOptions(cookies=cookies)
    copy = install_cookies(options, workdir)
    assert copy is not None
    copy.unlink()
    copy.symlink_to(cookies)
    with pytest.raises(PluginError, match="missing") as err:
        download_argv(URL, workdir, options, cookie_file=copy, markers=MARKERS)
    assert err.value.code == "youtube.cookies_invalid"


def test_a_stale_partial_copy_does_not_block_the_retry(tmp_path: Path, cookies: Path):
    """A crashed run's leftover .partial would make the O_EXCL create fail."""
    workdir = tmp_path / "job"
    workdir.mkdir()
    partial = cookie_copy_path(workdir).with_name(cookie_copy_path(workdir).name + ".partial")
    partial.write_text("left over by a crashed run")
    copy = install_cookies(DownloadOptions(cookies=cookies), workdir)
    assert copy is not None and copy.read_bytes() == cookies.read_bytes()
    assert not partial.exists()


@pytest.mark.parametrize(
    ("value", "expected"), [(2.0, "2"), (0, "0"), (0.5, "0.5"), (15.25, "15.25"), (3, "3")]
)
def test_pacing_numbers_are_formatted_for_ytdlp(value: float, expected: str):
    argv = download_argv(
        URL,
        WORK,
        DownloadOptions(sleep_requests=value, sleep_interval=value, max_sleep_interval=value),
        markers=MARKERS,
    )
    for flag in ("--sleep-requests", "--sleep-interval", "--max-sleep-interval"):
        assert _value_after(argv, flag) == expected


# ---- install_cookies failures leave no cookie data behind -----------------------

COOKIE_SECRET = "SYNTHETIC-COOKIE-VALUE"


@pytest.fixture
def secret_cookies(tmp_path: Path) -> Path:
    path = tmp_path / "secrets" / "cookies.txt"
    path.parent.mkdir()
    path.write_text(
        "# Netscape HTTP Cookie File\n"
        f".youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\t{COOKIE_SECRET}\n" * 2000  # ~100 KB
    )
    return path


def _leftovers(workdir: Path) -> list[str]:
    return sorted(p.name for p in workdir.iterdir()) if workdir.exists() else []


def test_a_full_disk_is_a_plugin_error_and_leaves_no_partial(
    tmp_path: Path, secret_cookies: Path, monkeypatch: pytest.MonkeyPatch
):
    import errno
    import shutil

    real_copy = shutil.copyfileobj

    def copy_then_fill_the_disk(src, dst, *args):
        dst.write(src.read(65536))  # some cookie data reaches the disk first
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    workdir = tmp_path / "job"
    monkeypatch.setattr(shutil, "copyfileobj", copy_then_fill_the_disk)
    with pytest.raises(PluginError) as err:
        install_cookies(DownloadOptions(cookies=secret_cookies), workdir)
    assert err.value.code == "youtube.cookies_install_failed"
    assert os.strerror(errno.ENOSPC) in err.value.message
    assert err.value.hint and "free space" in err.value.hint
    assert COOKIE_SECRET not in str(err.value) and COOKIE_SECRET not in repr(err.value)
    assert err.value.__cause__ is None and err.value.__suppress_context__
    assert _leftovers(workdir) == []
    # the next attempt, with space again, works
    monkeypatch.setattr(shutil, "copyfileobj", real_copy)
    copy = install_cookies(DownloadOptions(cookies=secret_cookies), workdir)
    assert copy is not None and copy.read_bytes() == secret_cookies.read_bytes()
    assert _leftovers(workdir) == [".cookies.txt"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_a_read_only_workdir_is_a_plugin_error(tmp_path: Path, secret_cookies: Path):
    workdir = tmp_path / "job"
    workdir.mkdir()
    workdir.chmod(0o500)
    try:
        with pytest.raises(PluginError) as err:
            install_cookies(DownloadOptions(cookies=secret_cookies), workdir)
        assert err.value.code == "youtube.cookies_install_failed"
        assert COOKIE_SECRET not in str(err.value)
    finally:
        workdir.chmod(0o700)
    assert _leftovers(workdir) == []


def test_an_interrupted_copy_leaves_no_partial(
    tmp_path: Path, secret_cookies: Path, monkeypatch: pytest.MonkeyPatch
):
    import shutil

    def interrupted(src, dst, *args):
        dst.write(src.read(4096))
        raise KeyboardInterrupt

    workdir = tmp_path / "job"
    monkeypatch.setattr(shutil, "copyfileobj", interrupted)
    with pytest.raises(KeyboardInterrupt):
        install_cookies(DownloadOptions(cookies=secret_cookies), workdir)
    assert _leftovers(workdir) == []


def test_a_failed_replace_removes_the_partial(
    tmp_path: Path, secret_cookies: Path, monkeypatch: pytest.MonkeyPatch
):
    import errno

    def refuse(src, dst):
        raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))

    workdir = tmp_path / "job"
    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(PluginError, match="cookies file into the job's work directory"):
        install_cookies(DownloadOptions(cookies=secret_cookies), workdir)
    assert _leftovers(workdir) == []


def test_two_jobs_sharing_a_workdir_both_install(tmp_path: Path, secret_cookies: Path):
    """The partial name used to be fixed: concurrent jobs failed on its O_EXCL create."""
    from concurrent.futures import ThreadPoolExecutor

    workdir = tmp_path / "job"
    options = DownloadOptions(cookies=secret_cookies)
    with ThreadPoolExecutor(max_workers=8) as pool:
        copies = list(pool.map(lambda _: install_cookies(options, workdir), range(32)))
    assert set(copies) == {cookie_copy_path(workdir)}
    assert cookie_copy_path(workdir).read_bytes() == secret_cookies.read_bytes()
    assert _leftovers(workdir) == [".cookies.txt"]


def test_a_stale_partial_of_any_kind_does_not_break_the_retry(tmp_path: Path, secret_cookies: Path):
    workdir = tmp_path / "job"
    workdir.mkdir()
    legacy = workdir / ".cookies.txt.partial"
    legacy.mkdir()  # can't even be unlinked as a file
    (legacy / "x").write_text("x")
    random_stale = workdir / ".cookies.txt.abc123.partial"
    random_stale.write_text("left over by a crashed run")
    random_stale.chmod(0)
    copy = install_cookies(DownloadOptions(cookies=secret_cookies), workdir)
    assert copy is not None and copy.read_bytes() == secret_cookies.read_bytes()
    assert stat.S_IMODE(copy.stat().st_mode) == 0o600


@pytest.mark.parametrize("build", [download_argv, prepare_download])
def test_workdir_must_be_absolute(build) -> None:
    # yt-dlp would print the finished file relative to it, and the parser wants
    # an absolute path, so the job would never see its file.
    with pytest.raises(ValueError, match="absolute"):
        build(URL, Path("job"), markers=MARKERS)


def test_yt_dlp_keeps_the_marker_templates_intact() -> None:
    """yt-dlp's option and template parsing leaves both markers as built."""
    import yt_dlp

    from boardtape.builtin.source_youtube.progress import FileDone, Progress, parse_line

    opts: Any = yt_dlp.parse_options(download_argv(URL, WORK, markers=MARKERS)).ydl_opts
    progress_template = opts["progress_template"]["download"]
    (file_template,) = opts["forceprint"]["after_move"]
    assert progress_template == f"[boardtape:progress:{MARKERS.token}] %(progress)j"
    assert file_template == f"[boardtape:file:{MARKERS.token}] %(filepath)s"
    ydl: Any
    with yt_dlp.YoutubeDL({"quiet": True}) as ydl:
        line = ydl.evaluate_outtmpl(
            progress_template, {"progress": {"status": "downloading", "downloaded_bytes": 1}}
        )
        assert parse_line(line, MARKERS) == Progress("downloading", 1)
        line = ydl.evaluate_outtmpl(file_template, {"filepath": "/work/job-1/a%(b)s.m4a"})
        assert parse_line(line, MARKERS) == FileDone("/work/job-1/a%(b)s.m4a")


def _match_filter(extra_args: tuple[str, ...] = ()) -> Any:
    """The match filter function yt-dlp builds from the job's arguments."""
    import yt_dlp

    options = DownloadOptions(extra_args=extra_args)
    argv = download_argv(URL, WORK, options, markers=MARKERS)
    opts: Any = yt_dlp.parse_options(argv).ydl_opts
    return opts["match_filter"]


def _video(title: str, live_status: str, duration: int | None = None) -> dict[str, Any]:
    return {
        "id": "SyntheticA1",
        "title": title,
        "is_live": live_status == "is_live",
        "live_status": live_status,
        "duration": duration,
    }


def test_live_streams_and_premieres_are_skipped() -> None:
    match = _match_filter()
    assert match(_video("Set", "not_live", 3600)) is None
    assert match(_video("Set", "was_live", 3600)) is None
    assert match(_video("Set", "is_live")) is not None
    assert match(_video("Set", "is_upcoming")) is not None


def test_user_match_filters_cannot_let_a_live_stream_through() -> None:
    """yt-dlp ORs its --match-filters: each user filter carries the live filter."""
    match = _match_filter(("--match-filters", "duration>3600", "--match-filters", "title~=Boiler"))
    assert match(_video("Boiler Room", "not_live", 600)) is None  # the second filter
    assert match(_video("Long set", "not_live", 7200)) is None  # the first filter
    assert match(_video("Short set", "not_live", 600)) is not None  # neither
    assert match(_video("Boiler Room", "is_live")) is not None
    assert match(_video("Boiler Room", "is_upcoming", 7200)) is not None


@pytest.mark.parametrize(
    "extra",
    [
        ("--match-filters", "title~=Boiler"),
        ("--match-filters=title~=Boiler",),
    ],
)
def test_match_filters_are_taken_out_however_spelled(extra: tuple[str, ...]) -> None:
    rest, filters = split_match_filters(("--limit-rate", "1M", *extra, "--no-mtime"))
    assert rest == ("--limit-rate", "1M", "--no-mtime")
    assert filters == ("title~=Boiler",)
    argv = download_argv(URL, WORK, DownloadOptions(extra_args=extra), markers=MARKERS)
    assert argv.count("--match-filters") == 1
    assert _value_after(argv, "--match-filters").endswith(" & title~=Boiler")
    assert not any(arg.startswith("--match-filter") and arg != "--match-filters" for arg in argv)


def test_match_filter_args() -> None:
    assert match_filter_args() == ["--match-filters", "!is_live & live_status!=is_upcoming"]
    assert match_filter_args(["a", "b"]) == [
        "--match-filters",
        "!is_live & live_status!=is_upcoming & a",
        "--match-filters",
        "!is_live & live_status!=is_upcoming & b",
    ]


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (("--no-match-filters",), "--no-match-filters is not allowed"),
        (("--no-match-filter",), "is not allowed"),  # abbreviated
        (("--match-filters", "-"), "interactive prompt"),
        (("--match-filters", " - "), "interactive prompt"),
        (("--match-filters", "&"), "not a valid filter"),
        (("--match-filters", "duration>3600 & "), "not a valid filter"),
        (("--match-filter", "title~=Boiler"), "spell out --match-filters"),
        (("--limit-r", "1M"), "spell out --limit-rate"),
        (("--limit-r=1M",), "spell out --limit-rate"),
        (("-v",), "-v is not allowed"),
        (("--verbose",), "--verbose is not allowed"),
        (("--match-filters=",), "empty --match-filters"),
        (("--match-filters", "  "), "empty --match-filters"),
        (("--encoding", "utf-16"), "--encoding is not allowed"),
        (("--encoding=latin-1",), "--encoding is not allowed"),
    ],
)
def test_options_that_undo_the_job_are_refused(extra: tuple[str, ...], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        DownloadOptions(extra_args=extra)


def test_output_is_utf8_whatever_the_locale() -> None:
    import yt_dlp

    argv = download_argv(URL, WORK, markers=MARKERS)
    opts: Any = yt_dlp.parse_options(argv).ydl_opts
    assert opts["encoding"] == "utf-8"


def test_user_filter_text_cannot_split_the_builders_conditions() -> None:
    """yt-dlp splits a filter on unescaped "&"; the builder's come before the user's."""
    # Each title holds the text a misplaced or trailing backslash would swallow:
    # "<user>&<builder's>" would read "Boiler\\&!is_live" as one regex.
    titles = ("Boiler a&b x & !is_live", "Boiler&!is_live", "Boiler&!is_live & live_status")
    for user in ("title~=Boiler\\", "title~=a\\&b", "title~=x \\& !is_live"):
        match = _match_filter(("--match-filters", user))
        for title in titles:
            assert match(_video(title, "is_live")) is not None
            assert match(_video(title, "is_upcoming")) is not None


def test_break_match_filters_cannot_let_a_live_stream_through() -> None:
    match = _match_filter(("--break-match-filters", "duration>?0"))
    assert match(_video("Set", "is_live")) is not None


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (("--break-match-filters", "-"), "interactive prompt"),
        (("--break-match-filters", " "), "empty --break-match-filters"),
        (("--break-match-filters=&",), "not a valid filter"),
        (("--break-match-filters", "duration>?0", "--break-match-filters", "-"), "prompt"),
    ],
)
def test_break_match_filters_are_checked_like_match_filters(
    extra: tuple[str, ...], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        DownloadOptions(extra_args=extra)


def test_valid_break_match_filters_stay_in_the_arguments() -> None:
    assert split_match_filters(("--break-match-filters", "duration>?0")) == (
        ("--break-match-filters", "duration>?0"),
        (),
    )
    split_match_filters(("--no-break-match-filters",))


@pytest.mark.parametrize(
    "url",
    [
        "http://pot:4416;disable_innertube=1",
        "http://pot:4416,http://evil",
        "http://pot:4416 ",
        "http://pot\\:4416",
        "ftp://pot:4416",
        "pot:4416",
        "http://",
        # only the host check refuses these
        "http://:4416",
        "http:///x",
        "http://@:1",
        # bgutil appends "/ping" and the like: a query or fragment breaks it
        "http://pot:4416?x=1",
        "http://pot:4416#x",
        "http://pot:notaport",
        "http://pot:99999",
        "http://[::1",
        "http://pot\x01:4416",
    ],
)
def test_pot_base_url_must_be_a_plain_http_url(url: str) -> None:
    with pytest.raises(ValueError, match="pot_base_url"):
        DownloadOptions(pot_base_url=url)


@pytest.mark.parametrize(
    "url",
    [
        DEFAULT_POT_BASE_URL,
        COMPOSE_POT_BASE_URL,
        "https://pot.lan/",
        "HTTP://pot:4416",
        "http://[::1]:4416",
        "http://pot:4416/bgutil",
    ],
)
def test_pot_base_url_accepts_plain_urls(url: str) -> None:
    DownloadOptions(pot_base_url=url)


def test_an_ambiguous_option_gets_a_short_message() -> None:
    with pytest.raises(ValueError, match="ambiguous option") as info:
        DownloadOptions(extra_args=("--=x",))
    assert len(str(info.value)) < 200


@pytest.mark.parametrize("call", [split_match_filters, match_filter_args])
def test_a_single_string_is_refused(call) -> None:
    with pytest.raises(TypeError, match="not a single string"):
        call("--no-mtime")
