# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import json
from pathlib import Path

import pytest

from boardtape.builtin._skeleton import NoConfig
from boardtape.builtin.setlist_1001tl import TracklistImporter
from boardtape.builtin.setlist_1001tl import parser as tl
from boardtape.builtin.setlist_1001tl.parser import (
    TracklistError,
    load_tracklist,
    parse_bytes,
    parse_tracklist,
)
from boardtape_sdk import ImportPayload, PluginError
from boardtape_sdk.testing import FakeJobContext, FakePluginContext

HERE = Path(__file__).parent
TRACKLISTS = HERE / "fixtures" / "tracklists"
GOLDEN = HERE / "golden"


def _yid(candidate):
    assert candidate.recording is not None
    return candidate.recording.id


def _doc(**overrides):
    base = {
        "schema": "superset.tracklist/1",
        "youtube_id": "SyntheticZ9",
        "tracks": [{"number": "01", "artist": "A", "title": "B", "timestamp": "0:00"}],
    }
    base.update(overrides)
    return base


def _new(**overrides):
    """A ``boardtape.tracklist/1`` document, which names its recording in ``media``."""
    base = {
        "schema": "boardtape.tracklist/1",
        "media": [{"source": "youtube", "id": "SyntheticZ9"}],
        "tracks": [{"number": "01", "artist": "A", "title": "B", "timestamp": "0:00"}],
    }
    base.update(overrides)
    return base


def test_load_unicode_fixture_is_nfc_and_clean():
    t = load_tracklist(TRACKLISTS / "unicode.json")
    first = t.entries[0].track
    assert first.artist == "Zoë Ångström"  # NFD input composed to NFC
    assert first.artist.encode() == "Zoë Ångström".encode()
    assert t.entries[5].track.title == "Rüzgâr Edit"  # zero-width space removed
    assert t.entries[6].track.title == "Señor Tab Newline"  # control chars -> spaces
    assert t.entries[3].parent_position is not None
    assert t.performer == "DJ Zoë Ångström"


def test_number_w_slash_sets_is_with():
    t = parse_tracklist(
        _doc(
            tracks=[
                {"number": "01", "artist": "A", "title": "B", "timestamp": "0:00"},
                {"number": "W/", "is_with": False, "artist": "C", "title": "D"},
            ]
        )
    )
    assert t.entries[1].parent_position == 0


@pytest.mark.parametrize(
    ("override", "msg"),
    [
        ({"schema": "other/1"}, "schema"),
        ({"youtube_id": "short"}, "youtube_id"),
        ({"youtube_id": "has space!!"}, "youtube_id"),
        ({"tracks": []}, "non-empty"),
        ({"tracks": "nope"}, "non-empty"),
        ({"tracks": ["x"]}, r"tracks\[0\]"),
        ({"tracks": [{"artist": {"nested": 1}}]}, r"tracks\[0\]"),
        ({"dj": ["list"]}, "header"),
    ],
)
def test_parse_rejects(override, msg):
    with pytest.raises(TracklistError, match=msg):
        parse_tracklist(_doc(**override))


def test_parse_rejects_non_object():
    with pytest.raises(TracklistError):
        parse_tracklist([1, 2])


def test_numeric_timestamp_kept_as_text():
    t = parse_tracklist(_doc(tracks=[{"artist": "A", "title": "B", "timestamp": 90}]))
    assert t.times[0].raw == "90"
    assert t.times[0].start_ms == 90_000


def test_filename_must_match_id(tmp_path: Path):
    p = tmp_path / "OtherIdXXXX.json"
    p.write_text(json.dumps(_doc()), encoding="utf-8")
    with pytest.raises(TracklistError, match="does not match"):
        load_tracklist(p)


def test_free_filename_allowed(tmp_path: Path):
    p = tmp_path / "my export.json"
    p.write_text(json.dumps(_doc()), encoding="utf-8")
    assert _yid(load_tracklist(p)) == "SyntheticZ9"


def test_bom_accepted(tmp_path: Path):
    p = tmp_path / "SyntheticZ9.json"
    p.write_bytes(b"\xef\xbb\xbf" + json.dumps(_doc()).encode())
    assert _yid(load_tracklist(p)) == "SyntheticZ9"


