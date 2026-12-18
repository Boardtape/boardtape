# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

from pathlib import Path

import pytest
from pydantic import ValidationError

from boardtape_sdk.errors import PluginError
from boardtape_sdk.models import EntryTime, SetlistEntry, TrackRef

THUMB_URL = "https://i.example.invalid/vi/x/hq.jpg"


def test_track_display_fallbacks():
    assert TrackRef(artist="A", title="B").display == "A - B"
    assert TrackRef(artist="A").display == "A"
    assert TrackRef(title="B").display == "B"
    assert TrackRef().display == "ID"


def test_models_are_frozen_and_strict():
    entry = SetlistEntry(position=0)
    with pytest.raises(ValidationError):
        entry.position = 1  # type: ignore[misc]
    with pytest.raises(ValidationError):
        SetlistEntry(position=0, unknown=True)  # type: ignore[call-arg]


def test_entry_time_confidence_bounds():
    with pytest.raises(ValidationError):
        EntryTime(position=0, start_ms=0, confidence=1.5)


def test_entry_time_start_bounds():
    from boardtape_sdk.models import MAX_START_MS

    # 1000 hours fits, and nothing past it does.
    assert MAX_START_MS == 1000 * 3600 * 1000
    assert EntryTime(position=0, start_ms=MAX_START_MS).start_ms == MAX_START_MS
    for start_ms in (MAX_START_MS + 1, 10**400):
        with pytest.raises(ValidationError):
            EntryTime(position=0, start_ms=start_ms)


def test_plugin_error_fields():
    err = PluginError("source.rate_limited", "slow down", hint="wait", retryable=True)
    assert (err.code, err.hint, err.retryable, str(err)) == (
        "source.rate_limited",
        "wait",
        True,
        "slow down",
    )


def test_models_reject_nan_and_out_of_range_values():
    import math

    from pydantic import ValidationError

    from boardtape_sdk.models import DeliveryConventions, EntryTime, RateLimitPolicy, SourceChapter

    for build in (
        lambda: SourceChapter(start_ms=math.nan, title="x"),  # type: ignore[arg-type]
        lambda: SourceChapter(start_ms=-1, title="x"),
        lambda: SourceChapter(start_ms=1.5, title="x"),  # type: ignore[arg-type]
        lambda: RateLimitPolicy(requests_per_minute=0),
        lambda: RateLimitPolicy(max_concurrent_downloads=0),
        lambda: EntryTime(position=0, start_ms=-1),
        lambda: DeliveryConventions(cover_sidecar="../cover.jpg"),
        lambda: DeliveryConventions(cover_sidecar=".."),
    ):
        try:
            build()
        except ValidationError:
            continue
        raise AssertionError("accepted an invalid value")


def test_import_payload_bytes_survive_json():
    from boardtape_sdk.models import ImportPayload

    payload = ImportPayload(filename="x.bin", content=b"\xff\xfe\x00binary")
    assert ImportPayload.model_validate_json(payload.model_dump_json()) == payload


def test_plugin_error_pickles_with_all_fields():
    import pickle

    from boardtape_sdk.errors import PluginConfigError, PluginError, RateLimitedError

    err = pickle.loads(pickle.dumps(PluginError("c", "m", hint="h", retryable=True)))
    assert (err.code, err.message, err.hint, err.retryable) == ("c", "m", "h", True)
    cfg = pickle.loads(pickle.dumps(PluginConfigError("bad", hint="fix")))
    assert type(cfg) is PluginConfigError and cfg.code == "plugin.config_invalid"
    limited = pickle.loads(pickle.dumps(RateLimitedError("slow", retry_after_ms=5000)))
    assert type(limited) is RateLimitedError
    assert (limited.code, limited.retryable, limited.retry_after_ms) == (
        "plugin.rate_limited",
        True,
        5000,
    )


def test_fake_job_context_has_no_network(tmp_path):
    import asyncio

    import httpx

    from boardtape_sdk.testing import FakeJobContext

    ctx = FakeJobContext(workdir=tmp_path)

    async def call():
        async with ctx.http:
            await ctx.http.get("https://example.invalid/")

    try:
        asyncio.run(call())
    except httpx.ConnectError as exc:
        assert "no network" in str(exc)
    else:
        raise AssertionError("FakeJobContext reached the network")


