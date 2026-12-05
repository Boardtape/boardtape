# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Structured errors that plugins raise and the core reports to users."""

from __future__ import annotations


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


class PluginConfigError(PluginError):
    """The plugin instance's configuration is invalid; never retryable."""

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__("plugin.config_invalid", message, hint=hint, retryable=False)


class Cancelled(BaseException):
    """Raised inside a plugin call when the job was cancelled (a signal, not an error).

    A BaseException, like ``asyncio.CancelledError``, so a plugin's broad
    ``except Exception`` can't swallow it.
    """
