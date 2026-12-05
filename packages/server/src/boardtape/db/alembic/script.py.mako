# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}
"""
<%!
    def lit(value):
        # Double-quoted literals, as ruff format writes them.
        return repr(value).replace("'", '"')
%>
from collections.abc import Sequence
% if upgrades or downgrades or imports:

import sqlalchemy as sa
from alembic import op
% if imports:
${imports}
% endif
% endif

revision: str = ${lit(up_revision)}
down_revision: str | Sequence[str] | None = ${lit(down_revision)}
branch_labels: str | Sequence[str] | None = ${lit(branch_labels)}
depends_on: str | Sequence[str] | None = ${lit(depends_on)}


def upgrade() -> None:
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    ${downgrades if downgrades else "pass"}
