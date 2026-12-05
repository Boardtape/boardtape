# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Folding a handle's case must not change its letters, and claims must be idempotent."""

import sys
import unicodedata
from urllib.parse import quote

import pytest

from boardtape.builtin.source_youtube import parse_youtube_url

BASE = "https://www.youtube.com/"


@pytest.mark.parametrize(
    ("path", "expected_id"),
    [
        ("@Straße", "@straße"),  # casefold would rewrite this to @strasse
        ("@STRAẞE", "@straße"),  # capital sharp s lowers to ß
        ("@ﬁsh", "@ﬁsh"),  # casefold would expand the ligature to @fish
        ("@İstanbul", None),  # lowers to i + U+0307, which is not a valid handle
        ("@ΟΔΥΣΣΕΥΣ", "@οδυσσευς"),  # final sigma
        ("@Synthetic", "@synthetic"),
        ("@synthetic.channel", "@synthetic.channel"),
        ("@Synthetic_Channel-1", "@synthetic_channel-1"),
        ("@Zoë", "@zoë"),
        ("c/Straße", "c/straße"),
        ("user/ﬁsh", "user/ﬁsh"),
        ("c/İstanbul", None),
    ],
)
def test_case_folding_keeps_the_letters(path: str, expected_id: str | None):
    ref = parse_youtube_url(BASE + quote(path, safe="/@"))
    assert (ref.id if ref is not None else None) == expected_id


def _roundtrips(path: str) -> None:
    ref = parse_youtube_url(BASE + quote(path, safe="/@"))
    if ref is None:
        return
    assert ref.url is not None
    assert parse_youtube_url(ref.url) == ref, path


@pytest.mark.parametrize(
    "path",
    [
        "@Straße",
        "@STRAẞE",
        "@ﬁsh",
        "@İstanbul",
        "@ΟΔΥΣΣΕΥΣ",
        "@" + chr(0x212A) + "elvin",  # Kelvin sign lowers to k
        "@Synthetic",
        "@sYnThEtIc",
        "@synthetic.channel",
        "@Zoë",
        "@Zoë",
        "c/SyntheticChannel",
        "user/Straße",
        "c/İstanbul",
    ],
)
def test_canonical_url_parses_back_to_the_same_ref(path: str):
    _roundtrips(path)


def _case_sensitive_or_composable() -> list[str]:
    """Every code point whose case or normal form changes (several thousand)."""
    chars = []
    for cp in range(sys.maxunicode + 1):
        ch = chr(cp)
        if unicodedata.category(ch) in ("Cs", "Cn"):
            continue
        if ch.lower() != ch or ch.upper() != ch or unicodedata.normalize("NFC", ch) != ch:
            chars.append(ch)
    return chars


def test_every_case_sensitive_character_roundtrips():
    for ch in _case_sensitive_or_composable():
        for path in (f"@a{ch}", f"@{ch}b", f"c/{ch}x"):
            _roundtrips(path)