def test_invalid_json_and_encoding(tmp_path: Path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(TracklistError, match="not valid JSON"):
        load_tracklist(bad)
    latin = tmp_path / "latin.json"
    latin.write_bytes(b'{"x": "\xe9"}')
    with pytest.raises(TracklistError, match="UTF-8"):
        load_tracklist(latin)


def test_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tl, "MAX_BYTES", 10)
    p = tmp_path / "big.json"
    p.write_text(json.dumps(_doc()), encoding="utf-8")
    with pytest.raises(TracklistError, match="limit"):
        load_tracklist(p)


def test_all_fixtures_load():
    for path in sorted(TRACKLISTS.glob("*.json")):
        assert load_tracklist(path).entries


def test_maps_rows_to_entries_and_times():
    t = load_tracklist(TRACKLISTS / "mashups.json")
    assert t.provider == "1001tracklists"
    assert t.recording is not None and t.recording.source == "youtube"
    heads = [e.position for e in t.entries if e.parent_position is None]
    for e in t.entries:
        if e.parent_position is not None:
            assert e.parent_position in heads and e.parent_position < e.position
    assert all(time.position in {e.position for e in t.entries} for time in t.times)


def test_unparseable_kept_raw_and_missing_markers_dropped():
    t = parse_tracklist(
        _doc(
            tracks=[
                {"artist": "A", "title": "B", "timestamp": "0:00"},
                {"artist": "C", "title": "D", "timestamp": "[?]"},
                {"artist": "E", "title": "F", "timestamp": "soon-ish"},
            ]
        )
    )
    assert [(x.position, x.start_ms, x.raw) for x in t.times] == [
        (0, 0, "0:00"),
        (2, None, "soon-ish"),
    ]


def test_parse_bytes_size_limit(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tl, "MAX_BYTES", 10)
    with pytest.raises(TracklistError, match="limit"):
        parse_bytes(json.dumps(_doc()).encode())


DEEP = (
    b'{"schema":"superset.tracklist/1","youtube_id":"SyntheticZ9","tracks":'
    + b"[" * 200_000
    + b"]" * 200_000
    + b"}"
)


def test_deeply_nested_json_is_a_tracklist_error():
    assert len(DEEP) < tl.MAX_BYTES
    with pytest.raises(TracklistError, match="nested too deeply"):
        parse_bytes(DEEP)


async def test_deeply_nested_json_is_not_accepted_or_imported(tmp_path: Path):
    plugin = TracklistImporter(NoConfig(), FakePluginContext())
    assert plugin.accepts(ImportPayload(content=DEEP)) is False
    with pytest.raises(PluginError) as err:
        await plugin.import_(ImportPayload(content=DEEP), FakeJobContext(workdir=tmp_path))
    assert err.value.code == "setlist.invalid"


async def test_importer_plugin(tmp_path: Path):
    plugin = TracklistImporter(NoConfig(), FakePluginContext())
    raw = (TRACKLISTS / "short_set.json").read_bytes()
    payload = ImportPayload(filename="short_set.json", content=raw)
    assert plugin.accepts(payload)
    assert not plugin.accepts(ImportPayload(content=b"{}"))
    assert not plugin.accepts(ImportPayload(content=b"not json"))
    (candidate,) = await plugin.import_(payload, FakeJobContext(workdir=tmp_path))
    assert candidate.entries
    with pytest.raises(PluginError) as err:
        await plugin.import_(ImportPayload(data={"schema": "other/1"}), FakeJobContext(tmp_path))
    assert err.value.code == "setlist.invalid"


@pytest.mark.parametrize(
    "bad", ["SyntheticZ9\n", "SyntheticZ9\r\n", "\nSyntheticZ9", "SyntheticZ9 "]
)
def test_youtube_id_must_match_exactly(bad: str):
    with pytest.raises(TracklistError, match="youtube_id"):
        parse_tracklist(_doc(youtube_id=bad))


def test_file_name_check_uses_a_full_match(tmp_path: Path):
    # "SyntheticZ9\n.json": "$" would match before the newline and compare ids
    assert tl.YOUTUBE_ID_RE.fullmatch("SyntheticZ9\n") is None
    p = tmp_path / "SyntheticZ9\n.json"
    p.write_text(json.dumps(_doc()), encoding="utf-8")
    assert _yid(load_tracklist(p)) == "SyntheticZ9"  # a free-form name, not an id


