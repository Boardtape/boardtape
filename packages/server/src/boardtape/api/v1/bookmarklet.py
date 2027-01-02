# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The 1001tracklists bookmarklet, made for this instance's address (CFG-7, HA-12).

- ``GET /api/v1/bookmarklet?origin=...&path=...``: the ``javascript:`` link,
  and the screen it opens. ``path`` is Home Assistant's panel path (ADR-0023
  decision 22), and is left out everywhere else. An address the build script
  would refuse is a ``422`` that names the parameter (``boardtape.bookmarklet``).

The address is the operator's to confirm, so nothing here guesses one. The
link holds that address and no credential. Making one changes nothing.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

import logging
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from ...auth.authorize import SETTINGS_READ
from ...bookmarklet import AddressRefused, TemplateMissing, make_bookmarklet
from ..deps import require
from ..errors import BookmarkletMissing, FieldError, ValidationFailed

log = logging.getLogger(__name__)

router = APIRouter(prefix="/bookmarklet", tags=["bookmarklet"])


class BookmarkletOut(BaseModel):
    """A bookmarklet, and where it hands its export to."""

    opens: str = Field(
        description="The address it opens, which leads to the Add screen, without the export."
    )
    link: str = Field(description="The `javascript:` link to save as a bookmark.")


# Not async: it reads a file, so FastAPI runs it in a thread.
@router.get("", operation_id="bookmarklet_make", dependencies=[require(SETTINGS_READ)])
def make(
    origin: Annotated[
        str,
        Query(
            description="Where the browser reaches Boardtape: `http` or `https`, a host and "
            "perhaps a port, with no path."
        ),
    ],
    path: Annotated[
        str | None,
        Query(
            description="Home Assistant's panel path, such as `/boardtape`: one or two parts, "
            "not under `/api`. Left out when Boardtape is opened at its own address."
        ),
    ] = None,
) -> BookmarkletOut:
    """Make the bookmarklet for an address the operator confirmed (CFG-7)."""
    try:
        made = make_bookmarklet(origin, path)
    except AddressRefused as exc:
        code = f"bookmarklet.{exc.field}_invalid"
        field = FieldError(location="query", field=exc.field, message=exc.message, code=code)
        raise ValidationFailed(
            "No bookmarklet can be made for this address.",
            hint="Correct the address and try again.",
            fields=[field],
        ) from None
    except TemplateMissing as exc:
        log.error("the bookmarklet cannot be made: %s", exc)
        raise BookmarkletMissing() from None
    return BookmarkletOut(opens=made.opens, link=made.link)
