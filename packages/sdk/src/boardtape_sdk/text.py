# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Text normalisation shared by every importer and tag writer."""

from __future__ import annotations

import unicodedata

# Format characters (category Cf) that carry meaning in real names, so they are
# kept here and accepted in storage keys (boardtape_sdk.keys):
# - ZWNJ (U+200C): Persian, Kurdish and Indic spelling ("می‌خواهم");
# - ZWJ (U+200D): emoji sequences ("👨‍👩‍👧", "🏳️‍🌈") and Indic conjuncts;
# - tag characters (U+E0020-U+E007F), but only inside a well-formed emoji tag
#   sequence: U+1F3F4, then one or more of U+E0020-U+E007E, then U+E007F CANCEL
#   TAG, as in the subdivision flag 🏴󠁧󠁢󠁳󠁣󠁴󠁿. Anywhere else they are invisible
#   text ("ASCII smuggling"), so they are dropped (see strip_stray_tags).
# Every other format character is dropped: zero-width spaces and joiners (U+200B,
# U+2060, U+FEFF), the soft hyphen, and the bidirectional controls (LRM/RLM,
# embeddings/overrides, isolates, ALM), which can make a title or file name display
# differently from what it is ("Trojan Source").
KEPT_FORMAT_CHARACTERS = frozenset("‌‍") | frozenset(map(chr, range(0xE0020, 0xE0080)))

TAG_BASE = "\U0001f3f4"  # WAVING BLACK FLAG
CANCEL_TAG = "\U000e007f"


def _is_tag(ch: str) -> bool:
    return "\U000e0020" <= ch <= CANCEL_TAG


def strip_stray_tags(text: str, *, allow_open_end: bool = False) -> str:
    """Drop the tag characters that aren't part of a well-formed emoji tag sequence.

    A well-formed sequence is :data:`TAG_BASE`, one or more tag characters
    U+E0020-U+E007E, and :data:`CANCEL_TAG`. With ``allow_open_end``, a sequence
    still open at the very end of ``text`` is kept too (``text`` is the start of a
    longer string, such as a storage prefix).
    """
    if not any(_is_tag(ch) for ch in text):
        return text
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == TAG_BASE:
            j = i + 1
            while j < n and _is_tag(text[j]) and text[j] != CANCEL_TAG:
                j += 1
            if j > i + 1 and j < n and text[j] == CANCEL_TAG:
                out.append(text[i : j + 1])
                i = j + 1
                continue
            if j > i + 1 and j == n and allow_open_end:
                out.append(text[i:])
                break
        if not _is_tag(ch):
            out.append(ch)
        i += 1
    return "".join(out)


def _clean_char(ch: str) -> str:
    category = unicodedata.category(ch)
    if category == "Cc":
        return " "
    if category == "Cs":  # lone surrogates can't even be encoded
        return ""
    if category == "Cf" and ch not in KEPT_FORMAT_CHARACTERS:
        return ""
    return ch


def clean_text(value: object) -> str:
    """Clean a display string for tags, CUE sheets and file names.

    Control characters become spaces; format characters (zero-width, soft-hyphen,
    bidi-control) and lone surrogates are dropped, except ZWNJ, ZWJ and the tag
    characters of well-formed emoji tag sequences (see
    :data:`KEPT_FORMAT_CHARACTERS`); whitespace runs (line and paragraph separators
    included) collapse to one space; the result is NFC-normalised (last, so a
    dropped character between a letter and its combining mark can't leave the text
    unnormalised). The result never contains a character that
    :func:`boardtape_sdk.keys.check_key` refuses for its category.
    """
    if value is None:
        return ""
    text = strip_stray_tags("".join(_clean_char(ch) for ch in str(value)))
    return unicodedata.normalize("NFC", " ".join(text.split()))
