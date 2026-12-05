# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The yt-dlp stdout parser, against recorded output (ADR-0005 progress spike) and edge cases."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from boardtape.builtin.source_youtube import progress as progress_module
from boardtape.builtin.source_youtube.argv import StdoutMarkers
from boardtape.builtin.source_youtube.progress import (
    MAX_LINE,
    FileDone,
    LineReader,
    LogLine,
    Progress,
    Stage,
    parse_line,
)

FIXTURES = Path(__file__).parent / "fixtures" / "ytdlp"
#: The token ``scripts/spikes/ytdlp_fixture.py`` writes into the fixtures.
MARKERS = StdoutMarkers("0" * 32)
PROGRESS_PREFIX = MARKERS.progress
FILE_PREFIX = MARKERS.file


def parse(line: str) -> Progress | FileDone | LogLine:
    return parse_line(line, MARKERS)


def events(name: str) -> list[Progress | FileDone | LogLine]:
    text = (FIXTURES / f"{name}.stdout.txt").read_text(encoding="utf-8")
    reader = LineReader()  # as a job reads its stdout
    return [parse(line) for line in reader.feed(text) + reader.close()]


def stages(evs: list[Progress | FileDone | LogLine]) -> list[Stage]:
    """The stage sequence a job would show, consecutive repeats removed."""
    out: list[Stage] = []
    for ev in evs:
        stage = Stage.DOWNLOADING if isinstance(ev, Progress) else getattr(ev, "stage", None)
        if stage is not None and (not out or out[-1] != stage):
            out.append(stage)
    return out


def progress(**fields: object) -> Progress | FileDone | LogLine:
    return parse(PROGRESS_PREFIX + json.dumps(fields))


# ---- recorded output ---------------------------------------------------------------


def test_single_format_download() -> None:
    evs = events("single_format")
    prog = [e for e in evs if isinstance(e, Progress)]
    assert len(prog) == 51
    # Every progress line parsed: no marker line fell through to the log.
    assert not any(isinstance(e, LogLine) and e.text.startswith("[boardtape:") for e in evs)
    assert all(p.total_bytes == 30767611 and not p.total_is_estimate for p in prog)
    fractions = [p.fraction for p in prog]
    assert fractions == sorted(fractions)  # type: ignore[type-var]
    assert fractions[-1] == 1.0
    assert prog[0].speed is None and prog[0].eta is None  # unknown on the first call
    assert prog[1].speed == 2173566.4453441296 and prog[1].eta == 14
    assert prog[-1].status == "finished"
    assert evs[-1] == FileDone("/data/work/job/BTspike0001.m4a")
    assert stages(evs) == [
        Stage.RESOLVING,
        Stage.WAITING,
        Stage.DOWNLOADING,
        Stage.POST_PROCESSING,
    ]


def test_fragmented_download_uses_fragment_counters() -> None:
    evs = events("hls_fragments")
    prog = [e for e in evs if isinstance(e, Progress)]
    downloading = [p for p in prog if p.status == "downloading"]
    assert downloading and all(p.total_is_estimate for p in downloading)
    assert all(p.fragment_count == 123 for p in downloading)
    # The byte estimate starts far off (1 KiB, then 123 KiB); the fragment
    # fraction never goes backwards.
    assert downloading[0].total_bytes == 1024
    fractions = [p.fraction for p in downloading]
    assert all(f is not None for f in fractions)
    assert fractions == sorted(fractions)  # type: ignore[type-var]
    assert fractions[0] == 0.0 and fractions[-1] == 1.0
    finished = prog[-1]
    assert finished.status == "finished" and not finished.total_is_estimate
    assert finished.fraction == 1.0
    assert evs[-1] == FileDone("/data/work/job/BTspike0001.m4a")
    log = [e for e in evs if isinstance(e, LogLine)]
    assert LogLine("[hlsnative] Total fragments: 123", "hlsnative", Stage.DOWNLOADING) in log


@pytest.mark.parametrize("name", ["cancel_during_download", "cancel_during_postprocessing"])
def test_cancelled_jobs_never_report_a_file(name: str) -> None:
    evs = events(name)
    assert not any(isinstance(e, FileDone) for e in evs)
    assert stages(evs)[-1] in {Stage.DOWNLOADING, Stage.POST_PROCESSING}


def test_cancel_during_postprocessing_ends_in_post_processing() -> None:
    evs = events("cancel_during_postprocessing")
    last = evs[-1]
    assert isinstance(last, LogLine)
    assert last.component == "ExtractAudio" and last.stage is Stage.POST_PROCESSING


