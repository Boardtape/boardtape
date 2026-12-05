# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Storage keys: check_key, check_prefix and sanitize_segment agree with clean_text."""

import random
import unicodedata

import pytest

from boardtape_sdk.errors import PluginError
from boardtape_sdk.keys import (
    MAX_SEGMENT_BYTES,
    PLACEHOLDER_SEGMENT,
    check_key,
    check_prefix,
    sanitize_segment,
)
from boardtape_sdk.text import clean_text

# Names that need a format character clean_text keeps on purpose.
FAMILY = "\U0001f468‍\U0001f469‍\U0001f467"  # man, woman, girl joined by ZWJ
RAINBOW_FLAG = "\U0001f3f3️‍\U0001f308"
SCOTLAND = "\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f"  # tags
PERSIAN = "می‌خواهم"  # "I want", with a ZWNJ
DEVANAGARI = "क्‍ष"  # ka + virama + ZWJ + ssa: a half-form conjunct
JOINED_NAMES = (f"DJ {FAMILY}", RAINBOW_FLAG, SCOTLAND, PERSIAN, DEVANAGARI, f"{PERSIAN} b2b x")


def is_valid(key: str) -> bool:
    try:
        check_key(key)
    except PluginError:
        return False
    return True


@pytest.mark.parametrize("name", JOINED_NAMES)
def test_clean_text_keeps_joiners_and_check_key_accepts_them(name: str):
    cleaned = clean_text(name)
    assert cleaned == name  # nothing a real name needs is dropped
    assert check_key(cleaned) == cleaned
    assert check_key(f"Artist/{cleaned}/Set.m4a")
    assert sanitize_segment(name) == name


@pytest.mark.parametrize(
    "bad",
    [
        "zero​width",
        "word⁠joiner",
        "﻿bom",
        "soft­hyphen",
        "evil‮gpj.m4a",
        "lrm‎",
        "isolate⁦x⁩",
        "alm؜",
        "mongolian᠎vs",
        "func⁡app",
        "arabic؀sign",
    ],
)
def test_check_key_still_rejects_other_format_characters(bad: str):
    assert not is_valid(bad)
    # ...and clean_text drops every one of them, so its output is always storable.
    assert is_valid(clean_text(bad))


def test_clean_text_output_never_has_a_character_check_key_refuses():
    rng = random.Random(20260412)
    alphabet = [chr(c) for c in range(0x20, 0x7F) if chr(c) not in '/\\:*?"<>|.']
    alphabet += [chr(c) for c in range(0x00, 0x20)] + ["\x7f", "\u0085", "\u2028", "\u2029"]
    alphabet += [chr(c) for c in range(0x200B, 0x2010)] + [chr(c) for c in range(0x2060, 0x2070)]
    alphabet += ["﻿", "­", "؜", "᠎", "́", "\ud800", "é", "\U000e0067"]
    alphabet += [chr(c) for c in range(0x202A, 0x202F)] + [FAMILY, PERSIAN, SCOTLAND]
    for _ in range(2000):
        raw = "x" + "".join(rng.choice(alphabet) for _ in range(rng.randrange(1, 24))) + "x"
        cleaned = clean_text(raw)
        assert is_valid(cleaned), (raw, cleaned)


@pytest.mark.parametrize(
    "bad",
    [
        *(f"a{ch}b" for ch in '?*"<>|:\\'),
        "Set.",
        "Set ",
        "dir./x",
        "dir /x",
        "a/..",
        *("CON", "con", "Prn", "aux", "NUL", "nul.txt", "NUL.tar.gz", "CON .m4a"),
        *(f"{port}{d}" for port in ("COM", "lpt", "Com") for d in "0123456789¹²³"),
        "COM¹.txt",
        "Artist/LPT²/Set.m4a",
    ],
)
def test_check_key_rejects_what_windows_and_smb_cannot_store(bad: str):
    with pytest.raises(PluginError) as info:
        check_key(bad)
    assert info.value.code == "storage.invalid_key"


@pytest.mark.parametrize(
    "good",
    [
        "CONCERT",
        "Console.m4a",
        "COM10",
        "LPT",
        "NULL",
        "aux_mix",
        "_CON",
        "A/.hidden",
        "A/..x",
        "a.b",
        " leading space",
        "Live (2026) - Set.m4a",
    ],
)
def test_check_key_accepts_names_that_only_look_reserved(good: str):
    assert check_key(good) == good


