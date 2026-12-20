# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The manual setlist provider: a tracklist file in CUE format (ING-14), with no network call.

The round trip: every golden CUE sheet (``golden/*.cue``, rendered from the
JSON fixtures by ``test_render.py``) reads back as a tracklist that plans and
renders to the same sheet, less its ``REM SKIPPED`` lines, and to the same
MP4 chapters. A sheet for a tracklist with no usable times (SET-8) reads back
as its rows, and renders to the same sheet. All data is synthetic.
"""

from __future__ import annotations

import codecs
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest

from boardtape.builtin._skeleton import NoConfig
from boardtape.builtin.setlist_1001tl import TracklistImporter
from boardtape.builtin.setlist_1001tl.parser import load_tracklist
from boardtape.builtin.setlist_manual import PROVIDER, ManualImporter
from boardtape.builtin.setlist_manual.cue import (
    MAX_BYTES,
    MAX_GROUP_ROWS,
    MAX_TEXT_CHARS,
    MAX_TRACKS,
    CueSheetError,
    parse_cue,
)
from boardtape.chapters.planner import ChapterPlan, group_entries, plan_chapters
from boardtape.chapters.timecode import (
    MAX_TIMESTAMP_SECONDS,
    TimecodeError,
    format_cue_time,
    format_hms,
    parse_cue_time,
    to_frames,
)
from boardtape.renditions.cue import CueHeader, cue_quote, render_cue
from boardtape_sdk import (
    EntryTime,
    ImportPayload,
    InvalidSetlistError,
    JobContext,
    SetlistCandidate,
    SetlistEntry,
    SourceRef,
    TrackRef,
)
from boardtape_sdk.testing import FakeJobContext, FakePluginContext
from boardtape_sdk.testing.contracts import SetlistImporterContract

HERE = Path(__file__).parent
GOLDEN = HERE / "golden"
TRACKLISTS = HERE / "fixtures" / "tracklists"

#: The golden sheets, with the duration and track cap ``test_render.py`` renders them with.
GOLDEN_CASES = [
    ("long_set", 10020, 99),
    ("mashups", 4300, 99),
    ("missing", 1800, 99),
    ("unicode", 3000, 99),
    ("over_99", 7500, 0),
]

#: A sheet as a person or a CUE tool writes it, not as Boardtape renders one.
SHEET = """\ufeffREM GENRE Electronic
REM DATE 2026
PERFORMER "DJ Synthetic"
TITLE "Synthetic Warehouse Night"
FILE "synthetic-night.flac" WAVE
  TRACK 01 AUDIO
    TITLE "Opening Pad"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    PERFORMER "Placeholder Duo"
    TITLE "Second Track"
    ISRC ZZSYN2600001
    INDEX 00 04:10:00
    INDEX 01 04:12:30
  track 03 audio
    performer "Synthetic Artist"
    title "No Time Given"
  TRACK 04 AUDIO
    PERFORMER Unquoted
    TITLE "A "Quoted" Word"
    INDEX 01 07:65:00
  TRACK 05 AUDIO
    PERFORMER "Synthetic Artist"
    TITLE "Closing Tune"
    INDEX 01 75:00:74
"""


def sheet_bytes(text: str = SHEET, *, newline: str = "\n", encoding: str = "utf-8") -> bytes:
    return text.replace("\n", newline).encode(encoding)


def payload(content: bytes, **fields: object) -> ImportPayload:
    return ImportPayload.model_validate({"content": content, **fields})


def importer() -> ManualImporter:
    return ManualImporter(NoConfig(), FakePluginContext())


def minimal(*tracks: str, header: str = "") -> bytes:
    """A sheet with one FILE and the given track blocks."""
    return (header + 'FILE "synthetic.wav" WAVE\n' + "".join(tracks)).encode()


def track(number: int, title: str = "Synthetic Title", index: str | None = "00:00:00") -> str:
    lines = f'  TRACK {number:02d} AUDIO\n    TITLE "{title}"\n'
    return lines + (f"    INDEX 01 {index}\n" if index is not None else "")


class Requests:
    """An HTTP transport that records every request and answers none."""

    def __init__(self) -> None:
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        raise AssertionError(f"the provider made a request: {request.url}")

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))


# ---------------------------------------------------------------- the contract


class TestManualImporterContract(SetlistImporterContract):
    requests: Requests

    async def make_provider(self, tmp_path: Path) -> ManualImporter:
        type(self).requests = Requests()
        return ManualImporter(NoConfig(), FakePluginContext(http=self.requests.client()))

    def make_job_context(self, tmp_path: Path) -> JobContext:
        workdir = tmp_path / "job"
        workdir.mkdir(exist_ok=True)
        return FakeJobContext(workdir=workdir, http=self.requests.client())

    def sample_payloads(self) -> Sequence[ImportPayload]:
        return (
            payload(sheet_bytes(), filename="synthetic-night.cue"),
            payload(sheet_bytes(), media_type="application/x-cue"),
            payload(sheet_bytes(newline="\r\n")),  # no name: found by its TRACK lines
            payload(sheet_bytes().removeprefix(codecs.BOM_UTF8), filename="x.cue"),
            payload(codecs.BOM_UTF16_LE + SHEET.lstrip("\ufeff").encode("utf-16-le")),
            payload(SHEET.lstrip("\ufeff").replace("Second", "Caf\u00e9").encode("cp1252")),
            payload((GOLDEN / "mashups.cue").read_bytes(), filename="mashups.cue"),
        )

    def unreadable_payloads(self) -> Sequence[ImportPayload]:
        return (
            payload(b"REM only a remark\n", filename="empty.cue"),
            payload(b"\x00\x01\x02 binary", filename="binary.cue"),
            payload(minimal(track(1)) + b'FILE "second.wav" WAVE\n' + track(2).encode()),
            payload(minimal(*(track(i + 1) for i in range(MAX_TRACKS + 1)))),
            payload(b" " * (MAX_BYTES + 1), filename="huge.cue"),
        )

    async def test_no_request_was_made(self, provider: ManualImporter, import_ctx: JobContext):
        for item in self.sample_payloads():
            await provider.import_(item, import_ctx)
        assert self.requests.seen == []


# ---------------------------------------------------------------- what it accepts


@pytest.mark.parametrize(
    "item",
    [
        ImportPayload(),
        ImportPayload(filename="named.cue"),
        payload(b"Just some notes, with no track in them.\n"),
        payload((TRACKLISTS / "short_set.json").read_bytes()),
        payload((TRACKLISTS / "short_set.json").read_bytes(), filename="short_set.cue"),
        payload(b'  \n[{"TRACK 01 AUDIO": 1}]', filename="list.cue"),
        ImportPayload(data={"schema": "superset.tracklist/1"}, filename="doc.cue"),
        payload(b"TRACK 01 AUDIO\n" + b" " * MAX_BYTES),  # too large to sniff
    ],
    ids=[
        "empty",
        "a name and no file",
        "text without TRACK",
        "a JSON export",
        "a JSON export named .cue",
        "JSON named .cue",
        "a document",
        "oversized without a name",
    ],
)
def test_it_does_not_accept(item: ImportPayload):
    assert importer().accepts(item) is False


def test_cue_and_json_have_one_importer_each():
    """The two first-party importers never both accept one file."""
    tracklists = TracklistImporter(NoConfig(), FakePluginContext())
    for case, *_ in GOLDEN_CASES:
        cue = payload((GOLDEN / f"{case}.cue").read_bytes())
        doc = payload((TRACKLISTS / f"{case}.json").read_bytes())
        assert (importer().accepts(cue), tracklists.accepts(cue)) == (True, False)
        assert (importer().accepts(doc), tracklists.accepts(doc)) == (False, True)


async def test_a_refusal_says_which_rule_the_sheet_broke(tmp_path: Path):
    item = payload(minimal(track(1)) + b'FILE "second.wav" WAVE\n', filename="two.cue")
    with pytest.raises(InvalidSetlistError) as info:
        await importer().import_(item, FakeJobContext(workdir=tmp_path))
    assert "second audio file" in info.value.message
    assert info.value.hint == "Import a sheet with one FILE line, for the whole recording."
    assert info.value.code == "setlist.invalid"


# ---------------------------------------------------------------- reading a sheet


def test_a_hand_written_sheet_reads_as_a_tracklist():
    found = parse_cue(sheet_bytes())
    assert found.provider == PROVIDER
    assert (found.title, found.performer) == ("Synthetic Warehouse Night", "DJ Synthetic")
    assert found.recording is None and found.source_url is None
    assert [(e.position, e.number, e.track.artist, e.track.title) for e in found.entries] == [
        (0, "01", "DJ Synthetic", "Opening Pad"),  # no PERFORMER: the sheet's
        (1, "02", "Placeholder Duo", "Second Track"),
        (2, "03", "Synthetic Artist", "No Time Given"),
        (3, "04", "Unquoted", 'A "Quoted" Word'),  # the first quote to the last
        (4, "05", "Synthetic Artist", "Closing Tune"),
    ]
    assert found.entries[1].track.isrc == "ZZSYN2600001"
    assert [(t.position, t.start_ms, t.raw) for t in found.times] == [
        (0, 0, "00:00:00"),
        (1, 252_400, "04:12:30"),  # INDEX 01, not the INDEX 00 pregap
        (3, None, "07:65:00"),  # kept, so the preview can say why it is skipped
        (4, 4_500_987, "75:00:74"),
    ]


def test_a_sheet_reads_the_same_in_every_encoding_and_line_ending():
    expected = parse_cue(sheet_bytes())
    text = SHEET.lstrip("\ufeff")
    for data in (
        text.encode(),
        sheet_bytes(newline="\r\n"),
        sheet_bytes(newline="\r"),
        codecs.BOM_UTF16_LE + text.encode("utf-16-le"),
        codecs.BOM_UTF16_BE + text.encode("utf-16-be"),
        text.encode("cp1252"),
    ):
        assert parse_cue(data) == expected


def test_windows_1252_is_read_when_the_sheet_is_not_utf8():
    data = minimal(track(1, "Caf\u00e9 \u2013 Synthetic")).decode().encode("cp1252")
    assert parse_cue(data).entries[0].track.title == "Caf\u00e9 \u2013 Synthetic"


def test_boardtape_s_own_header_names_the_recording_and_the_page():
    found = parse_cue((GOLDEN / "mashups.cue").read_bytes())
    assert found.recording == SourceRef(source="youtube", id="SyntheticB2")
    assert found.source_url == (
        "https://www.1001tracklists.com/tracklist/synthetic/syntheticb2.html"
    )
    assert (found.performer, found.title) == ("DJ Mashup Placeholder", "Synthetic Mashup Hour")


def test_a_link_that_is_not_http_is_dropped():
    header = 'REM TRACKLIST_URL "javascript:alert(1)"\nREM SOURCE "youtube"\n'
    found = parse_cue(minimal(track(1), header=header))
    assert found.source_url is None
    assert found.recording is None  # a source with no id names nothing


def test_the_renderer_s_placeholder_names_no_artist():
    data = minimal(
        '  TRACK 01 AUDIO\n    PERFORMER "Unknown Artist"\n    TITLE "Intro"\n'
        "    INDEX 01 00:00:00\n",
        header='PERFORMER "DJ Synthetic"\n',
    )
    [entry] = parse_cue(data).entries
    assert entry.track.artist is None  # not the sheet's performer either


def test_original_start_is_the_time_the_tracklist_gave():
    data = minimal(
        '  TRACK 01 AUDIO\n    TITLE "Late Start"\n    REM ORIGINAL_START 0:00:30\n'
        "    INDEX 01 00:00:00\n"
    )
    [time] = parse_cue(data).times
    assert (time.start_ms, time.raw) == (30_000, "0:00:30")


def test_an_original_start_that_cannot_be_read_falls_back_to_the_index():
    data = minimal(
        '  TRACK 01 AUDIO\n    TITLE "Odd"\n    REM ORIGINAL_START soon\n    INDEX 01 00:01:00\n'
    )
    [time] = parse_cue(data).times
    assert (time.start_ms, time.raw) == (1_000, "00:01:00")


def test_a_track_with_no_index_has_no_time():
    found = parse_cue(minimal(track(1, index=None), track(2, index=None)))
    assert len(found.entries) == 2 and found.times == ()


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"REM nothing else\n", "no TRACK lines"),
        (minimal("  TRACK AUDIO\n"), "Line 2: TRACK needs a number"),
        (b'FILE "x.wav" WAVE\nINDEX 01 00:00:00\n', "Line 2: INDEX comes before"),
        (minimal("  TRACK 01 AUDIO\n    INDEX 01\n"), "Line 3: INDEX needs a number and a time"),
        (minimal(track(1) + "    INDEX 01 00:01:00\n"), "a second INDEX 01"),
        (minimal(track(1)) + b'FILE "b.wav" WAVE\n', "second audio file"),
        (b"\xff\xfe\x00\xd8", "not text"),
        (b"TRACK 01 AUDIO\x00\n", "not text"),
    ],
    ids=[
        "no tracks",
        "bad TRACK",
        "INDEX first",
        "bad INDEX",
        "two INDEX 01",
        "two files",
        "bad UTF-16",
        "a NUL",
    ],
)
def test_a_broken_sheet_is_refused(data: bytes, message: str):
    with pytest.raises(CueSheetError, match=message):
        parse_cue(data)


def test_the_limits_hold():
    with pytest.raises(CueSheetError, match="limit is 2,097,152 bytes"):
        parse_cue(b" " * (MAX_BYTES + 1))
    with pytest.raises(CueSheetError, match="more than 1,000 tracks"):
        parse_cue(minimal(*(track(i + 1) for i in range(MAX_TRACKS + 1))))
    parse_cue(minimal(*(track(i + 1, index=None) for i in range(MAX_TRACKS))))
    with pytest.raises(CueSheetError, match="Line 3: the title is 1,001 characters"):
        parse_cue(minimal(track(1, "x" * (MAX_TEXT_CHARS + 1))))
    with pytest.raises(CueSheetError, match="more than 33 tracks start at the same time"):
        parse_cue(minimal(*(track(i + 1) for i in range(MAX_GROUP_ROWS + 1))))
    parse_cue(minimal(*(track(i + 1) for i in range(MAX_GROUP_ROWS)), track(99, index="00:01:00")))


# ---------------------------------------------------------------- the round trip


def plan_of(candidate: SetlistCandidate, duration: float, max_tracks: int) -> ChapterPlan:
    return plan_chapters(group_entries(candidate.entries, candidate.times), duration, max_tracks)


def rendered(candidate: SetlistCandidate, plan: ChapterPlan) -> str:
    """The sheet as ``test_render.py`` renders the goldens."""
    assert candidate.recording is not None
    header = CueHeader(
        performer=candidate.performer or "Synthetic Uploader",
        title=candidate.title or "",
        source=candidate.recording.source,
        source_id=candidate.recording.id,
        tracklist_url=candidate.source_url or "",
        generator="boardtape",
    )
    return render_cue(plan, header, f"Synthetic_Set [{candidate.recording.id}].m4a")


@pytest.mark.parametrize(("case", "duration", "max_tracks"), GOLDEN_CASES)
def test_a_golden_sheet_reads_back_as_the_sheet_it_was(case: str, duration: int, max_tracks: int):
    golden = (GOLDEN / f"{case}.cue").read_text("utf-8")
    found = parse_cue(golden.encode())
    again = rendered(found, plan_of(found, duration, max_tracks))
    kept = [line for line in golden.splitlines() if not line.lstrip().startswith("REM SKIPPED")]
    assert again.splitlines() == kept


@pytest.mark.parametrize(("case", "duration", "max_tracks"), GOLDEN_CASES)
def test_a_golden_sheet_gives_the_chapters_its_tracklist_gave(
    case: str, duration: int, max_tracks: int
):
    original = plan_of(load_tracklist(TRACKLISTS / f"{case}.json"), duration, max_tracks)
    read = plan_of(parse_cue((GOLDEN / f"{case}.cue").read_bytes()), duration, max_tracks)
    # CUE cannot hold a double quote: the renderer writes ' in its place (cue_quote).
    assert [(to_frames(c.start), to_frames(c.end), c.title) for c in read.chapters()] == [
        (to_frames(c.start), to_frames(c.end), cue_quote(c.title)) for c in original.chapters()
    ]
    assert [(t.number, t.credited, format_hms(t.original)) for t in read.tracks] == [
        (t.number, t.credited, format_hms(t.original)) for t in original.tracks
    ]


#: An untimed tracklist's rows: an artist and a title, a title alone, a title
#: holding the separator, and a row that names nothing.
UNTIMED_ROWS = (
    TrackRef(artist="Synthetic One", title="Opener"),
    TrackRef(title="Synthetic Interlude"),
    TrackRef(artist="Synthetic Two", title="Closer - Extended Mix"),
    TrackRef(title="ID"),
)


def untimed(*rows: TrackRef, times: Sequence[EntryTime] = ()) -> SetlistCandidate:
    return SetlistCandidate(
        provider="synthetic",
        title="Closing Set",
        performer="Synthetic Artist",
        recording=SourceRef(source="youtube", id="SyntheticU1"),
        entries=tuple(SetlistEntry(position=i, track=row) for i, row in enumerate(rows)),
        times=tuple(times),
    )


def published(candidate: SetlistCandidate) -> str:
    """The sheet as publishing renders it: a plan with no tracks is allowed (SET-8)."""
    plan = plan_chapters(group_entries(candidate.entries, candidate.times), 1800, allow_empty=True)
    return rendered(candidate, plan)


def test_an_untimed_sheet_reads_back_as_its_rows():
    sheet = published(untimed(*UNTIMED_ROWS))
    assert "    REM WHOLE_RECORDING" in sheet.splitlines()
    found = parse_cue(sheet.encode())
    assert [entry.track for entry in found.entries] == list(UNTIMED_ROWS)
    assert found.times == ()
    assert (found.title, found.performer) == ("Closing Set", "Synthetic Artist")
    assert found.recording == SourceRef(source="youtube", id="SyntheticU1")


def test_an_untimed_sheet_plans_and_renders_to_the_same_sheet():
    sheet = published(untimed(*UNTIMED_ROWS))
    found = parse_cue(sheet.encode())
    with pytest.raises(ValueError, match="no usable timestamps"):
        plan_of(found, 1800, 99)
    plan = plan_chapters(group_entries(found.entries, found.times), 1800, allow_empty=True)
    assert plan.chapters() == []
    assert published(found) == sheet


def test_an_untimed_sheet_s_rows_come_back_without_the_times_they_could_not_use():
    rows = UNTIMED_ROWS[:2]
    times = [
        EntryTime(position=0, start_ms=None, raw="?"),
        EntryTime(position=1, start_ms=3_600_000),
    ]
    sheet = published(untimed(*rows, times=times))
    assert "(unparseable timestamp '?')" in sheet and "(beyond end 1:00:00 >= 0:30:00)" in sheet
    found = parse_cue(sheet.encode())
    assert [entry.track for entry in found.entries] == list(rows) and found.times == ()


def test_the_mark_is_only_read_on_a_sheet_s_only_track():
    marked = "  TRACK 01 AUDIO\n    REM WHOLE_RECORDING\n    INDEX 01 00:00:00\n"
    skipped = '    REM SKIPPED "Synthetic One - Opener" (no timestamp)\n'
    found = parse_cue(minimal(marked + skipped, track(2, "Timed", "01:00:00")))
    assert [entry.track.title for entry in found.entries] == [None, "Timed"]
    assert len(found.times) == 2


def test_a_marked_track_with_no_rows_is_refused():
    with pytest.raises(CueSheetError, match="Line 2: the track for the whole recording lists no"):
        parse_cue(minimal("  TRACK 01 AUDIO\n    REM WHOLE_RECORDING\n    INDEX 01 00:00:00\n"))


def test_a_marked_track_s_rows_keep_the_limits():
    head = "  TRACK 01 AUDIO\n    REM WHOLE_RECORDING\n    INDEX 01 00:00:00\n"
    long_title = f'    REM SKIPPED "Synthetic - {"x" * (MAX_TEXT_CHARS + 1)}" (no timestamp)\n'
    with pytest.raises(CueSheetError, match="Line 5: the title is 1,001 characters long"):
        parse_cue(minimal(head + long_title))
    rows = '    REM SKIPPED "Synthetic Row" (no timestamp)\n' * (MAX_TRACKS + 1)
    with pytest.raises(CueSheetError, match="more than 1,000 rows"):
        parse_cue(minimal(head + rows))
    found = parse_cue(minimal(head + "    REM SKIPPED Unquoted Row (no timestamp)\n"))
    assert found.entries[0].track == TrackRef(title="Unquoted Row (no timestamp)")


# ---------------------------------------------------------------- CUE times


@pytest.mark.parametrize(
    ("text", "frames"),
    [
        ("00:00:00", 0),
        ("00:01:00", 75),
        ("00:00:74", 74),
        ("04:12:30", (4 * 60 + 12) * 75 + 30),
        ("143:12:00", (143 * 60 + 12) * 75),
        (" 01:02:03 ", (62 * 75) + 3),
    ],
)
def test_parse_cue_time(text: str, frames: int):
    assert parse_cue_time(text) == frames


@pytest.mark.parametrize(
    "text",
    ["", "1:2:3", "00:60:00", "00:00:75", "00:00", "0:00:00:00", "-1:00:00", "a:00:00", "9" * 40],
)
def test_parse_cue_time_refuses_what_is_not_a_cue_time(text: str):
    with pytest.raises(TimecodeError):
        parse_cue_time(text)


def test_parse_cue_time_is_bounded_and_inverts_format_cue_time():
    limit = MAX_TIMESTAMP_SECONDS * 75
    assert parse_cue_time(format_cue_time(MAX_TIMESTAMP_SECONDS)) == limit
    with pytest.raises(TimecodeError, match="beyond 1000 hours"):
        parse_cue_time(format_cue_time(MAX_TIMESTAMP_SECONDS + 1))
    for frames in (*range(0, 4 * 75), 75 * 3600 - 1, 75 * 7200 + 37):
        assert parse_cue_time(format_cue_time(frames / 75)) == frames