@pytest.mark.parametrize("value", ["false", "true", 0, 1, [], {}])
def test_is_with_must_be_a_boolean(value):
    doc = _doc(
        tracks=[
            {"number": "01", "artist": "A", "title": "B"},
            {"number": "02", "is_with": value, "artist": "C", "title": "D"},
        ]
    )
    with pytest.raises(TracklistError, match=r"tracks\[1\]: is_with"):
        parse_tracklist(doc)


@pytest.mark.parametrize(("value", "parent"), [(True, 0), (False, None), (None, None)])
def test_is_with_booleans(value, parent):
    t = parse_tracklist(
        _doc(
            tracks=[
                {"number": "01", "artist": "A", "title": "B"},
                {"number": "02", "is_with": value, "artist": "C", "title": "D"},
            ]
        )
    )
    assert t.entries[1].parent_position == parent


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        "data:text/html,x",
        "file:///etc/passwd",
        "//www.1001tracklists.com/tracklist/x.html",
        "www.1001tracklists.com/tracklist/x.html",
        "https://",
    ],
)
def test_source_url_must_be_http(url: str):
    with pytest.raises(TracklistError, match="header: source_url"):
        parse_tracklist(_doc(source_url=url))


@pytest.mark.parametrize(
    "url", ["https://www.1001tracklists.com/tracklist/x/y.html", "HTTP://example.invalid/t"]
)
def test_http_source_url_kept(url: str):
    t = parse_tracklist(_doc(source_url=url))
    assert t.source_url == url and t.provider_ref == url


def test_missing_source_url_is_fine():
    t = parse_tracklist(_doc())
    assert t.source_url is None and t.provider_ref is None


def test_accepts_checks_size_before_decoding(monkeypatch: pytest.MonkeyPatch):
    raw = json.dumps(_doc()).encode()
    plugin = TracklistImporter(NoConfig(), FakePluginContext())
    assert plugin.accepts(ImportPayload(content=raw))
    monkeypatch.setattr(tl, "MAX_BYTES", len(raw) - 1)

    def boom(*_a, **_kw):
        raise AssertionError("decoded an oversized payload")

    monkeypatch.setattr(json, "loads", boom)
    assert not plugin.accepts(ImportPayload(content=raw))


def test_extracted_at_is_an_aware_datetime():
    from datetime import UTC, datetime

    c = load_tracklist(TRACKLISTS / "short_set.json")
    assert c.extracted_at == datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("2026-01-01T00:00:00.000Z", "2026-01-01T00:00:00+00:00"),
     ("2026-01-01T01:00:00+01:00", "2026-01-01T01:00:00+01:00"),
     ("2026-01-01T00:00:00", "2026-01-01T00:00:00+00:00"),
     (None, None)],
)  # fmt: skip
def test_extracted_at_parsing(value, expected):
    data = json.loads((TRACKLISTS / "short_set.json").read_text())
    data["extracted_at"] = value
    got = parse_tracklist(data).extracted_at
    assert (got.isoformat() if got else None) == expected


def test_extracted_at_garbage_is_an_error():
    data = json.loads((TRACKLISTS / "short_set.json").read_text())
    data["extracted_at"] = "yesterday"
    with pytest.raises(TracklistError, match="extracted_at"):
        parse_tracklist(data)


def _rows(count: int, **row) -> list[dict]:
    return [{"artist": "A", "title": "B", **row} for _ in range(count)]


def test_row_count_is_capped_before_building_entries(monkeypatch: pytest.MonkeyPatch):
    assert parse_tracklist(_doc(tracks=_rows(tl.MAX_TRACKS))).entries
    built: list[object] = []
    monkeypatch.setattr(tl, "SetlistEntry", lambda **kw: built.append(kw))
    with pytest.raises(TracklistError, match=rf"tracks has 1001 rows \(limit {tl.MAX_TRACKS}\)"):
        parse_tracklist(_doc(tracks=_rows(tl.MAX_TRACKS + 1)))
    assert not built