# ---- stage mapping -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "component", "stage"),
    [
        ("[youtube] Extracting URL: https://www.youtube.com/watch?v=x", "youtube", Stage.RESOLVING),
        ("[youtube:tab] Downloading playlist", "youtube:tab", Stage.RESOLVING),
        ("[info] x: Downloading 1 format(s): 140", "info", Stage.RESOLVING),
        ("[download] Sleeping 12.80 seconds ...", "download", Stage.WAITING),
        ("[wait] Waiting for 00:04:59 - Press Ctrl+C to try now", "wait", Stage.WAITING),
        ("[download] Destination: /w/.partial/x.m4a", "download", Stage.DOWNLOADING),
        ("[dashsegments] Total fragments: 12", "dashsegments", Stage.DOWNLOADING),
        ("[ffmpeg] Downloading m3u8 manifest", "ffmpeg", Stage.DOWNLOADING),
        ('[FixupM4a] Correcting container of "/w/x.m4a"', "FixupM4a", Stage.POST_PROCESSING),
        ("[ExtractAudio] Destination: /w/x.m4a", "ExtractAudio", Stage.POST_PROCESSING),
        ('[Metadata] Adding metadata to "/w/x.m4a"', "Metadata", Stage.POST_PROCESSING),
        (
            '[EmbedSubtitle] Embedding subtitles in "/w/x.m4a"',
            "EmbedSubtitle",
            Stage.POST_PROCESSING,
        ),
        ('[Merger] Merging formats into "/w/x.mkv"', "Merger", Stage.POST_PROCESSING),
        ("[youtube_live_chat] Total fragments: 3", "youtube_live_chat", Stage.DOWNLOADING),
        (
            '[ThumbnailsConvertor] Converting thumbnail "/w/x.webp" to jpg',
            "ThumbnailsConvertor",
            None,
        ),
        ('[MoveFiles] Moving file "/w/.partial/x.m4a" to "/w/x.m4a"', "MoveFiles", None),
        ("[debug] yt-dlp version 2026.11.23", "debug", None),
    ],
)
def test_stage_of_log_lines(line: str, component: str, stage: Stage | None) -> None:
    assert parse(line) == LogLine(line, component, stage)


def test_stage_names_exist_in_yt_dlp() -> None:
    import importlib

    from boardtape.builtin.source_youtube import progress as module

    # Untyped internals: yt-dlp's post-processor registry and its downloaders.
    registry = importlib.import_module("yt_dlp.postprocessor").postprocessors.value
    protocol_map = importlib.import_module("yt_dlp.downloader").PROTOCOL_MAP
    pp_keys = {cls.pp_key() for cls in registry.values()}
    assert pp_keys >= module._POST_PROCESSORS
    fd_names = {getattr(cls, "FD_NAME", None) for cls in protocol_map.values()}
    assert module._DOWNLOADERS - {"download"} <= fd_names


@pytest.mark.parametrize(
    "line",
    [
        "Deleting original file /w/.partial/x.webp (pass -k to keep)",
        "",
        "[] empty",
        "[1abc] starts with a digit",
        "[youtube]no space",
    ],
)
def test_plain_lines(line: str) -> None:
    assert parse(line) == LogLine(line)


# ---- progress edge cases -----------------------------------------------------------


def test_total_bytes_estimate_when_total_is_missing() -> None:
    ev = progress(status="downloading", downloaded_bytes=50, total_bytes_estimate=200.5)
    assert ev == Progress("downloading", 50, 200, total_is_estimate=True)
    assert isinstance(ev, Progress) and ev.fraction == 0.25


def test_total_bytes_wins_over_the_estimate() -> None:
    ev = progress(status="downloading", downloaded_bytes=1, total_bytes=4, total_bytes_estimate=9)
    assert isinstance(ev, Progress)
    assert ev.total_bytes == 4 and not ev.total_is_estimate and ev.fraction == 0.25


def test_unknown_size_has_no_fraction() -> None:
    ev = progress(
        status="downloading", downloaded_bytes=1024, total_bytes=None, speed=None, eta=None
    )
    assert ev == Progress("downloading", 1024)
    assert isinstance(ev, Progress) and ev.fraction is None


def test_fraction_is_clamped() -> None:
    over = progress(status="downloading", downloaded_bytes=11, total_bytes=10)
    assert isinstance(over, Progress) and over.fraction == 1.0
    frags = progress(status="downloading", fragment_index=130, fragment_count=123)
    assert isinstance(frags, Progress) and frags.fraction == 1.0


