# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""Boardtape plugin SDK: protocols, models and pure helpers.

The SDK is 0.x and unstable until Boardtape 1.0. Plugins should pin a compatible
range and declare it through their requires_sdk attribute.

**The public surface is what this module exports** (ADR-0013), plus the test
helpers in :mod:`boardtape_sdk.testing` (the ``testing`` extra). Import from
here: ``from boardtape_sdk import SourcePlugin, SourceRef``. Every other module
(``boardtape_sdk.models``, ``boardtape_sdk.keys`` and the rest) is private and may
change without notice.
"""

from importlib.metadata import PackageNotFoundError, version

from .capabilities import (
    PlayerCapability,
    SetlistCapability,
    SourceCapability,
    StorageCapability,
)
from .context import (
    JobContext,
    PluginContext,
    SecretStore,
)
from .errors import (
    AuthenticationError,
    EmptyImportError,
    HashMismatchError,
    HostNotDeclaredError,
    InvalidKeyError,
    InvalidSetlistError,
    KeyConflictError,
    MediaUnavailableError,
    NotALibraryError,
    ObjectExistsError,
    ObjectNotFoundError,
    OtherLibraryError,
    PluginConfigError,
    PluginError,
    RateLimitedError,
    ServiceUnavailableError,
)
from .hosts import (
    check_hosts,
    host_declared,
    url_host,
)
from .keys import (
    MAX_KEY_BYTES,
    MAX_SEGMENT_BYTES,
    PLACEHOLDER_SEGMENT,
    check_key,
    check_prefix,
    sanitize_segment,
)
from .marker import (
    LIBRARY_MARKER_NAME,
    check_library_marker,
    library_marker,
)
from .models import (
    CONTENT_HASH_PATTERN,
    MAX_DURATION_MS,
    MAX_START_MS,
    STORED_VALUE_PATTERN,
    DeliveryConventions,
    DownloadedMedia,
    EntryKind,
    EntryTime,
    HealthStatus,
    ImportPayload,
    LiveStatus,
    NotifyResult,
    ObjectMeta,
    PerformanceQuery,
    PluginHealth,
    PublishedChange,
    PublishedEvent,
    RateLimitPolicy,
    Rendition,
    SetlistCandidate,
    SetlistEntry,
    SourceChapter,
    SourceItem,
    SourceKind,
    SourceMetadata,
    SourceRef,
    StoredObject,
    TagSchema,
    Thumbnail,
    TimingSource,
    TrackRef,
    load_stored,
)
from .protocols import (
    PlayerAdapter,
    PluginBase,
    SetlistImporter,
    SetlistProvider,
    SetlistSearcher,
    SourcePlugin,
    SourceResolver,
    StorageDriver,
)
from .text import (
    clean_text,
)

try:
    __version__ = version("boardtape-sdk")
except PackageNotFoundError:  # pragma: no cover - running from a source tree
    __version__ = "0.0.0"

__all__ = [
    "CONTENT_HASH_PATTERN",
    "LIBRARY_MARKER_NAME",
    "MAX_DURATION_MS",
    "MAX_KEY_BYTES",
    "MAX_SEGMENT_BYTES",
    "MAX_START_MS",
    "PLACEHOLDER_SEGMENT",
    "STORED_VALUE_PATTERN",
    "AuthenticationError",
    "DeliveryConventions",
    "DownloadedMedia",
    "EmptyImportError",
    "EntryKind",
    "EntryTime",
    "HashMismatchError",
    "HealthStatus",
    "HostNotDeclaredError",
    "ImportPayload",
    "InvalidKeyError",
    "InvalidSetlistError",
    "JobContext",
    "KeyConflictError",
    "LiveStatus",
    "MediaUnavailableError",
    "NotALibraryError",
    "NotifyResult",
    "ObjectExistsError",
    "ObjectMeta",
    "ObjectNotFoundError",
    "OtherLibraryError",
    "PerformanceQuery",
    "PlayerAdapter",
    "PlayerCapability",
    "PluginBase",
    "PluginConfigError",
    "PluginContext",
    "PluginError",
    "PluginHealth",
    "PublishedChange",
    "PublishedEvent",
    "RateLimitPolicy",
    "RateLimitedError",
    "Rendition",
    "SecretStore",
    "ServiceUnavailableError",
    "SetlistCandidate",
    "SetlistCapability",
    "SetlistEntry",
    "SetlistImporter",
    "SetlistProvider",
    "SetlistSearcher",
    "SourceCapability",
    "SourceChapter",
    "SourceItem",
    "SourceKind",
    "SourceMetadata",
    "SourcePlugin",
    "SourceRef",
    "SourceResolver",
    "StorageCapability",
    "StorageDriver",
    "StoredObject",
    "TagSchema",
    "Thumbnail",
    "TimingSource",
    "TrackRef",
    "__version__",
    "check_hosts",
    "check_key",
    "check_library_marker",
    "check_prefix",
    "clean_text",
    "host_declared",
    "library_marker",
    "load_stored",
    "sanitize_segment",
    "url_host",
]
