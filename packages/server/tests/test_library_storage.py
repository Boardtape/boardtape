# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The library's marker is checked by the core, whatever its driver does (PUB-8, ADR-0027).

The driver here is the SDK's ``InMemoryStorage``, which checks nothing unless it
is asked to. Each call of the storage contract is tried on a library whose
marker is gone, as an unmounted share's is, and on one that holds another
instance's.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path

import pytest

from boardtape.pipeline.storage import LibraryStorage
from boardtape_sdk import (
    NotALibraryError,
    ObjectMeta,
    ObjectNotFoundError,
    OtherLibraryError,
    PluginError,
    StorageDriver,
    library_marker,
)
from boardtape_sdk.testing import InMemoryStorage

HELD, ABSENT, NEW = "Synthetic/Set.m4a", "Synthetic/Gone.m4a", "Synthetic/New.m4a"
IN_TRASH, OTHER_ID = "0" * 32, "1" * 32

Call = Callable[[LibraryStorage, Path], Awaitable[object]]


async def listed(storage: LibraryStorage, _: Path) -> list[str]:
    return [found.key async for found in storage.iter_objects("")]


#: Every call that must not reach a library that is not there.
CHECKED: dict[str, Call] = {
    "put": lambda s, tmp: s.put(NEW, tmp / "src.m4a", ObjectMeta()),
    "move": lambda s, _: s.move(HELD, NEW),
    "delete": lambda s, _: s.delete(HELD),
    "trash": lambda s, _: s.trash(HELD, OTHER_ID),
    "restore": lambda s, _: s.restore(IN_TRASH, NEW),
    "purge": lambda s, _: s.purge(IN_TRASH),
    "iter_objects": listed,
    "stat": lambda s, _: s.stat(ABSENT),
    "get": lambda s, tmp: s.get(ABSENT, tmp / "dest.m4a"),
}


@pytest.fixture
async def driver(tmp_path: Path) -> InMemoryStorage:
    (tmp_path / "src.m4a").write_bytes(b"synthetic audio")
    driver = InMemoryStorage()
    await driver.create_marker()
    for key in (HELD, "Synthetic/Trashed.m4a"):
        await driver.put(key, tmp_path / "src.m4a", ObjectMeta())
    await driver.trash("Synthetic/Trashed.m4a", IN_TRASH)
    return driver


@pytest.mark.parametrize("call", CHECKED)
@pytest.mark.parametrize(
    ("marker", "error"),
    [(None, NotALibraryError), (library_marker("elsewhere"), OtherLibraryError)],
    ids=["gone", "another library's"],
)
async def test_no_call_touches_a_library_that_is_not_the_instance_s(
    driver: InMemoryStorage,
    tmp_path: Path,
    call: str,
    marker: bytes | None,
    error: type[PluginError],
):
    driver.root.marker = marker
    objects, trash = dict(driver.root.objects), dict(driver.root.trash)
    with pytest.raises(error):
        await CHECKED[call](LibraryStorage(driver), tmp_path)
    assert (driver.root.objects, driver.root.trash) == (objects, trash)


@pytest.mark.parametrize("call", [name for name in CHECKED if name != "get"])
async def test_a_call_on_the_instance_s_own_library_goes_through(
    driver: InMemoryStorage, tmp_path: Path, call: str
):
    await CHECKED[call](LibraryStorage(driver), tmp_path)


async def test_a_read_that_finds_its_file_is_not_checked(driver: InMemoryStorage, tmp_path: Path):
    """The pipeline compares hashes wherever the content matters."""
    storage = LibraryStorage(driver)
    driver.root.marker = None
    found = await storage.stat(HELD)
    assert found is not None and found.key == HELD
    await storage.get(HELD, tmp_path / "dest.m4a")
    assert (tmp_path / "dest.m4a").read_bytes() == b"synthetic audio"


async def test_a_file_missing_from_a_library_that_is_there_is_missing(
    driver: InMemoryStorage, tmp_path: Path
):
    storage = LibraryStorage(driver)
    assert await storage.stat(ABSENT) is None
    with pytest.raises(ObjectNotFoundError):
        await storage.get(ABSENT, tmp_path / "dest.m4a")


async def test_the_marker_is_checked_again_at_every_write(driver: InMemoryStorage, tmp_path: Path):
    """PUB-8 says every write: a share may go away between two."""
    storage = LibraryStorage(driver)
    await storage.put(NEW, tmp_path / "src.m4a", ObjectMeta())
    driver.root.marker = None
    with pytest.raises(NotALibraryError):
        await storage.put(NEW, tmp_path / "src.m4a", ObjectMeta())


async def test_every_call_of_the_contract_is_wrapped(driver: InMemoryStorage):
    """A method added to the contract must be decided on here too."""
    storage = LibraryStorage(driver)
    contract: set[str] = getattr(StorageDriver, "__protocol_attrs__")  # noqa: B009
    lifecycle = {"id", "version", "requires_sdk", "capabilities", "config_model"}
    lifecycle |= {"health", "aclose", "create_marker"}  # not calls on a library's files
    calls = {name for name in contract if name not in lifecycle}
    assert calls <= {name for name in dir(storage) if not name.startswith("_")}
    assert calls - set(CHECKED) == {"check_marker", "local_path", "presign_get"}
    assert storage.local_path(HELD) is None
    assert await storage.presign_get(HELD, timedelta(minutes=1)) is None
