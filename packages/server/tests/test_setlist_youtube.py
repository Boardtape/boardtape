# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The YouTube chapters and description-timestamp provider (SET-3), with no network call."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest

from boardtape.builtin._skeleton import NoConfig
from boardtape.builtin.setlist_youtube import (
    PROVIDER,
    YouTubeChapters,
    chapters_candidate,
    description_candidate,
)
from boardtape.builtin.setlist_youtube.description import (
    MAX_ENTRIES,
    drop_track_numbers,
    parse_description,
)
from boardtape.builtin.source_youtube.metadata import metadata_from_info
from boardtape_sdk import (
    EntryKind,
    ImportPayload,
    InvalidSetlistError,
    JobContext,
    PluginContext,
    SourceChapter,
    SourceMetadata,
    TimingSource,
)
from boardtape_sdk.testing import FakeJobContext, FakePluginContext
from boardtape_sdk.testing.contracts import SetlistImporterContract

DESCRIPTION = """Recorded at a synthetic festival.

Tracklist:
0:00 Synthetic Artist - Intro
04:12 Placeholder Duo \u2013 Second Track [Synthetic Label]
1:02:03 ID - ID
[1:10:00] Closing Tune

Follow us at https://example.invalid/synthetic
"""

CHAPTERS = (
    SourceChapter(start_ms=0, end_ms=252_000, title="Synthetic Artist - Intro"),
    SourceChapter(start_ms=252_000, end_ms=3_723_000, title="Placeholder Duo - Second Track"),
    SourceChapter(start_ms=3_723_000, title="Closing Tune"),
)


def metadata(**changes: object) -> SourceMetadata:
    values: dict[str, object] = {
        "id": "SyntheticC3",
        "title": "Synthetic Artist - Closing Set",
        "description": DESCRIPTION,
        "chapters": CHAPTERS,
    }
    return SourceMetadata.model_validate(values | changes)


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


class TestYouTubeChaptersContract(SetlistImporterContract):
    requests: Requests

    def make_plugin_context(self, tmp_path: Path) -> FakePluginContext:
        type(self).requests = Requests()
        return FakePluginContext(http=self.requests.client())

    async def make_provider(self, tmp_path: Path, context: PluginContext) -> YouTubeChapters:
        return YouTubeChapters(NoConfig(), context)

    def sample_payloads(self) -> Sequence[ImportPayload]:
        return (
            ImportPayload(metadata=metadata()),
            ImportPayload(metadata=metadata(description=None)),
            ImportPayload(metadata=metadata(chapters=())),
        )

    def unreadable_payloads(self) -> Sequence[ImportPayload]:
        many = "\n".join(f"{i // 60}:{i % 60:02d} Track {i}" for i in range(MAX_ENTRIES + 1))
        return (ImportPayload(metadata=metadata(chapters=(), description=many)),)

    async def test_no_request_was_made(self, provider: YouTubeChapters, import_ctx: JobContext):
        """SET-3: everything comes from the stored metadata."""
        for payload in self.sample_payloads():
            await provider.import_(payload, import_ctx)
        assert self.requests.seen == []


# ---------------------------------------------------------------- what it accepts


@pytest.mark.parametrize(
    "payload",
    [
        ImportPayload(),
        ImportPayload(metadata=metadata(chapters=(), description=None)),
        ImportPayload(metadata=metadata(), content=b"0:00 Synthetic Artist - Intro"),
        ImportPayload(metadata=metadata(), data={"schema": "anything"}),
        ImportPayload(metadata=metadata(), url="https://example.invalid/setlist"),
    ],
    ids=["empty", "nothing to read", "a file", "a document", "an address"],
)
def test_it_accepts_only_metadata_with_something_to_read(payload: ImportPayload):
    """A file, document or address is another importer's, even beside the metadata."""
    assert YouTubeChapters(NoConfig(), FakePluginContext()).accepts(payload) is False


async def test_both_tracklists_come_back_chapters_first(tmp_path: Path):
    plugin = YouTubeChapters(NoConfig(), FakePluginContext())
    found = await plugin.import_(
        ImportPayload(metadata=metadata()), FakeJobContext(workdir=tmp_path)
    )
    assert [c.provider_ref for c in found] == ["SyntheticC3:chapters", "SyntheticC3:description"]
    assert {c.provider for c in found} == {PROVIDER}
    assert {c.title for c in found} == {"Synthetic Artist - Closing Set"}


