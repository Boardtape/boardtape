# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Replace a job's working copy with an edited temp sibling, durably.

Tags and chapters are never written into a file in place: a crash half way
through mutagen moving the audio data, or through ffmpeg, would leave a file
that probes fine but no longer decodes. They are written into a hidden temp
sibling (:func:`boardtape.storage.atomic.make_tmp_sibling`), which this module
then fsyncs and renames over the original, fsyncing the directory after.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

from ..storage.atomic import fsync_dir, safe_target_mode

_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
#: fsync errors that only mean "not supported here", not "the data is lost".
_FSYNC_UNSUPPORTED = {errno.EINVAL, errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)}


def replace_durably(tmp: Path, target: Path) -> None:
    """Give ``tmp`` ``target``'s mode, fsync it, rename it over ``target``, fsync the dir.

    The mode is :func:`~boardtape.storage.atomic.safe_target_mode`'s: never a
    planted file's setuid bits or another user's mode. Raises ``OSError``; the
    caller removes ``tmp`` if this fails. An error from fsyncing the directory
    (EIO) comes after the rename: ``target`` then has the new content, but it
    may not survive a crash, so it is still reported as a failed write.
    """
    mode = safe_target_mode(os.stat(target, follow_symlinks=False))
    fd = os.open(tmp, os.O_RDONLY | os.O_NOFOLLOW | _CLOEXEC)
    try:
        os.fchmod(fd, mode)  # not subject to the umask
        try:
            os.fsync(fd)
        except OSError as exc:
            if exc.errno not in _FSYNC_UNSUPPORTED:
                raise
    finally:
        os.close(fd)
    os.replace(tmp, target)
    fsync_dir(target.parent)
