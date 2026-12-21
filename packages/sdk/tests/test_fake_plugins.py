# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""The fake source, setlist provider and player pass the contracts the SDK ships."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import ClassVar

import pytest
from pydantic import ValidationError

from boardtape_sdk import (
    DeliveryConventions,
    EntryKind,
    ImportPayload,
    NotifyResult,
    PerformanceQuery,
    PluginContext,
    PluginError,
    RateLimitPolicy,
    Rendition,
    SourceItem,
    SourceKind,
    SourceRef,
    TimingSource,
    TrackRef,
)
from boardtape_sdk.testing import (
    FakeJobContext,
    FakePlayer,
    FakePlayerConfig,
    FakeRecording,
    FakeSetlists,
    FakeSetlistsConfig,
    FakeSource,
    FakeSourceConfig,
    synthetic_m4a,
)
from boardtape_sdk.testing.contracts import (
    PlayerAdapterContract,
    SetlistImporterContract,
    SetlistSearcherContract,
    SourcePluginContract,
)

# ------------------------------------------------------------------ the contracts


class TestFakeSource(SourcePluginContract):
    async def make_source(self, tmp_path: Path, context: PluginContext) -> FakeSource:
        return FakeSource(context=context)

    def source_urls(self) -> list[str]:
        return [
            "https://fake.invalid/channel/synthetic-channel",
            "https://fake.invalid/playlist/synthetic-playlist",
            "https://fake.invalid/item/SyntheticB2",
        ]

    def short_urls(self) -> list[str]:
        return ["https://fake.invalid/s/SyntheticA1"]

    def unavailable_items(self) -> list[SourceItem]:
        ref = SourceRef(source="fake", kind=SourceKind.ITEM, id="NoSuchSynthetic")
        return [SourceItem(ref=ref)]


class TestFakeSourceWithAnUnavailableRecording(SourcePluginContract):
    """A configured recording can be unavailable, as a removed video is."""

    async def make_source(self, tmp_path: Path, context: PluginContext) -> FakeSource:
        return FakeSource(
            FakeSourceConfig(
                recordings=(
                    FakeRecording(
                        id="SyntheticGone",
                        title="Synthetic Removed Set",
                        published_at=dt.datetime(2026, 4, 1, tzinfo=dt.UTC),
                        unavailable=True,
                    ),
                    FakeRecording(
                        id="SyntheticKept",
                        title="Synthetic Kept Set",
                        published_at=dt.datetime(2026, 3, 1, tzinfo=dt.UTC),
                    ),
                ),
                playlists={},
            ),
            context,
        )

    def source_urls(self) -> list[str]:
        return ["https://fake.invalid/item/SyntheticKept"]

    def short_urls(self) -> list[str]:
        return ["https://fake.invalid/s/SyntheticKept"]

    def unavailable_items(self) -> list[SourceItem]:
        ref = SourceRef(source="fake", kind=SourceKind.ITEM, id="SyntheticGone")
        return [SourceItem(ref=ref)]


class TestFakeSetlists(SetlistImporterContract, SetlistSearcherContract):
    async def make_provider(self, tmp_path: Path, context: PluginContext) -> FakeSetlists:
        return FakeSetlists(context=context)

    def sample_payloads(self) -> list[ImportPayload]:
        return [
            ImportPayload(
                filename="synthetic.txt",
                content=b"0:00 Synthetic Artist - Intro\n4:30 Placeholder Duo - Second\nID - ID\n",
            ),
            ImportPayload(media_type="text/plain", content=b"Synthetic Artist - Untimed\n"),
        ]

    def unreadable_payloads(self) -> list[ImportPayload]:
        return [
            ImportPayload(media_type="text/plain", content=b"\xff\xfe\x00broken"),
            ImportPayload(media_type="text/plain", content=b"\n   \n"),
        ]

    def matching_queries(self) -> list[PerformanceQuery]:
        return [
            PerformanceQuery(artist="synthetic artist"),
            PerformanceQuery(artist="Synthetic Artist", title="Closing"),
        ]


