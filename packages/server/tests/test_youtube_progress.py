# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The yt-dlp stdout parser, against recorded output (ADR-0005 progress spike) and edge cases."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from boardtape.builtin.source_youtube.argv import AFTER_MOVE_PREFIX, PROGRESS_PREFIX
from boardtape.builtin.source_youtube.progress import (
    MAX_LINE,
    FileDone,
    LogLine,
    Progress,
    Stage,
    parse_line,
)

FIXTURES = Path(__file__).parent / "fixtures" / "ytdlp"


def events(name: str) -> list[Progress | FileDone | LogLine]:
    text = (FIXTURES / f"{name}.stdout.txt").read_text(encoding="utf-8")
    return [parse_line(line) for line in text.splitlines()]


def stages(evs: list[Progress | FileDone | LogLine]) -> list[Stage]:
    """The stage sequence a job would show, consecutive repeats removed."""
    out: list[Stage] = []
    for ev in evs:
        stage = Stage.DOWNLOADING if isinstance(ev, Progress) else getattr(ev, "stage", None)
        if stage is not None and (not out or out[-1] != stage):
            out.append(stage)
    return out


def progress(**fields: object) -> Progress | FileDone | LogLine:
    return parse_line(PROGRESS_PREFIX + json.dumps(fields))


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
    assert prog[1].speed and prog[1].eta == 14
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
        ("[download] Destination: /w/.partial/x.m4a", "download", Stage.DOWNLOADING),
        ("[dashsegments] Total fragments: 12", "dashsegments", Stage.DOWNLOADING),
        ('[FixupM4a] Correcting container of "/w/x.m4a"', "FixupM4a", Stage.POST_PROCESSING),
        ("[ExtractAudio] Destination: /w/x.m4a", "ExtractAudio", Stage.POST_PROCESSING),
        ('[Metadata] Adding metadata to "/w/x.m4a"', "Metadata", Stage.POST_PROCESSING),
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
    assert parse_line(line) == LogLine(line, component, stage)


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
    assert parse_line(line) == LogLine(line)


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


def test_error_status() -> None:
    ev = progress(status="error", downloaded_bytes=5, total_bytes=10)
    assert isinstance(ev, Progress) and ev.status == "error" and ev.fraction == 0.5


@pytest.mark.parametrize(
    "value",
    [None, "12", True, -1, float("nan"), float("inf"), 10**400, [1], {"a": 1}],
)
def test_bad_numbers_become_none(value: object) -> None:
    raw = json.dumps({"status": "downloading", "downloaded_bytes": value, "speed": value})
    ev = parse_line(PROGRESS_PREFIX + raw)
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
        '{"downloaded_bytes": 1}',
        "[" * 30_000 + "]" * 30_000,
        '{"status": "downloading", "downloaded_bytes": ' + "9" * 5000 + "}",
    ],
    ids=lambda payload: payload[:20],
)
def test_malformed_progress_is_a_log_line(payload: str) -> None:
    line = PROGRESS_PREFIX + payload
    assert parse_line(line) == LogLine(line)


def test_file_line() -> None:
    assert parse_line(AFTER_MOVE_PREFIX + "/w/a b [x].m4a\n") == FileDone("/w/a b [x].m4a")
    assert parse_line(AFTER_MOVE_PREFIX.rstrip()) == LogLine(AFTER_MOVE_PREFIX.rstrip())
    assert parse_line(AFTER_MOVE_PREFIX) == LogLine(AFTER_MOVE_PREFIX)


def test_line_endings_are_stripped() -> None:
    assert parse_line("[download] Destination: x\r\n").text == "[download] Destination: x"  # type: ignore[union-attr]


def test_long_lines_are_not_parsed() -> None:
    line = PROGRESS_PREFIX + json.dumps({"status": "downloading", "pad": "x" * MAX_LINE})
    ev = parse_line(line)
    assert ev == LogLine(line[:MAX_LINE])


def test_markers_only_at_line_start() -> None:
    line = "[youtube] title " + PROGRESS_PREFIX + '{"status": "finished"}'
    ev = parse_line(line)
    assert isinstance(ev, LogLine) and ev.stage is Stage.RESOLVING
