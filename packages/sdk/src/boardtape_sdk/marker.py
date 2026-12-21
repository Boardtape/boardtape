# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""The library marker: the small file or object that says whose library a root is (ADR-0027).

A storage driver writes it once, when a library is created
(:meth:`~boardtape_sdk.StorageDriver.create_marker`), and reads it whenever the
core asks (:meth:`~boardtape_sdk.StorageDriver.check_marker`), so that an
unmounted share or the wrong bucket is never written to, or read as empty. On a
file system it is the file :data:`LIBRARY_MARKER_NAME` at the root; on an object
store, an object of that name directly under the configured prefix. The content
is the same everywhere: :func:`library_marker` makes it and
:func:`check_library_marker` checks it.

:func:`~boardtape_sdk.check_key` refuses the name in every key, so the marker is
never an object of the library, and a driver never lists it.
"""

from __future__ import annotations

import json
from typing import Final

from .errors import NotALibraryError, OtherLibraryError

#: The marker's name, directly under the library's root or prefix.
LIBRARY_MARKER_NAME: Final = ".boardtape-library"

_FORMAT = 1


def library_marker(instance_id: str) -> bytes:
    """The content of the marker of ``instance_id``'s library.

    ``instance_id`` is the driver's own :attr:`PluginContext.instance_id`.
    """
    data = {"format": _FORMAT, "instance": instance_id}
    return (json.dumps(data, sort_keys=True) + "\n").encode()


def check_library_marker(
    content: bytes | None, instance_id: str, *, where: str = "the storage"
) -> None:
    """Return if ``content`` is the marker of ``instance_id``'s library; raise if it isn't.

    ``content`` is what the driver read, or None when there is no marker.
    ``where`` names the root in the message, for example ``"the folder /library"``.

    Raises :class:`~boardtape_sdk.NotALibraryError` when there is no marker, and
    :class:`~boardtape_sdk.OtherLibraryError` for another instance's marker or
    one that cannot be read as a marker.
    """
    if content is None:
        raise NotALibraryError(
            f"{where} is not a Boardtape library: it has no {LIBRARY_MARKER_NAME}",
            hint=(
                "Is the library's storage mounted or reachable? Boardtape writes only to a "
                f"place that holds its {LIBRARY_MARKER_NAME}."
            ),
        )
    if _instance_of(content) != instance_id:
        raise OtherLibraryError(
            f"{where} holds another Boardtape library",
            hint=(
                "Is it the right share, folder or bucket? If that library is no longer used, "
                f"remove its {LIBRARY_MARKER_NAME} file first."
            ),
        )


def _instance_of(content: bytes) -> object:
    """The instance id a marker names; None when it cannot be read as a marker."""
    try:
        found = json.loads(content)
    except (ValueError, RecursionError):  # not JSON, or not UTF-8
        return None
    return found.get("instance") if isinstance(found, dict) else None
