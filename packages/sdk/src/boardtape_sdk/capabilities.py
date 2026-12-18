# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The capability vocabulary: what a plugin may put in its ``capabilities`` (ADR-0013).

Each plugin group has its own set of known capabilities, as the members of a
:class:`~enum.StrEnum`. Declare them with the constants::

    capabilities: ClassVar[frozenset[str]] = frozenset({SetlistCapability.IMPORT})

A capability the core does not know is ignored, not refused, so a plugin written
for a newer Boardtape still loads.
"""

from __future__ import annotations

from enum import StrEnum


class SourceCapability(StrEnum):
    """``boardtape.sources``: which kinds of ``SourceRef`` the source expands, and more."""

    #: Expands ``SourceKind.ITEM`` refs: single recordings.
    ITEM = "item"
    #: Expands ``SourceKind.PLAYLIST`` refs.
    PLAYLIST = "playlist"
    #: Expands ``SourceKind.CHANNEL`` refs.
    CHANNEL = "channel"
    #: Expands ``SourceKind.FEED`` refs.
    FEED = "feed"
    #: Implements ``SourceResolver.resolve``: follows short or redirecting links.
    RESOLVE = "resolve"


class SetlistCapability(StrEnum):
    """``boardtape.setlists``: what the provider does, and what its setlists carry."""

    #: Implements ``SetlistImporter``: reads files, pastes or URLs the user hands in.
    IMPORT = "import"
    #: Implements ``SetlistSearcher``: finds setlists in an external database.
    SEARCH = "search"
    #: Its setlists may carry start times.
    TIMED = "timed"
    #: Its setlists may come without start times.
    UNTIMED = "untimed"


class StorageCapability(StrEnum):
    """``boardtape.storage``: what the driver offers beyond the protocol's methods."""

    #: ``local_path`` returns a path on this machine for stored objects.
    LOCAL_PATH = "local_path"
    #: ``move`` within the driver is one atomic rename.
    ATOMIC_RENAME = "atomic_rename"
    #: ``presign_get`` returns URLs.
    PRESIGN = "presign"
    #: Reserved for ``open_range(key, start, length)``, a Phase 2 range read (ADR-0009).
    #: No SDK release defines the method yet, and the core never calls it.
    RANGE_READ = "range_read"


class PlayerCapability(StrEnum):
    """``boardtape.players``: no capabilities are defined yet."""
