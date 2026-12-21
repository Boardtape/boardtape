# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""The SDK decisions: ADR-0007 to ADR-0009, ADR-0011 to ADR-0013 and ADR-0027."""

from __future__ import annotations

import datetime as dt
import inspect
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

import boardtape_sdk
from boardtape_sdk import (
    DeliveryConventions,
    DownloadedMedia,
    EntryKind,
    EntryTime,
    HealthStatus,
    ImportPayload,
    JobContext,
    LiveStatus,
    NotifyResult,
    ObjectMeta,
    PluginError,
    PluginHealth,
    PublishedChange,
    PublishedEvent,
    RateLimitPolicy,
    Rendition,
    SetlistCandidate,
    SetlistEntry,
    SetlistSearcher,
    SourceCapability,
    SourceChapter,
    SourceItem,
    SourceKind,
    SourceMetadata,
    SourcePlugin,
    SourceRef,
    StorageCapability,
    StorageDriver,
    TagSchema,
    TimingSource,
    TrackRef,
    load_stored,
)
from boardtape_sdk.testing import FakeJobContext, ProgressEvent, WarningEvent

# ------------------------------------------------------------------ ADR-0013 surface

PUBLIC = {
    "AuthenticationError",
    "CONTENT_HASH_PATTERN",
    "DeliveryConventions",
    "DownloadedMedia",
    "EmptyImportError",
    "EntryKind",
    "EntryTime",
    "HashMismatchError",
    "HostNotDeclaredError",
    "HealthStatus",
    "ImportPayload",
    "InvalidKeyError",
    "InvalidSetlistError",
    "JobContext",
    "KeyConflictError",
    "LIBRARY_MARKER_NAME",
    "LiveStatus",
    "MAX_DURATION_MS",
    "MAX_KEY_BYTES",
    "MAX_SEGMENT_BYTES",
    "MAX_START_MS",
    "MediaUnavailableError",
    "NotALibraryError",
    "NotifyResult",
    "ObjectExistsError",
    "ObjectMeta",
    "ObjectNotFoundError",
    "OtherLibraryError",
    "PLACEHOLDER_SEGMENT",
    "PerformanceQuery",
    "PlayerAdapter",
    "PlayerCapability",
    "PluginBase",
    "PluginConfigError",
    "PluginContext",
    "PluginError",
    "PluginHealth",
    "PublishedChange",
    "PublishedEvent",
    "RateLimitPolicy",
    "RateLimitedError",
    "Rendition",
    "STORED_VALUE_PATTERN",
    "SecretStore",
    "ServiceUnavailableError",
    "SetlistCandidate",
    "SetlistCapability",
    "SetlistEntry",
    "SetlistImporter",
    "SetlistProvider",
    "SetlistSearcher",
    "SourceCapability",
    "SourceChapter",
    "SourceItem",
    "SourceKind",
    "SourceMetadata",
    "SourcePlugin",
    "SourceRef",
    "SourceResolver",
    "StorageCapability",
    "StorageDriver",
    "StoredObject",
    "TagSchema",
    "Thumbnail",
    "TimingSource",
    "TrackRef",
    "__version__",
    "check_hosts",
    "check_key",
    "check_library_marker",
    "check_prefix",
    "clean_text",
    "host_declared",
    "library_marker",
    "load_stored",
    "sanitize_segment",
    "url_host",
}


def test_the_public_surface_is_the_curated_list():
    """Adding to or removing from the public surface is a deliberate change."""
    assert set(boardtape_sdk.__all__) == PUBLIC
    assert len(set(boardtape_sdk.__all__)) == len(boardtape_sdk.__all__)
    for name in boardtape_sdk.__all__:
        assert getattr(boardtape_sdk, name) is not None, name


def test_cue_timecode_is_not_in_the_sdk():
    with pytest.raises(ModuleNotFoundError):
        __import__("boardtape_sdk.timecode")


ERRORS = {
    "PluginConfigError": ("plugin.config_invalid", False),
    "ServiceUnavailableError": ("plugin.service_unavailable", True),
    "AuthenticationError": ("plugin.auth_failed", False),
    "RateLimitedError": ("plugin.rate_limited", True),
    "InvalidKeyError": ("storage.invalid_key", False),
    "ObjectNotFoundError": ("storage.not_found", False),
    "ObjectExistsError": ("storage.exists", False),
    "KeyConflictError": ("storage.conflict", False),
    "HashMismatchError": ("storage.hash_mismatch", False),
    "HostNotDeclaredError": ("plugin.host_not_declared", False),
    "NotALibraryError": ("storage.not_a_library", True),
    "OtherLibraryError": ("storage.other_library", False),
    "MediaUnavailableError": ("source.unavailable", False),
    "InvalidSetlistError": ("setlist.invalid", False),
    "EmptyImportError": ("setlist.empty_payload", False),
}


