# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Redaction of job log text before it is stored (ACT-3, SEC-7).

``write_job_log`` passes every entry's message and hint through a
``Redactor`` before the row is written, so nothing a job logs, and nothing the
worker logs about it, reaches ``job_logs`` with a secret in it. The job
backend does the same to a failure's message and hint before it stores them
in ``jobs.error``, which the job routes and the event stream show. What is
replaced with ``[redacted]``:

1. **Every secret the server knows of,** wherever it appears in the text.
   Code that holds a secret in memory registers it with ``REDACTOR.add()``:
   the setup token when it is issued (``auth.setup``), and each plugin
   secret when the secret store writes or decrypts it (CFG-6,
   ``boardtape.secrets``).
   Values shorter than ``MIN_KNOWN_SECRET`` characters are not registered:
   they would blank out ordinary words.
2. **Credential headers:** the value of an ``Authorization``,
   ``Proxy-Authorization``, ``Cookie``, ``Set-Cookie``, ``X-Api-Key``,
   ``Api-Key`` or ``X-Auth-Token`` header, to the end of the line.
3. **Named values:** the value after ``=`` or ``:`` (quoted or not, as in a
   query string, a command line, a config dump or JSON) of a name that
   contains ``password``, ``passwd``, ``secret``, ``token``, ``api_key``,
   ``access_key``, ``private_key``, ``session``, ``cookie`` or
   ``credential``, or that is exactly ``pot`` (YouTube's PO token, ADR-0005),
   ``key``, ``sig``, ``signature``, ``pwd`` or ``auth``. So a media URL's
   ``pot=``, ``sig=`` and ``key=`` go, and its host and path stay.
4. **URL user information:** ``scheme://user:password@host`` and
   ``scheme://token@host`` become ``scheme://[redacted]@host``.
5. **Webhook URLs:** a URL whose host contains ``hook`` or whose path has a
   ``/webhook`` or ``/hooks/`` segment keeps its scheme and host only, since
   such a URL carries its secret in the path.
6. **Command-line options:** the argument after an option whose name
   contains one of the words in rule 3, such as ``--po-token VALUE`` or
   ``--password VALUE`` (the ``--name=VALUE`` form is rule 3's).
7. **JSON Web Tokens:** three dot-separated base64url parts starting ``eyJ``.

A random string with nothing around it that marks it as a credential, and
that the server has not registered, is not recognised: no rule here guesses
from how random a string looks, because file names and hashes look random
too. Session tokens and API keys never reach a job; a plugin's secrets
reach it only through its ``PluginContext``, which registers them.

Redaction runs on write, so what is stored is what every reader sees: the
log route, a diagnostics bundle, a backup.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Iterable
from typing import Final

__all__ = [
    "MIN_KNOWN_SECRET",
    "REDACTED",
    "REDACTOR",
    "RedactingFilter",
    "Redactor",
    "redact",
]

#: What a secret is replaced with.
REDACTED: Final = "[redacted]"
#: The shortest value ``Redactor.add`` keeps.
MIN_KNOWN_SECRET: Final = 4

_HEADER = re.compile(
    r"(?im)\b(?P<name>proxy-authorization|authorization|set-cookie|cookie|x-api-key|api-key"
    r"|x-auth-token)(?P<sep>[ \t]*:[ \t]*)(?P<value>[^\r\n]+)"
)

_SECRET_WORDS = (
    r"password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|session"
    r"|cookie|credential"
)
_SECRET_NAMES = r"pot|key|sig|signature|pwd|auth"
_NAMED = re.compile(
    # The name: a whole word that contains a secret word, or is a secret name.
    rf"(?i)(?<![A-Za-z0-9_.-])(?P<name>[A-Za-z0-9_.-]*(?:{_SECRET_WORDS})[A-Za-z0-9_.-]*"
    rf"|(?:{_SECRET_NAMES})(?![A-Za-z0-9_.-]))"
    # The separator, with the name's closing quote and the value's opening one.
    r"(?P<sep>[\"']?[ \t]*[=:][ \t]*)"
    # The value: quoted, or up to the next space, quote or separator.
    r"(?P<value>\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s\"'&;,<>]+)"
)

_FLAG = re.compile(
    rf"(?i)(?<!\S)(?P<flag>--?[A-Za-z0-9_-]*(?:{_SECRET_WORDS})[A-Za-z0-9_-]*)"
    r"(?P<sep>[ \t]+)(?P<value>\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s\"']+)"
)

_USERINFO = re.compile(r"(?i)\b(?P<scheme>[a-z][a-z0-9+.-]*://)(?P<userinfo>[^/\s@]+)@")

_URL = re.compile(r"(?i)\b(?P<origin>https?://[^/\s?#]+)(?P<rest>[/?#][^\s\"'<>]*)?")
_HOOK_PATH = re.compile(r"(?i)/(?:webhooks?|hooks)(?:/|$|\?)")

_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*")


def _named(match: re.Match[str]) -> str:
    value = match["value"]
    if value == REDACTED or value.strip("\"'") == REDACTED:
        return match[0]
    quote = value[0] if value[:1] in ("'", '"') and len(value) > 1 else ""
    return f"{match['name']}{match['sep']}{quote}{REDACTED}{quote}"


def _flag(match: re.Match[str]) -> str:
    if match["value"].startswith("-"):  # the next option, not this one's argument
        return match[0]
    return f"{match['flag']}{match['sep']}{REDACTED}"


def _hook(match: re.Match[str]) -> str:
    origin, rest = match["origin"], match["rest"] or ""
    host = origin.split("://", 1)[1]
    if rest.strip("/") and ("hook" in host.lower() or _HOOK_PATH.search(rest)):
        return f"{origin}/{REDACTED}"
    return match[0]


class Redactor:
    """Removes secrets from text: the ones registered with it, and credential shapes.

    Thread-safe: plugins may register a secret from a worker thread.
    """

    def __init__(self, known: Iterable[str] = ()) -> None:
        self._lock = threading.Lock()
        self._known: frozenset[str] = frozenset()
        for value in known:
            self.add(value)

    def add(self, value: str | None) -> None:
        """Redact ``value`` from now on, wherever it appears. Short or empty values are ignored."""
        if value is None or len(value) < MIN_KNOWN_SECRET:
            return
        with self._lock:
            self._known = self._known | {value}

    def discard(self, value: str | None) -> None:
        """Stop redacting ``value`` as a known secret (it no longer works anywhere)."""
        with self._lock:
            self._known = self._known - {value or ""}

    def __contains__(self, value: object) -> bool:
        return value in self._known

    def __call__(self, text: str) -> str:
        """``text`` with every secret replaced by ``REDACTED``."""
        # Longest first, so a secret that contains another goes whole.
        for value in sorted(self._known, key=len, reverse=True):
            if value in text:
                text = text.replace(value, REDACTED)
        text = _HEADER.sub(lambda m: f"{m['name']}{m['sep']}{REDACTED}", text)
        text = _USERINFO.sub(lambda m: f"{m['scheme']}{REDACTED}@", text)
        text = _URL.sub(_hook, text)
        text = _JWT.sub(REDACTED, text)
        text = _FLAG.sub(_flag, text)
        return _NAMED.sub(_named, text)


#: The server's redactor: ``write_job_log`` uses it, and secrets are registered with it.
REDACTOR: Final = Redactor()


def redact(text: str) -> str:
    """``text`` with every secret ``REDACTOR`` recognises replaced by ``REDACTED``."""
    return REDACTOR(text)


class RedactingFilter(logging.Filter):
    """Redacts a log record in place, before any handler sees it (SEC-7).

    Put it on a logger that a plugin or a job writes to (a job's logger,
    ``boardtape.jobs.context``; a plugin instance's, ``boardtape.plugins.instances``),
    so the record is clean in every handler and in the loggers it propagates
    to. The message is formatted and redacted once; an exception's traceback
    is formatted, redacted and kept as text only.
    """

    _formatter = logging.Formatter()

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # a bad format string in a plugin's log call
            message = str(record.msg)
        record.msg, record.args = REDACTOR(message), None
        if record.exc_info:
            record.exc_text = REDACTOR(self._formatter.formatException(record.exc_info))
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = REDACTOR(record.exc_text)
        if record.stack_info:
            record.stack_info = REDACTOR(record.stack_info)
        return True
