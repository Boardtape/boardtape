# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import unicodedata

import pytest

from boardtape_sdk.text import clean_text


def test_clean_text_keeps_emoji_zwj():
    family = "\U0001f469\u200d\U0001f467"
    assert clean_text(f"  a\u200b{family}\x07b  ") == f"a{family} b"


def test_clean_text_nfc_controls_and_none():
    nfd = unicodedata.normalize("NFD", "Zoë Ångström")
    assert clean_text(nfd) == "Zoë Ångström"
    assert clean_text("Señor\tTab\nNewline") == "Señor Tab Newline"
    assert clean_text(None) == ""
    assert clean_text(90) == "90"


def test_lone_surrogates_and_bidi_controls_are_dropped():
    assert clean_text("a\ud800b") == "ab"
    assert clean_text("evil\u202egpj.exe") == "evilgpj.exe"
    assert clean_text("\u2066x\u2069 \u200ey") == "x y"
    assert clean_text("👩\u200d💻") == "👩\u200d💻"  # ZWJ kept


def test_clean_text_output_is_nfc_after_dropping_characters():
    import unicodedata

    for raw in ("e\u00ad\u0301", "e\u200b\u0301", "e\u202e\u0301"):
        cleaned = clean_text(raw)
        assert cleaned == "é" and unicodedata.is_normalized("NFC", cleaned)


def test_clean_text_keeps_zwnj_and_tag_characters_but_drops_other_format_characters():
    persian = "می‌خواهم"
    scotland = "\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f"
    assert clean_text(persian) == persian
    assert clean_text(scotland) == scotland
    assert clean_text("a⁠b﻿c᠎d⁡e؀f") == "abcdef"


# Every invisible or direction-changing character clean_text must drop: zero-width
# space, word joiner, BOM, soft hyphen, and the twelve bidirectional controls.
INVISIBLE = ["​", "⁠", "﻿", "­"]
BIDI_CONTROLS = [
    "‎",  # LRM
    "‏",  # RLM
    "‪",  # LRE
    "‫",  # RLE
    "‬",  # PDF
    "‭",  # LRO
    "‮",  # RLO
    "⁦",  # LRI
    "⁧",  # RLI
    "⁨",  # FSI
    "⁩",  # PDI
    "؜",  # ALM
]


@pytest.mark.parametrize("ch", INVISIBLE + BIDI_CONTROLS, ids=lambda ch: f"U+{ord(ch):04X}")
def test_trojan_source_characters_are_dropped_and_refused(ch: str):
    from boardtape_sdk.errors import PluginError
    from boardtape_sdk.keys import check_key

    assert clean_text(f"a{ch}b{ch}") == "ab"
    with pytest.raises(PluginError):
        check_key(f"a{ch}b")


def _code_points(*categories: str) -> list[str]:
    return [chr(cp) for cp in range(0x110000) if unicodedata.category(chr(cp)) in categories]


# Every format (Cf) character in the installed Unicode database, plus every line and
# paragraph separator: the bidi controls and zero-width characters are all in here.
FORMAT_CHARACTERS = _code_points("Cf")
SEPARATORS = _code_points("Zl", "Zp")


def test_the_scan_covers_the_known_invisible_and_bidi_characters():
    assert set(INVISIBLE + BIDI_CONTROLS) <= set(FORMAT_CHARACTERS)
    assert len(FORMAT_CHARACTERS) > 150


@pytest.mark.parametrize("ch", FORMAT_CHARACTERS, ids=lambda ch: f"U+{ord(ch):04X}")
def test_every_format_character_is_dropped_unless_kept_on_purpose(ch: str):
    from boardtape_sdk.errors import PluginError
    from boardtape_sdk.keys import check_key
    from boardtape_sdk.text import KEPT_FORMAT_CHARACTERS

    if ch in ("‌", "‍"):  # ZWNJ, ZWJ: real names need them
        assert clean_text(f"a{ch}b") == f"a{ch}b"
        assert check_key(f"a{ch}b") == f"a{ch}b"
        return
    if ch in KEPT_FORMAT_CHARACTERS:  # a tag character: only inside an emoji tag sequence
        assert clean_text(f"a{ch}b") == "ab"
    else:
        assert clean_text(f"a{ch}b{ch}") == "ab"
    with pytest.raises(PluginError):
        check_key(f"a{ch}b")


@pytest.mark.parametrize("ch", SEPARATORS, ids=lambda ch: f"U+{ord(ch):04X}")
def test_line_and_paragraph_separators_become_spaces_and_are_refused(ch: str):
    from boardtape_sdk.errors import PluginError
    from boardtape_sdk.keys import check_key

    assert clean_text(f"a{ch}b") == "a b"
    with pytest.raises(PluginError):
        check_key(f"a{ch}b")