class TestFakePlayer(PlayerAdapterContract):
    async def make_player(self, tmp_path: Path, context: PluginContext) -> FakePlayer:
        return FakePlayer(context=context)

    async def make_unreachable_player(self, tmp_path: Path, context: PluginContext) -> FakePlayer:
        player = FakePlayer(context=context)
        player.results.append(
            NotifyResult(
                delivered=False, detail="connection refused", retryable=True, retry_after_ms=5000
            )
        )
        return player


# ------------------------------------------------------------------ the fake source


@pytest.fixture
def ctx(tmp_path: Path) -> FakeJobContext:
    return FakeJobContext(workdir=tmp_path)


async def test_fake_source_downloads_a_synthetic_m4a(ctx: FakeJobContext):
    source = FakeSource()
    ref = source.claims("https://fake.invalid/item/SyntheticC3")
    assert ref is not None
    [item] = [i async for i in source.discover(ref, ctx)]
    media = await source.download(item, ctx)
    assert media.path == ctx.workdir / "SyntheticC3.m4a"
    assert media.path.read_bytes() == synthetic_m4a(9000)
    assert media.codec == "aac" and media.metadata is not None
    assert media.metadata.duration_ms == 9000
    assert [c.title for c in media.metadata.chapters] == ["Intro", "Second Track"]
    assert media.metadata.upload_date == dt.date(2026, 3, 3)
    assert [p.name for p in ctx.workdir.iterdir()] == ["SyntheticC3.m4a"]
    assert source.downloads == ["SyntheticC3"]
    assert ctx.progress_events[-1].fraction == 1.0


async def test_fake_source_lists_its_channel_newest_first(ctx: FakeJobContext):
    source = FakeSource()
    ref = source.claims("https://fake.invalid/channel/synthetic-channel")
    assert ref is not None
    assert ref == SourceRef(source="fake", kind=SourceKind.CHANNEL, id="synthetic-channel")
    ids = [i.ref.id async for i in source.discover(ref, ctx)]
    assert ids == ["SyntheticC3", "SyntheticB2", "SyntheticA1"]
    assert [i.ref.id async for i in source.discover(ref, ctx, cursor="SyntheticB2")] == [
        "SyntheticC3"
    ]
    since = dt.datetime(2026, 3, 1, 21, 0, tzinfo=dt.UTC)
    assert [i.ref.id async for i in source.discover(ref, ctx, since=since)] == [
        "SyntheticC3",
        "SyntheticB2",
    ]
    assert [e.done for e in ctx.progress_events[:3]] == [1, 2, 3]


async def test_fake_source_stops_when_the_job_is_cancelled(ctx: FakeJobContext):
    source = FakeSource()
    ref = SourceRef(source="fake", kind=SourceKind.CHANNEL, id="synthetic-channel")
    found = []
    async for item in source.discover(ref, ctx):
        found.append(item.ref.id)
        ctx.cancel()
    assert found == ["SyntheticC3"]


async def test_fake_source_refuses_what_it_does_not_have(ctx: FakeJobContext):
    source = FakeSource()
    for url in (
        "https://fake.invalid/item/NoSuchSynthetic",
        "https://fake.invalid/channel/another-channel",
        "https://fake.invalid/feed/synthetic-channel",
        "https://elsewhere.invalid/item/SyntheticA1",
        "https://fake.invalid/item/SyntheticA1/extra",
    ):
        assert source.claims(url) is None, url
    assert await source.resolve("https://fake.invalid/s/NoSuchSynthetic") is None
    with pytest.raises(PluginError) as info:
        [i async for i in source.discover(SourceRef(source="other", id="SyntheticA1"), ctx)]
    assert info.value.code == "source.unavailable"


def test_fake_source_takes_its_rate_limit_from_the_config():
    assert isinstance(FakeSource.rate_limit, RateLimitPolicy)
    policy = RateLimitPolicy(requests_per_minute=1, min_interval_ms=0)
    assert FakeSource(FakeSourceConfig(rate_limit=policy)).rate_limit == policy
    assert FakeSource().rate_limit == FakeSource.rate_limit


