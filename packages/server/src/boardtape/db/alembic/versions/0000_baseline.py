# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Empty baseline. Schema 0001 (users, libraries, jobs, ...) lands in Phase 1.

Revision ID: 0000
Revises:
Create Date: 2026-12-04
"""

from collections.abc import Sequence

revision: str = "0000"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
