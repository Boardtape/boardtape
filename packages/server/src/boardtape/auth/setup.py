# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""First-run setup: the one-time setup token and when setup is open (SETUP-1 to SETUP-5).

**Set up** means the ``users`` table has an administrator (``role =
'admin'``), however it got there: the setup wizard, ``boardtape
create-admin`` from another process, or, inside Home Assistant, Home
Assistant's sign-in (HA-8). ``admin_exists`` asks the database.
``SetupState`` remembers the answer once it is yes, since nothing in v0.1
removes the last administrator; until then each request asks again, so an
administrator that ``create-admin`` made while ``serve`` runs closes setup at
once.

**The setup token** (SETUP-2, PD-3). ``serve`` asks ``SetupState`` for one at
startup when there is no administrator and prints it once, on a line that
starts with ``TOKEN_LINE_PREFIX``. It lives only in this process's memory: it
is never written to a file, a later log line, the UI or diagnostics, and a
restart makes a new one. It stops working when the administrator is created,
when the process exits, or after ``MAX_TOKEN_FAILURES`` wrong ones, when the
log says how to get a new one. A token is compared in constant time.

**Host rule** (SETUP-3). The setup routes answer only a request whose
``Host`` is a loopback name or address, or ``server.base_url``'s host.

In app mode (``home_assistant.enabled``) none of this runs: no token is
created or printed, the setup routes answer ``404``, and nothing redirects to
setup (ADR-0023 decision 17).
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import logging
import secrets
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from sqlalchemy import select

from ..api.guards import host_name, is_loopback_name, split_host
from ..db.models import Role, User
from ..jobs.redact import REDACTOR
from . import audit
from .passwords import hash_password

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

    from ..config import Settings
    from .audit import AuditActor

__all__ = [
    "MAX_TOKEN_FAILURES",
    "SETUP_PAGE",
    "TOKEN_LINE_PREFIX",
    "SetupState",
    "admin_exists",
    "admin_exists_at",
    "create_administrator",
    "setup_host_allowed",
]

log = logging.getLogger(__name__)

#: ``serve`` prints the token on one line that starts with this, and nothing else
#: on that line: ``Boardtape setup token: <token>``. Tests and the end-to-end
#: harness read it from the log; keep it stable.
TOKEN_LINE_PREFIX: Final = "Boardtape setup token: "
#: Wrong tokens after which the token stops working (SETUP-4).
MAX_TOKEN_FAILURES: Final = 5
#: The wizard's page, below the path prefix. The UI serves it; pages redirect here.
SETUP_PAGE: Final = "/setup"
#: Random bytes in a token: 160 bits, 27 URL-safe characters.
TOKEN_BYTES: Final = 20


class SetupState:
    """This process's view of setup: whether it is done, and the token while it is not.

    ``create_app`` keeps one in ``app.state.setup``. ``serve`` calls
    ``issue_token`` or ``mark_complete`` before the server starts.
    """

    def __init__(self) -> None:
        self._complete = False
        self._token: str | None = None
        self._failures = 0
        self._lock: asyncio.Lock | None = None

    @property
    def lock(self) -> asyncio.Lock:
        """Held while a setup request checks the token and creates the administrator."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    @property
    def token_issued(self) -> bool:
        """Whether a token exists that ``check_token`` could accept."""
        return self._token is not None

    def issue_token(self) -> str:
        """A new token, which replaces any earlier one. The caller prints it, once."""
        REDACTOR.discard(self._token)
        self._token = secrets.token_urlsafe(TOKEN_BYTES)
        self._failures = 0
        REDACTOR.add(self._token)  # never in a job log (SEC-7)
        return self._token

    def check_token(self, presented: str | None) -> bool:
        """Whether ``presented`` is the token. Each refusal counts towards the limit.

        Missing, wrong, used and invalidated tokens are all just ``False``.
        """
        token = self._token
        # Compared as bytes: given text, compare_digest raises on any character
        # outside ASCII, and a wrong token must be refused, not be an error
        # (#514). A lone surrogate, which UTF-8 has no bytes for, is passed
        # through for the same reason. The token itself is ASCII.
        offered = (presented or "").strip().encode("utf-8", "surrogatepass")
        if token is not None and offered and hmac.compare_digest(offered, token.encode("ascii")):
            return True
        if token is not None:
            self._failures += 1
            if self._failures >= MAX_TOKEN_FAILURES:
                self._token = None
                log.warning(
                    "The setup token was refused %d times and no longer works. Restart "
                    "Boardtape for a new one, or create the administrator with "
                    "`boardtape create-admin`.",
                    MAX_TOKEN_FAILURES,
                )
        return False

    def mark_complete(self) -> None:
        """An administrator exists: setup is closed for good and the token is gone."""
        self._complete = True
        self._token = None

    async def is_complete(self, engine: AsyncEngine | None) -> bool:
        """Whether an administrator exists, asking the database until one does."""
        if self._complete:
            return True
        if await admin_exists(engine):
            self.mark_complete()
            return True
        return False


async def admin_exists(engine: AsyncEngine | None) -> bool:
    """Whether the database has an administrator. ``False`` before the database is open.

    The one place that decides whether the instance is set up; the test suite
    replaces it (``tests/conftest.py``).
    """
    if engine is None:
        return False
    async with engine.connect() as connection:
        found = await connection.scalar(select(User.id).where(User.role == Role.ADMIN).limit(1))
    return found is not None


async def create_administrator(
    db: AsyncSession, username: str, password: str, *, by: AuditActor = audit.CLI
) -> User:
    """Add an administrator who signs in with ``username`` and ``password``.

    The one way an administrator with a password is made: the setup wizard
    here (``by=audit.SETUP``), and ``boardtape create-admin`` (work package
    2.5, the default ``audit.CLI``). ``username`` is stripped of leading and
    trailing spaces. The password is checked against AUTH-2 and hashed with
    Argon2id in a worker thread (``PasswordTooShort`` or ``PasswordTooLong``
    if it breaks the rule). The row is flushed, so it has its id, and an
    audit entry (``users.create_admin``, AUTH-8) records who made it; the
    caller commits both.
    """
    name = username.strip()
    if not name:
        raise ValueError("an administrator needs a username")
    password_hash = await asyncio.to_thread(hash_password, password)
    user = User(username=name, password_hash=password_hash, role=Role.ADMIN)
    db.add(user)
    await db.flush()
    await audit.record(db, by, audit.ADMIN_CREATE, audit.Target.user(user.id))
    return user


def admin_exists_at(settings: Settings) -> bool:
    """``admin_exists`` for the CLI, on an engine of its own. Raises SQLAlchemy errors."""
    from sqlalchemy import pool

    from ..db.engine import create_engine

    async def check() -> bool:
        engine = create_engine(settings.database_url, poolclass=pool.NullPool)
        try:
            return await admin_exists(engine)
        finally:
            await engine.dispose()

    return asyncio.run(check())


def setup_host_allowed(host_header: str | None, base_url: str | None) -> bool:
    """Whether the wizard may be served to a request with this ``Host`` (SETUP-3).

    A loopback name (``localhost``, ``*.localhost``) or address (``127.0.0.0/8``,
    ``::1``), or the host of ``base_url`` when it is set.
    """
    parsed = split_host(host_header or "")
    if parsed is None:
        return False
    host = parsed[0]
    if is_loopback_name(host):
        return True
    try:
        if ipaddress.ip_address(host.strip("[]")).is_loopback:
            return True
    except ValueError:
        pass
    if base_url:
        configured = urlsplit(base_url).hostname
        if configured and host_name(configured, "server.base_url") == host.strip("[]"):
            return True
    return False