@pytest.mark.parametrize(("name", "expected"), sorted(ERRORS.items()))
def test_error_subclasses_have_fixed_codes(name: str, expected: tuple[str, bool]):
    cls = getattr(boardtape_sdk, name)
    if cls is boardtape_sdk.HostNotDeclaredError:  # its first argument is the host
        err = cls("h.example.invalid", message="what happened", hint="what to do")
    else:
        err = cls("what happened", hint="what to do")
    assert isinstance(err, PluginError)
    assert (err.code, err.retryable, err.message, err.hint) == (
        *expected,
        "what happened",
        "what to do",
    )


def test_every_exported_error_is_listed():
    exported = {n for n in boardtape_sdk.__all__ if n.endswith("Error") and n != "PluginError"}
    assert exported == set(ERRORS)
    assert len({code for code, _ in ERRORS.values()}) == len(ERRORS)


def test_rate_limited_carries_retry_after():
    err = boardtape_sdk.RateLimitedError("slow down", retry_after_ms=30_000)
    assert err.retry_after_ms == 30_000
    assert boardtape_sdk.RateLimitedError("slow down").retry_after_ms is None
    with pytest.raises(ValueError):
        boardtape_sdk.RateLimitedError("slow down", retry_after_ms=-1)


def test_check_key_raises_the_invalid_key_error():
    with pytest.raises(boardtape_sdk.InvalidKeyError):
        boardtape_sdk.check_key("../escape")


def test_capability_vocabulary():
    assert {c.value for c in SourceCapability} == {"item", "playlist", "channel", "feed", "resolve"}
    assert {c.value for c in boardtape_sdk.SetlistCapability} == {
        "import",
        "search",
        "timed",
        "untimed",
    }
    assert {c.value for c in StorageCapability} == {
        "local_path",
        "atomic_rename",
        "presign",
        "range_read",
    }
    assert list(boardtape_sdk.PlayerCapability) == []
    # A source's kinds are capabilities of the same name.
    assert {k.value for k in SourceKind} <= {c.value for c in SourceCapability}


# ------------------------------------------------------------------ ADR-0007 open strings

REF = SourceRef(source="synthetic", id="SyntheticA1")
STORED_FIELDS = [
    (SourceRef, {"source": "s", "id": "i"}, "kind", SourceKind),
    (SourceItem, {"ref": REF}, "live_status", LiveStatus),
    (SourceMetadata, {"id": "i"}, "live_status", LiveStatus),
    (SetlistEntry, {"position": 0}, "kind", EntryKind),
    (EntryTime, {"position": 0, "start_ms": 0}, "source", TimingSource),
    (DeliveryConventions, {}, "tag_schema", TagSchema),
    (PluginHealth, {}, "status", HealthStatus),
    (
        PublishedChange,
        {"publication_id": "p", "storage_id": "local"},
        "event",
        PublishedEvent,
    ),
]


@pytest.mark.parametrize(
    ("model", "base", "field", "known"), STORED_FIELDS, ids=lambda v: getattr(v, "__name__", "")
)
def test_stored_values_are_open_strings(model, base, field, known):
    for value in known:
        made = model(**base, **{field: value})
        assert type(getattr(made, field)) is str and getattr(made, field) == value
    future = model(**base, **{field: "added.later_2"})
    assert getattr(future, field) == "added.later_2" and "added.later_2" not in known
    assert load_stored(model, future.model_dump_json()) == future
    for bad in ("", "Upper", "has space", "1digit", "x" * 65, "dash-ed"):
        with pytest.raises(ValidationError):
            model(**base, **{field: bad})


def test_renditions_are_open_strings():
    conventions = DeliveryConventions(renditions=(Rendition.CUE_SIDECAR, "split_tracks", "later"))
    assert conventions.renditions == ("cue_sidecar", "split_tracks", "later")
    assert DeliveryConventions().renditions == ("embedded_chapters", "cue_sidecar")
    assert DeliveryConventions().tag_schema == "mp4"
    with pytest.raises(ValidationError):
        DeliveryConventions(renditions=("Bad Value",))


