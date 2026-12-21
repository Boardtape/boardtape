# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""Setlist contracts: :class:`SetlistImporterContract` and :class:`SetlistSearcherContract`.

A provider that both imports and searches inherits both classes in one test
class: their test names don't collide, and both use the ``provider`` fixture
built by the async :meth:`make_provider` hook from the ``PluginContext`` it is
given, which the suite closes with ``aclose()`` exactly once after each test.

An importer lists :meth:`SetlistImporterContract.sample_payloads`, payloads it
reads; a searcher lists :meth:`SetlistSearcherContract.matching_queries`, queries
that find something. A provider talks to its service through
``context.http``: override :meth:`make_plugin_context` to return a
``FakePluginContext`` whose ``http`` is an ``httpx.AsyncClient`` on an
``httpx.MockTransport``.

What the suites check, beyond the protocol's names:

- ``hosts`` is a valid declaration (ADR-0028), and every request the provider
  sends through ``context.http`` goes to one of them;

- every candidate survives being stored, names the plugin as its ``provider``,
  and has at least one entry;
- the ``timed`` and ``untimed`` capabilities match what the candidates carry:
  one with a start time needs ``timed``, one without any needs ``untimed``;
- ``accepts`` never raises; a payload with nothing in it fails with
  ``setlist.empty_payload``, and one the plugin can't read with a
  ``PluginError`` that is not retryable;
- a payload reads the same after the job queue's JSON round trip;
- a query that matches nothing returns an empty list.
"""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from ...capabilities import SetlistCapability
from ...context import JobContext, PluginContext
from ...errors import PluginError
from ...models import ImportPayload, PerformanceQuery, SetlistCandidate
from ...protocols import PluginBase, SetlistImporter, SetlistSearcher
from ..fakes import FakePluginContext
from ._base import (
    assert_stored,
    check_context,
    check_plugin_base,
    job_context,
    refuse_fixture_override,
    under_test,
)

#: Payloads ``accepts`` must survive without raising.
ODD_PAYLOADS = (
    ImportPayload(),
    ImportPayload(content=b"\xff\xfe\x00\x00not text"),
    ImportPayload(data={"unexpected": [1, None, {"nested": True}]}),
    ImportPayload(url="https://example.invalid/not-a-setlist"),
    ImportPayload(filename="../../outside.bin", media_type="application/octet-stream"),
    ImportPayload(filename="\u202etxt.exe", media_type="text/plain; charset=utf-8"),
)
#: A query no provider should find anything for.
UNMATCHED_QUERY = PerformanceQuery(
    artist="Nobody Synthetic Qzxj", title="No Such Set Vkwq", event="Nowhere Synthetic Fest"
)


def check_candidates(plugin: PluginBase, candidates: object) -> list[SetlistCandidate]:
    """What every setlist a provider returns must be."""
    assert isinstance(candidates, list), "a provider returns a list of SetlistCandidate"
    capabilities = type(plugin).capabilities
    for candidate in candidates:
        assert_stored(SetlistCandidate, candidate)
        assert candidate.provider == type(plugin).id, "a candidate's provider is the plugin id"
        assert candidate.entries, "a candidate has no entries"
        if any(time.start_ms is not None for time in candidate.times):
            assert SetlistCapability.TIMED in capabilities, "a timed setlist needs 'timed'"
        if not candidate.times:
            assert SetlistCapability.UNTIMED in capabilities, "an untimed setlist needs 'untimed'"
    return candidates


def _empty(payload: ImportPayload) -> ImportPayload:
    """``payload`` with nothing left to read: what a user sends with an empty form."""
    return payload.model_copy(update={"content": None, "data": None, "url": None, "metadata": None})


def _comparable(candidates: list[SetlistCandidate]) -> list[dict[str, Any]]:
    return [c.model_dump(mode="json", exclude={"extracted_at"}) for c in candidates]


class _ProviderLifecycle:
    pytestmark = pytest.mark.asyncio

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        refuse_fixture_override(cls, "provider", "make_provider")

    async def make_provider(self, tmp_path: Path, context: PluginContext) -> Any:
        """Build the provider under test with ``context``.

        Don't close it: the contract calls ``aclose()``.
        """
        raise NotImplementedError(f"{type(self).__name__} must override make_provider()")

    def make_plugin_context(self, tmp_path: Path) -> FakePluginContext:
        """The context a provider is built with; override it to give ``http`` a mock transport."""
        return FakePluginContext()

    @pytest_asyncio.fixture
    async def provider(self, tmp_path: Path) -> AsyncIterator[Any]:
        context = check_context(self.make_plugin_context(tmp_path))
        async with under_test(lambda c: self.make_provider(tmp_path, c), context) as provider:
            yield provider


class SetlistImporterContract(_ProviderLifecycle):
    """Subclass in a test module; override :meth:`make_provider` and :meth:`sample_payloads`."""

    def make_job_context(self, tmp_path: Path) -> JobContext:
        """The context for ``import_``."""
        return job_context(tmp_path)

    def sample_payloads(self) -> Sequence[ImportPayload]:
        """Payloads the importer accepts and reads into at least one setlist."""
        raise NotImplementedError(f"{type(self).__name__} must override sample_payloads()")

    def unreadable_payloads(self) -> Sequence[ImportPayload]:
        """Payloads the importer accepts but can't read (a damaged file)."""
        return ()

    @pytest.fixture
    def import_ctx(self, tmp_path: Path) -> JobContext:
        return self.make_job_context(tmp_path)

    async def test_importer_conforms_to_protocol(self, provider: SetlistImporter):
        await check_plugin_base(provider)
        assert isinstance(provider, SetlistImporter)
        assert SetlistCapability.IMPORT in type(provider).capabilities
        assert not inspect.iscoroutinefunction(provider.accepts), "accepts must be sync"
        assert inspect.iscoroutinefunction(provider.import_), "import_ must be async"

    async def test_importer_reads_its_samples(
        self, provider: SetlistImporter, import_ctx: JobContext
    ):
        samples = self.sample_payloads()
        assert samples, "sample_payloads() is empty"
        for payload in samples:
            assert provider.accepts(payload) is True, f"the importer refuses {payload!r}"
            candidates = check_candidates(provider, await provider.import_(payload, import_ctx))
            assert candidates, "a sample payload gave no setlist"

    async def test_importer_reads_a_queued_payload_the_same(
        self, provider: SetlistImporter, import_ctx: JobContext
    ):
        for payload in self.sample_payloads():
            queued = ImportPayload.model_validate_json(payload.model_dump_json())
            assert provider.accepts(queued) is True
            first = await provider.import_(payload, import_ctx)
            again = await provider.import_(queued, import_ctx)
            assert _comparable(again) == _comparable(first), (
                "the payload reads differently after the job queue's JSON round trip"
            )

    @pytest.mark.parametrize("payload", ODD_PAYLOADS, ids=repr)
    async def test_accepts_never_raises(self, provider: SetlistImporter, payload: ImportPayload):
        assert isinstance(provider.accepts(payload), bool)

    async def test_an_empty_payload_is_refused(
        self, provider: SetlistImporter, import_ctx: JobContext
    ):
        for payload in (ImportPayload(), *(_empty(p) for p in self.sample_payloads())):
            if not provider.accepts(payload):
                continue
            with pytest.raises(PluginError) as info:
                await provider.import_(payload, import_ctx)
            assert info.value.code == "setlist.empty_payload", info.value

    async def test_an_unreadable_payload_is_refused(
        self, provider: SetlistImporter, import_ctx: JobContext
    ):
        payloads = self.unreadable_payloads()
        if not payloads:
            pytest.skip("unreadable_payloads() is empty")
        for payload in payloads:
            assert provider.accepts(payload) is True, f"the importer refuses {payload!r}"
            with pytest.raises(PluginError) as info:
                await provider.import_(payload, import_ctx)
            assert not info.value.retryable, "an unreadable payload stays unreadable"


