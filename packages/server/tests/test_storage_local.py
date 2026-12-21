# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The local storage driver: the SDK contract, the library marker, case-folded conflicts."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from boardtape.builtin.storage_local import (
    MARKER_NAME,
    TRASH_NAME,
    LocalStorage,
    LocalStorageConfig,
)
from boardtape_sdk import ObjectMeta, PluginContext, PluginError, StorageDriver, library_marker
from boardtape_sdk.testing import FakePluginContext
from boardtape_sdk.testing.contracts import StorageDriverContract

TRASH_ID = "0123456789abcdef" * 2


def make(root: Path, instance_id: str = "test") -> LocalStorage:
    return LocalStorage(LocalStorageConfig(root=root), FakePluginContext(instance_id=instance_id))


class TestLocalStorageContract(StorageDriverContract):
    async def make_driver(self, tmp_path: Path, context: PluginContext) -> LocalStorage:
        library = tmp_path / "library"
        library.mkdir(exist_ok=True)
        return LocalStorage(LocalStorageConfig(root=library), context)

    async def remove_marker(self, driver: StorageDriver, tmp_path: Path) -> None:
        (tmp_path / "library" / MARKER_NAME).unlink()


@pytest.fixture
def library(tmp_path: Path) -> Path:
    root = tmp_path / "library"
    root.mkdir()
    return root


@pytest.fixture
async def driver(library: Path):
    storage = make(library)
    await storage.create_marker()
    yield storage
    await storage.aclose()


@pytest.fixture
def payload(tmp_path: Path) -> Path:
    src = tmp_path / "payload.bin"
    src.write_bytes(b"synthetic set\x00" * 32)
    return src


async def refused(call, code: str) -> PluginError:
    with pytest.raises(PluginError) as info:
        await call
    assert info.value.code == code, info.value
    return info.value


def library_files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


# ---- configuration -------------------------------------------------------------------


@pytest.mark.parametrize("root", ["library", "./library", "/srv/../etc"])
def test_root_must_be_an_absolute_plain_path(root: str):
    with pytest.raises(ValidationError):
        LocalStorageConfig(root=Path(root))


def test_local_path_is_under_the_root(library: Path):
    storage = make(library)
    assert storage.local_path("Artist/Set.m4a") == library / "Artist" / "Set.m4a"
    with pytest.raises(PluginError):
        storage.local_path("../escape")


# ---- the library marker (PUB-8, LIB-3) -----------------------------------------------


async def test_create_marker_names_the_instance(library: Path):
    storage = make(library, "instance-1")
    await storage.create_marker()
    marker = json.loads((library / MARKER_NAME).read_text("utf-8"))
    assert marker == {"format": 1, "instance": "instance-1"}
    before = (library / MARKER_NAME).stat().st_mtime_ns
    await storage.create_marker()  # idempotent for the same instance
    assert (library / MARKER_NAME).stat().st_mtime_ns == before
    assert (await storage.health()).status == "ok"


async def test_create_marker_never_creates_the_root(tmp_path: Path):
    missing = tmp_path / "not-mounted"
    error = await refused(make(missing).create_marker(), "storage.not_a_library")
    assert "does not exist" in error.message
    assert not missing.exists()


async def test_create_marker_refuses_another_instances_library(library: Path):
    await make(library, "first").create_marker()
    await refused(make(library, "second").create_marker(), "storage.other_library")
    assert json.loads((library / MARKER_NAME).read_text("utf-8"))["instance"] == "first"


