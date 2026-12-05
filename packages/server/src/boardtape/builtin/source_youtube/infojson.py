# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Remove cookie values and credential headers from the ``.info.json`` files yt-dlp writes.

yt-dlp stores, for every format (and for the selected download at the top
level), a ``cookies`` field holding the *values* of the cookies its jar would
send to that URL (``YoutubeDL._calc_headers``). ``--clean-info-json`` does not
remove it, and no yt-dlp option stops it being written. With a cookie file
configured, the job's ``<id>.info.json`` therefore contains account cookies.

yt-dlp also writes an ``http_headers`` mapping wherever a request would be made
(the top level, every entry of ``formats``, ``requested_formats`` and
``requested_downloads``, thumbnails and subtitles): the extractor's headers
merged with the global ones, including any ``--add-headers`` value. Headers that
can carry a credential (see :func:`is_credential_header`) are removed from every
``http_headers`` mapping, at any depth.

The Phase 1 download job must call ``scrub_info_json`` on every
``*.info.json`` in the workdir after yt-dlp exits and before it reads, stores,
logs or publishes the file. If it raises, the file has already been deleted
(best effort: the error says if it could not be); the job must not use it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from boardtape_sdk.errors import PluginError

#: Field yt-dlp fills with cookie values, at any depth.
COOKIES_FIELD = "cookies"
#: Field holding a request's headers, at any depth.
HEADERS_FIELD = "http_headers"
#: Header names (lower case) that carry credentials.
_CREDENTIAL_HEADERS = frozenset(
    {"cookie", "set-cookie", "cookie2", "authorization", "proxy-authorization"}
)
#: A header whose lower-cased name contains one of these is treated as a
#: credential too: ``X-Goog-Api-Key``, ``X-YouTube-Identity-Token``,
#: ``X-Goog-Visitor-Id``, ``X-Csrf-Token``, ``X-Auth-...``. A harmless header
#: dropped by mistake costs nothing: the file is metadata, not a request.
_CREDENTIAL_PARTS = (
    "auth",
    "token",
    "cookie",
    "secret",
    "session",
    "password",
    "passwd",
    "key",
    "signature",
    "credential",
    "csrf",
    "xsrf",
    "identity",
    "visitor",
)


class InfoJsonScrubError(PluginError):
    """``scrub_info_json`` could not make the file safe; it was deleted (if possible)."""

    def __init__(self, message: str) -> None:
        super().__init__(
            "youtube.info_json_scrub_failed",
            message,
            hint="Check the job's work directory (free space, permissions) and retry the job.",
        )


def is_credential_header(name: object) -> bool:
    """Does an ``http_headers`` entry named ``name`` (any case) possibly carry a credential?"""
    lowered = str(name).strip().lower()
    return lowered in _CREDENTIAL_HEADERS or any(part in lowered for part in _CREDENTIAL_PARTS)


def scrub_cookies(value: object) -> tuple[object, int]:
    """``value`` without cookie fields or credential headers, and how many went. Pure.

    Removes every ``cookies`` key from every mapping, however deeply nested,
    and the credential entries (see :func:`is_credential_header`) of every
    ``http_headers`` mapping. Iterative, so no nesting depth raises
    ``RecursionError``. ``value`` must be a tree, as ``json.loads`` returns it.
    """
    removed = 0
    root: list[Any] = [None]
    # (source value, the container its copy goes into, the key or index there)
    stack: list[tuple[object, Any, Any]] = [(value, root, 0)]
    while stack:
        source, parent, slot = stack.pop()
        if isinstance(source, dict):
            out: dict[Any, Any] = {}
            parent[slot] = out
            for key, item in source.items():
                if key == COOKIES_FIELD:
                    removed += 1
                    continue
                if key == HEADERS_FIELD and isinstance(item, dict):
                    kept = {k: v for k, v in item.items() if not is_credential_header(k)}
                    removed += len(item) - len(kept)
                    item = kept
                out[key] = None  # keeps the key order; filled in from the stack
                stack.append((item, out, key))
        elif isinstance(source, list):
            items: list[Any] = [None] * len(source)
            parent[slot] = items
            stack.extend((item, items, index) for index, item in enumerate(source))
        else:
            parent[slot] = source
    return root[0], removed


def scrub_info_json(path: Path) -> int:
    """Rewrite ``path`` without cookie fields or credential headers; returns how many went.

    The file is opened without following a symlink. A file with nothing to
    remove is left untouched. Otherwise the scrubbed JSON goes to a private
    (0600) sibling that replaces ``path`` with ``os.replace``, so a reader sees
    either the old file or the scrubbed one.

    On any failure (not JSON, nested too deeply, unreadable, a full disk) the
    original is deleted before :class:`InfoJsonScrubError` is raised: deleting
    needs no free space, and a file that may hold cookie values must not stay.
    """
    partial = path.with_name(path.name + ".scrub-partial")
    try:
        return _scrub(path, partial)
    except BaseException as exc:
        _unlink(partial)
        deleted = _unlink(path)
        if not isinstance(exc, Exception):
            raise  # KeyboardInterrupt, Cancelled: not an error to report
        if isinstance(exc, InfoJsonScrubError):
            reason = exc.message
        elif isinstance(exc, OSError):
            reason = exc.strerror or type(exc).__name__
        else:
            reason = type(exc).__name__
        state = "it was deleted" if deleted else "it could NOT be deleted: remove it by hand"
        raise InfoJsonScrubError(f"could not scrub {path.name} ({reason}); {state}") from None


def _scrub(path: Path, partial: Path) -> int:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    with os.fdopen(fd, "rb") as src:
        raw = src.read()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InfoJsonScrubError(f"not valid JSON: {exc}") from None
    except RecursionError:
        raise InfoJsonScrubError("not valid JSON: nested too deeply") from None
    scrubbed, removed = scrub_cookies(data)
    if not removed:
        return 0

    partial.unlink(missing_ok=True)  # left over by a crashed run
    out = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(out, "wb") as dst:
        dst.write(json.dumps(scrubbed, ensure_ascii=False).encode("utf-8"))
        dst.flush()
        os.fsync(dst.fileno())
    os.replace(partial, path)
    return removed


def _unlink(path: Path) -> bool:
    """Remove ``path`` (a symlink itself, never its target); True unless it is still there."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return not os.path.lexists(path)
    return True
