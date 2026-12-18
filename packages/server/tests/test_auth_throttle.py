# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Sign-in throttling (AUTH-3), on a fake clock. Usernames and addresses are synthetic."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI

from boardtape.api.errors import TooManySignInAttempts, error_response
from boardtape.auth.throttle import (
    FAILURE_LIMIT,
    MAX_DELAY,
    WINDOW,
    SignInThrottle,
    address_key,
    delay_after,
    sign_in_throttle,
    username_key,
)

ADDRESS = "192.0.2.10"  # TEST-NET-1
OTHER_ADDRESS = "198.51.100.20"  # TEST-NET-2


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def throttle(clock: Clock) -> SignInThrottle:
    return SignInThrottle(clock=clock)


def fail(
    throttle: SignInThrottle, times: int, user: str = "admin-one", address: str | None = ADDRESS
) -> None:
    for _ in range(times):
        throttle.begin(user, address)  # never succeeds: a failure


def refused(
    throttle: SignInThrottle, user: str = "admin-one", address: str | None = ADDRESS
) -> int:
    """The Retry-After of the refusal of the next attempt (which must be refused)."""
    with pytest.raises(TooManySignInAttempts) as info:
        throttle.begin(user, address)
    return info.value.retry_after


def test_five_failures_are_not_slowed(throttle: SignInThrottle):
    fail(throttle, FAILURE_LIMIT - 1)
    throttle.begin("admin-one", ADDRESS)  # the fifth attempt is still allowed
    assert refused(throttle) == 1


def test_the_wait_doubles_with_each_failure_up_to_a_minute(throttle: SignInThrottle, clock: Clock):
    fail(throttle, FAILURE_LIMIT)
    waits = []
    for _ in range(9):
        wait = refused(throttle)
        waits.append(wait)
        clock.advance(wait - 0.5)
        assert refused(throttle) == 1, "still too soon"
        clock.advance(0.5)
        throttle.begin("admin-one", ADDRESS)  # allowed, and fails again
    assert waits == [1, 2, 4, 8, 16, 32, 60, 60, 60]
    assert [delay_after(n) for n in range(1, 13)] == [0, 0, 0, 0, 1, 2, 4, 8, 16, 32, 60, 60]
    assert MAX_DELAY == 60


def test_a_refused_attempt_does_not_count(throttle: SignInThrottle, clock: Clock):
    fail(throttle, FAILURE_LIMIT)
    for _ in range(50):
        assert refused(throttle) == 1
    clock.advance(1)
    throttle.begin("admin-one", ADDRESS)
    assert refused(throttle) == 2, "the fifty refusals did not lengthen the wait"


def test_failures_count_for_fifteen_minutes(throttle: SignInThrottle, clock: Clock):
    fail(throttle, FAILURE_LIMIT)
    clock.advance(WINDOW)
    throttle.begin("admin-one", ADDRESS)
    fail(throttle, FAILURE_LIMIT - 2)
    throttle.begin("admin-one", ADDRESS)  # five in the window again
    assert refused(throttle) == 1
    assert WINDOW == 15 * 60


def test_one_username_from_many_addresses_is_slowed(throttle: SignInThrottle):
    for i in range(FAILURE_LIMIT):
        throttle.begin("admin-one", f"203.0.113.{i}")
    assert refused(throttle, address="203.0.113.99") == 1
    throttle.begin("someone-else", "203.0.113.99")  # that address is not slowed


def test_many_usernames_from_one_address_are_slowed(throttle: SignInThrottle):
    for i in range(FAILURE_LIMIT):
        throttle.begin(f"guess-{i}", ADDRESS)
    assert refused(throttle, user="guess-99") == 1
    throttle.begin("guess-99", OTHER_ADDRESS)  # that username is not slowed


def test_a_burst_sent_at_once_is_slowed_too(throttle: SignInThrottle):
    """Attempts count from the moment they begin, before any password is checked."""
    attempts = [throttle.begin("admin-one", ADDRESS) for _ in range(FAILURE_LIMIT)]
    assert refused(throttle) == 1
    assert len(attempts) == FAILURE_LIMIT


