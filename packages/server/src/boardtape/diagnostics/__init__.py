# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The diagnostics report (work package 7.2; CFG-10, CFG-11, CLI-7, SEC-7).

One report, from the API (``GET /api/v1/system/diagnostics``), the Settings
screen's Diagnostics section and ``boardtape doctor``. ``checks.collect``
makes it; ``report`` holds its model and its redacted text.
"""

from .checks import Database, Runtime, Sources, collect, database_kind, database_status
from .report import (
    GROUPS,
    CheckStatus,
    DiagnosticCheck,
    DiagnosticsReport,
    build_report,
    report_text,
)

__all__ = [
    "GROUPS",
    "CheckStatus",
    "Database",
    "DiagnosticCheck",
    "DiagnosticsReport",
    "Runtime",
    "Sources",
    "build_report",
    "collect",
    "database_kind",
    "database_status",
    "report_text",
]
