# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The server's log: one line per event on standard output (OPS-2, SEC-7).

``boardtape serve`` runs inside ``server_log()``, which puts one handler on the
root logger, so every line has the same form whoever logs it: Boardtape, a job
(``jobs.context.JOB_LOGGER``), a plugin (``plugins.instances.PLUGIN_LOGGER``,
or a logger of its own), uvicorn, Alembic, SQLAlchemy's ``database.echo`` or
Python's ``warnings``. The setting ``log.format`` chooses the form:

``text`` (the default)::

    2026-01-02T03:04:05.678Z INFO boardtape.jobs.job.7 job=7: Fetching the recording.

The time (UTC), the level, the logger, `` job=<id>`` for a job's event only, a
colon, a space and the message. An exception's traceback follows the message.

``json``: an object per line, with ``time``, ``level``, ``logger`` and
``message``, and where they apply ``job_id`` (a number), ``exception`` (the
traceback) and ``stack``.

**One line, whatever is logged.** Titles, URLs and plugins' messages come from
outside. In ``text``, every character that could end a line or drive a terminal
is written as an escape (``\\n``, ``\\x1b``), so a value cannot start a line of
its own. The fields before the message cannot be forged either: the level is
one of five, the job's id is a number, and a logger's name is written without
spaces or colons. JSON escapes all of that by itself.

**Redaction.** Every string goes through the server's ``REDACTOR`` before it is
escaped or encoded, tracebacks included. An access line's address is redacted
as the server decodes it too, so percent-encoding hides nothing from the rules.

**A job's id** comes from the job's own logger, or else from
``jobs.context.logging_as_job``, in which the worker runs each job.

What a command prints for a person (the setup token, "Upgraded ...",
``error: ...``) is not a log line: it goes to standard error as it is. The
other commands do not use this module.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from typing import Final
from urllib.parse import quote, unquote, unquote_plus

from boardtape.config.settings import LogFormat
from boardtape.jobs.context import job_of
from boardtape.jobs.redact import REDACTOR

__all__ = ["JsonFormatter", "ServerLogHandler", "TextFormatter", "server_log"]

#: The levels a line may have, highest first. A level between two takes the lower one's name.
_LEVELS: Final = (
    (logging.CRITICAL, "CRITICAL"),
    (logging.ERROR, "ERROR"),
    (logging.WARNING, "WARNING"),
    (logging.INFO, "INFO"),
)

#: What each logger writes; everything else (the libraries') writes warnings and worse.
#: uvicorn's children are named because uvicorn reads their own level.
_LOGGER_LEVELS: Final = {
    "": logging.WARNING,
    "boardtape": logging.INFO,
    "uvicorn": logging.INFO,
    "uvicorn.access": logging.INFO,
    "uvicorn.error": logging.INFO,
}

#: The logger of ``database.echo``. SQLAlchemy gives it a handler of its own, which
#: prints statements over many lines, unless it has one already.
_SQL_LOGGER: Final = "sqlalchemy.engine.Engine"

#: Characters that end a line somewhere, move a terminal's cursor or reorder the
#: text after them, and lone surrogates, which no encoding can write.
_UNSAFE = re.compile(
    "[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]"
)
_SURROGATE = re.compile("[\ud800-\udfff]")
_NOT_IN_A_NAME = re.compile(r"[^\w.\-]")


@dataclass(frozen=True, slots=True)
class _Event:
    """What a line says: redacted, not yet escaped for either format."""

    time: str
    level: str
    logger: str
    job_id: int | None
    message: str
    exception: str | None
    stack: str | None


def _level(levelno: int) -> str:
    return next((name for floor, name in _LEVELS if levelno >= floor), "DEBUG")


def _redact_encoded(text: str, decode: Callable[[str], str]) -> str:
    """``text``, unless a secret shows once it is decoded; then the redacted text, encoded."""
    plain = decode(text)
    clean = REDACTOR(plain)
    return text if clean == plain else quote(clean, safe="/=[]")


def _redact_target(target: str) -> str:
    """A request's path and query string, with what they hold when decoded redacted."""
    path, mark, query = target.partition("?")
    parts = [_redact_encoded(part, unquote_plus) for part in query.split("&")]
    return _redact_encoded(path, unquote) + mark + "&".join(parts)


def _message(record: logging.LogRecord) -> str:
    message, args = record.msg, record.args
    # uvicorn's access line: client, method, target, HTTP version, status.
    if record.name == "uvicorn.access" and isinstance(args, tuple) and len(args) == 5:
        args = (*args[:2], _redact_target(str(args[2])), *args[3:])
    try:
        text = str(message)
        return REDACTOR(text % args if args else text)
    except Exception:  # a bad format string, or an argument that cannot be shown
        return REDACTOR(f"{message!r} (logged with arguments that do not fit it)")


