# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Secrets at rest: the key file and the encrypted ``secrets`` rows (4.2; CFG-6, SEC-9).

All values are synthetic and random for each run.
"""

from __future__ import annotations

import os
import secrets as std_secrets
import stat
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import PluginInstance, Secret
from boardtape.jobs.redact import REDACTOR
from boardtape.secrets import (
    KEY_FILE,
    SecretsKey,
    SecretsKeyError,
    UnreadableSecret,
    clear_secret,
    load_or_create_key,
    load_secrets,
    open_value,
    seal_value,
    secret_fields_of,
    set_secret,
)

POSIX = sys.platform != "win32"


def synthetic(label: str) -> str:
    return f"synthetic-{label}-{std_secrets.token_urlsafe(12)}"


# ---------------------------------------------------------------- the key file


@pytest.mark.skipif(not POSIX, reason="POSIX file modes")
def test_the_key_is_created_private_and_kept(tmp_path: Path):
    data = tmp_path / "data"
    key = load_or_create_key(data)
    path = data / KEY_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(data.stat().st_mode) == 0o700
    assert load_or_create_key(data) == key  # read again, never replaced
    assert [p.name for p in data.iterdir()] == [KEY_FILE]  # no staging file left


@pytest.mark.skipif(not POSIX, reason="POSIX file modes")
def test_the_key_is_private_whatever_the_umask(tmp_path: Path):
    old = os.umask(0)
    try:
        load_or_create_key(tmp_path)
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / KEY_FILE).stat().st_mode) == 0o600


def test_a_key_that_appears_first_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Two servers starting at once: the second link fails, and it reads the first one's key."""
    first = SecretsKey.generate()
    real_link = os.link

    def link_after_another(src: str, dst: str) -> None:
        Path(dst).write_bytes(first.encoded())  # the other server got there first
        real_link(src, dst)

    monkeypatch.setattr(os, "link", link_after_another)
    assert load_or_create_key(tmp_path) == first
    assert [p.name for p in tmp_path.iterdir()] == [KEY_FILE]


@pytest.mark.parametrize(
    ("content", "error"),
    [
        (b"", "is not a key"),
        (b"not base64 at all!\n", "is not a key"),
        (b"c2hvcnQ=\n", "is not a key"),  # base64 of a value that is too short
        (b"A" * 2000, "too long"),
    ],
)
def test_a_damaged_key_stops_the_server_and_is_not_replaced(
    tmp_path: Path, content: bytes, error: str
):
    path = tmp_path / KEY_FILE
    path.write_bytes(content)
    with pytest.raises(SecretsKeyError, match=error) as caught:
        load_or_create_key(tmp_path)
    assert caught.value.hint and "backup" in caught.value.hint
    assert path.read_bytes() == content


@pytest.mark.skipif(not POSIX or os.geteuid() == 0, reason="POSIX permissions, not as root")
def test_an_unreadable_key_stops_the_server(tmp_path: Path):
    path = tmp_path / KEY_FILE
    path.write_bytes(SecretsKey.generate().encoded())
    path.chmod(0)
    try:
        with pytest.raises(SecretsKeyError, match="Cannot read"):
            load_or_create_key(tmp_path)
    finally:
        path.chmod(0o600)


def test_the_key_id_names_the_key_and_reveals_nothing():
    key = SecretsKey.generate()
    assert key.key_id == SecretsKey(key.material).key_id
    assert key.key_id != SecretsKey.generate().key_id
    assert len(key.key_id) == 16
    assert key.material.hex()[:16] != key.key_id
    assert key.material.hex() not in repr(key)
    assert SecretsKey.decode(key.encoded()) == key


# ---------------------------------------------------------------- sealing


def test_a_sealed_value_opens_only_for_its_instance_field_and_key():
    key = SecretsKey.generate()
    value = synthetic("token")
    sealed = seal_value(key, 7, "token", value)
    assert value.encode() not in sealed
    assert open_value(key, 7, "token", sealed) == value
    assert seal_value(key, 7, "token", value) != sealed  # a fresh nonce each time
    for other in (
        lambda: open_value(key, 8, "token", sealed),  # another instance's row
        lambda: open_value(key, 7, "password", sealed),  # another field
        lambda: open_value(SecretsKey.generate(), 7, "token", sealed),  # another key
        lambda: open_value(key, 7, "token", sealed[:-1] + bytes([sealed[-1] ^ 1])),
        lambda: open_value(key, 7, "token", b"\x02" + sealed[1:]),  # an unknown format
        lambda: open_value(key, 7, "token", b"\x01"),
    ):
        with pytest.raises(UnreadableSecret) as caught:
            other()
        assert value not in str(caught.value)