async def test_every_call_needs_the_marker(library: Path, payload: Path, tmp_path: Path):
    storage = make(library)
    (library / "Artist").mkdir()
    (library / "Artist" / "Set.m4a").write_bytes(b"left by someone")
    calls = [
        storage.put("Artist/New.m4a", payload, ObjectMeta()),
        storage.get("Artist/Set.m4a", tmp_path / "out"),
        storage.stat("Artist/Set.m4a"),
        storage.move("Artist/Set.m4a", "Artist/Moved.m4a"),
        storage.delete("Artist/Set.m4a"),
        storage.trash("Artist/Set.m4a", TRASH_ID),
        storage.restore("0" * 32, "Artist/Back.m4a"),
        storage.purge("0" * 32),
    ]
    for call in calls:
        error = await refused(call, "storage.not_a_library")
        assert error.retryable and error.hint and "mounted" in error.hint
    with pytest.raises(PluginError) as info:
        [o async for o in storage.iter_objects("")]
    assert info.value.code == "storage.not_a_library"
    assert library_files(library) == ["Artist/Set.m4a"]
    assert not (tmp_path / "out").exists()
    health = await storage.health()
    assert health.status == "fail" and health.hint and "mounted" in health.hint


async def test_an_unmounted_library_is_never_created(tmp_path: Path, payload: Path):
    missing = tmp_path / "mnt" / "library"
    storage = make(missing)
    error = await refused(
        storage.put("Artist/Set.m4a", payload, ObjectMeta()), "storage.not_a_library"
    )
    assert "does not exist" in error.message
    assert not missing.exists() and not missing.parent.exists()
    assert (await storage.health()).status == "fail"


async def test_the_wrong_share_is_refused(library: Path, payload: Path):
    await make(library, "another-boardtape").create_marker()
    storage = make(library, "this-boardtape")
    await refused(storage.put("Artist/Set.m4a", payload, ObjectMeta()), "storage.other_library")
    assert library_files(library) == [MARKER_NAME]
    assert (await storage.health()).status == "fail"


@pytest.mark.parametrize(
    "content",
    [b"", b"not json", b"[]", b'{"instance": 7}', b"\xff", library_marker("test") + b" " * 4096],
    ids=["empty", "text", "list", "number", "bytes", "too long"],
)
async def test_a_damaged_marker_is_another_library(library: Path, payload: Path, content: bytes):
    (library / MARKER_NAME).write_bytes(content)
    await refused(make(library).put("k", payload, ObjectMeta()), "storage.other_library")