def test_two_megabytes_of_empty_rows_are_refused_quickly():
    """~700k "{}" rows fit MAX_BYTES (and a #tracklist= fragment, gzipped)."""
    head = json.dumps({"schema": tl.SCHEMA_ID, "youtube_id": "SyntheticZ9"})[:-1]
    head += ', "tracks": ['
    count = (tl.MAX_BYTES - len(head) - 2) // 3
    data = (head + ",".join(["{}"] * count) + "]}").encode()
    assert len(data) <= tl.MAX_BYTES
    with pytest.raises(TracklistError, match=f"tracks has {count} rows"):
        parse_bytes(data)


@pytest.mark.parametrize("field", ["number", "artist", "title", "label", "timestamp"])
def test_track_text_fields_are_length_capped(field: str):
    ok = "x" * tl.MAX_TEXT_CHARS
    assert parse_tracklist(_doc(tracks=[{"artist": "A", "title": "B", field: ok}]))
    long = ok + "x"
    with pytest.raises(
        TracklistError, match=rf"tracks\[0\]: {field} is 1001 characters long \(limit 1000\)"
    ):
        parse_tracklist(_doc(tracks=[{"artist": "A", "title": "B", field: long}]))


@pytest.mark.parametrize("field", ["set_title", "dj", "source_url", "extracted_at"])
def test_header_text_fields_are_length_capped(field: str):
    long = "https://example.invalid/" + "x" * tl.MAX_TEXT_CHARS
    with pytest.raises(TracklistError, match=rf"header: {field} is \d+ characters long"):
        parse_tracklist(_doc(**{field: long}))


def test_with_group_size_is_capped():
    head = [{"number": "01", "artist": "A", "title": "B"}]
    ok = head + _rows(tl.MAX_WITH_ROWS, number="w/")
    assert parse_tracklist(_doc(tracks=ok)).entries[-1].parent_position == 0
    # a new head resets the count
    assert parse_tracklist(_doc(tracks=ok + head + _rows(tl.MAX_WITH_ROWS, is_with=True)))
    with pytest.raises(
        TracklistError,
        match=rf"tracks\[33\]: more than {tl.MAX_WITH_ROWS} w/ rows under tracks\[0\]",
    ):
        parse_tracklist(_doc(tracks=ok + _rows(1, is_with=True)))


async def test_oversized_json_integer_is_a_tracklist_error(tmp_path: Path):
    data = json.dumps(_doc()).encode().replace(b'"0:00"', b"1" + b"0" * 5000)
    with pytest.raises(TracklistError, match="number too long"):
        parse_bytes(data)
    plugin = TracklistImporter(NoConfig(), FakePluginContext())
    with pytest.raises(PluginError) as err:
        await plugin.import_(ImportPayload(content=data), FakeJobContext(workdir=tmp_path))
    assert err.value.code == "setlist.invalid"


@pytest.mark.parametrize("where", ["schema", "youtube_id", "title"])
def test_oversized_python_integer_in_data_is_a_tracklist_error(where: str):
    huge = 10**5000
    doc = (
        _doc(tracks=[{"artist": "A", "title": huge}]) if where == "title" else _doc(**{where: huge})
    )
    with pytest.raises(TracklistError, match="too long"):
        parse_tracklist(doc)


def test_unvalidated_header_values_are_cut_short_in_errors():
    with pytest.raises(TracklistError) as info:
        parse_tracklist(_doc(schema="s" * 100_000))
    assert len(str(info.value)) < 200


@pytest.mark.parametrize("name", ["evil\x1b[2J.json", "line\nbreak.json"])
def test_file_names_in_errors_are_escaped(name: str):
    with pytest.raises(TracklistError) as info:
        parse_bytes(b"{not json", name=name)
    message = str(info.value)
    assert repr(name) in message
    assert "\x1b" not in message and "\n" not in message


def test_file_name_mismatch_is_escaped(tmp_path: Path):
    with pytest.raises(TracklistError) as info:
        tl._check_name("OtherIdXXXX.json", parse_tracklist(_doc()))
    assert "'OtherIdXXXX.json'" in str(info.value)
    size_error = tmp_path / "big\x07.json"
    size_error.write_bytes(b" " * (tl.MAX_BYTES + 1))
    with pytest.raises(TracklistError) as info:
        load_tracklist(size_error)
    assert "\x07" not in str(info.value) and "'big\\x07.json'" in str(info.value)