def test_check_key():
    import pytest

    from boardtape_sdk.errors import PluginError
    from boardtape_sdk.keys import check_key

    assert check_key("Artist/2026/Set.m4a") == "Artist/2026/Set.m4a"
    for bad in ("", "/a", "a/../b", "..", "a//b", "a\\b", "x\ny", "C:x"):
        with pytest.raises(PluginError):
            check_key(bad)


def test_load_stored_ignores_fields_from_newer_versions():
    from boardtape_sdk.models import SetlistCandidate, load_stored

    row = {
        "provider": "x",
        "added_in_a_later_version": 1,
        "entries": [{"position": 0, "track": {"title": "T", "future": True}}],
    }
    candidate = load_stored(SetlistCandidate, row)
    assert candidate.entries[0].track.title == "T"
    import json

    assert load_stored(SetlistCandidate, json.dumps(row)) == candidate
    with pytest.raises(ValidationError) as info:
        SetlistCandidate.model_validate(row)  # plugin output stays strict
    errors = {(e["type"], e["loc"]) for e in info.value.errors()}
    assert errors == {
        ("extra_forbidden", ("added_in_a_later_version",)),
        ("extra_forbidden", ("entries", 0, "track", "future")),
    }


@pytest.mark.parametrize(
    "bad",
    [
        "1:05 Intro.m4a",
        "evil\u202egpj.m4a",  # bidi override
        "a\u2028b",  # line separator
        "zero\u200bwidth",
        "Cafe\u0301/x",  # NFD
        "x" * 256,  # one 256-byte segment
        "é" * 128,  # 256 UTF-8 bytes
        "/".join(["d" * 200] * 6),  # over 1024 bytes in all
        ".boardtape-trash/a",
        "A/.Set.m4a.abc12345.boardtape-tmp",
    ],
)
def test_check_key_rejects_names_drivers_cannot_store(bad: str):
    from boardtape_sdk.keys import check_key

    with pytest.raises(PluginError) as info:
        check_key(bad)
    assert info.value.code == "storage.invalid_key"


def test_check_key_accepts_ordinary_names():
    from boardtape_sdk.keys import check_key

    for good in ("Café/Set.m4a", "x" * 255, "é" * 127, "A/.hidden", "Artist - Live (2026)"):
        assert check_key(good) == good


def test_check_prefix():
    from boardtape_sdk.keys import check_prefix

    for good in ("", "Artist/", "Artist/20", "a/b/"):
        assert check_prefix(good) == good
    for bad in ("/", "../", "a//", "a/../", "C:", "\x00"):
        with pytest.raises(PluginError):
            check_prefix(bad)


def test_plugin_error_pickles_subclass_state_and_notes():
    import pickle

    class RateLimited(PluginError):
        def __init__(self, retry_after: int) -> None:
            super().__init__("source.rate_limited", "slow down", retryable=True)
            self.retry_after = retry_after

    err = RateLimited(30)
    err.add_note("from the test")
    globals()["RateLimited"] = RateLimited  # picklable by qualified name
    RateLimited.__qualname__ = "RateLimited"
    back = pickle.loads(pickle.dumps(err))
    assert type(back) is RateLimited
    assert back.retry_after == 30 and back.code == "source.rate_limited" and back.retryable
    assert back.__notes__ == ["from the test"]


def test_datetimes_must_be_timezone_aware():
    from datetime import UTC, datetime

    from boardtape_sdk.models import SourceItem, SourceRef, StoredObject

    ref = SourceRef(source="s", id="i")
    with pytest.raises(ValidationError):
        SourceItem(ref=ref, published_at=datetime(2026, 1, 1))
    with pytest.raises(ValidationError):
        StoredObject(key="k", size=0, modified_at=datetime(2026, 1, 1))
    assert SourceItem(ref=ref, published_at=datetime(2026, 1, 1, tzinfo=UTC)).published_at


def test_quantities_are_range_checked():
    from boardtape_sdk.models import (
        DeliveryConventions,
        SourceChapter,
        SourceMetadata,
        StoredObject,
        Thumbnail,
    )

    for make in (
        lambda: StoredObject(key="k", size=-1),
        lambda: SourceMetadata(id="x", duration_ms=-1),
        lambda: Thumbnail(url=THUMB_URL, width=0),
        lambda: SourceChapter(start_ms=5, end_ms=1, title="t"),
        lambda: DeliveryConventions(cover_sidecar="cov\x00er.jpg"),
        lambda: DeliveryConventions(cover_sidecar="cover\u202e.jpg"),
    ):
        with pytest.raises(ValidationError):
            make()
    assert SourceChapter(start_ms=1, end_ms=1, title="t").end_ms == 1