def test_defaults_are_plain_strings():
    assert type(SourceRef(source="s", id="i").kind) is str
    assert json.loads(SetlistEntry(position=0).model_dump_json())["kind"] == "track"


# ------------------------------------------------------------------ ADR-0008 units and None


def test_absent_text_is_none_never_empty():
    candidate = SetlistCandidate(
        provider="p",
        title="",
        performer="",
        source_url="",
        entries=(SetlistEntry(position=0, track=TrackRef(artist="", title="")),),
    )
    assert (candidate.title, candidate.performer, candidate.source_url) == (None, None, None)
    assert candidate.entries[0].track == TrackRef()
    assert TrackRef().display == "ID"
    assert SourceItem(ref=REF, title="").title is None
    assert SourceMetadata(id="x", title="", uploader="").title is None
    assert PluginHealth(status=HealthStatus.OK, message="").message is None
    assert NotifyResult(delivered=True, detail="").detail is None
    # Text that is present is kept as it is, whitespace included.
    assert SourceItem(ref=REF, title=" ").title == " "


def test_durations_and_offsets_are_int_milliseconds():
    meta = SourceMetadata(
        id="x",
        duration_ms=7_200_000,
        upload_date=dt.date(2026, 3, 1),
        chapters=(SourceChapter(start_ms=0, end_ms=60_000, title="One"),),
    )
    dumped = json.loads(meta.model_dump_json())
    assert dumped["duration_ms"] == 7_200_000 and dumped["upload_date"] == "2026-03-01"
    assert dumped["chapters"][0] == {"start_ms": 0, "end_ms": 60_000, "title": "One"}
    assert load_stored(SourceMetadata, dumped) == meta
    assert RateLimitPolicy().min_interval_ms == 1000
    for bad in (
        lambda: SourceMetadata(id="x", duration_ms=boardtape_sdk.MAX_DURATION_MS + 1),
        lambda: SourceMetadata(id="x", upload_date="20260301"),  # type: ignore[arg-type]
        lambda: SourceChapter(start_ms=10**400, title="x"),
        lambda: NotifyResult(delivered=False, retry_after_ms=-1),
    ):
        with pytest.raises(ValidationError):
            bad()


# ------------------------------------------------------------------ ADR-0012 sources and players


def test_provider_data_is_stored_json():
    item = SourceItem(ref=REF, cursor="c-1", provider_data={"index": 3, "tags": ["a", None]})
    assert load_stored(SourceItem, item.model_dump_json()) == item
    meta = SourceMetadata(id="x", provider_data={"nested": {"ok": True}})
    assert load_stored(SourceMetadata, meta.model_dump_json()) == meta
    with pytest.raises(ValidationError):
        SourceItem(ref=REF, provider_data={"not json": object()})  # type: ignore[dict-item]


def test_metadata_carries_the_live_status():
    """A source says whether an item is live or upcoming, so the core can refuse it (ING-5)."""
    assert SourceMetadata(id="x").live_status == LiveStatus.UNKNOWN
    live = SourceMetadata(id="x", live_status=LiveStatus.LIVE)
    assert load_stored(SourceMetadata, live.model_dump_json()).live_status == "live"
    # A stored value a later release adds loads as it is (ADR-0007).
    assert load_stored(SourceMetadata, {"id": "x", "live_status": "later"}).live_status == "later"
    # A row stored before the field existed loads as unknown.
    assert load_stored(SourceMetadata, {"id": "x"}).live_status == LiveStatus.UNKNOWN


def test_downloaded_media_carries_metadata_not_an_info_path():
    meta = SourceMetadata(id="SyntheticA1", title="Synthetic Set")
    media = DownloadedMedia(path=Path("SyntheticA1.m4a"), metadata=meta)
    assert media.metadata == meta
    assert "info_path" not in DownloadedMedia.model_fields
    with pytest.raises(ValidationError):
        DownloadedMedia(path=Path("a"), info_path=Path("a.info.json"))  # type: ignore[call-arg]


def test_import_payload_carries_typed_metadata():
    meta = SourceMetadata(
        id="SyntheticA1",
        description="0:00 Intro",
        chapters=(SourceChapter(start_ms=0, title="Intro"),),
    )
    payload = ImportPayload(metadata=meta)
    assert ImportPayload.model_validate_json(payload.model_dump_json()).metadata == meta


