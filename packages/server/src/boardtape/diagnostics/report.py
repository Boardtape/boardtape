# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The diagnostics report, and its text for a bug report (CFG-10, CLI-7, SEC-7).

A report is a list of checks in groups. Each check has a stable ``id``, a
``status`` and, where it applies, a value (a version, a path, free space), a
message saying what was found and a hint saying what to do. ``counts`` says
whether a failure of the check fails the report: a required check, or an
integration that is switched on. An integration that is switched off is
``off``, and never a failure (CLI-7).

**Redaction.** Every string a check holds goes through the server's
``REDACTOR`` as the check is made, and the text again as a whole, so neither
the API's answer nor the text can hold a secret Boardtape knows (SEC-7).
Control characters are written as escapes in the text, so a library's name
or a plugin's message cannot start a line of its own or drive a terminal.
"""

from __future__ import annotations

import datetime as dt
import re
from enum import StrEnum
from typing import Final

from pydantic import BaseModel, Field

from ..jobs.redact import REDACTOR

__all__ = [
    "GROUPS",
    "CheckStatus",
    "DiagnosticCheck",
    "DiagnosticsReport",
    "build_report",
    "clean",
    "report_text",
]


class CheckStatus(StrEnum):
    OK = "ok"
    WARNING = "warning"
    FAIL = "fail"
    #: An integration that is switched off, or something not set up that need not be.
    OFF = "off"
    #: Could not be told, and the check says why.
    UNKNOWN = "unknown"


#: The groups, in the order the report lists them, with their titles.
GROUPS: Final = {
    "versions": "Versions",
    "tools": "Tools",
    "database": "Database",
    "storage": "Storage",
    "jobs": "Worker and scheduler",
    "plugins": "Plugin instances",
}

_UNSAFE = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")


def clean(text: str | None) -> str | None:
    """``text`` redacted (SEC-7); None stays None."""
    return None if text is None else REDACTOR(text)


def _one_line(text: str) -> str:
    return _UNSAFE.sub(lambda m: m[0].encode("unicode_escape").decode("ascii"), text)


class DiagnosticCheck(BaseModel):
    """One thing the report looked at."""

    id: str = Field(description="Stable within a version: `tool.ffmpeg`, `library.3`.")
    group: str = Field(description="versions, tools, database, storage, jobs or plugins.")
    name: str = Field(description="What was checked, for people.")
    status: str = Field(
        description="ok, warning, fail, off (switched off, or not set up and not needed) or "
        "unknown (could not be told; the message says why). More values may be added."
    )
    value: str | None = Field(
        default=None, description="What was found: a version, a path, free space."
    )
    message: str | None = Field(default=None, description="What is wrong, or worth knowing.")
    hint: str | None = Field(default=None, description="What to do about it.")
    counts: bool = Field(
        default=True,
        description="Whether a failure of this check fails the report: a required check, or "
        "an integration that is switched on.",
    )

    @classmethod
    def of(
        cls,
        id: str,
        group: str,
        name: str,
        status: CheckStatus | str,
        value: str | None = None,
        message: str | None = None,
        hint: str | None = None,
        *,
        counts: bool = True,
    ) -> DiagnosticCheck:
        """A check with every string redacted."""
        return cls(
            id=id,
            group=group,
            name=clean(name) or "",
            status=str(status),
            value=clean(value),
            message=clean(message),
            hint=clean(hint),
            counts=counts,
        )


class DiagnosticsReport(BaseModel):
    """The diagnostics report (CFG-10)."""

    generated_at: dt.datetime
    status: str = Field(
        description="fail when a check that counts failed; warning when any check is a warning "
        "or failed without counting; ok otherwise."
    )
    checks: list[DiagnosticCheck]
    text: str = Field(description="The same report as redacted text, for a bug report.")

    @property
    def passed(self) -> bool:
        """Whether every required check and every enabled integration passed (CLI-7)."""
        return self.status != CheckStatus.FAIL


def _status(checks: list[DiagnosticCheck]) -> str:
    if any(c.status == CheckStatus.FAIL and c.counts for c in checks):
        return CheckStatus.FAIL
    if any(c.status in (CheckStatus.FAIL, CheckStatus.WARNING) for c in checks):
        return CheckStatus.WARNING
    return CheckStatus.OK


def build_report(checks: list[DiagnosticCheck], generated_at: dt.datetime) -> DiagnosticsReport:
    """The report of ``checks``, ordered by group, with its text."""
    order = list(GROUPS)
    ordered = sorted(checks, key=lambda c: order.index(c.group) if c.group in order else len(order))
    status = _status(ordered)
    return DiagnosticsReport(
        generated_at=generated_at,
        status=status,
        checks=ordered,
        text=report_text(ordered, status, generated_at),
    )


_RESULTS: Final[dict[str, str]] = {
    CheckStatus.OK: "ok: every check passed",
    CheckStatus.WARNING: "ok, with warnings",
    CheckStatus.FAIL: "failed",
}


def report_text(checks: list[DiagnosticCheck], status: str, generated_at: dt.datetime) -> str:
    """The report as text: a heading, then each group's checks, one per line, with notes."""
    when = generated_at.astimezone(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    lines = [f"Boardtape diagnostics, {when}", f"Result: {_RESULTS.get(status, status)}"]
    width = max((len(c.name) for c in checks), default=0)
    for group, title in GROUPS.items():
        members = [c for c in checks if c.group == group]
        if not members:
            continue
        lines += ["", title]
        for c in members:
            mark = c.status.upper() if c.status == CheckStatus.FAIL and c.counts else c.status
            row = f"  {mark:<8} {c.name:<{width}}"
            if c.value:
                row += f"  {c.value}"
            lines.append(row.rstrip())
            if c.message:
                lines.append(f"           {c.message}")
            if c.hint:
                lines.append(f"           What to do: {c.hint}")
    return REDACTOR("\n".join(_one_line(line) for line in lines)) + "\n"
