#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drop every table of the configured database: CI's test-only reset.

Usage: uv run python .github/scripts/reset-database.py

`boardtape migrate --down` refuses a downgrade that would drop every table
(PRD-0001 CLI-3, ADR-0017), so CI's migrations job resets the database with
`boardtape.db.migrate.reset()` instead, which the CLI does not offer. The
database is the one `boardtape migrate` would use (BOARDTAPE__DATABASE__URL,
or <data_dir>/boardtape.db).
"""

from __future__ import annotations

from boardtape.db import migrate

print(f"Reset the database to revision {migrate.reset()}.")