class SetlistSearcherContract(_ProviderLifecycle):
    """Subclass in a test module; override :meth:`make_provider` and :meth:`matching_queries`."""

    def matching_queries(self) -> Sequence[PerformanceQuery]:
        """Queries that find at least one setlist."""
        raise NotImplementedError(f"{type(self).__name__} must override matching_queries()")

    def unmatched_queries(self) -> Sequence[PerformanceQuery]:
        """Queries that find nothing."""
        return (UNMATCHED_QUERY,)

    async def test_searcher_conforms_to_protocol(self, provider: SetlistSearcher):
        await check_plugin_base(provider)
        assert isinstance(provider, SetlistSearcher)
        assert SetlistCapability.SEARCH in type(provider).capabilities
        assert inspect.iscoroutinefunction(provider.search), "search must be async"
        params = list(inspect.signature(provider.search).parameters)
        assert params == ["query"], "search(query) takes no job context (ADR-0011)"

    async def test_search_finds_its_matches(self, provider: SetlistSearcher):
        queries = self.matching_queries()
        assert queries, "matching_queries() is empty"
        for query in queries:
            candidates = check_candidates(provider, await provider.search(query))
            assert candidates, f"{query!r} found nothing"

    async def test_search_without_a_match_is_empty(self, provider: SetlistSearcher):
        for query in self.unmatched_queries():
            assert await provider.search(query) == [], f"{query!r} found something"

    async def test_an_empty_query_is_not_a_crash(self, provider: SetlistSearcher):
        # Refusing a query that says nothing is fine; crashing is not.
        with contextlib.suppress(PluginError):
            check_candidates(provider, await provider.search(PerformanceQuery()))
