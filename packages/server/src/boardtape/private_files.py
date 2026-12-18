# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Files and directories that only the Boardtape user may read (PRD-0001 SEC-9, ADR-0017).

The database files, every backup of them and the secrets key hold password
hashes and secrets, so each is created ``0600`` in a directory created ``0700``.
The mode is set when the file is created, never afterwards: a file created with
the usual umask (``022``) and narrowed later would be readable by everyone in
between.

The process umask is left alone. Published media must stay readable by the media
server, which usually runs as another user (``storage.atomic`` sets those modes).

SQLite gives a database's ``-wal``, ``-shm`` and ``-journal`` files the mode of
the database file, so creating the database file here is enough for all of them.
A ``VACUUM INTO`` backup is written into an existing empty file and keeps its
mode, so create the backup here first and then let SQLite fill it.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Read and write for the owner only.
PRIVATE_FILE_MODE = 0o600
#: Read, write and search for the owner only.
PRIVATE_DIR_MODE = 0o700

_CREATE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)


def create_private_file(path: Path) -> None:
    """Create ``path`` as an empty file only its owner can read and write (``0600``).

    Raises ``FileExistsError`` if anything is already at ``path`` (a link
    included, which is never followed), and any other ``OSError`` as it comes.
    The mode is exactly ``0600`` whatever the umask, which could otherwise leave
    the owner without write access.
    """
    fd = os.open(path, _CREATE_FLAGS, PRIVATE_FILE_MODE)
    try:
        os.fchmod(fd, PRIVATE_FILE_MODE)  # not subject to the umask
    except BaseException:
        os.close(fd)
        path.unlink(missing_ok=True)
        raise
    os.close(fd)


def make_private_dir(path: Path) -> None:
    """Create the directory ``path`` (``0700``) and its missing parents, unless it exists.

    An existing directory keeps its mode: it may be a bind mount or a volume
    that the operator set up. Missing parents get the default mode, as
    ``Path.mkdir`` gives them. Raises ``FileExistsError`` if ``path`` is a file.
    """
    path.mkdir(parents=True, exist_ok=True, mode=PRIVATE_DIR_MODE)