def test_an_oversized_file_is_refused_before_it_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    p = tmp_path / "big.json"
    p.write_text(json.dumps(_doc()), encoding="utf-8")
    monkeypatch.setattr(tl, "MAX_BYTES", 10)

    def no_read(self: Path) -> bytes:
        raise AssertionError(f"read {self.name} although its size is over the limit")

    monkeypatch.setattr(Path, "read_bytes", no_read)
    monkeypatch.setattr(Path, "read_text", no_read)
    with pytest.raises(TracklistError, match=r"'big.json' is \d+ bytes \(limit 10\)"):
        load_tracklist(p)


@pytest.mark.parametrize(("raw", "ms"), [("0:01.005", 1005), ("1:02.999", 62_999), ("4.35", 4350)])
def test_fractional_timestamps_round_to_the_nearest_millisecond(raw: str, ms: int):
    t = parse_tracklist(_doc(tracks=[{"artist": "A", "title": "B", "timestamp": raw}]))
    assert t.times[0].start_ms == ms  # 1.005 * 1000 is 1004.999...: truncating loses 1 ms


@pytest.mark.parametrize("field", ["number", "artist", "title", "label", "timestamp"])
@pytest.mark.parametrize("value", [True, False])
def test_booleans_are_not_strings(field: str, value: bool):
    with pytest.raises(TracklistError, match=r"tracks\[0\]: .*expected a string, got bool"):
        parse_tracklist(_doc(tracks=[{"artist": "A", "title": "B", field: value}]))


@pytest.mark.parametrize("field", ["dj", "set_title", "source_url"])
def test_booleans_are_not_header_strings(field: str):
    with pytest.raises(TracklistError, match=r"header: .*expected a string, got bool"):
        parse_tracklist(_doc(**{field: True}))


# ---------------------------------------------------------------- boardtape.tracklist/1 (ADR-0010)


def test_both_schemas_are_read_and_only_the_new_one_is_written():
    assert tl.SCHEMA_ID == "boardtape.tracklist/1"
    assert {"boardtape.tracklist/1", "superset.tracklist/1"} == tl.SCHEMA_IDS


def test_the_first_medium_is_the_recording():
    t = parse_tracklist(
        _new(
            media=[
                {"source": "fake", "id": "Synthetic Item 1", "url": "https://fake.invalid/item/1"},
                {"source": "youtube", "id": "SyntheticZ9"},
            ]
        )
    )
    assert t.recording is not None
    assert (t.recording.source, t.recording.kind, t.recording.id) == (
        "fake",
        "item",
        "Synthetic Item 1",
    )
    assert t.recording.url == "https://fake.invalid/item/1"


@pytest.mark.parametrize("media", ["absent", None, []])
def test_a_document_that_names_no_recording_is_accepted(media):
    """ING-9: the operator picks the performance, or enters its recording's address."""
    doc = _new()
    if media == "absent":
        del doc["media"]
    else:
        doc["media"] = media
    t = parse_tracklist(doc)
    assert t.recording is None
    assert [e.track.title for e in t.entries] == ["B"]


def test_a_new_document_needs_no_youtube_id_and_ignores_one():
    t = parse_tracklist(_new(media=[], youtube_id="SyntheticZ9"))
    assert t.recording is None


def test_a_legacy_document_still_needs_its_youtube_id():
    doc = _doc()
    del doc["youtube_id"]
    with pytest.raises(TracklistError, match="youtube_id"):
        parse_tracklist(doc)
    # media is not part of superset.tracklist/1: its youtube_id names the recording.
    t = parse_tracklist(_doc(media=[{"source": "fake", "id": "other"}]))
    assert t.recording is not None and (t.recording.source, t.recording.id) == (
        "youtube",
        "SyntheticZ9",
    )