# ---------------------------------------------------------------- the chapters


def test_chapters_become_entries_in_order():
    shuffled = metadata(chapters=(CHAPTERS[2], CHAPTERS[0], CHAPTERS[1]))
    candidate = chapters_candidate(shuffled)
    assert candidate is not None
    assert [(e.track.artist, e.track.title) for e in candidate.entries] == [
        ("Synthetic Artist", "Intro"),
        ("Placeholder Duo", "Second Track"),
        (None, "Closing Tune"),
    ]
    assert [(t.start_ms, t.source) for t in candidate.times] == [
        (0, TimingSource.PROVIDER),
        (252_000, TimingSource.PROVIDER),
        (3_723_000, TimingSource.PROVIDER),
    ]
    assert candidate.source_url is None  # it did not come from a page


def test_an_untitled_chapter_before_the_first_is_left_out():
    chapters = (SourceChapter(start_ms=0, end_ms=30_000, title="<Untitled Chapter 1>"), *CHAPTERS)
    candidate = chapters_candidate(metadata(chapters=chapters))
    assert candidate is not None
    assert [e.track.display for e in candidate.entries] == [
        "Synthetic Artist - Intro",
        "Placeholder Duo - Second Track",
        "Closing Tune",
    ]


def test_one_chapter_is_not_a_tracklist():
    assert chapters_candidate(metadata(chapters=CHAPTERS[:1])) is None
    assert chapters_candidate(metadata(chapters=())) is None


def test_too_many_chapters_are_refused():
    chapters = tuple(
        SourceChapter(start_ms=i * 1000, title=f"Track {i}") for i in range(MAX_ENTRIES + 1)
    )
    with pytest.raises(InvalidSetlistError):
        chapters_candidate(metadata(chapters=chapters))


# ---------------------------------------------------------------- the description


def test_a_description_s_timestamps_become_entries():
    candidate = description_candidate(metadata())
    assert candidate is not None
    entries = [(e.kind, e.track.artist, e.track.title) for e in candidate.entries]
    assert entries == [
        (EntryKind.TRACK, "Synthetic Artist", "Intro"),
        (EntryKind.TRACK, "Placeholder Duo", "Second Track [Synthetic Label]"),
        (EntryKind.ID, None, None),
        (EntryKind.TRACK, None, "Closing Tune"),
    ]
    assert [(t.start_ms, t.raw, t.source) for t in candidate.times] == [
        (0, "0:00", TimingSource.PARSED),
        (252_000, "04:12", TimingSource.PARSED),
        (3_723_000, "1:02:03", TimingSource.PARSED),
        (4_200_000, "1:10:00", TimingSource.PARSED),
    ]


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("1. 0:00 First\n2. 3:30 Second", [(0, "First"), (210_000, "Second")]),
        ("0:00 - First\n3:30 | Second", [(0, "First"), (210_000, "Second")]),
        ("(0:00) First\n(62:33) Second", [(0, "First"), (3_753_000, "Second")]),
        ("First 0:00\nSecond (3:30)", [(0, "First"), (210_000, "Second")]),
        ("First - 0:00\nSecond - 3:30", [(0, "First"), (210_000, "Second")]),
    ],
    ids=["numbered", "separators", "brackets and overflow minutes", "trailing", "trailing dash"],
)
def test_common_timestamp_layouts_are_read(description: str, expected: list[tuple[int, str]]):
    found = parse_description(description)
    assert found is not None
    entries, times = found
    assert [(t.start_ms, e.track.title) for e, t in zip(entries, times, strict=True)] == expected


@pytest.mark.parametrize(
    "description",
    [
        "",
        "No tracklist here.",
        "Doors at 20:00, see you there.",
        "0:00 Only one line",
        "0:00 First\n0:00 Second",
        "0:00 Part one\n5:00 First\n0:00 Part two\n4:00 Second",
        "0:00 First\n99:99 Second",
    ],
    ids=["empty", "no times", "a time in a sentence", "one line", "no gap", "two lists", "bad"],
)
def test_a_description_without_a_tracklist_gives_none(description: str):
    assert parse_description(description) is None
    assert description_candidate(metadata(description=description)) is None