def test_zero_counts_do_not_divide() -> None:
    ev = progress(status="downloading", downloaded_bytes=0, total_bytes=0, fragment_count=0)
    assert isinstance(ev, Progress) and ev.fraction is None


def test_finished_is_complete_even_without_counts() -> None:
    ev = progress(status="finished")
    assert isinstance(ev, Progress) and ev.fraction == 1.0


@pytest.mark.parametrize("status", ["error", "started", "processing", "Finished"])
def test_unknown_status_is_a_log_line(status: str) -> None:
    # --progress-template only formats "downloading" and "finished"
    line = PROGRESS_PREFIX + json.dumps({"status": status, "downloaded_bytes": 5})
    assert parse(line) == LogLine(line)


@pytest.mark.parametrize(
    "value",
    [None, "12", True, -1, float("nan"), float("inf"), 10**400, [1], {"a": 1}],
)
def test_bad_numbers_become_none(value: object) -> None:
    raw = json.dumps({"status": "downloading", "downloaded_bytes": value, "speed": value})
    ev = parse(PROGRESS_PREFIX + raw)
    assert isinstance(ev, Progress)
    assert ev.downloaded_bytes is None and ev.speed is None


@pytest.mark.parametrize(
    "payload",
    [
        "",
        "{",
        "null",
        "[1, 2]",
        '"downloading"',
        "{}",
        '{"status": ""}',
        '{"status": 3}',
        '{"status": []}',
        '{"status": {}}',
        '{"status": null}',
        '{"downloaded_bytes": 1}',
        "[" * 30_000 + "]" * 30_000,
        '{"status": "downloading", "downloaded_bytes": ' + "9" * 5000 + "}",
    ],
    ids=lambda payload: payload[:20],
)
def test_malformed_progress_is_a_log_line(payload: str) -> None:
    line = PROGRESS_PREFIX + payload
    assert parse(line) == LogLine(line)


def test_file_line() -> None:
    assert parse(FILE_PREFIX + "/w/a b [x].m4a\n") == FileDone("/w/a b [x].m4a")


@pytest.mark.parametrize("path", ["", "NA", "x.m4a", "../x.m4a", " /w/x.m4a", "job/x.m4a"])
def test_file_line_needs_an_absolute_path(path: str) -> None:
    # "NA" is what yt-dlp prints for a missing template field
    assert parse(FILE_PREFIX + path) == LogLine(FILE_PREFIX + path)


def test_file_marker_without_its_space_is_a_log_line() -> None:
    assert parse(FILE_PREFIX.rstrip()) == LogLine(FILE_PREFIX.rstrip())


@pytest.mark.parametrize(
    "line",
    [
        "[boardtape:file] /etc/passwd",  # the fixed prefix of earlier builds
        '[boardtape:progress] {"status": "finished"}',
        "[boardtape:file:" + "f" * 32 + "] /etc/passwd",  # another job's token
        "[boardtape:file:] /etc/passwd",
        "[boardtape:file:" + "AB" * 16 + "] /etc/passwd",  # upper case
    ],
)
def test_markers_without_the_job_token_are_log_lines(line: str) -> None:
    # yt-dlp prints a skipped live stream's raw title on stdout ("[download]
    # <title> does not pass filter ..."); a title with a line break could put
    # any of these at the start of a line.
    assert parse(line) == LogLine(line)


def test_markers_from_different_jobs_differ() -> None:
    first, second = StdoutMarkers.new(), StdoutMarkers.new()
    assert first.token != second.token
    assert parse_line(first.file + "/w/x.m4a", second) == LogLine(first.file + "/w/x.m4a")
    assert parse_line(first.file + "/w/x.m4a", first) == FileDone("/w/x.m4a")


@pytest.mark.parametrize(
    "token", ["", "abc", "0" * 31, "0" * 33, "G" * 32, "A" * 32, "0" * 31 + "]"]
)
def test_marker_tokens_are_checked(token: str) -> None:
    with pytest.raises(ValueError, match="token"):
        StdoutMarkers(token)


def test_line_endings_are_stripped() -> None:
    assert parse("[download] Destination: x\r\n").text == "[download] Destination: x"  # type: ignore[union-attr]


def test_long_lines_are_not_parsed() -> None:
    line = PROGRESS_PREFIX + json.dumps({"status": "downloading", "pad": "x" * MAX_LINE})
    ev = parse(line)
    assert ev == LogLine(line[:MAX_LINE])


