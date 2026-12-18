# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The audit log, newest first, with paging (AUTH-8, AUTH-9).

- ``GET /api/v1/audit-log``: one page of entries, newest first. Each names
  who acted (``actor_kind``, and for a user their id and username, and the API
  key they used, if any), the action, its target and when. ``auth.audit``
  writes the entries; none holds a secret (SEC-7).
"""

# No ``from __future__ import annotations``: FastAPI reads the ``require()``
# dependency below.

import datetime as dt
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

from ...auth.authorize import AUDIT_READ
from ...db.models import ApiKey, AuditEntry, User
from ..deps import DbSession, require
from ..paging import Page, PageQuery, Sort, fetch_page

router = APIRouter(prefix="/audit-log", tags=["audit"])


class AuditEntryInfo(BaseModel):
    """One audited action."""

    id: int
    occurred_at: dt.datetime
    action: str = Field(
        description="`<area>.<verb>`, such as `account.sign_in`. Open: new actions are added."
    )
    actor_kind: str = Field(
        description="Who acted: `user`, `cli` (a command run on the data directory), `setup` "
        "(the setup wizard), `system` or `anonymous` (nobody signed in, such as a failed "
        "sign-in). Open: new kinds may be added."
    )
    actor_user_id: int | None
    actor_username: str | None = Field(
        description="The acting user's username or, for a Home Assistant user, display name; "
        "null when there is no user, or it was deleted."
    )
    actor_api_key_id: int | None = Field(description="The API key the user acted with, if any.")
    actor_api_key_name: str | None
    target_type: str | None = Field(
        description="What the action was done to: `user`, "
        "`api_key`, and more as other actions are audited."
    )
    target_id: str | None
    library_id: int | None
    details: dict[str, Any] = Field(description="What else a reader needs; never a secret.")


@router.get("", operation_id="audit_log_list", dependencies=[require(AUDIT_READ)])
async def list_audit_log(page: PageQuery, db: DbSession) -> Page[AuditEntryInfo]:
    """The audit log, newest first."""
    sort = [Sort(AuditEntry.occurred_at, descending=True), Sort(AuditEntry.id, descending=True)]
    rows, cursor = await fetch_page(db, select(AuditEntry), sort, page)
    user_ids = {row.actor_user_id for row in rows if row.actor_user_id is not None}
    key_ids = {row.actor_api_key_id for row in rows if row.actor_api_key_id is not None}
    names: dict[int, str | None] = {}
    if user_ids:
        found = await db.execute(
            select(User.id, User.username, User.display_name).where(User.id.in_(user_ids))
        )
        names = {user_id: username or display for user_id, username, display in found}
    keys: dict[int, str] = {}
    if key_ids:
        found_keys = await db.execute(select(ApiKey.id, ApiKey.name).where(ApiKey.id.in_(key_ids)))
        keys = {key_id: name for key_id, name in found_keys}
    items = [
        AuditEntryInfo(
            id=row.id,
            occurred_at=row.occurred_at,
            action=row.action,
            actor_kind=row.actor_kind,
            actor_user_id=row.actor_user_id,
            actor_username=names.get(row.actor_user_id) if row.actor_user_id else None,
            actor_api_key_id=row.actor_api_key_id,
            actor_api_key_name=keys.get(row.actor_api_key_id) if row.actor_api_key_id else None,
            target_type=row.target_type,
            target_id=row.target_id,
            library_id=row.library_id,
            details=dict(row.details or {}),
        )
        for row in rows
    ]
    return Page(items=items, next_cursor=cursor)