@pytest.mark.parametrize(
    ("media", "msg"),
    [
        ("youtube", "media must be a list"),
        ({"source": "youtube"}, "media must be a list"),
        (["x"], r"media\[0\] must be an object"),
        ([{"id": "SyntheticZ9"}], r"media\[0\]\.source"),
        ([{"source": "YouTube", "id": "SyntheticZ9"}], r"media\[0\]\.source"),
        ([{"source": "you tube", "id": "SyntheticZ9"}], r"media\[0\]\.source"),
        ([{"source": "x" * 65, "id": "SyntheticZ9"}], r"media\[0\]\.source"),
        ([{"source": "youtube"}], r"invalid media\[0\]\.id"),
        ([{"source": "youtube", "id": "short"}], r"invalid media\[0\]\.id"),
        ([{"source": "youtube", "id": "SyntheticZ9\n"}], r"invalid media\[0\]\.id"),
        ([{"source": "fake"}], r"media\[0\]\.id must be a non-empty string"),
        ([{"source": "fake", "id": ""}], r"media\[0\]\.id must be a non-empty string"),
        ([{"source": "fake", "id": 7}], r"media\[0\]\.id must be a non-empty string"),
        ([{"source": "fake", "id": " padded"}], r"media\[0\]\.id has spaces"),
        ([{"source": "fake", "id": "a\x00b"}], r"media\[0\]\.id has spaces"),
        (
            [{"source": "fake", "id": "a", "url": "javascript:alert(1)"}],
            r"media\[0\]\.url must be an http\(s\) URL",
        ),
        ([{"source": "fake", "id": "a", "url": ["x"]}], r"media\[0\]\.url: expected a string"),
        (
            [{"source": "youtube", "id": "SyntheticZ9"}, {"source": "fake"}],
            r"media\[1\]\.id",
        ),
    ],
)
def test_a_damaged_medium_is_refused(media, msg):
    with pytest.raises(TracklistError, match=msg) as err:
        parse_tracklist(_new(media=media))
    assert err.value.reason == tl.INVALID


def test_media_is_capped():
    media = [{"source": "fake", "id": f"item-{i}"} for i in range(tl.MAX_MEDIA)]
    assert parse_tracklist(_new(media=media)).recording is not None
    with pytest.raises(TracklistError, match="limit 16"):
        parse_tracklist(_new(media=[*media, {"source": "fake", "id": "one-more"}]))


def test_a_long_medium_id_is_a_field_too_long():
    with pytest.raises(TracklistError, match="characters long") as err:
        parse_tracklist(_new(media=[{"source": "fake", "id": "x" * (tl.MAX_TEXT_CHARS + 1)}]))
    assert err.value.reason == tl.FIELD_TOO_LONG


def test_the_file_name_check_reads_the_youtube_medium(tmp_path: Path):
    p = tmp_path / "OtherIdXXXX.json"
    p.write_text(json.dumps(_new()), encoding="utf-8")
    with pytest.raises(TracklistError, match="does not match"):
        load_tracklist(p)
    right = tmp_path / "SyntheticZ9.json"
    right.write_text(json.dumps(_new()), encoding="utf-8")
    assert _yid(load_tracklist(right)) == "SyntheticZ9"


@pytest.mark.parametrize(
    "media", [[], [{"source": "fake", "id": "OtherIdXXXX"}]], ids=["none", "another source"]
)
def test_a_file_name_like_an_id_is_free_when_no_youtube_video_is_named(tmp_path: Path, media):
    """An 11-character name is only checked against a YouTube recording (ING-9)."""
    p = tmp_path / "set-of-2026.json"
    p.write_text(json.dumps(_new(media=media)), encoding="utf-8")
    assert load_tracklist(p).entries


async def test_the_importer_takes_both_schemas_and_one_with_no_recording(tmp_path: Path):
    plugin = TracklistImporter(NoConfig(), FakePluginContext())
    ctx = FakeJobContext(workdir=tmp_path)
    for doc in (_new(), _doc(), _new(media=[])):
        for payload in (ImportPayload(data=doc), ImportPayload(content=json.dumps(doc).encode())):
            assert plugin.accepts(payload)
            (candidate,) = await plugin.import_(payload, ctx)
            assert candidate.provider == "1001tracklists"
    (none,) = await plugin.import_(ImportPayload(data=_new(media=[])), ctx)
    assert none.recording is None
    assert not plugin.accepts(ImportPayload(data={**_new(), "schema": "boardtape.tracklist/2"}))