async def test_a_symlinked_marker_is_not_a_marker(library: Path, tmp_path: Path, payload: Path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text(json.dumps({"format": 1, "instance": "test"}))
    (library / MARKER_NAME).symlink_to(elsewhere)
    await refused(make(library).put("k", payload, ObjectMeta()), "storage.not_a_library")


async def test_the_root_may_be_a_symlink(tmp_path: Path, library: Path, payload: Path):
    link = tmp_path / "mounted"
    link.symlink_to(library, target_is_directory=True)
    storage = make(link)
    await storage.create_marker()
    await storage.put("Artist/Set.m4a", payload, ObjectMeta())
    assert (library / "Artist" / "Set.m4a").read_bytes() == payload.read_bytes()


# ---- case-folded conflicts (PUB-9) ---------------------------------------------------


@pytest.mark.parametrize(
    "variant", ["artist/Set.m4a", "ARTIST/Other.m4a", "Artist/set.m4a", "Artist/SET.M4A"]
)
async def test_a_key_that_differs_only_in_case_is_a_conflict(
    driver: LocalStorage, library: Path, payload: Path, tmp_path: Path, variant: str
):
    await driver.put("Artist/Set.m4a", payload, ObjectMeta())
    other = tmp_path / "other.bin"
    other.write_bytes(b"something else")
    error = await refused(driver.put(variant, other, ObjectMeta()), "storage.conflict")
    assert "letter case" in error.message
    assert library_files(library) == [MARKER_NAME, "Artist/Set.m4a"]
    assert (library / "Artist" / "Set.m4a").read_bytes() == payload.read_bytes()


async def test_moves_and_restores_check_case_too(
    driver: LocalStorage, library: Path, payload: Path
):
    await driver.put("Artist/Set.m4a", payload, ObjectMeta())
    await driver.put("Other/Set.m4a", payload, ObjectMeta())
    await refused(driver.move("Other/Set.m4a", "artist/Set 2.m4a"), "storage.conflict")
    trash_id = TRASH_ID
    await driver.trash("Other/Set.m4a", trash_id)
    await refused(driver.restore(trash_id, "ARTIST/Set 2.m4a"), "storage.conflict")
    restored = await driver.restore(trash_id, "Artist/Set 2.m4a")  # still in the trash
    assert restored.key == "Artist/Set 2.m4a"


async def test_case_folding_covers_non_ascii_letters(driver: LocalStorage, payload: Path):
    await driver.put("Caf\u00e9/Set.m4a", payload, ObjectMeta())
    await refused(driver.put("CAF\u00c9/Set.m4a", payload, ObjectMeta()), "storage.conflict")


async def test_a_file_on_the_way_is_a_conflict(driver: LocalStorage, payload: Path):
    await driver.put("Artist", payload, ObjectMeta())
    await refused(driver.put("Artist/Set.m4a", payload, ObjectMeta()), "storage.conflict")
    await refused(driver.put("artist/Set.m4a", payload, ObjectMeta()), "storage.conflict")


async def test_something_other_than_a_file_at_the_key_is_a_conflict(
    driver: LocalStorage, library: Path, payload: Path, tmp_path: Path
):
    os.mkfifo(library / "pipe")
    (library / "link").symlink_to(tmp_path / "payload.bin")
    for key in ("pipe", "link"):
        await refused(driver.put(key, payload, ObjectMeta()), "storage.conflict")
        assert await driver.stat(key) is None
    assert (library / "link").is_symlink()


# ---- content, symlinks and listing ---------------------------------------------------


async def test_unchanged_content_is_not_rewritten(
    driver: LocalStorage, library: Path, payload: Path
):
    first = await driver.put("Artist/Set.m4a", payload, ObjectMeta())
    before = (library / "Artist" / "Set.m4a").stat()
    second = await driver.put("Artist/Set.m4a", payload, ObjectMeta())
    after = (library / "Artist" / "Set.m4a").stat()
    assert (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)
    assert second == first


async def test_a_changed_file_gets_a_new_hash(driver: LocalStorage, library: Path, payload: Path):
    stored = await driver.put("Set.m4a", payload, ObjectMeta())
    target = library / "Set.m4a"
    st = target.stat()
    target.write_bytes(b"X" * st.st_size)  # same size...
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))  # ...and the same mtime
    now = await driver.stat("Set.m4a")
    assert now is not None and now.content_hash != stored.content_hash


async def test_a_hash_mismatch_leaves_no_temp_file(
    driver: LocalStorage, library: Path, payload: Path
):
    wrong = ObjectMeta(content_hash="sha256:" + "0" * 64)
    await refused(driver.put("Artist/Set.m4a", payload, wrong), "storage.hash_mismatch")
    assert library_files(library) == [MARKER_NAME]


async def test_writes_never_go_through_a_symlinked_folder(
    driver: LocalStorage, library: Path, tmp_path: Path, payload: Path
):
    outside = tmp_path / "outside"
    outside.mkdir()
    (library / "Artist").symlink_to(outside, target_is_directory=True)
    await refused(driver.put("Artist/Set.m4a", payload, ObjectMeta()), "storage.conflict")
    assert await driver.stat("Artist/Set.m4a") is None
    assert list(outside.iterdir()) == []


async def test_listing_skips_links_reserved_names_and_invalid_keys(
    driver: LocalStorage, library: Path, tmp_path: Path, payload: Path
):
    await driver.put("Artist/Set.m4a", payload, ObjectMeta())
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "Leak.m4a").write_bytes(b"not in the library")
    (library / "Linked").symlink_to(outside, target_is_directory=True)
    (library / "Artist" / "Link.m4a").symlink_to(outside / "Leak.m4a")
    (library / "Artist" / "what?.m4a").write_bytes(b"a name the key rules refuse")
    (library / "Artist" / ".Set.m4a.abc.boardtape-tmp").write_bytes(b"half written")
    trash_id = TRASH_ID
    await driver.trash("Artist/Set.m4a", trash_id)
    await driver.put("Artist/Set.m4a", payload, ObjectMeta())
    assert [o.key async for o in driver.iter_objects("")] == ["Artist/Set.m4a"]
    assert [o.key async for o in driver.iter_objects("Linked/")] == []
    await driver.purge(trash_id)