def test_a_success_clears_the_usernames_failures(throttle: SignInThrottle):
    for i in range(FAILURE_LIMIT - 1):
        throttle.begin("admin-one", f"203.0.113.{i}")
    throttle.begin("admin-one", OTHER_ADDRESS).succeeded()
    for i in range(FAILURE_LIMIT):
        throttle.begin("admin-one", f"203.0.113.{50 + i}")
    assert refused(throttle, address="203.0.113.99") == 1


def test_a_success_does_not_count_against_its_address(throttle: SignInThrottle):
    fail(throttle, FAILURE_LIMIT - 1, user="guess")
    attempt = throttle.begin("admin-one", ADDRESS)
    attempt.succeeded()
    attempt.succeeded()  # twice is harmless
    throttle.begin("guess-again", ADDRESS)  # the fifth failure from it
    assert refused(throttle, user="guess-more") == 1


def test_usernames_are_counted_without_case_or_surrounding_space(throttle: SignInThrottle):
    for i, spelling in enumerate(
        ["Admin-One", "ADMIN-ONE", " admin-one ", "admin-one", "Admin-one"]
    ):
        throttle.begin(spelling, f"203.0.113.{i}")
    assert refused(throttle, user="aDmIn-OnE", address="203.0.113.99") == 1
    assert username_key("\uff21dmin") == "admin"  # FULLWIDTH LATIN CAPITAL LETTER A


def test_an_ipv6_address_counts_with_its_slash_64(throttle: SignInThrottle):
    for i in range(FAILURE_LIMIT):
        throttle.begin(f"guess-{i}", f"2001:db8:1:2::{i + 1}")
    assert refused(throttle, user="guess-99", address="2001:db8:1:2:ffff::1") == 1
    throttle.begin("guess-99", "2001:db8:1:3::1")  # the next /64 is not slowed


def test_address_keys():
    assert address_key("192.0.2.10") == "192.0.2.10"
    assert address_key("::ffff:192.0.2.10") == "192.0.2.10"
    assert address_key("2001:db8::1") == "2001:db8::/64"
    assert address_key("[2001:db8::1]") == "2001:db8::/64"
    assert address_key("testclient") == "testclient"
    assert address_key(None) is None
    assert address_key("") is None


def test_no_address_counts_the_username_only(throttle: SignInThrottle):
    fail(throttle, FAILURE_LIMIT, address=None)
    assert refused(throttle, address=None) == 1
    throttle.begin("someone-else", None)


def test_retry_after_rounds_up(throttle: SignInThrottle, clock: Clock):
    fail(throttle, FAILURE_LIMIT)
    clock.advance(0.4)
    assert throttle.retry_after("admin-one", ADDRESS) == pytest.approx(0.6)
    assert refused(throttle) == 1
    clock.advance(0.6)
    throttle.begin("admin-one", ADDRESS)  # the sixth failure: a 2 s wait
    clock.advance(0.5)
    assert throttle.retry_after("admin-one", ADDRESS) == pytest.approx(1.5)
    assert refused(throttle) == 2


def test_the_refusal_says_to_try_later_and_not_why(throttle: SignInThrottle):
    fail(throttle, FAILURE_LIMIT, user="admin-one")
    with pytest.raises(TooManySignInAttempts) as info:
        throttle.begin("admin-one", ADDRESS)
    response = error_response(info.value)
    assert response.status_code == 429
    assert response.headers["retry-after"] == "1"
    body = json.loads(bytes(response.body))
    assert body["code"] == "auth.too_many_attempts"
    assert body["retryable"] is True
    assert body["fields"] == []
    assert "try again later" in body["message"].lower()
    text = json.dumps(body).lower()
    for word in ("admin-one", ADDRESS, "username", "address", "user", "password", "fail"):
        assert word not in text, word


def test_memory_is_bounded(clock: Clock):
    throttle = SignInThrottle(clock=clock, max_tracked=3)
    fail(throttle, FAILURE_LIMIT, user="first", address=None)
    for name in ("second", "third", "fourth"):
        throttle.begin(name, None)
    throttle.begin("first", None)  # forgotten, the least recently used


def test_the_app_has_one_throttle():
    first, second = FastAPI(), FastAPI()
    assert sign_in_throttle(first) is sign_in_throttle(first)
    assert sign_in_throttle(first) is not sign_in_throttle(second)