def test_check_prefix_accepts_a_partial_last_segment():
    for good in ("A/.", "A/..", "A/CON", "A/Set.", "A/Set ", ".", "..", "A/.boardtape"):
        assert check_prefix(good) == good
    for prefix, key in (("A/.", "A/.hidden"), ("A/..", "A/..x")):
        assert key.startswith(prefix) and check_key(key)


def test_check_prefix_checks_complete_segments_and_partial_characters():
    for bad in ("A/../", "A/./", "../", "./", "A/CON/", "A/Set./", "A//", "A/b?", "A/x:", "\x00"):
        with pytest.raises(PluginError):
            check_prefix(bad)


SANITIZED = [
    ("Synthetic Series: London", "Synthetic Series - London"),
    ("Synthetic Series : London", "Synthetic Series - London"),
    ("Live 12:30", "Live 12-30"),
    ("A/B Side", "A-B Side"),
    ("A \\ B | C", "A - B - C"),
    ('Who? "Me" <live> *x*', "Who 'Me' (live) _x_"),
    ("What?", "What"),
    ("Set...", "Set"),
    ("Set . . .", "Set"),
    ("  padded  ", "padded"),
    ("tab\there\nnewline", "tab here newline"),
    ("evil‮gpj.m4a", "evilgpj.m4a"),
    ("zero​width", "zerowidth"),
    ("é", "é"),  # NFC
    ("e?́", "é"),  # NFC after a drop
    ("CON", "_CON"),
    ("con.m4a", "_con.m4a"),
    ("NUL .txt", "_NUL .txt"),
    ("LPT¹", "_LPT¹"),
    ("COM10", "COM10"),
    (".boardtape-trash", "_boardtape-trash"),
    ("x.boardtape-tmp", "x_boardtape-tmp"),
    (".hidden", ".hidden"),
    ("", PLACEHOLDER_SEGMENT),
    ("   ", PLACEHOLDER_SEGMENT),
    ("...", PLACEHOLDER_SEGMENT),
    ("?*", "_"),
    ("??", PLACEHOLDER_SEGMENT),
    ("​‮", PLACEHOLDER_SEGMENT),
    ("Café", "Café"),
    (f"DJ {FAMILY}", f"DJ {FAMILY}"),
]


@pytest.mark.parametrize(("text", "expected"), SANITIZED)
def test_sanitize_segment_table(text: str, expected: str):
    segment = sanitize_segment(text)
    assert segment == expected
    assert check_key(segment) == segment and "/" not in segment