def test_fake_source_config_is_checked():
    when = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    one = FakeRecording(id="SyntheticX", title="X", published_at=when)
    with pytest.raises(ValidationError, match="same id"):
        FakeSourceConfig(recordings=(one, one), playlists={})
    with pytest.raises(ValidationError, match="unknown recordings"):
        FakeSourceConfig(recordings=(one,), playlists={"p": ("SyntheticY",)})
    with pytest.raises(ValidationError):
        FakeRecording(id="has/slash", title="X", published_at=when)
    loaded = FakeSourceConfig.model_validate_json(FakeSourceConfig().model_dump_json())
    assert loaded == FakeSourceConfig()


# ------------------------------------------------------------------ the fake setlists


async def test_fake_import_reads_times_and_unknown_tracks(ctx: FakeJobContext):
    payload = ImportPayload(
        filename="Synthetic.TXT",
        content=(
            b"\xef\xbb\xbf[0:00] Synthetic Artist - Intro\n"
            b"1:02:03 Placeholder Duo - Late\n"
            b"9:99 Broken Time - Kept\n"
            b"ID\n"
            b"Untitled Interlude\n"
        ),
    )
    setlists = FakeSetlists()
    [candidate] = await setlists.import_(payload, ctx)
    assert candidate.provider == "fake" and candidate.title == "Synthetic.TXT"
    assert [e.track for e in candidate.entries] == [
        TrackRef(artist="Synthetic Artist", title="Intro"),
        TrackRef(artist="Placeholder Duo", title="Late"),
        TrackRef(artist="Broken Time", title="Kept"),
        TrackRef(),
        TrackRef(title="Untitled Interlude"),
    ]
    assert candidate.entries[3].kind == EntryKind.ID
    assert [(t.position, t.start_ms, t.raw) for t in candidate.times] == [
        (0, 0, "0:00"),
        (1, 3_723_000, "1:02:03"),
        (2, None, "9:99"),
    ]
    assert {t.source for t in candidate.times} == {TimingSource.PARSED}


async def test_fake_import_refuses_an_empty_text_payload(ctx: FakeJobContext):
    for content in (None, b""):
        payload = ImportPayload(media_type="text/plain", content=content)
        with pytest.raises(PluginError) as info:
            await FakeSetlists().import_(payload, ctx)
        assert info.value.code == "setlist.empty_payload"


async def test_fake_search_matches_every_term():
    setlists = FakeSetlists()
    found = await setlists.search(PerformanceQuery(artist="SYNTHETIC", title="warm-up"))
    assert [c.provider_ref for c in found] == ["synthetic-setlist-2"]
    assert await setlists.search(PerformanceQuery(date=dt.date(2026, 3, 1))) == []
    assert len(setlists.queries) == 2
    custom = FakeSetlists(FakeSetlistsConfig(setlists=()))
    assert await custom.search(PerformanceQuery(artist="Synthetic Artist")) == []


# ------------------------------------------------------------------ the fake player


SAMPLE_CHANGES = tuple(PlayerAdapterContract().sample_changes())


async def test_fake_player_records_batches_and_returns_queued_results(ctx: FakeJobContext):
    conventions = DeliveryConventions(renditions=(Rendition.CUE_SIDECAR,), cover_sidecar=None)
    player = FakePlayer(FakePlayerConfig(conventions=conventions))
    assert player.wants() == conventions
    failed = NotifyResult(delivered=False, retryable=False, detail="refused")
    player.results.append(failed)
    assert await player.notify(SAMPLE_CHANGES[:2], ctx) == failed
    assert (await player.notify(SAMPLE_CHANGES[2:], ctx)).delivered
    assert player.batches == [SAMPLE_CHANGES[:2], SAMPLE_CHANGES[2:]]
    assert player.changes == list(SAMPLE_CHANGES)
    await player.aclose()
    assert player.closed


# ------------------------------------------------------------------ the contracts catch faults


