# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""The SDK's own reference fakes must pass the contracts they ship."""

import asyncio
import builtins
import inspect
from collections.abc import Iterator
from pathlib import Path

import pytest

from boardtape_sdk import protocols
from boardtape_sdk.errors import PluginError
from boardtape_sdk.models import ObjectMeta
from boardtape_sdk.protocols import StorageDriver
from boardtape_sdk.testing import FakePluginContext, InMemoryRoot, InMemoryStorage
from boardtape_sdk.testing.contracts import StorageDriverContract


class InMemoryContract(StorageDriverContract):
    """The hooks both suites below share: one root per test, whichever instance asks."""

    __test__ = False

    @pytest.fixture(autouse=True)
    def _root(self) -> None:
        self.root = InMemoryRoot()

    async def remove_marker(self, driver: StorageDriver, tmp_path: Path) -> None:
        assert self.root.marker is not None
        self.root.marker = None


class TestInMemoryStorage(InMemoryContract):
    __test__ = True

    async def make_driver(self, tmp_path: Path, instance_id: str) -> InMemoryStorage:
        return InMemoryStorage(context=FakePluginContext(instance_id=instance_id), root=self.root)


class StrictStorage(InMemoryStorage):
    """Needs async setup, and refuses to be closed twice (or used after closing)."""

    created: list["StrictStorage"] = []  # noqa: RUF012 - shared on purpose

    def __init__(self, instance_id: str, root: InMemoryRoot) -> None:
        super().__init__(context=FakePluginContext(instance_id=instance_id), root=root)
        self.ready = False
        self.close_calls = 0
        StrictStorage.created.append(self)

    async def connect(self) -> None:
        await asyncio.sleep(0)
        self.ready = True

    async def aclose(self) -> None:
        self.close_calls += 1
        assert self.close_calls == 1, "aclose() called more than once"
        await super().aclose()


class TestStrictStorage(InMemoryContract):
    __test__ = True

    async def make_driver(self, tmp_path: Path, instance_id: str) -> StrictStorage:
        driver = StrictStorage(instance_id, self.root)
        await driver.connect()
        return driver

    async def test_driver_is_set_up_and_open_during_the_test(self, driver: StrictStorage):
        assert driver.ready and driver.close_calls == 0


@pytest.fixture(scope="module", autouse=True)
def _every_strict_driver_was_closed_exactly_once() -> Iterator[None]:
    StrictStorage.created.clear()
    yield
    assert [d.close_calls for d in StrictStorage.created] == [1] * len(StrictStorage.created)


def test_overriding_the_driver_fixture_is_refused():
    with pytest.raises(TypeError, match="make_driver"):

        class TestOwnFixture(StorageDriverContract):
            @pytest.fixture
            def driver(self) -> InMemoryStorage:  # pyright: ignore[reportIncompatibleMethodOverride]
                return InMemoryStorage()


def test_protocol_methods_do_not_shadow_builtins():
    """A method named like a builtin (``list``) shadows it in the class body, so a later
    ``-> list[str]`` annotation fails at import on Python 3.12 and 3.13."""
    for cls in (
        protocols.PluginBase,
        protocols.SourcePlugin,
        protocols.SetlistImporter,
        protocols.SetlistSearcher,
        protocols.StorageDriver,
        protocols.PlayerAdapter,
        InMemoryStorage,
    ):
        methods = {n for n, v in vars(cls).items() if inspect.isfunction(v)}
        assert not methods & set(dir(builtins)), cls


class _NoScan(dict):
    def __iter__(self):
        raise AssertionError("put/move/delete scanned every key")


async def test_in_memory_conflict_checks_do_not_scan_every_key(tmp_path: Path):
    src = tmp_path / "x"
    src.write_bytes(b"x")
    storage = InMemoryStorage()
    storage.root.objects = _NoScan()
    for i in range(50):
        await storage.put(f"a/b/{i}", src, ObjectMeta())
    await storage.put("c", src, ObjectMeta())
    for key in ("a", "a/b", "a/b/1/x", "c/d"):
        with pytest.raises(PluginError) as info:
            await storage.put(key, src, ObjectMeta())
        assert info.value.code == "storage.conflict"
    await storage.move("c", "c2")
    await storage.move("c2", "c2/inner")  # its own old name is not a conflict
    await storage.put("c2/other", src, ObjectMeta())
    await storage.delete("c2/other")
    await storage.move("c2/inner", "c2")  # its own folder is not a conflict either


async def test_in_memory_folder_index_is_cleaned_up(tmp_path: Path):
    src = tmp_path / "x"
    src.write_bytes(b"x")
    storage = InMemoryStorage()
    await storage.put("a/b/c", src, ObjectMeta())
    await storage.put("a/b/c", src, ObjectMeta())  # overwrite: counted once
    await storage.put("a/d", src, ObjectMeta())
    assert storage.root.folders == {"a": 2, "a/b": 1}
    await storage.move("a/b/c", "e/f")
    assert storage.root.folders == {"a": 1, "e": 1}
    await storage.delete("a/d")
    await storage.delete("e/f")
    assert storage.root.folders == {}
    await storage.put("a", src, ObjectMeta())  # "a" is no longer a folder