@pytest.mark.parametrize(
    ("unit", "whole"),
    [
        ("x", 1),
        ("é", 2),
        ("€", 3),
        ("\U0001f3b6", 4),
        (FAMILY, len(FAMILY.encode())),
        (SCOTLAND, len(SCOTLAND.encode())),
        ("\U0001f1ec\U0001f1e7", 8),  # a flag: two regional indicators
        ("\U0001f44b\U0001f3fd", 8),  # waving hand + skin tone
        ("é̂", 4),  # one letter, two accents (NFC precomposes only one)
        ("क्ष", 9),  # Devanagari conjunct (virama)
    ],
)
def test_sanitize_segment_cuts_on_grapheme_boundaries(unit: str, whole: int):
    segment = sanitize_segment("a" + unit * 300)
    assert check_key(segment) == segment
    size = len(segment.encode("utf-8"))
    assert MAX_SEGMENT_BYTES - whole < size <= MAX_SEGMENT_BYTES
    body = segment[1:]
    assert body == unit * (len(body) // len(unit)), "a grapheme was split"


def test_sanitize_segment_escapes_survive_truncation():
    for text in ("CON." + "x" * 300, "x" * 240 + ".boardtape-tmp" + "y" * 50, "a" * 254 + ". b"):
        segment = sanitize_segment(text)
        assert check_key(segment) == segment
        assert len(segment.encode()) <= MAX_SEGMENT_BYTES


def test_sanitize_segment_fuzz():
    rng = random.Random(1001)
    pools = [
        [chr(c) for c in range(0x00, 0x80)],
        list('/\\:*?"<>|.  '),
        ["CON", "nul", "LPT¹", "com3", ".boardtape-", ".boardtape-tmp", "..", ". "],
        ["​", "‌", "‍", "⁠", "﻿", "‮", "⁦", "­"],
        ["́", "̈", "्", "️", "\U0001f3fd", "\U000e0067", "\U000e007f"],
        ["é", "ß", "\u0131", "क", "ष", "م", "ی", "日本", "\U0001f1ec", "\U0001f468"],
        ["\ud800", "\udfff", "\u2028", "\u0085", "\x00", "￿", "\U0010ffff", ""],
    ]
    for _ in range(3000):
        length = rng.choice((0, 1, 2, 5, 20, 80, 300))
        text = "".join(rng.choice(rng.choice(pools)) for _ in range(length))
        segment = sanitize_segment(text)
        assert "/" not in segment, text
        assert check_key(segment) == segment, text
        assert unicodedata.is_normalized("NFC", segment)
        assert len(segment.encode("utf-8")) <= MAX_SEGMENT_BYTES
        assert sanitize_segment(segment) == segment, text  # idempotent


def _tags(text: str) -> str:
    return "".join(chr(0xE0000 + ord(ch)) for ch in text)


CANCEL = "\U000e007f"
BLACK_FLAG = "\U0001f3f4"
ENGLAND = BLACK_FLAG + _tags("gbeng") + CANCEL
WALES = BLACK_FLAG + _tags("gbwls") + CANCEL


@pytest.mark.parametrize("flag", [SCOTLAND, ENGLAND, WALES])
def test_subdivision_flags_are_kept_and_storable(flag: str):
    assert flag == BLACK_FLAG + flag[1:-1] + CANCEL
    for text in (flag, f"Live {flag} 2026", flag * 3):
        assert clean_text(text) == text
        assert check_key(text) == text
        assert sanitize_segment(text) == text


@pytest.mark.parametrize(
    ("text", "cleaned"),
    [
        (f"title{_tags('hidden')}", "title"),  # a lone run of tags
        (f"{_tags('hi')}{CANCEL}x", "x"),
        (f"\U0001f600{_tags('gbsct')}{CANCEL}", "\U0001f600"),  # tags after another base
        (f"A{_tags('gbsct')}{CANCEL}", "A"),
        (f"{BLACK_FLAG}{_tags('gbsct')}", BLACK_FLAG),  # no cancel tag
        (f"{BLACK_FLAG}{_tags('gbsct')} {CANCEL}", BLACK_FLAG),  # cancel tag cut off
        (f"{BLACK_FLAG}{CANCEL}", BLACK_FLAG),  # no tag between base and cancel
        (f"{SCOTLAND}{CANCEL}", SCOTLAND),  # a second cancel tag
        (f"{SCOTLAND}{_tags('x')}", SCOTLAND),  # tags after a complete sequence
    ],
)
def test_stray_tag_characters_are_dropped_and_refused(text: str, cleaned: str):
    assert clean_text(text) == cleaned
    with pytest.raises(PluginError) as info:
        check_key(text)
    assert "tag characters" in info.value.message
    assert check_key(cleaned) == cleaned
    assert sanitize_segment(text) == cleaned


def test_a_prefix_may_end_inside_a_tag_sequence():
    open_flag = BLACK_FLAG + _tags("gbs")
    assert check_prefix(f"A/{open_flag}") == f"A/{open_flag}"
    assert f"A/{SCOTLAND}".startswith(f"A/{open_flag}")
    for bad in (f"A/{open_flag}/", f"A/x{_tags('gb')}", f"{open_flag}/B"):
        with pytest.raises(PluginError):
            check_prefix(bad)


def test_sanitize_segment_never_cuts_a_tag_sequence_open():
    huge = BLACK_FLAG + _tags("a" * 100) + CANCEL  # one 408-byte grapheme
    segment = sanitize_segment(huge)
    assert check_key(segment) == segment and segment == BLACK_FLAG


def test_lone_surrogates_are_a_plugin_error_not_a_unicode_error():
    for bad in ("a\ud800b", "\udfff", "A/\ud83c/x"):
        with pytest.raises(PluginError) as info:
            check_key(bad)
        assert info.value.code == "storage.invalid_key"
    with pytest.raises(PluginError):
        check_prefix("A/\ud800")


@pytest.mark.parametrize("bad", [None, 0, 123, b"Artist/Set.m4a", ["a"], ("a",)])
def test_non_string_keys_are_a_plugin_error(bad: object):
    with pytest.raises(PluginError) as info:
        check_key(bad)  # type: ignore[arg-type]
    assert info.value.code == "storage.invalid_key"
    with pytest.raises(PluginError):
        check_prefix(bad)  # type: ignore[arg-type]


def _key_of_bytes(size: int) -> str:
    """A valid-looking key of exactly ``size`` UTF-8 bytes, mostly 2-byte characters."""
    segment = "é" * 127  # 254 bytes
    parts: list[str] = []
    used = 0
    while used + 255 + (1 if parts else 0) <= size:
        used += 254 + (1 if parts else 0)
        parts.append(segment)
    rest = size - used - (1 if parts else 0)
    parts.append("x" * rest)
    key = "/".join(parts)
    assert len(key.encode("utf-8")) == size and len(key) < size
    return key


def test_key_byte_limit_is_exact():
    assert check_key(_key_of_bytes(1024))
    for size in (1025, 1026, 1100, 1101):
        with pytest.raises(PluginError, match="longer than 1024 UTF-8 bytes"):
            check_key(_key_of_bytes(size))
    # A 3-byte character crossing the limit counts in bytes, not characters.
    with pytest.raises(PluginError):
        check_key(_key_of_bytes(1022) + "€")
    with pytest.raises(PluginError):
        check_prefix(_key_of_bytes(1025))


@pytest.mark.parametrize(
    ("good", "bad"),
    [
        ("é" * 127 + "x", "é" * 128),  # 255 / 256 bytes, 128 characters
        ("€" * 85, "€" * 85 + "x"),  # 255 / 256 bytes, 85-86 characters
        ("\U0001f3b6" * 63 + "abc", "\U0001f3b6" * 64),  # 255 / 256 bytes
    ],
)
def test_segment_byte_limit_is_exact(good: str, bad: str):
    assert len(good.encode()) == MAX_SEGMENT_BYTES and len(bad.encode()) == MAX_SEGMENT_BYTES + 1
    assert check_key(f"A/{good}/x")
    with pytest.raises(PluginError, match="segment longer than 255"):
        check_key(f"A/{bad}/x")


# ---- case-insensitive file systems and the remaining Windows device names --------


@pytest.mark.parametrize(
    "bad",
    [
        ".BoardTape-trash",
        ".BOARDTAPE-TRASH",
        "A/.Boardtape-x/Set.m4a",
        "x.BoardTape-TMP",
        "Set.m4a.BOARDTAPE-tmp",
        "x.boardtape-TMP",
    ],
)
def test_reserved_names_are_refused_in_any_case(bad: str):
    """macOS, Windows, SMB and FAT ignore case: '.BoardTape-trash' is the trash too."""
    with pytest.raises(PluginError, match="reserved for Boardtape"):
        check_key(bad)
    for part in bad.split("/"):
        segment = sanitize_segment(part)
        assert check_key(segment) == segment
        assert sanitize_segment(segment) == segment


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (".BoardTape-trash", "_BoardTape-trash"),
        ("x.BOARDTAPE-TMP", "x_BOARDTAPE-TMP"),
        (".BoardTape-x.boardtape-Tmp", "_BoardTape-x_boardtape-Tmp"),
        ("CONIN$", "_CONIN$"),
        ("conout$", "_conout$"),
        ("ConIn$.txt", "_ConIn$.txt"),
        ("CLOCK$", "_CLOCK$"),
        ("CONIN", "CONIN"),
        ("CLOCK", "CLOCK"),
    ],
)
def test_sanitize_segment_escapes_case_variants_and_console_devices(text: str, expected: str):
    segment = sanitize_segment(text)
    assert segment == expected
    assert check_key(segment) == segment
    assert sanitize_segment(segment) == segment  # idempotent


@pytest.mark.parametrize(
    "bad", ["CONIN$", "conin$", "CONOUT$", "Conout$.log", "CONIN$ .txt", "A/CONOUT$/x", "clock$"]
)
def test_console_device_names_are_refused(bad: str):
    with pytest.raises(PluginError, match="reserves for a device"):
        check_key(bad)


@pytest.mark.parametrize("good", ["CONIN", "CONOUT", "CLOCK", "CONIN$x", "x$CONIN$", "$"])
def test_names_near_the_console_devices_are_accepted(good: str):
    assert check_key(good) == good


def test_a_lone_surrogate_is_refused_for_its_category():
    """Not by accident: without the 'Cs' check, encoding the key would raise UnicodeEncodeError."""
    with pytest.raises(PluginError, match="control, format or line-separator") as info:
        check_key("a\ud800b")
    assert info.value.code == "storage.invalid_key"