# ---- the trash -----------------------------------------------------------------------


async def test_trash_is_a_hidden_folder_at_the_root(
    driver: LocalStorage, library: Path, payload: Path
):
    await driver.put("Artist/Set.m4a", payload, ObjectMeta())
    trash_id = TRASH_ID
    await driver.trash("Artist/Set.m4a", trash_id)
    assert (library / TRASH_NAME / trash_id / "Set.m4a").read_bytes() == payload.read_bytes()
    await driver.restore(trash_id, "Artist/Set.m4a")
    assert not (library / TRASH_NAME / trash_id).exists()
    trash_id = TRASH_ID
    await driver.trash("Artist/Set.m4a", trash_id)
    await driver.purge(trash_id)
    assert not (library / TRASH_NAME / trash_id).exists()


@pytest.mark.parametrize(
    "trash_id", ["..", "../library", "", "0" * 31, "0" * 33, "A" * 32, "/etc", None, 1]
)
async def test_odd_trash_ids_are_unknown(
    driver: LocalStorage, library: Path, payload: Path, trash_id
):
    await driver.put("Set.m4a", payload, ObjectMeta())
    await refused(driver.restore(trash_id, "Back.m4a"), "storage.not_found")
    await driver.purge(trash_id)
    assert library_files(library) == [MARKER_NAME, "Set.m4a"]


@pytest.mark.parametrize("trash_id", ["..", "../library", "", "0" * 31, "A" * 32, None])
async def test_a_file_is_never_trashed_under_an_odd_id(
    driver: LocalStorage, library: Path, payload: Path, trash_id
):
    """The id becomes a folder's name, so only the ids the contract describes will do."""
    await driver.put("Set.m4a", payload, ObjectMeta())
    await refused(driver.trash("Set.m4a", trash_id), "storage.invalid_key")
    assert library_files(library) == [MARKER_NAME, "Set.m4a"]


async def test_a_trash_id_that_holds_a_file_is_refused(
    driver: LocalStorage, library: Path, payload: Path
):
    """Two files under one id could not be told apart, and neither could be restored."""
    await driver.put("One.m4a", payload, ObjectMeta())
    await driver.put("Two.m4a", payload, ObjectMeta())
    await driver.trash("One.m4a", TRASH_ID)
    await refused(driver.trash("Two.m4a", TRASH_ID), "storage.exists")
    assert (library / "Two.m4a").exists()
    await driver.restore(TRASH_ID, "One.m4a")


async def test_purge_never_follows_a_symlink_in_the_trash(
    driver: LocalStorage, library: Path, tmp_path: Path
):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.m4a").write_bytes(b"keep")
    (library / TRASH_NAME).mkdir()
    trash_id = "f" * 32
    (library / TRASH_NAME / trash_id).symlink_to(outside, target_is_directory=True)
    with pytest.raises(PluginError):
        await driver.purge(trash_id)
    assert (outside / "keep.m4a").read_bytes() == b"keep"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
async def test_a_write_error_names_the_key_and_says_what_to_check(
    driver: LocalStorage, library: Path, payload: Path
):
    (library / "Locked").mkdir()
    (library / "Locked").chmod(0o555)
    try:
        error = await refused(driver.put("Locked/Set.m4a", payload, ObjectMeta()), "local.io_error")
    finally:
        (library / "Locked").chmod(0o755)
    assert "Locked/Set.m4a" in error.message
    assert error.hint is not None and not error.retryable


async def test_put_takes_only_a_regular_file(driver: LocalStorage, library: Path, tmp_path: Path):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    await refused(driver.put("Set.m4a", fifo, ObjectMeta()), "local.io_error")
    assert library_files(library) == [MARKER_NAME]
