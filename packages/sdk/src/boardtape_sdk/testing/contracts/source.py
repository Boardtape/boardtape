# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""SourcePlugin contract: behaviour every source plugin must share.

A subclass overrides the async :meth:`SourcePluginContract.make_source` hook and
:meth:`SourcePluginContract.source_urls`, the URLs the source claims (each must
expand to at least one item). The suite's ``source`` fixture awaits
``make_source`` with the ``PluginContext`` to build the source with, and calls
``aclose()`` exactly once after each test.

Every job-scoped call gets a :class:`~boardtape_sdk.testing.FakeJobContext`. A
source that talks to its service through ``context.http`` overrides
:meth:`SourcePluginContract.make_plugin_context` to return a
:class:`~boardtape_sdk.testing.FakePluginContext` whose ``http`` is a client on
an ``httpx.MockTransport``; one that runs a tool (yt-dlp) fakes the tool in
``make_source``.

What the suite checks, beyond the protocol's names:

- ``hosts`` is a valid declaration (ADR-0028), and every request the source
  sends through ``context.http`` goes to one of them;

- ``claims`` is sync, recognises :meth:`~SourcePluginContract.source_urls`,
  returns the same ref every time, refuses
  :meth:`~SourcePluginContract.foreign_urls`, and never raises;
- ``discover`` yields stored-safe ``SourceItem`` s of kind ``item``, newest
  first, can be stopped after the first item, and honours ``since`` and
  ``cursor`` (unless the subclass says it ignores them);
- ``metadata`` describes the item it was given, with chapters inside the
  recording, and any thumbnail it reports is an ``https`` URL on one of the
  source's ``thumbnail_hosts``, which is a valid declaration if present;
- ``download`` writes into ``ctx.workdir`` and nowhere else, and returns paths
  inside it;
- a source with the ``resolve`` capability is a ``SourceResolver``, and its
  :meth:`~SourcePluginContract.short_urls` resolve to URLs it claims;
- :meth:`~SourcePluginContract.unavailable_items` fail with
  ``source.unavailable`` and leave nothing behind.