def test_published_change_paths_are_storage_keys():
    change = PublishedChange(
        event=PublishedEvent.MOVED,
        publication_id="pub-1",
        storage_id="local",
        paths={"audio": "Synthetic Artist/2026/Set.m4a", "cue": "Synthetic Artist/2026/Set.cue"},
        previous_paths={"audio": "Old/Set.m4a"},
    )
    assert change.storage_id == "local"
    for bad in ("/srv/music/Set.m4a", "../Set.m4a", "C:/Music/Set.m4a"):
        with pytest.raises(ValidationError):
            PublishedChange(
                event=PublishedEvent.CREATED,
                publication_id="p",
                storage_id="local",
                paths={"audio": bad},
            )
    with pytest.raises(ValidationError):
        PublishedChange(event=PublishedEvent.CREATED, publication_id="p")  # type: ignore[call-arg]


def test_notify_result_says_whether_to_retry():
    result = NotifyResult(delivered=False, retryable=True, retry_after_ms=120_000)
    assert (result.retryable, result.retry_after_ms) == (True, 120_000)
    assert NotifyResult(delivered=True).retryable is False


def test_source_protocol_shape():
    discover = inspect.signature(SourcePlugin.discover)
    assert [p.name for p in discover.parameters.values()] == [
        "self",
        "ref",
        "ctx",
        "since",
        "cursor",
    ]
    for name in ("since", "cursor"):
        assert discover.parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert discover.parameters[name].default is None
    assert isinstance(SourcePlugin.__dict__["rate_limit"], property)
    assert inspect.iscoroutinefunction(boardtape_sdk.SourceResolver.resolve)


def test_setlist_search_takes_no_job_context():
    assert list(inspect.signature(SetlistSearcher.search).parameters) == ["self", "query"]


# ------------------------------------------------------------------ ADR-0009 storage


def test_storage_protocol_has_trash_and_reserves_range_reads():
    for name in ("trash", "restore", "purge"):
        assert inspect.iscoroutinefunction(getattr(StorageDriver, name)), name
    # The core chooses the trash id, and records it before the move (ADR-0027).
    trash = inspect.signature(StorageDriver.trash)
    assert list(trash.parameters) == ["self", "key", "trash_id"]
    assert not hasattr(StorageDriver, "open_range")
    assert StorageCapability.RANGE_READ == "range_read"


def test_object_meta_content_hash_is_a_sha256():
    good = "sha256:" + "0" * 64
    assert ObjectMeta(content_hash=good).content_hash == good
    for bad in ("0" * 64, "md5:" + "0" * 32, "sha256:" + "A" * 64, "sha256:"):
        with pytest.raises(ValidationError):
            ObjectMeta(content_hash=bad)


# ------------------------------------------------------------------ ADR-0011 job context


def test_job_context_progress_is_sync_and_has_no_cancel_helpers():
    assert not inspect.iscoroutinefunction(JobContext.progress)
    params = inspect.signature(JobContext.progress).parameters
    assert list(params) == ["self", "fraction", "stage", "message", "done", "total"]
    assert list(inspect.signature(JobContext.emit_warning).parameters) == [
        "self",
        "code",
        "message",
        "hint",
    ]
    for gone in ("raise_if_cancelled", "secrets", "http"):  # http: ADR-0028 decision 10
        assert not hasattr(JobContext, gone), gone
    assert not hasattr(boardtape_sdk, "Cancelled")


def test_fake_job_context_records_without_awaiting(tmp_path: Path):
    ctx = FakeJobContext(workdir=tmp_path)
    assert isinstance(ctx, JobContext)
    assert ctx.progress(0.5, stage="download", done=5, total=10) is None
    ctx.progress(message="almost there")
    ctx.emit_warning("synthetic.thumbnail_missing", "No cover image was offered.")
    ctx.emit_warning("synthetic.slow", "The service was slow.", hint="Try again later.")
    assert ctx.progress_events == [
        ProgressEvent(0.5, "download", None, 5, 10),
        ProgressEvent(None, None, "almost there", None, None),
    ]
    assert ctx.warnings == [
        WarningEvent("synthetic.thumbnail_missing", "No cover image was offered.", None),
        WarningEvent("synthetic.slow", "The service was slow.", "Try again later."),
    ]
    assert not ctx.cancelled
    ctx.cancel()
    assert ctx.cancelled
    assert not hasattr(ctx, "secrets")