class OldestFirst(FakeSource):
    async def discover(self, ref, ctx, *, since=None, cursor=None):
        items = [i async for i in super().discover(ref, ctx, since=since, cursor=cursor)]
        for item in reversed(items):
            yield item


class WritesOutside(FakeSource):
    async def download(self, item, ctx):
        (ctx.workdir.parent / "stray.part").write_bytes(b"x")
        return await super().download(item, ctx)


class IgnoresCursor(FakeSource):
    async def discover(self, ref, ctx, *, since=None, cursor=None):
        async for item in super().discover(ref, ctx, since=since):
            yield item


@pytest.mark.parametrize(
    ("broken", "test", "message"),
    [
        (OldestFirst, "test_discover_yields_items_newest_first", "newest first"),
        (WritesOutside, "test_download_lands_in_the_workdir", "outside ctx.workdir"),
        (IgnoresCursor, "test_discover_honours_cursor", "newer than the cursor"),
    ],
)
async def test_the_source_contract_catches_faults(
    tmp_path: Path, broken: type[FakeSource], test: str, message: str
):
    contract = TestFakeSource()
    with pytest.raises(AssertionError, match=message):
        await getattr(contract, test)(broken(), contract.make_job_context(tmp_path))


class WrongProvider(FakeSetlists):
    async def search(self, query):
        return [c.model_copy(update={"provider": "other"}) for c in await super().search(query)]


class NoUntimed(FakeSetlists):
    capabilities: ClassVar[frozenset[str]] = FakeSetlists.capabilities - {"untimed"}


class RetryableUnreadable(FakeSetlists):
    async def import_(self, payload, ctx):
        try:
            return await super().import_(payload, ctx)
        except PluginError as exc:
            raise PluginError("fake.flaky", exc.message, retryable=True) from None


async def test_the_setlist_contracts_catch_faults(tmp_path: Path):
    contract = TestFakeSetlists()
    ctx = contract.make_job_context(tmp_path)
    with pytest.raises(AssertionError, match="provider is the plugin id"):
        await contract.test_search_finds_its_matches(WrongProvider())
    with pytest.raises(AssertionError, match="needs 'untimed'"):
        await contract.test_importer_reads_its_samples(NoUntimed(), ctx)
    with pytest.raises(AssertionError, match="stays unreadable"):
        await contract.test_an_unreadable_payload_is_refused(RetryableUnreadable(), ctx)


class ClaimsToDeliver(FakePlayer):
    async def notify(self, changes, ctx):
        return NotifyResult(delivered=True)


class RefusesATest(FakePlayer):
    async def notify(self, changes, ctx):
        if not changes:
            return NotifyResult(delivered=False, detail="nothing to tell")
        return await super().notify(changes, ctx)


async def test_the_player_contract_catches_faults(tmp_path: Path):
    class Contract(PlayerAdapterContract):
        async def make_player(self, tmp_path: Path, context: PluginContext) -> FakePlayer:
            return FakePlayer()

        async def make_unreachable_player(
            self, tmp_path: Path, context: PluginContext
        ) -> FakePlayer:
            return ClaimsToDeliver()

    contract = Contract()
    with pytest.raises(AssertionError, match="server that is down"):
        await contract.test_an_unreachable_server_is_retryable(
            tmp_path, contract.make_job_context(tmp_path)
        )
    with pytest.raises(AssertionError, match="test notification was not delivered"):
        await contract.test_notify_delivers_a_test_notification(
            RefusesATest(), contract.make_job_context(tmp_path)
        )


def test_overriding_a_contract_fixture_is_refused():
    for contract, fixture, hook in (
        (SourcePluginContract, "source", "make_source"),
        (SetlistImporterContract, "provider", "make_provider"),
        (SetlistSearcherContract, "provider", "make_provider"),
        (PlayerAdapterContract, "player", "make_player"),
    ):
        with pytest.raises(TypeError, match=hook):
            type("TestOwnFixture", (contract,), {fixture: pytest.fixture(lambda self: None)})