@pytest.mark.parametrize(
    "line",
    [
        "[youtube] title " + PROGRESS_PREFIX + '{"status": "finished"}',
        "[youtube] title " + FILE_PREFIX + "/w/x.m4a",
        "1: " + PROGRESS_PREFIX + '{"status": "finished"}',  # parallel downloads
    ],
)
def test_markers_only_at_line_start(line: str) -> None:
    assert isinstance(parse(line), LogLine)


def test_missing_fragment_index_has_no_fragment_fraction() -> None:
    ev = progress(status="downloading", fragment_count=5)
    assert isinstance(ev, Progress) and ev.fraction is None
    ev = progress(status="downloading", fragment_count=5, downloaded_bytes=1, total_bytes=4)
    assert isinstance(ev, Progress) and ev.fraction == 0.25


def test_zero_total_falls_back_to_the_estimate() -> None:
    ev = progress(status="downloading", downloaded_bytes=1, total_bytes=0, total_bytes_estimate=4)
    assert ev == Progress("downloading", 1, 4, total_is_estimate=True)


def test_byte_counts_beyond_sqlite_integer_are_unknown() -> None:
    ev = progress(status="downloading", downloaded_bytes=2**63, total_bytes=1e308)
    assert ev == Progress("downloading")
    ev = progress(status="downloading", downloaded_bytes=2**53)
    assert isinstance(ev, Progress) and ev.downloaded_bytes == 2**53


def test_recursion_error_is_a_log_line(monkeypatch: pytest.MonkeyPatch) -> None:
    # Python 3.12 raises RecursionError for deeply nested JSON; 3.15's limit
    # depends on the stack, so force it.
    def deep(_: str) -> object:
        raise RecursionError

    monkeypatch.setattr(progress_module, "json", type("Json", (), {"loads": staticmethod(deep)}))
    line = PROGRESS_PREFIX + '{"status": "downloading"}'
    assert parse(line) == LogLine(line)


def test_token_is_not_in_the_repr() -> None:
    other = StdoutMarkers.new()
    assert other.token not in repr(other) and MARKERS.token not in repr(MARKERS)


# ---- line splitting ----------------------------------------------------------------


def read(chunks: list[str]) -> list[str]:
    reader = LineReader()
    lines = [line for chunk in chunks for line in reader.feed(chunk)]
    return lines + reader.close()


@pytest.mark.parametrize(
    ("chunks", "lines"),
    [
        (["a\nb\n"], ["a", "b"]),
        (["a\r\nb"], ["a", "b"]),
        (["a\r", "\nb\n"], ["a", "b"]),  # "\r\n" split across chunks
        (["a\r", "\r\nb"], ["a", "", "b"]),
        (
            ["[wait] Remaining 00:03   \r[wait] Remaining 00:02   \r", "[youtube] x\n"],
            ["[wait] Remaining 00:03   ", "[wait] Remaining 00:02   ", "[youtube] x"],
        ),
        (["ab", "c", "\nd"], ["abc", "d"]),
        (["\n"], [""]),
        ([""], []),
        (["tail"], ["tail"]),
    ],
)
def test_line_reader_splits_on_every_line_break(chunks: list[str], lines: list[str]) -> None:
    assert read(chunks) == lines


def test_line_reader_bounds_long_lines() -> None:
    lines = read(["x" * 50_000] * 4 + ["\nnext\n"])
    assert [len(line) for line in lines] == [MAX_LINE + 1, 4]
    assert parse(lines[0]) == LogLine("x" * MAX_LINE)
    reader = LineReader()
    reader.feed("y" * (MAX_LINE * 3))
    assert len(reader._buffer) == MAX_LINE + 1  # memory stays bounded
    assert reader.feed("\n") == ["y" * (MAX_LINE + 1)]


def test_line_reader_ignores_empty_chunks() -> None:
    reader = LineReader()
    lines = [line for chunk in ("a\r", "", "\nb") for line in reader.feed(chunk)]
    assert lines + reader.close() == ["a", "b"]


def test_line_reader_starts_afresh_after_close() -> None:
    reader = LineReader()
    assert reader.feed("a\r") == ["a"]
    assert reader.close() == []
    assert reader.feed("\nb\n") == ["", "b"]


def test_byte_counts_are_kept_exactly() -> None:
    from boardtape.builtin.source_youtube.progress import _int

    assert _int(2**63 - 1) == 2**63 - 1
    assert _int(2**53 + 1) == 2**53 + 1
    assert _int(2**63) is None
    assert _int(-1) is None
    assert _int(True) is None