# ---------------------------------------------------------- track numbers (#449, #496)

NUMBERED = Path(__file__).parent / "fixtures" / "ytdlp" / "numbered_chapters.info.json"


def recorded_numbered() -> SourceMetadata:
    """The recorded yt-dlp document of a set whose chapters and description are numbered."""
    return metadata_from_info(json.loads(NUMBERED.read_text("utf-8")))


def test_a_numbered_set_s_chapters_lose_their_track_numbers():
    """#449: ``1. Artist - Title`` gives the artist ``Artist``, not ``1. Artist``."""
    candidate = chapters_candidate(recorded_numbered())
    assert candidate is not None
    assert [(e.kind, e.track.artist, e.track.title) for e in candidate.entries] == [
        (EntryKind.TRACK, None, "Intro"),
        (EntryKind.TRACK, "Synthetic One", "First Tune"),
        (EntryKind.TRACK, "Synthetic Two", "Second Tune"),
        (EntryKind.TRACK, "4 Example Strings", "Third Tune"),
        (EntryKind.ID, None, None),
    ]
    assert [t.start_ms for t in candidate.times] == [0, 60_000, 300_000, 600_000, 900_000]


def test_a_numbered_set_s_description_loses_its_track_numbers():
    candidate = description_candidate(recorded_numbered())
    assert candidate is not None
    assert [(e.kind, e.track.artist, e.track.title) for e in candidate.entries] == [
        (EntryKind.TRACK, "Synthetic One", "First Tune"),
        (EntryKind.TRACK, "Synthetic Two", "Second Tune"),
        (EntryKind.TRACK, "4 Example Strings", "Third Tune"),
        (EntryKind.ID, None, None),
    ]


@pytest.mark.parametrize(
    ("texts", "expected"),
    [
        (["1. A - B", "2. C - D"], ["A - B", "C - D"]),
        (["01. A - B", "02. C - D"], ["A - B", "C - D"]),
        (["1) A - B", "2) C - D"], ["A - B", "C - D"]),
        (["1 - A - B", "2 \u2013 C - D"], ["A - B", "C - D"]),
        (["Intro", "11. A - B", "12. C - D"], ["Intro", "A - B", "C - D"]),
        (["1. A - B", "Interlude", "2. C - D"], ["A - B", "Interlude", "C - D"]),
        (["1. A - B", "2. C - D", "4. E - F"], ["A - B", "C - D", "E - F"]),
        (
            [f"{n}. A{n} - B" for n in (1, 2, 3, 4, 6, 7, 9, 10)],
            [f"A{n} - B" for n in (1, 2, 3, 4, 6, 7, 9, 10)],
        ),
    ],
    ids=[
        "dot",
        "zero-padded",
        "bracket",
        "dash",
        "an intro first",
        "an entry between",
        "half the steps by one",
        "two numbers skipped",
    ],
)
def test_a_list_s_track_numbers_are_dropped(texts: list[str], expected: list[str]):
    assert drop_track_numbers(texts) == expected


@pytest.mark.parametrize(
    "texts",
    [
        ["4 Example Strings - A", "5 Example Strings - B"],
        ["311 - First", "Other Artist - Second"],
        ["1. A - B", "Other - C"],
        ["1. A - B", "3. C - D"],
        ["2. A - B", "1. C - D"],
        ["1.5 Mix - A", "2.5 Mix - B"],
        ["311 - First", "702 - Second"],
        ["1. A - B", "2. C - D", "5. E - F", "9. G - H"],
        ["1. A - B", "2. C - D", "2. E - F"],
        ["1. A - B", "2. C - D", "3. E - F", "1. G - H"],
    ],
    ids=[
        "no punctuation",
        "one number",
        "one numbered",
        "a gap",
        "counting down",
        "decimals",
        "names that go up",
        "mostly gaps",
        "a repeated number",
        "starting again",
    ],
)
def test_names_that_start_with_a_number_are_kept(texts: list[str]):
    assert drop_track_numbers(texts) == texts