def test_load_stored_keeps_values_from_newer_versions():
    """Stored values are open strings (ADR-0007): an unknown one loads as it is."""
    from boardtape_sdk.models import EntryKind, SetlistEntry, load_stored

    entry = load_stored(SetlistEntry, {"position": 0, "kind": "remix"})
    assert entry.kind == "remix" and entry.kind not in EntryKind
    assert load_stored(SetlistEntry, entry.model_dump_json()) == entry


def test_source_ref_identity_ignores_the_url():
    from boardtape_sdk.models import SourceItem, SourceRef, load_stored

    claimed = SourceRef(source="youtube", id="SyntheticA1", url="https://example.invalid/w")
    named = SourceRef(source="youtube", id="SyntheticA1")  # as a setlist parser builds it
    assert claimed == named and hash(claimed) == hash(named)
    assert claimed.key == named.key == ("youtube", "item", "SyntheticA1")
    assert len({claimed, named}) == 1
    # A SourceItem holds provider_data, a dict, so it is not hashable: it compares by value.
    assert SourceItem(ref=claimed) == SourceItem(ref=named)
    for other in (
        SourceRef(source="youtube", id="SyntheticA1", kind="playlist"),
        SourceRef(source="other", id="SyntheticA1"),
        SourceRef(source="youtube", id="SyntheticA2"),
    ):
        assert claimed != other
    assert claimed != claimed.key  # not equal to a bare tuple
    # Still a frozen model that round-trips, url included.
    with pytest.raises(ValidationError):
        claimed.id = "x"  # type: ignore[misc]
    assert claimed.model_dump()["url"] == "https://example.invalid/w"
    back = load_stored(SourceRef, claimed.model_dump_json())
    assert back == claimed and back.url == claimed.url
    assert load_stored(SourceRef, {**named.model_dump(), "later_field": 1}) == claimed


def _candidate(entries, times=()):
    from boardtape_sdk.models import SetlistCandidate

    return SetlistCandidate(provider="p", entries=tuple(entries), times=tuple(times))


@pytest.mark.parametrize(
    ("entries", "times", "message"),
    [
        ([(0, None), (0, None)], [], "two entries have position 0"),
        ([(0, None), (1, 1)], [], "its own parent"),
        ([(0, None), (1, 7)], [], "parent 7, which is not an entry"),
        ([(0, 1), (1, 0)], [], "cycle"),
        ([(0, None), (1, 2), (2, 3), (3, 1)], [], "cycle"),
        ([(0, None)], [1], "time is given for position 1"),
        ([(0, None)], [0, 0], "two times are given for position 0"),
    ],
)
def test_setlist_candidate_integrity(entries, times, message):
    from boardtape_sdk.models import EntryTime, SetlistEntry

    with pytest.raises(ValidationError, match=message):
        _candidate(
            [SetlistEntry(position=p, parent_position=parent) for p, parent in entries],
            [EntryTime(position=p, start_ms=0) for p in times],
        )


def test_setlist_candidate_accepts_heads_with_rows_and_chains():
    from boardtape_sdk.models import EntryTime, SetlistEntry, load_stored

    candidate = _candidate(
        [
            SetlistEntry(position=0),
            SetlistEntry(position=1, parent_position=0),
            SetlistEntry(position=2, parent_position=1),  # a chain ending at a head
            SetlistEntry(position=5),  # positions needn't be contiguous
        ],
        [EntryTime(position=0, start_ms=0), EntryTime(position=5, start_ms=60_000)],
    )
    assert len(candidate.entries) == 4
    with pytest.raises(ValidationError, match="two entries"):
        load_stored(type(candidate), {"provider": "p", "entries": [{"position": 0}] * 2})


def test_performance_query_date_is_a_date():
    import datetime

    from boardtape_sdk.models import PerformanceQuery, load_stored

    query = PerformanceQuery(artist="A", date=datetime.date(2026, 3, 1))
    assert query.model_dump(mode="json")["date"] == "2026-03-01"
    assert load_stored(PerformanceQuery, query.model_dump_json()) == query
    assert load_stored(PerformanceQuery, {"date": "2026-03-01"}).date == datetime.date(2026, 3, 1)
    assert PerformanceQuery().date is None
    for bad in ("March 1st", "2026-13-01", "01/03/2026"):
        with pytest.raises(ValidationError):
            PerformanceQuery.model_validate({"date": bad})


