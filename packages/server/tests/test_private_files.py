# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Private files and directories (PRD-0001 SEC-9, ADR-0017)."""

import os
import sqlite3
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from boardtape.private_files import (
    PRIVATE_DIR_MODE,
    PRIVATE_FILE_MODE,
    create_private_file,
    make_private_dir,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")


def mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


@pytest.fixture(params=[0o022, 0o002, 0o000, 0o277], ids=lambda m: f"umask-{m:03o}")
def umask(request: pytest.FixtureRequest) -> Iterator[int]:
    old = os.umask(request.param)
    try:
        yield request.param
    finally:
        os.umask(old)


def test_new_file_is_0600_whatever_the_umask(tmp_path: Path, umask: int):
    path = tmp_path / "boardtape.db"
    create_private_file(path)
    assert mode(path) == PRIVATE_FILE_MODE == 0o600
    assert path.stat().st_size == 0


def test_existing_file_is_left_alone(tmp_path: Path):
    path = tmp_path / "boardtape.db"
    path.write_bytes(b"data")
    path.chmod(0o640)
    with pytest.raises(FileExistsError):
        create_private_file(path)
    assert (mode(path), path.read_bytes()) == (0o640, b"data")


def test_a_link_is_never_followed(tmp_path: Path):
    target = tmp_path / "elsewhere"
    link = tmp_path / "boardtape.db.bak"
    link.symlink_to(target)
    with pytest.raises(FileExistsError):
        create_private_file(link)
    assert not target.exists()


def test_new_dir_is_0700(tmp_path: Path, umask: int):
    if umask & 0o700:
        pytest.skip("an owner-restricting umask also limits mkdir")
    path = tmp_path / "data"
    make_private_dir(path)
    assert mode(path) == PRIVATE_DIR_MODE == 0o700


def test_existing_dir_keeps_its_mode(tmp_path: Path):
    path = tmp_path / "data"
    path.mkdir(mode=0o755)
    path.chmod(0o755)
    make_private_dir(path)
    assert mode(path) == 0o755


def test_a_file_where_the_dir_should_be_is_an_error(tmp_path: Path):
    (tmp_path / "data").write_text("")
    with pytest.raises(FileExistsError):
        make_private_dir(tmp_path / "data")


def test_sqlite_fills_a_private_file_and_keeps_its_mode(tmp_path: Path):
    """What a database and a VACUUM INTO backup rely on: SQLite keeps the mode."""
    old = os.umask(0o022)
    try:
        database = tmp_path / "boardtape.db"
        create_private_file(database)
        conn = sqlite3.connect(database, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE t (x)")
            conn.execute("INSERT INTO t VALUES (1)")
            for suffix in ("-wal", "-shm"):
                assert mode(tmp_path / f"boardtape.db{suffix}") == 0o600
            backup = tmp_path / "boardtape.db.backup"
            create_private_file(backup)
            conn.execute("VACUUM INTO ?", (str(backup),))
        finally:
            conn.close()
    finally:
        os.umask(old)
    assert mode(database) == mode(backup) == 0o600
    copy = sqlite3.connect(backup)
    try:
        assert copy.execute("SELECT x FROM t").fetchall() == [(1,)]
    finally:
        copy.close()
