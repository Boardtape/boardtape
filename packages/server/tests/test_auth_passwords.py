# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Password rules and hashing (AUTH-1, AUTH-2). Every password here is synthetic."""

from __future__ import annotations

import unicodedata

import pytest
from pwdlib.hashers.argon2 import Argon2Hasher

from boardtape.auth import passwords
from boardtape.auth.passwords import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    PASSWORD_RULE,
    PasswordRejected,
    PasswordTooLong,
    PasswordTooShort,
    check_password,
    hash_password,
    verify_password,
)

GOOD = "correct-horse-staple"


@pytest.fixture
def verify_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The hashes Argon2 is asked to check a password against, in order."""
    calls: list[str] = []
    real = Argon2Hasher.verify

    def spy(self: Argon2Hasher, password: str | bytes, hash: str | bytes) -> bool:
        calls.append(hash if isinstance(hash, str) else hash.decode())
        return real(self, password, hash)

    monkeypatch.setattr(Argon2Hasher, "verify", spy)
    return calls


# ---- AUTH-1: a stored password cannot be recovered -------------------------------


def test_the_hash_is_argon2id_and_does_not_contain_the_password():
    stored = hash_password(GOOD)
    assert stored.startswith("$argon2id$")
    assert GOOD not in stored
    assert verify_password(GOOD, stored).ok


def test_each_hash_has_its_own_salt():
    assert hash_password(GOOD) != hash_password(GOOD)


def test_a_wrong_password_does_not_match():
    stored = hash_password(GOOD)
    assert verify_password("correct-horse-stapler", stored) == (False, None)
    assert not verify_password(GOOD.upper(), stored).ok
    assert not verify_password(GOOD + " ", stored).ok


def test_no_user_costs_a_real_check(verify_calls: list[str]):
    """A missing user, or one with no password, takes as long as a wrong password."""
    stored = hash_password(GOOD)
    assert verify_password("wrong-password-here", stored) == (False, None)
    assert verify_password("wrong-password-here", None) == (False, None)
    assert len(verify_calls) == 2
    assert verify_calls[1] != stored
    assert verify_calls[1].startswith("$argon2id$")


def test_a_password_too_long_to_set_never_matches_but_still_costs_a_check(
    verify_calls: list[str],
):
    long = "x" * (MAX_PASSWORD_LENGTH + 1)
    stored = Argon2Hasher().hash(long)  # not something hash_password would store
    assert verify_password(long, stored) == (False, None)
    assert len(verify_calls) == 1
    assert verify_calls[0] != stored


@pytest.mark.parametrize("stored", ["", "plaintext", "$argon2id$v=19$m=65536,t=3,p=4$broken"])
def test_an_unreadable_stored_hash_never_matches(stored: str):
    assert verify_password(GOOD, stored) == (False, None)


def test_a_hash_with_older_parameters_is_replaced_on_sign_in():
    weak = Argon2Hasher(time_cost=1, memory_cost=8 * 1024).hash(GOOD)
    ok, new_hash = verify_password(GOOD, weak)
    assert ok and new_hash is not None and new_hash != weak
    assert verify_password(GOOD, new_hash) == (True, None)
    assert verify_password("not-the-password", weak) == (False, None)


# ---- AUTH-2: 12 to 1,024 characters, no composition rules ------------------------


@pytest.mark.parametrize(
    "password",
    [
        "a" * MIN_PASSWORD_LENGTH,
        "x" * MAX_PASSWORD_LENGTH,
        " " * MIN_PASSWORD_LENGTH,  # nothing is stripped, and no character class is required
        "alllowercase",
        "123456789012",
        "\u30d1\u30b9\u30ef\u30fc\u30c9\u306f\u5341\u4e8c\u6587\u5b57\u3067\u3059",
    ],
)
def test_any_password_of_an_allowed_length_is_accepted(password: str):
    assert check_password(password) == unicodedata.normalize("NFKC", password)
    assert verify_password(password, hash_password(password)).ok


def test_a_short_password_is_refused():
    with pytest.raises(PasswordTooShort) as info:
        hash_password("a" * (MIN_PASSWORD_LENGTH - 1))
    assert isinstance(info.value, PasswordRejected)
    assert info.value.code == "auth.password_too_short"
    assert info.value.hint == PASSWORD_RULE
    assert not info.value.retryable


def test_a_long_password_is_refused():
    with pytest.raises(PasswordTooLong) as info:
        hash_password("a" * (MAX_PASSWORD_LENGTH + 1))
    assert info.value.code == "auth.password_too_long"
    assert info.value.hint == PASSWORD_RULE


def test_the_rule_is_stated_for_the_forms():
    assert "12" in PASSWORD_RULE and "1,024" in PASSWORD_RULE


def test_characters_are_counted_after_normalisation():
    # Eleven "e" + COMBINING ACUTE ACCENT pairs: 22 code points, 11 characters.
    decomposed = "e\u0301" * 11
    with pytest.raises(PasswordTooShort):
        check_password(decomposed)
    assert check_password("e\u0301" * 12) == "\u00e9" * 12


def test_one_password_however_the_keyboard_composes_it():
    composed = "caf\u00e9-au-lait-noir"
    decomposed = unicodedata.normalize("NFD", composed)
    assert composed != decomposed
    assert verify_password(decomposed, hash_password(composed)).ok
    assert verify_password(composed, hash_password(decomposed)).ok


def test_the_dummy_hash_is_made_once(monkeypatch: pytest.MonkeyPatch):
    passwords._dummy_hash.cache_clear()
    made: list[str] = []
    real = Argon2Hasher.hash

    def spy(self: Argon2Hasher, password: str | bytes, *, salt: bytes | None = None) -> str:
        made.append("hash")
        return real(self, password, salt=salt)

    monkeypatch.setattr(Argon2Hasher, "hash", spy)
    verify_password(GOOD, None)
    verify_password(GOOD, None)
    assert made == ["hash"]
