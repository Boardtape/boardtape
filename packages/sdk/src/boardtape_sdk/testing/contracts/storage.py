# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""StorageDriver contract: behaviour every storage plugin must share.

Needs ``pytest-asyncio`` (installed with ``boardtape-sdk[testing]``); the class
marks its tests itself, so ``asyncio_mode`` doesn't matter.

The suite owns the driver's lifecycle, as the core does: a subclass overrides the
async :meth:`StorageDriverContract.make_driver` hook, and the suite's ``driver``
fixture awaits it and calls ``aclose()`` exactly once after each test. Don't
close the driver yourself, and don't override the ``driver`` fixture.

Drivers must report each object's SHA-256 ``content_hash`` and ``modified_at``. A
backend that truly can't sets ``reports_content_hash`` or ``reports_modified_at``
to False on its subclass, and then must report None rather than something else.
A driver that doesn't refuse a key that is also a folder of other keys (an object
store, which ADR-0009 allows) sets ``refuses_key_prefix_conflicts`` to False.
"""

from __future__ import annotations

import hashlib
import inspect
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest
import pytest_asyncio

from ...errors import PluginError
from ...models import ObjectMeta
from ...protocols import StorageDriver

BAD_KEYS = (
    "",
    "/abs",
    "../escape",
    "a/../b",
    "a//b",
    "a/./b",
    "a\\b",
    "C:/x",
    "nul\x00",
    "a/",
    "bidi\u202egpj.m4a",
    "Cafe\u0301",  # NFD
    "x" * 256,
    ".boardtape-trash/a",
    "a/.b.123.boardtape-tmp",
    "what?",
    'say "x"',
    "a|b",
    "a*",
    "<a>",
    "dot./x",
    "space /x",
    "CON",
    "a/nul.m4a",
    "Lpt\u00b9",
    "com0.txt",
    "a\ud800b",  # lone surrogate: a PluginError, not a UnicodeEncodeError
    "/".join(["\u00e9" * 127] * 4) + "/xxxxx",  # 1025 UTF-8 bytes, 517 characters
    "A/" + "\u00e9" * 128,  # a 256-byte segment of 128 characters
    "A/" + "\u20ac" * 85 + "x",  # a 256-byte segment of 86 characters
    "tag\U000e0068\U000e0069",  # tag characters outside an emoji flag
)
NON_STRING_KEYS: tuple[object, ...] = (None, 0, b"Artist/Set.m4a")
BAD_PREFIXES = ("/", "../", "a/../", "a//", "C:", "\x00", "a?", "CON/", "a./")


def sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class StorageDriverContract:
    """Subclass in a test module and override :meth:`make_driver`."""

    pytestmark = pytest.mark.asyncio
    #: Set to False only if the backend can't report a payload's SHA-256; its
    #: ``content_hash`` must then be None, never some other value.
    reports_content_hash: ClassVar[bool] = True
    #: Set to False only if the backend can't report modification times.
    reports_modified_at: ClassVar[bool] = True
    #: Set to False only if the backend may hold both ``a`` and ``a/b`` (an object
    #: store): refusing such a pair is a MAY, and a MUST only for filesystems.
    refuses_key_prefix_conflicts: ClassVar[bool] = True
    #: How far a backend's clock may be from the test machine's.
    clock_skew: ClassVar[timedelta] = timedelta(minutes=5)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if "driver" in cls.__dict__:
            raise TypeError(
                f"{cls.__name__} overrides the `driver` fixture: override the async "
                "make_driver(tmp_path) hook instead, and let the contract close the driver"
            )

    async def make_driver(self, tmp_path: Path) -> StorageDriver:
        """Build the driver under test; ``tmp_path`` is the test's own directory.

        Async, so a driver can do async setup (start a client, create a bucket).
        Don't close the driver: the contract calls ``aclose()`` exactly once.
        """
        raise NotImplementedError(f"{type(self).__name__} must override make_driver()")

    @pytest_asyncio.fixture
    async def driver(self, tmp_path: Path) -> AsyncIterator[StorageDriver]:
        driver = await self.make_driver(tmp_path)
        try:
            yield driver
        finally:
            await driver.aclose()

    @pytest.fixture
    def payload(self, tmp_path: Path) -> Path:
        src = tmp_path / "payload.bin"
        src.write_bytes(b"boardtape-contract\x00\xff" * 64)
        return src

    @pytest.fixture
    def other(self, tmp_path: Path) -> Path:
        src = tmp_path / "other.bin"
        src.write_bytes(b"a different payload")
        return src

    async def read(self, driver: StorageDriver, key: str, tmp_path: Path) -> bytes:
        out = tmp_path / "read.bin"
        out.unlink(missing_ok=True)
        await driver.get(key, out)
        return out.read_bytes()

    async def test_conforms_to_protocol(self, driver: StorageDriver) -> None:
        assert isinstance(driver, StorageDriver)  # only checks that the names exist...
        names = ("health", "aclose", "put", "get", "stat", "move", "delete", "presign_get")
        for name in (*names, "trash", "restore", "purge"):
            assert inspect.iscoroutinefunction(getattr(driver, name)), f"{name} must be async"
        listing = driver.iter_objects("")
        assert hasattr(listing, "__aiter__"), "iter_objects() must return an async iterator"
        aclose = getattr(listing, "aclose", None)
        if aclose is not None:
            await aclose()
        assert not inspect.iscoroutinefunction(driver.local_path), "local_path must be sync"
        assert not hasattr(driver, "open_range"), "open_range is reserved for Phase 2 (ADR-0009)"

    @pytest.mark.parametrize("key", BAD_KEYS)
    async def test_invalid_keys_are_refused(
        self, driver: StorageDriver, payload: Path, tmp_path: Path, key
    ):
        for call in (
            lambda: driver.put(key, payload, ObjectMeta()),
            lambda: driver.get(key, tmp_path / "out"),
            lambda: driver.stat(key),
            lambda: driver.delete(key),
            lambda: driver.move(key, "ok"),
            lambda: driver.move("ok", key),
        ):
            with pytest.raises(PluginError) as info:
                await call()
            assert info.value.code == "storage.invalid_key"

    async def test_invalid_dst_never_touches_src(
        self, driver: StorageDriver, payload: Path, tmp_path: Path
    ):
        await driver.put("src", payload, ObjectMeta())
        with pytest.raises(PluginError):
            await driver.move("src", "../escape")
        assert await self.read(driver, "src", tmp_path) == payload.read_bytes()

    @pytest.mark.parametrize("key", NON_STRING_KEYS, ids=repr)
    async def test_non_string_keys_are_refused(
        self, driver: StorageDriver, payload: Path, tmp_path: Path, key: Any
    ):
        for call in (
            lambda: driver.put(key, payload, ObjectMeta()),
            lambda: driver.get(key, tmp_path / "out"),
            lambda: driver.stat(key),
            lambda: driver.delete(key),
            lambda: driver.move(key, "ok"),
            lambda: driver.move("ok", key),
        ):
            with pytest.raises(PluginError) as info:
                await call()
            assert info.value.code == "storage.invalid_key"

    @pytest.mark.parametrize("prefix", BAD_PREFIXES)
    async def test_invalid_prefixes_are_refused(self, driver: StorageDriver, prefix: str):
        with pytest.raises(PluginError) as info:
            [o async for o in driver.iter_objects(prefix)]
        assert info.value.code == "storage.invalid_key"

    async def test_get_missing_is_not_found(self, driver: StorageDriver, tmp_path: Path):
        with pytest.raises(PluginError) as info:
            await driver.get("does/not/exist", tmp_path / "out")
        assert info.value.code == "storage.not_found"

    async def test_content_hash_is_the_payload_sha256(
        self, driver: StorageDriver, payload: Path, other: Path
    ):
        stored = await driver.put("h", payload, ObjectMeta())
        stat = await driver.stat("h")
        assert stat is not None
        if not self.reports_content_hash:
            assert stored.content_hash is None and stat.content_hash is None
            return
        assert stored.content_hash is not None, "put() returned no content_hash"
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", stored.content_hash)
        assert stored.content_hash == sha256(payload.read_bytes())
        assert stat.content_hash == stored.content_hash
        replaced = await driver.put("h", other, ObjectMeta())
        assert replaced.content_hash == sha256(other.read_bytes())

    async def test_modified_at_is_when_the_object_was_written(
        self, driver: StorageDriver, payload: Path
    ):
        before = datetime.now(UTC) - self.clock_skew
        stored = await driver.put("m", payload, ObjectMeta())
        stat = await driver.stat("m")
        after = datetime.now(UTC) + self.clock_skew
        assert stat is not None
        if not self.reports_modified_at:
            assert stored.modified_at is None and stat.modified_at is None
            return
        for found in (stored.modified_at, stat.modified_at):
            assert found is not None, "no modified_at"
            assert found.tzinfo is not None and before <= found <= after
        listed = [o async for o in driver.iter_objects("m")]
        assert [o.modified_at is not None for o in listed] == [True]

    async def test_put_stat_get_roundtrip(
        self, driver: StorageDriver, payload: Path, tmp_path: Path
    ):
        stored = await driver.put("Artist/Set.m4a", payload, ObjectMeta())
        assert stored.key == "Artist/Set.m4a"
        assert stored.size == payload.stat().st_size
        stat = await driver.stat("Artist/Set.m4a")
        assert stat is not None and stat.key == "Artist/Set.m4a" and stat.size == stored.size
        assert await self.read(driver, "Artist/Set.m4a", tmp_path) == payload.read_bytes()

    async def test_stat_missing_is_none(self, driver: StorageDriver):
        assert await driver.stat("does/not/exist") is None

    async def test_put_overwrites(
        self, driver: StorageDriver, payload: Path, other: Path, tmp_path: Path
    ):
        await driver.put("k", payload, ObjectMeta())
        stored = await driver.put("k", other, ObjectMeta())
        assert stored.size == other.stat().st_size
        assert await self.read(driver, "k", tmp_path) == other.read_bytes()

    async def test_move(self, driver: StorageDriver, payload: Path, tmp_path: Path):
        await driver.put("a/one", payload, ObjectMeta())
        moved = await driver.move("a/one", "b/two")
        assert moved.key == "b/two" and moved.size == payload.stat().st_size
        assert await driver.stat("a/one") is None
        assert await self.read(driver, "b/two", tmp_path) == payload.read_bytes()

    async def test_move_missing_is_not_found(self, driver: StorageDriver):
        with pytest.raises(PluginError) as info:
            await driver.move("does/not/exist", "dst")
        assert info.value.code == "storage.not_found"
        assert await driver.stat("dst") is None

    async def test_move_refuses_to_clobber(
        self, driver: StorageDriver, payload: Path, other: Path, tmp_path: Path
    ):
        await driver.put("x", payload, ObjectMeta())
        await driver.put("y", other, ObjectMeta())
        with pytest.raises(PluginError) as info:
            await driver.move("x", "y")
        assert info.value.code == "storage.exists"
        assert await self.read(driver, "x", tmp_path) == payload.read_bytes()
        assert await self.read(driver, "y", tmp_path) == other.read_bytes()

    async def test_move_onto_itself_is_a_no_op(
        self, driver: StorageDriver, payload: Path, tmp_path: Path
    ):
        await driver.put("same", payload, ObjectMeta())
        assert (await driver.move("same", "same")).key == "same"
        assert await self.read(driver, "same", tmp_path) == payload.read_bytes()

    async def test_key_and_prefix_conflict(
        self, driver: StorageDriver, payload: Path, tmp_path: Path
    ):
        if not self.refuses_key_prefix_conflicts:
            pytest.skip("the driver may hold a key that is also a folder (ADR-0009)")
        await driver.put("a/b", payload, ObjectMeta())
        with pytest.raises(PluginError) as info:
            await driver.put("a", payload, ObjectMeta())
        assert info.value.code == "storage.conflict"
        await driver.put("c", payload, ObjectMeta())
        with pytest.raises(PluginError) as info:
            await driver.put("c/d", payload, ObjectMeta())
        assert info.value.code == "storage.conflict"
        with pytest.raises(PluginError) as info:
            await driver.move("c", "a/b/e")
        assert info.value.code == "storage.conflict"
        assert await self.read(driver, "c", tmp_path) == payload.read_bytes()

    async def test_delete_is_idempotent(self, driver: StorageDriver, payload: Path):
        await driver.put("gone", payload, ObjectMeta())
        await driver.delete("gone")
        await driver.delete("gone")
        assert await driver.stat("gone") is None

    async def test_list_prefix(self, driver: StorageDriver, payload: Path):
        for key in ("p/1", "p/2", "pp/1", "q/1"):
            await driver.put(key, payload, ObjectMeta())
        keys = [o.key async for o in driver.iter_objects("p/")]
        assert sorted(keys) == ["p/1", "p/2"]  # plain string prefix, like S3
        everything = [o.key async for o in driver.iter_objects("")]
        assert sorted(everything) == ["p/1", "p/2", "pp/1", "q/1"]

    async def test_prefix_may_end_inside_a_segment(self, driver: StorageDriver, payload: Path):
        for key in ("A/.hidden", "A/..x", "A/CONCERT.m4a", "A/x y"):
            await driver.put(key, payload, ObjectMeta())
        assert sorted([o.key async for o in driver.iter_objects("A/.")]) == ["A/..x", "A/.hidden"]
        assert [o.key async for o in driver.iter_objects("A/..")] == ["A/..x"]
        assert [o.key async for o in driver.iter_objects("A/CON")] == ["A/CONCERT.m4a"]
        assert [o.key async for o in driver.iter_objects("A/x ")] == ["A/x y"]

    async def test_put_leaves_src(self, driver: StorageDriver, payload: Path):
        before = payload.read_bytes()
        await driver.put("kept", payload, ObjectMeta())
        assert payload.read_bytes() == before, "put() moved or changed its src"

    async def test_put_checks_a_given_content_hash(
        self, driver: StorageDriver, payload: Path, other: Path, tmp_path: Path
    ):
        right = sha256(payload.read_bytes())
        stored = await driver.put("checked", payload, ObjectMeta(content_hash=right))
        assert stored.size == payload.stat().st_size
        wrong = sha256(b"something else")
        with pytest.raises(PluginError) as info:
            await driver.put("refused", payload, ObjectMeta(content_hash=wrong))
        assert info.value.code == "storage.hash_mismatch"
        assert await driver.stat("refused") is None
        with pytest.raises(PluginError) as info:  # an overwrite is refused the same way
            await driver.put("checked", other, ObjectMeta(content_hash=wrong))
        assert info.value.code == "storage.hash_mismatch"
        assert await self.read(driver, "checked", tmp_path) == payload.read_bytes()

    async def test_get_is_atomic_at_dest(
        self, driver: StorageDriver, payload: Path, tmp_path: Path
    ):
        folder = tmp_path / "dest"
        folder.mkdir()
        dest = folder / "out.bin"
        dest.write_bytes(b"earlier")
        with pytest.raises(PluginError):
            await driver.get("does/not/exist", dest)
        assert dest.read_bytes() == b"earlier", "a failed get() touched dest"
        await driver.put("whole", payload, ObjectMeta())
        await driver.get("whole", dest)
        assert dest.read_bytes() == payload.read_bytes()
        assert [p.name for p in folder.iterdir()] == ["out.bin"], "get() left a temporary file"

    async def test_trash_and_restore(self, driver: StorageDriver, payload: Path, tmp_path: Path):
        await driver.put("A/Set.m4a", payload, ObjectMeta())
        trash_id = await driver.trash("A/Set.m4a")
        assert isinstance(trash_id, str) and trash_id
        assert await driver.stat("A/Set.m4a") is None
        assert [o.key async for o in driver.iter_objects("")] == []
        with pytest.raises(PluginError) as info:
            await driver.get("A/Set.m4a", tmp_path / "out")
        assert info.value.code == "storage.not_found"
        restored = await driver.restore(trash_id, "A/Set.m4a")
        assert restored.key == "A/Set.m4a" and restored.size == payload.stat().st_size
        assert await self.read(driver, "A/Set.m4a", tmp_path) == payload.read_bytes()
        with pytest.raises(PluginError) as info:  # a trash id is spent once restored
            await driver.restore(trash_id, "B/Set.m4a")
        assert info.value.code == "storage.not_found"

    async def test_restore_to_another_key(
        self, driver: StorageDriver, payload: Path, tmp_path: Path
    ):
        await driver.put("old", payload, ObjectMeta())
        trash_id = await driver.trash("old")
        await driver.restore(trash_id, "new/place")
        assert await driver.stat("old") is None
        assert await self.read(driver, "new/place", tmp_path) == payload.read_bytes()

    async def test_the_same_key_can_be_trashed_twice(
        self, driver: StorageDriver, payload: Path, other: Path, tmp_path: Path
    ):
        await driver.put("k", payload, ObjectMeta())
        first = await driver.trash("k")
        await driver.put("k", other, ObjectMeta())
        second = await driver.trash("k")
        assert first != second
        await driver.restore(first, "k")
        await driver.restore(second, "k2")
        assert await self.read(driver, "k", tmp_path) == payload.read_bytes()
        assert await self.read(driver, "k2", tmp_path) == other.read_bytes()

    async def test_restore_refuses_to_clobber(
        self, driver: StorageDriver, payload: Path, other: Path, tmp_path: Path
    ):
        await driver.put("x", payload, ObjectMeta())
        trash_id = await driver.trash("x")
        await driver.put("x", other, ObjectMeta())
        with pytest.raises(PluginError) as info:
            await driver.restore(trash_id, "x")
        assert info.value.code == "storage.exists"
        assert await self.read(driver, "x", tmp_path) == other.read_bytes()
        await driver.restore(trash_id, "y")  # still in the trash
        assert await self.read(driver, "y", tmp_path) == payload.read_bytes()

    async def test_trash_missing_is_not_found(self, driver: StorageDriver):
        with pytest.raises(PluginError) as info:
            await driver.trash("does/not/exist")
        assert info.value.code == "storage.not_found"

    async def test_restore_unknown_trash_id_is_not_found(self, driver: StorageDriver):
        with pytest.raises(PluginError) as info:
            await driver.restore("no-such-trash-id", "k")
        assert info.value.code == "storage.not_found"
        assert await driver.stat("k") is None

    async def test_purge(self, driver: StorageDriver, payload: Path):
        await driver.put("p", payload, ObjectMeta())
        trash_id = await driver.trash("p")
        await driver.purge(trash_id)
        await driver.purge(trash_id)  # idempotent, like delete
        await driver.purge("no-such-trash-id")
        with pytest.raises(PluginError) as info:
            await driver.restore(trash_id, "p")
        assert info.value.code == "storage.not_found"

    @pytest.mark.parametrize("key", BAD_KEYS[:6])
    async def test_trash_and_restore_check_keys(
        self, driver: StorageDriver, payload: Path, key: str
    ):
        with pytest.raises(PluginError) as info:
            await driver.trash(key)
        assert info.value.code == "storage.invalid_key"
        await driver.put("t", payload, ObjectMeta())
        trash_id = await driver.trash("t")
        with pytest.raises(PluginError) as info:
            await driver.restore(trash_id, key)
        assert info.value.code == "storage.invalid_key"