def _infinite_or_invalid_values():
    import math
    from datetime import datetime

    from boardtape_sdk.models import (
        DeliveryConventions,
        DownloadedMedia,
        RateLimitPolicy,
        SetlistCandidate,
        SetlistEntry,
        SourceChapter,
        SourceMetadata,
        Thumbnail,
    )

    entry = SetlistEntry(position=0)
    return {
        "chapter start inf": lambda: SourceChapter(start_ms=math.inf, title="x"),  # type: ignore[arg-type]
        "chapter end inf": lambda: SourceChapter(start_ms=0, end_ms=math.inf, title="x"),  # type: ignore[arg-type]
        "duration inf": lambda: SourceMetadata(id="x", duration_ms=math.inf),  # type: ignore[arg-type]
        "bitrate inf": lambda: DownloadedMedia(path=Path("a"), bitrate_kbps=math.inf),
        "requests_per_minute inf": lambda: RateLimitPolicy(requests_per_minute=math.inf),
        "negative min_interval": lambda: RateLimitPolicy(min_interval_ms=-1),
        "negative parent_position": lambda: SetlistEntry(position=1, parent_position=-1),
        "backslash cover_sidecar": lambda: DeliveryConventions(cover_sidecar="art\\cover.jpg"),
        "zero thumbnail height": lambda: Thumbnail(url=THUMB_URL, height=0),
        "zero thumbnail width": lambda: Thumbnail(url=THUMB_URL, width=0),
        "naive extracted_at": lambda: SetlistCandidate(
            provider="p", entries=(entry,), extracted_at=datetime(2026, 1, 1)
        ),
    }


@pytest.mark.parametrize("case", sorted(_infinite_or_invalid_values()))
def test_models_reject_infinite_and_out_of_range_values(case: str):
    with pytest.raises(ValidationError):
        _infinite_or_invalid_values()[case]()


def test_plugin_error_repr_and_config_error_hint():
    from boardtape_sdk.errors import PluginConfigError

    assert repr(PluginError("c", "m", hint="h")) == "PluginError(code='c', message='m')"
    err = PluginConfigError("bad", hint="fix the root")
    assert (err.code, err.message, err.hint, err.retryable) == (
        "plugin.config_invalid",
        "bad",
        "fix the root",
        False,
    )
    assert repr(err) == "PluginConfigError(code='plugin.config_invalid', message='bad')"


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "JavaScript://example.invalid/%0Aalert(1)",
        "data:image/png;base64,AAAA",
        "file:///etc/passwd",
        "ftp://example.invalid/t.jpg",
        "//example.invalid/t.jpg",
        "/vi/x/hq.jpg",
        "https://",
        "https:///t.jpg",
        "https://[::1/t.jpg",
        "https://example.invalid/t.jpg\n",
        "https://example.invalid/t\u202e.jpg",
        "https://example.invalid/a b.jpg",
        "",
    ],
)
def test_thumbnail_url_must_be_absolute_http(url: str):
    from boardtape_sdk.models import Thumbnail, load_stored

    with pytest.raises(ValidationError):
        Thumbnail(url=url)
    with pytest.raises(ValidationError):
        load_stored(Thumbnail, {"url": url})


@pytest.mark.parametrize(
    "url", [THUMB_URL, "http://example.invalid:8080/t.jpg?x=1", "HTTPS://I.YTIMG.COM/vi/x/0.jpg"]
)
def test_thumbnail_http_urls_are_kept_as_given(url: str):
    from boardtape_sdk.models import Thumbnail

    assert Thumbnail(url=url, width=1, height=1).url == url


def test_thumbnail_dimensions_are_checked_with_a_valid_url():
    """With a valid URL, the only reason left to refuse is the dimension itself."""
    from boardtape_sdk.models import Thumbnail

    assert Thumbnail(url=THUMB_URL, width=1, height=1).height == 1
    for bad in ({"height": 0}, {"width": 0}, {"height": -1}):
        with pytest.raises(ValidationError):
            Thumbnail(url=THUMB_URL, **bad)