_plain = logging.Formatter()


def _event(record: logging.LogRecord) -> _Event:
    # record.exc_text alone is what jobs.redact.RedactingFilter leaves of a traceback.
    exception = _plain.formatException(record.exc_info) if record.exc_info else record.exc_text
    when = dt.datetime.fromtimestamp(record.created, dt.UTC)
    return _Event(
        time=when.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        level=_level(record.levelno),
        logger=_NOT_IN_A_NAME.sub("_", REDACTOR(record.name)),
        job_id=job_of(record),
        message=_message(record),
        exception=REDACTOR(exception) if exception else None,
        stack=REDACTOR(record.stack_info) if record.stack_info else None,
    )


def _escape(match: re.Match[str]) -> str:
    return match[0].encode("unicode_escape").decode("ascii")


class TextFormatter(logging.Formatter):
    """``<time> <level> <logger>[ job=<id>]: <message>``, on one line."""

    def format(self, record: logging.LogRecord) -> str:
        event = _event(record)
        job = "" if event.job_id is None else f" job={event.job_id}"
        text = "\n".join(part for part in (event.message, event.exception, event.stack) if part)
        return f"{event.time} {event.level} {event.logger}{job}: {_UNSAFE.sub(_escape, text)}"


class JsonFormatter(logging.Formatter):
    """A JSON object on one line, in ASCII; a field that does not apply is left out."""

    def format(self, record: logging.LogRecord) -> str:
        event = _event(record)
        fields = {
            "time": event.time,
            "level": event.level,
            "logger": event.logger,
            "job_id": event.job_id,
            "message": event.message,
            "exception": event.exception,
            "stack": event.stack,
        }
        # A lone surrogate is not valid JSON to every parser, even escaped.
        return json.dumps(
            {
                name: _SURROGATE.sub("\ufffd", value) if isinstance(value, str) else value
                for name, value in fields.items()
                if value is not None
            }
        )


_FORMATTERS: Final[dict[LogFormat, type[logging.Formatter]]] = {
    "text": TextFormatter,
    "json": JsonFormatter,
}


class ServerLogHandler(logging.StreamHandler):
    """Writes events to standard output, once it knows the format.

    Reading the settings may itself log, before ``log.format`` is known. Those
    records are held until ``use()``, and written by ``write_held()`` as
    ``text`` if the settings turn out to be invalid.
    """

    def __init__(self) -> None:
        super().__init__(sys.stdout)
        self._held: list[logging.LogRecord] | None = []

    def use(self, log_format: LogFormat) -> None:
        """Write in ``log_format`` from now on, starting with what was held."""
        self.setFormatter(_FORMATTERS[log_format]())
        self.write_held()

    def write_held(self) -> None:
        self.acquire()
        try:
            held, self._held = self._held, None
            for record in held or ():
                self.emit(record)
        finally:
            self.release()

    def emit(self, record: logging.LogRecord) -> None:
        if self._held is not None:
            self._held.append(record)
        else:
            super().emit(record)

    def format(self, record: logging.LogRecord) -> str:
        line = (self.formatter or TextFormatter()).format(record)
        # A title in any script must not fail on a terminal or a pipe that is not UTF-8.
        encoding = getattr(self.stream, "encoding", None) or "utf-8"
        return line.encode(encoding, "backslashreplace").decode(encoding)

    def handleError(self, record: logging.LogRecord) -> None:
        # logging's own prints the record and its arguments, unredacted, over many lines.
        del record
        with suppress(Exception):
            kind = type(sys.exception()).__name__
            print(f"error: a log line could not be written: {kind}", file=sys.stderr)


@contextmanager
def server_log() -> Iterator[ServerLogHandler]:
    """Send every event logged inside to standard output; call ``use()`` with the format.

    Everything is put back on the way out, so running the command in a test
    leaves no handler behind.
    """
    handler = ServerLogHandler()
    loggers = {name: logging.getLogger(name) for name in _LOGGER_LEVELS}
    before = {name: logger.level for name, logger in loggers.items()}
    keeps_sqlalchemy_quiet = logging.NullHandler()
    for name, level in _LOGGER_LEVELS.items():
        loggers[name].setLevel(level)
    logging.getLogger(_SQL_LOGGER).addHandler(keeps_sqlalchemy_quiet)
    logging.getLogger().addHandler(handler)
    logging.captureWarnings(True)
    try:
        yield handler
    finally:
        handler.write_held()
        logging.captureWarnings(False)
        logging.getLogger().removeHandler(handler)
        logging.getLogger(_SQL_LOGGER).removeHandler(keeps_sqlalchemy_quiet)
        for name, level in before.items():
            loggers[name].setLevel(level)
