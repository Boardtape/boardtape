# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Sign-in throttling (AUTH-3).

After five failed sign-ins for one username, or from one address, within 15
minutes, the next attempt for it waits: one second after the fifth failure,
then twice as long after each further failure, up to one minute. An attempt
that comes too soon is refused with ``TooManySignInAttempts`` (429, with
``Retry-After``) before its password is checked, and is not counted. The
refusal says to try again later, never why.

Every attempt counts as a failure from the moment it begins, and stops
counting if it succeeds. So a burst of attempts sent at the same moment is
slowed just like attempts sent one after the other, rather than all passing
the check before any of them has failed. A success also clears the username's
failures; the address's other failures still count until they are 15 minutes
old.

Usernames are compared case-insensitively, after NFKC normalisation, so that
spelling one differently does not escape the count. An IPv6 address counts
with its whole ``/64``, which one household or one server is usually given.

The counts are kept in memory, in the one server process, and are lost on a
restart: nothing about an address is written to the database. Each kind of key
keeps at most ``MAX_TRACKED`` entries, dropping the one used longest ago, so
a flood of made-up usernames cannot exhaust memory.

Usage, in the sign-in route::

    attempt = sign_in_throttle(request.app).begin(username, request.client.host)
    ...  # check the password; on success:
    attempt.succeeded()
"""

from __future__ import annotations

import ipaddress
import math
import time
import unicodedata
from collections import OrderedDict, deque
from collections.abc import Callable
from typing import Final

from starlette.applications import Starlette

from ..api.errors import TooManySignInAttempts

__all__ = [
    "FAILURE_LIMIT",
    "FIRST_DELAY",
    "MAX_DELAY",
    "MAX_TRACKED",
    "WINDOW",
    "SignInAttempt",
    "SignInThrottle",
    "TooManySignInAttempts",
    "address_key",
    "sign_in_throttle",
    "username_key",
]

#: Failures within ``WINDOW`` before attempts are slowed.
FAILURE_LIMIT: Final = 5
#: How long a failure counts, in seconds.
WINDOW: Final = 15 * 60.0
#: The wait after the ``FAILURE_LIMIT``-th failure, in seconds; it doubles with each further one.
FIRST_DELAY: Final = 1.0
#: The longest wait, in seconds.
MAX_DELAY: Final = 60.0
#: The most usernames, and separately the most addresses, kept.
MAX_TRACKED: Final = 10_000

#: The ``app.state`` attribute that holds the application's throttle.
STATE_KEY: Final = "sign_in_throttle"


def username_key(username: str) -> str:
    """What a username is counted as: NFKC, case-folded, without surrounding space."""
    return unicodedata.normalize("NFKC", username).strip().casefold()


def address_key(address: str | None) -> str | None:
    """What a client address is counted as: an IPv4 address, or an IPv6 ``/64``.

    None for no address. A value that is not an IP address (a Unix socket's
    peer, a test client's name) counts as itself.
    """
    if not address:
        return None
    try:
        ip = ipaddress.ip_address(address.strip().strip("[]"))
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network((ip, 64), strict=False))
    return str(ip)


def delay_after(failures: int) -> float:
    """How long to wait after the ``failures``-th failure in the window, in seconds."""
    if failures < FAILURE_LIMIT:
        return 0.0
    return min(MAX_DELAY, FIRST_DELAY * 2.0 ** (failures - FAILURE_LIMIT))


class _Failures:
    """The failure times of each key of one kind, the most recently used last."""

    def __init__(self, max_tracked: int) -> None:
        self.max_tracked = max_tracked
        self.times: OrderedDict[str, deque[float]] = OrderedDict()

    def current(self, key: str, now: float) -> deque[float] | None:
        times = self.times.get(key)
        if times is None:
            return None
        while times and times[0] <= now - WINDOW:
            times.popleft()
        if not times:
            del self.times[key]
            return None
        return times

    def wait(self, key: str, now: float) -> float:
        times = self.current(key, now)
        if times is None:
            return 0.0
        return max(0.0, times[-1] + delay_after(len(times)) - now)

    def add(self, key: str, at: float) -> None:
        times = self.current(key, at)
        if times is None:
            times = self.times[key] = deque()
        times.append(at)
        self.times.move_to_end(key)
        while len(self.times) > self.max_tracked:
            self.times.popitem(last=False)

    def withdraw(self, key: str, at: float) -> None:
        times = self.times.get(key)
        if times is None:
            return
        try:
            times.remove(at)
        except ValueError:
            return
        if not times:
            del self.times[key]

    def forget(self, key: str) -> None:
        self.times.pop(key, None)


class SignInAttempt:
    """One sign-in attempt, counted as a failure unless ``succeeded`` is called."""

    def __init__(self, throttle: SignInThrottle, user: str, address: str | None, at: float):
        self._throttle = throttle
        self._user = user
        self._address = address
        self._at = at
        self._done = False

    def succeeded(self) -> None:
        """The password was right: forget the username's failures, and this attempt."""
        if self._done:
            return
        self._done = True
        self._throttle._users.forget(self._user)
        if self._address is not None:
            self._throttle._addresses.withdraw(self._address, self._at)


class SignInThrottle:
    """The failed sign-ins of one server process (see the module docs)."""

    def __init__(
        self, *, clock: Callable[[], float] = time.monotonic, max_tracked: int = MAX_TRACKED
    ) -> None:
        self._clock = clock
        self._users = _Failures(max_tracked)
        self._addresses = _Failures(max_tracked)

    def retry_after(self, username: str, address: str | None) -> float:
        """How many seconds until an attempt for ``username`` from ``address`` is allowed."""
        now = self._clock()
        wait = self._users.wait(username_key(username), now)
        address = address_key(address)
        if address is not None:
            wait = max(wait, self._addresses.wait(address, now))
        return wait

    def begin(self, username: str, address: str | None) -> SignInAttempt:
        """Start an attempt, counted as failed until it succeeds.

        Raises ``TooManySignInAttempts`` if it comes too soon; that attempt is
        not counted.
        """
        wait = self.retry_after(username, address)
        if wait > 0:
            raise TooManySignInAttempts(math.ceil(wait))
        now = self._clock()
        user = username_key(username)
        addr = address_key(address)
        self._users.add(user, now)
        if addr is not None:
            self._addresses.add(addr, now)
        return SignInAttempt(self, user, addr, now)


def sign_in_throttle(app: Starlette) -> SignInThrottle:
    """The application's throttle, made on first use and kept on ``app.state``."""
    throttle = getattr(app.state, STATE_KEY, None)
    if not isinstance(throttle, SignInThrottle):
        throttle = SignInThrottle()
        setattr(app.state, STATE_KEY, throttle)
    return throttle