"""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlsplit

import pytest
import pytest_asyncio

from ...capabilities import SourceCapability
from ...context import JobContext, PluginContext
from ...errors import PluginError
from ...hosts import check_hosts, host_declared
from ...models import (
    DownloadedMedia,
    RateLimitPolicy,
    SourceItem,
    SourceKind,
    SourceMetadata,
    SourceRef,
)
from ...protocols import SourcePlugin, SourceResolver
from ..fakes import FakePluginContext
from ._base import (
    assert_stored,
    check_context,
    check_plugin_base,
    job_context,
    refuse_fixture_override,
    under_test,
)

#: URLs no source should claim or resolve.
FOREIGN_URLS = (
    "",
    "   ",
    "not a url",
    "javascript:alert(1)",
    "file:///etc/passwd",
    "mailto:someone@example.invalid",
    "data:text/plain,hello",
)
#: Inputs ``claims`` must survive without raising.
ODD_URLS = (
    "http://[::1",
    "https://example.invalid:99999/",
    "https://\x00/",
    "https://example.invalid/" + "a" * 5000,
    "\u202ehttps://example.invalid/",
    "https://example.invalid/\ud800",
)


def _dated(items: Sequence[SourceItem]) -> list[SourceItem]:
    return [item for item in items if item.published_at is not None]


class SourcePluginContract:
    """Subclass in a test module; override :meth:`make_source` and :meth:`source_urls`."""

    pytestmark = pytest.mark.asyncio
    #: Set to False if ``discover`` ignores ``since`` (the core skips the items
    #: it has already dealt with).
    honours_since: ClassVar[bool] = True
    #: Set to False if ``discover`` ignores ``cursor``, or takes it only as the
    #: sign of a later check and lists items it has listed before.
    honours_cursor: ClassVar[bool] = True

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        refuse_fixture_override(cls, "source", "make_source")

    # ------------------------------------------------------------------ hooks

    async def make_source(self, tmp_path: Path, context: PluginContext) -> SourcePlugin:
        """Build the source under test with ``context``; ``tmp_path`` is the test's own directory.

        Don't close it: the contract calls ``aclose()`` exactly once.
        """
        raise NotImplementedError(f"{type(self).__name__} must override make_source()")

    def make_plugin_context(self, tmp_path: Path) -> FakePluginContext:
        """The context a source is built with; override it to give ``http`` a mock transport."""
        return FakePluginContext()

    def make_job_context(self, tmp_path: Path) -> JobContext:
        """The context for job-scoped calls. Its ``workdir`` must be an empty folder."""
        return job_context(tmp_path)

    def source_urls(self) -> Sequence[str]:
        """URLs the source claims; ``discover`` finds at least one item under each."""
        raise NotImplementedError(f"{type(self).__name__} must override source_urls()")

    def foreign_urls(self) -> Sequence[str]:
        """URLs the source must not claim. Extend it with your neighbours' URLs."""
        return FOREIGN_URLS

    def short_urls(self) -> Sequence[str]:
        """For a source with the ``resolve`` capability: links it resolves."""
        return ()

    def unavailable_items(self) -> Sequence[SourceItem]:
        """Items the source must refuse with ``source.unavailable`` (a removed video)."""
        return ()

    # ------------------------------------------------------------------ fixtures

    @pytest_asyncio.fixture
    async def source(self, tmp_path: Path) -> AsyncIterator[SourcePlugin]:
        context = check_context(self.make_plugin_context(tmp_path))
        async with under_test(lambda c: self.make_source(tmp_path, c), context) as source:
            yield source

    @pytest.fixture
    def ctx(self, tmp_path: Path) -> JobContext:
        return self.make_job_context(tmp_path)

    def refs(self, source: SourcePlugin) -> list[SourceRef]:
        refs = []
        for url in self.source_urls():
            ref = source.claims(url)
            assert ref is not None, f"the source does not claim {url!r}"
            refs.append(ref)
        assert refs, "source_urls() is empty"
        return refs

    async def items(
        self, source: SourcePlugin, ref: SourceRef, ctx: JobContext, **filters: Any
    ) -> list[SourceItem]:
        return [item async for item in source.discover(ref, ctx, **filters)]

    # ------------------------------------------------------------------ shape

    async def test_conforms_to_protocol(self, source: SourcePlugin):
        await check_plugin_base(source)
        assert isinstance(source, SourcePlugin)
        assert not inspect.iscoroutinefunction(source.claims), "claims must be sync"
        assert not inspect.iscoroutinefunction(source.discover), (
            "discover must return an async iterator (an async generator), not a coroutine"
        )
        for name in ("metadata", "download"):
            assert inspect.iscoroutinefunction(getattr(source, name)), f"{name} must be async"
        assert isinstance(getattr(type(source), "rate_limit", None), RateLimitPolicy), (
            "the class must declare a default RateLimitPolicy rate_limit"
        )
        assert isinstance(source.rate_limit, RateLimitPolicy)
        for owner in (type(source), source):
            declared = getattr(owner, "thumbnail_hosts", frozenset())
            try:
                check_hosts(declared)
            except ValueError as exc:
                pytest.fail(f"thumbnail_hosts: {exc}")

    async def test_resolve_capability_means_a_resolver(self, source: SourcePlugin):
        if SourceCapability.RESOLVE not in type(source).capabilities:
            pytest.skip("the source has no resolve capability")
        assert isinstance(source, SourceResolver), "the resolve capability needs resolve()"
        assert inspect.iscoroutinefunction(source.resolve), "resolve must be async"

    # ------------------------------------------------------------------ claims

    async def test_claims_its_urls(self, source: SourcePlugin):
        capabilities = type(source).capabilities
        for url in self.source_urls():
            ref = source.claims(url)
            assert ref is not None, f"the source does not claim {url!r}"
            assert ref.source == type(source).id, "a ref's source is the plugin id"
            if ref.kind in SourceKind:
                assert ref.kind in capabilities, (
                    f"the source claims a {ref.kind} but has no {ref.kind!r} capability"
                )
            assert source.claims(url) == ref, "claims() is not deterministic"
            assert_stored(SourceRef, ref)

    async def test_does_not_claim_foreign_urls(self, source: SourcePlugin):
        for url in self.foreign_urls():
            assert source.claims(url) is None, f"the source claims {url!r}"

    @pytest.mark.parametrize("url", ODD_URLS, ids=repr)
    async def test_claims_never_raises(self, source: SourcePlugin, url: str):
        ref = source.claims(url)
        assert ref is None or isinstance(ref, SourceRef)

    # ------------------------------------------------------------------ discover

    async def test_discover_yields_items_newest_first(self, source: SourcePlugin, ctx: JobContext):
        for ref in self.refs(source):
            items = await self.items(source, ref, ctx)
            assert items, f"discover() found nothing under {ref.key}"
            for item in items:
                assert_stored(SourceItem, item)
                assert item.ref.source == type(source).id
                assert item.ref.kind == SourceKind.ITEM, "discover() yields items"
            assert len({item.ref.key for item in items}) == len(items), "an item came twice"
            dates = [item.published_at for item in items if item.published_at is not None]
            assert dates == sorted(dates, reverse=True), "discover() must yield newest first"

    async def test_discover_can_stop_after_the_first_item(
        self, source: SourcePlugin, ctx: JobContext
    ):
        ref = self.refs(source)[0]
        listing = source.discover(ref, ctx)
        first = await anext(aiter(listing))
        assert isinstance(first, SourceItem)
        aclose = getattr(listing, "aclose", None)
        if aclose is not None:
            await aclose()
        again = await self.items(source, ref, ctx)
        assert again[0].ref.key == first.ref.key, "discover() starts somewhere else the second time"

    async def test_discover_honours_since(self, source: SourcePlugin, ctx: JobContext):
        if not self.honours_since:
            pytest.skip("the source ignores since")
        checked = False
        for ref in self.refs(source):
            items = _dated(await self.items(source, ref, ctx))
            if len(items) < 2:
                continue
            since = items[len(items) // 2].published_at
            assert since is not None
            newer = await self.items(source, ref, ctx, since=since)
            expected = [i.ref.key for i in items if i.published_at and i.published_at > since]
            assert [i.ref.key for i in newer] == expected
            checked = True
        if not checked:
            pytest.skip("no source URL has two dated items")

    async def test_discover_honours_cursor(self, source: SourcePlugin, ctx: JobContext):
        if not self.honours_cursor:
            pytest.skip("the source ignores cursor")
        checked = False
        for ref in self.refs(source):
            items = await self.items(source, ref, ctx)
            for index, item in enumerate(items):
                if item.cursor is None:
                    continue
                newer = await self.items(source, ref, ctx, cursor=item.cursor)
                assert [i.ref.key for i in newer] == [i.ref.key for i in items[:index]], (
                    "discover(cursor=...) must yield the items newer than the cursor's"
                )
                checked = True
        if not checked:
            pytest.skip("no discovered item has a cursor")

    # ------------------------------------------------------------------ items

    async def test_metadata_describes_the_item(self, source: SourcePlugin, ctx: JobContext):
        for ref in self.refs(source):
            for item in await self.items(source, ref, ctx):
                meta = await source.metadata(item, ctx)
                assert_stored(SourceMetadata, meta)
                assert meta.id == item.ref.id, "metadata() describes another item"
                hosts = getattr(source, "thumbnail_hosts", frozenset())
                for thumbnail in meta.thumbnails:
                    parts = urlsplit(thumbnail.url)
                    assert parts.scheme == "https", "a thumbnail is not an https URL"
                    assert host_declared(parts.hostname or "", hosts), (
                        f"thumbnail host {parts.hostname!r} is not in thumbnail_hosts"
                    )
                starts = [c.start_ms for c in meta.chapters]
                assert starts == sorted(starts), "chapters are not in order"
                if meta.duration_ms is not None:
                    for chapter in meta.chapters:
                        assert chapter.start_ms <= meta.duration_ms, (
                            "a chapter starts after the end"
                        )
                        end = chapter.end_ms
                        assert end is None or end <= meta.duration_ms, (
                            "a chapter ends after the end"
                        )

    async def test_download_lands_in_the_workdir(self, source: SourcePlugin, ctx: JobContext):
        workdir = ctx.workdir.resolve()
        outside_before = sorted(p.name for p in workdir.parent.iterdir())
        item = (await self.items(source, self.refs(source)[0], ctx))[0]
        media = await source.download(item, ctx)
        assert_stored(DownloadedMedia, media)
        for path in (media.path, media.thumbnail_path):
            if path is None:
                continue
            assert path.resolve().is_relative_to(workdir), f"{path} is outside ctx.workdir"
            assert path.is_file() and path.stat().st_size > 0, f"{path} is missing or empty"
        assert sorted(p.name for p in workdir.parent.iterdir()) == outside_before, (
            "download() wrote outside ctx.workdir"
        )
        if media.metadata is not None:
            assert media.metadata.id == item.ref.id, "the download's metadata is another item's"

    async def test_unavailable_items_are_refused(self, source: SourcePlugin, ctx: JobContext):
        items = self.unavailable_items()
        if not items:
            pytest.skip("unavailable_items() is empty")
        for item in items:
            with pytest.raises(PluginError) as info:
                await source.download(item, ctx)
            assert info.value.code == "source.unavailable"
            assert not info.value.retryable
        assert list(ctx.workdir.iterdir()) == [], "a refused download left files behind"

    # ------------------------------------------------------------------ resolve

    async def test_short_urls_resolve_to_claimed_urls(self, source: SourcePlugin):
        if SourceCapability.RESOLVE not in type(source).capabilities:
            pytest.skip("the source has no resolve capability")
        assert isinstance(source, SourceResolver)
        short = self.short_urls()
        assert short, "a source with the resolve capability must list short_urls()"
        for url in short:
            full = await source.resolve(url)
            assert isinstance(full, str), f"{url!r} did not resolve"
            assert source.claims(full) is not None, f"{url!r} resolved to {full!r}, unclaimed"
        for url in self.foreign_urls():
            assert await source.resolve(url) is None, f"the source resolves {url!r}"
