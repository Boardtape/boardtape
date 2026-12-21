# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""Structured errors that plugins raise and the core reports to users.

Every error carries a stable machine-readable ``code``, a human ``message``, an
optional ``hint`` (what the user can do about it) and ``retryable`` (whether a
retry with backoff may succeed without anyone acting first).

The subclasses below have fixed codes, so the core can rely on them; raise one
whenever it fits. For a failure none of them describes, raise :class:`PluginError`
with a code of your own, prefixed with your plugin id (``youtube.cookies_invalid``).
The prefixes ``plugin.``, ``storage.``, ``source.``, ``setlist.`` and ``player.``
belong to the SDK's codes.

Cancellation is not an error: the core cancels the task running the plugin call,
which raises :class:`asyncio.CancelledError` inside it (ADR-0011).
"""

from __future__ import annotations

from typing import ClassVar


class PluginError(Exception):
    """A failure with a stable machine-readable code and a human hint.

    retryable tells the job runner whether a retry with backoff may succeed
    (network blips, rate limits) or whether the user must act first.
    """

    def __init__(
        self, code: str, message: str, *, hint: str | None = None, retryable: bool = False
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.retryable = retryable

    def __repr__(self) -> str:
        return f"{type(self).__name__}(code={self.code!r}, message={self.message!r})"

    def __reduce__(self):  # type: ignore[override]
        # Keyword-only fields aren't in self.args; keep them across pickling
        # (process pools, the Phase 2 remote worker). The third item restores the
        # rest of the instance dict: a subclass's own fields and add_note() notes.
        return (
            _rebuild,
            (type(self), self.code, self.message, self.hint, self.retryable),
            dict(self.__dict__),
        )


def _rebuild(
    cls: type[PluginError], code: str, message: str, hint: str | None, retryable: bool
) -> PluginError:
    err = PluginError.__new__(cls)
    PluginError.__init__(err, code, message, hint=hint, retryable=retryable)
    return err


class _FixedCodeError(PluginError):
    """A :class:`PluginError` whose ``code`` and ``retryable`` are set by its class."""

    #: The code every instance of the class carries.
    CODE: ClassVar[str]
    #: Whether a retry may succeed, unless the instance says otherwise.
    RETRYABLE: ClassVar[bool] = False

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(self.CODE, message, hint=hint, retryable=self.RETRYABLE)


# --------------------------------------------------------------------------- plugins


class PluginConfigError(_FixedCodeError):
    """The plugin instance's configuration is invalid; never retryable."""

    CODE = "plugin.config_invalid"


class ServiceUnavailableError(_FixedCodeError):
    """The remote service could not be reached or answered with a server error.

    Retryable: a network blip or an outage usually passes. For a refusal that
    will not pass by waiting (a removed video, a wrong password), raise another error.
    """

    CODE = "plugin.service_unavailable"
    RETRYABLE = True


class AuthenticationError(_FixedCodeError):
    """The remote service refused the plugin's credentials; the user must fix them."""

    CODE = "plugin.auth_failed"


class RateLimitedError(_FixedCodeError):
    """The remote service asked the plugin to slow down (an HTTP 429, say).

    ``retry_after_ms`` is how long it asked to wait, when it said (a 429's
    ``Retry-After``), in milliseconds.
    """

    CODE = "plugin.rate_limited"
    RETRYABLE = True

    def __init__(
        self, message: str, *, hint: str | None = None, retry_after_ms: int | None = None
    ) -> None:
        super().__init__(message, hint=hint)
        if retry_after_ms is not None and retry_after_ms < 0:
            raise ValueError("retry_after_ms must not be negative")
        self.retry_after_ms = retry_after_ms


class HostNotDeclaredError(_FixedCodeError):
    """A request to a host that the plugin does not declare in its ``hosts`` (ADR-0028).

    ``PluginContext.http`` raises it before the request is sent, on the first
    address and on every redirect. Not retryable: the plugin's declaration, or
    the address in its settings, has to change first. It is not an
    :class:`httpx.HTTPError`, so code that handles network failures does not
    take it for one. ``host`` is the host that was refused.
    """

    CODE = "plugin.host_not_declared"

    def __init__(self, host: str, *, message: str | None = None, hint: str | None = None) -> None:
        super().__init__(
            message or f"The plugin may not contact {host!r}: it is not one of its hosts.",
            hint=hint
            or (
                "Check the address in the instance's settings. If it is right, the plugin "
                "must add the host to its `hosts`: report it to the plugin's authors."
            ),
        )
        self.host = host


# --------------------------------------------------------------------------- storage


class InvalidKeyError(_FixedCodeError):
    """A storage key or prefix breaks the rules that ``check_key`` and ``check_prefix`` apply."""

    CODE = "storage.invalid_key"


class ObjectNotFoundError(_FixedCodeError):
    """No object is stored at the key (or in the trash under the trash id)."""

    CODE = "storage.not_found"


class ObjectExistsError(_FixedCodeError):
    """A ``move`` or ``restore`` would replace an object that is already there.

    A ``trash`` whose trash id still holds an object may raise it too.
    """

    CODE = "storage.exists"


class KeyConflictError(_FixedCodeError):
    """A key would also be a folder of other keys (``a`` and ``a/b``).

    Drivers *may* raise it (a filesystem must); the core never asks for such a pair.
    """

    CODE = "storage.conflict"


class HashMismatchError(_FixedCodeError):
    """``put`` was given a ``content_hash`` that the source file does not have."""

    CODE = "storage.hash_mismatch"


class NotALibraryError(_FixedCodeError):
    """The storage's root holds no library marker, or is not there at all.

    Retryable: an unmounted share or an unreachable bucket may come back.
    :func:`~boardtape_sdk.check_library_marker` raises it.
    """

    CODE = "storage.not_a_library"
    RETRYABLE = True


class OtherLibraryError(_FixedCodeError):
    """The storage's root holds another library's marker, or one that cannot be read.

    Not retryable: someone must point the storage at the right place, or remove
    the marker of a library that is no longer used.
    """

    CODE = "storage.other_library"


# --------------------------------------------------------------------------- sources


class MediaUnavailableError(_FixedCodeError):
    """The item exists no more, or not for this user: removed, private, blocked.

    Not retryable: waiting does not bring it back.
    """

    CODE = "source.unavailable"


# --------------------------------------------------------------------------- setlists


class InvalidSetlistError(_FixedCodeError):
    """What the user handed in is not a setlist this plugin can read."""

    CODE = "setlist.invalid"


class EmptyImportError(_FixedCodeError):
    """The import carried nothing to read: no content, data or URL."""

    CODE = "setlist.empty_payload"