def test_unicode_values_round_trip():
    key = SecretsKey.generate()
    value = "synthetic-\u00e9t\u00e9-\U0001f511-" + std_secrets.token_hex(4)
    assert open_value(key, 1, "f", seal_value(key, 1, "f", value)) == value


# ---------------------------------------------------------------- the table


@pytest.fixture
async def engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'secrets.db'}")
    try:
        await migrate.upgrade_async(engine)
        yield engine
    finally:
        await engine.dispose()


async def add_instance(db: AsyncSession) -> int:
    row = PluginInstance(kind="source", plugin="synthetic", name=synthetic("name"), config={})
    db.add(row)
    await db.flush()
    return row.id


async def test_set_load_replace_and_clear(engine: AsyncEngine):
    key = SecretsKey.generate()
    first, second, other = synthetic("first"), synthetic("second"), synthetic("other")
    async with AsyncSession(engine) as db:
        instance = await add_instance(db)
        await set_secret(db, key, instance, "token", first)
        await set_secret(db, key, instance, "password", other)
        await db.commit()
        stored = await load_secrets(db, key, instance)
        assert dict(stored.values) == {"token": first, "password": other}
        assert stored.get("token") == first and stored.get("missing") is None
        assert stored.unreadable == {}
        assert first not in repr(stored)

        await set_secret(db, key, instance, "token", second)  # replaces the row
        await clear_secret(db, instance, "password")
        await clear_secret(db, instance, "never-set")
        await db.commit()
        assert dict((await load_secrets(db, key, instance)).values) == {"token": second}
        rows = (await db.scalars(select(Secret))).all()
        assert [(r.field, r.key_id) for r in rows] == [("token", key.key_id)]
        assert await secret_fields_of(db, [instance, instance + 1]) == {
            instance: frozenset({"token"}),
            instance + 1: frozenset(),
        }


async def test_values_are_registered_with_the_redactor(engine: AsyncEngine):
    key = SecretsKey.generate()
    written, read = synthetic("written"), synthetic("read")
    async with AsyncSession(engine) as db:
        instance = await add_instance(db)
        try:
            await set_secret(db, key, instance, "a", written)
            assert written in REDACTOR
            db.add(
                Secret(
                    plugin_instance_id=instance,
                    field="b",
                    ciphertext=seal_value(key, instance, "b", read),
                    key_id=key.key_id,
                )
            )
            await db.flush()
            assert read not in REDACTOR
            await load_secrets(db, key, instance)
            assert read in REDACTOR
        finally:
            REDACTOR.discard(written)
            REDACTOR.discard(read)


async def test_a_secret_from_another_key_is_unreadable_not_an_error(engine: AsyncEngine):
    old, new = SecretsKey.generate(), SecretsKey.generate()
    value = synthetic("old")
    async with AsyncSession(engine) as db:
        instance = await add_instance(db)
        await set_secret(db, old, instance, "token", value)
        db.add(
            Secret(
                plugin_instance_id=instance,
                field="damaged",
                ciphertext=b"\x01" + b"\x00" * 40,
                key_id=new.key_id,
            )
        )
        await db.commit()
        stored = await load_secrets(db, new, instance)
        assert stored.values == {}
        assert set(stored.unreadable) == {"token", "damaged"}
        assert "another secrets key" in stored.unreadable["token"]
        assert stored.names == {"token", "damaged"}
        assert value not in repr(stored.unreadable)


async def test_a_copy_of_the_database_alone_reveals_no_secret(engine: AsyncEngine, tmp_path: Path):
    """CFG-6: the stored bytes hold neither the value nor the key."""
    key = SecretsKey.generate()
    value = synthetic("at-rest")
    async with AsyncSession(engine) as db:
        instance = await add_instance(db)
        await set_secret(db, key, instance, "token", value)
        await db.commit()
    await engine.dispose()
    files = b"".join(p.read_bytes() for p in tmp_path.glob("secrets.db*"))
    assert value.encode() not in files
    assert key.material not in files and key.encoded().strip() not in files
