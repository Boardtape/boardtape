# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Storage keys: the one shape every StorageDriver accepts.

A key is a relative, ``/``-separated path such as ``Artist/2026/Set.m4a``. Drivers
must call :func:`check_key` on every key they receive and :func:`check_prefix` on
every ``iter_objects`` prefix. To turn free text (a set title, an artist name)
into one segment, use :func:`sanitize_segment`. A valid key can be stored as-is
on a local filesystem (Linux, macOS or Windows), an SMB share and S3:

- it is relative, with no empty, ``.`` or ``..`` segment, so it can't escape the
  storage root or name the root itself;
- it has none of ``\\ : * ? " < > |``, the characters Windows and SMB forbid in
  file names (``\\`` and ``:`` are also separators, drive letters and NTFS streams);
- no segment ends in ``.`` or a space, which Windows silently strips (so ``Set.``
  and ``Set`` would be the same file);
- no segment is a Windows device name: ``CON``, ``PRN``, ``AUX``, ``NUL``,
  ``COM0``-``COM9`` and ``LPT0``-``LPT9`` (also with ``¹``, ``²`` or ``³``), the
  console handles ``CONIN$`` and ``CONOUT$``, and ``CLOCK$`` (a device only on
  old Windows versions, refused anyway: no real name needs it), in any case,
  with or without an extension (``nul.txt`` is the device too);
- it has no control, surrogate, line/paragraph-separator or format characters
  (bidi overrides, zero-width spaces), except the format characters that real
  names need and :func:`~boardtape_sdk.text.clean_text` keeps: ZWNJ (U+200C),
  ZWJ (U+200D), and tag characters U+E0020-U+E007F inside a well-formed emoji
  tag sequence (U+1F3F4, tags, U+E007F CANCEL TAG: flags such as 🏴󠁧󠁢󠁳󠁣󠁴󠁿);
  stray tag characters are refused, since they hide invisible text;
- it is NFC-normalised, so two spellings of ``Café`` can't become two keys that
  are the same file on macOS;
- each segment is at most 255 UTF-8 bytes (the usual file-name limit) and the
  whole key at most 1024 (S3's limit);
- no segment starts with ``.boardtape-`` or ends with ``.boardtape-tmp``, in any
  case (``.BoardTape-Trash`` too, compared with ``str.casefold``): those names
  belong to the core's trash and temp files, and macOS, Windows, SMB and FAT
  file systems ignore case by default.
"""

from __future__ import annotations

import re
import unicodedata

from .errors import PluginError
from .text import KEPT_FORMAT_CHARACTERS, clean_text, strip_stray_tags

MAX_KEY_BYTES = 1024
MAX_SEGMENT_BYTES = 255
#: What :func:`sanitize_segment` returns when nothing usable is left of its input.
PLACEHOLDER_SEGMENT = "Untitled"
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
_RESERVED_CHARACTERS = frozenset('\\:*?"<>|')
_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "CLOCK$"}
    | {f"{port}{digit}" for port in ("COM", "LPT") for digit in "0123456789¹²³"}
)
#: Compared with ``str.casefold()``: both are already case-folded.
_RESERVED_PREFIX = ".boardtape-"
_RESERVED_SUFFIX = ".boardtape-tmp"
_ZWJ = "‍"


def check_key(key: str) -> str:
    """Return ``key`` unchanged, or raise ``PluginError("storage.invalid_key")``."""
    _raise(key, _problem(key))
    return key


def check_prefix(prefix: str) -> str:
    """Return an ``iter_objects`` prefix unchanged, or raise ``PluginError("storage.invalid_key")``.

    A prefix is a plain string prefix, like S3's: ``""`` lists everything,
    ``"Artist/"`` lists one folder, and ``"Artist/20"`` lists keys that start with it.
    Every complete segment (one followed by ``/``) follows the key rules. The
    trailing partial segment only has to use allowed characters, since it may be
    the start of a longer name: ``"A/."`` and ``"A/.."`` are prefixes of the valid
    keys ``A/.hidden`` and ``A/..x``, while ``"A/../"`` is invalid.
    """
    if prefix == "":
        return prefix
    if isinstance(prefix, str) and prefix.endswith("/"):
        _raise(prefix, _problem(prefix[:-1]))
    else:
        _raise(prefix, _problem(prefix, partial_last=True))
    return prefix


def sanitize_segment(text: str) -> str:
    """Turn free text, such as a set title, into one valid key segment.

    The result always passes :func:`check_key` and contains no ``/``:

    - the text is cleaned with :func:`~boardtape_sdk.text.clean_text` (control
      characters become spaces, refused format characters are dropped, whitespace
      collapses, NFC);
    - a ``:`` followed by a space reads as a separator, so ``Synthetic Series: London``
      becomes ``Synthetic Series - London``; any other ``:``, and ``/``, ``\\`` and ``|``,
      become ``-``; ``"`` becomes ``'``, ``<`` and ``>`` become ``(`` and ``)``,
      ``*`` becomes ``_`` and ``?`` is dropped;
    - trailing dots and spaces are stripped;
    - a Windows device name gets a ``_`` in front (``CON`` -> ``_CON``), and a
      name in the ``.boardtape-`` namespace, in any case, has the dot that starts
      the reserved part replaced with ``_`` (``.BoardTape-x`` -> ``_BoardTape-x``);
    - it is cut to 255 UTF-8 bytes, never inside a character and, best effort,
      not inside a grapheme (an emoji sequence, a letter and its accents);
    - if nothing is left, the result is :data:`PLACEHOLDER_SEGMENT`.
    """
    text = clean_text(text)
    text = _COLON_SEPARATOR.sub(" - ", text).replace(":", "-").translate(_REPLACEMENTS)
    text = unicodedata.normalize("NFC", " ".join(text.split()))
    for _ in range(8):  # each step only shortens or escapes, so this settles in two rounds
        fitted = _truncate(text, MAX_SEGMENT_BYTES)
        fitted = strip_stray_tags(unicodedata.normalize("NFC", fitted)).rstrip(". ")
        if not fitted:
            fitted = PLACEHOLDER_SEGMENT
        fitted = _escape_reserved(fitted)
        if _is_device_name(fitted):
            fitted = "_" + fitted
        if fitted == text:
            break
        text = fitted
    problem = _problem(text)
    if problem or "/" in text:  # pragma: no cover - the steps above rule it out
        raise AssertionError(f"sanitize_segment produced {text!r}: {problem}")
    return text


_COLON_SEPARATOR = re.compile(r"\s*:\s+")
_REPLACEMENTS = str.maketrans(
    {"/": "-", "\\": "-", "|": "-", '"': "'", "<": "(", ">": ")", "*": "_", "?": None}
)


def _is_reserved(segment: str) -> bool:
    folded = segment.casefold()
    return folded.startswith(_RESERVED_PREFIX) or folded.endswith(_RESERVED_SUFFIX)


def _escape_reserved(segment: str) -> str:
    """Replace the ``.`` that starts a reserved prefix or suffix with ``_``.

    Case folding works per character and only ``.`` folds to ``.``, so the
    reserved part starts at a ``.`` of ``segment`` itself. The rest keeps its case.
    """
    if segment.casefold().startswith(_RESERVED_PREFIX):
        segment = "_" + segment[1:]
    if segment.casefold().endswith(_RESERVED_SUFFIX):
        for index in range(len(segment) - 1, -1, -1):
            if segment[index] == "." and segment[index:].casefold() == _RESERVED_SUFFIX:
                segment = segment[:index] + "_" + segment[index + 1 :]
                break
    return segment


def _raise(key: object, problem: str | None) -> None:
    if problem:
        raise PluginError(
            "storage.invalid_key",
            f"invalid storage key {key!r}: {problem}",
            hint="Keys are relative paths like 'Artist/Set.m4a'.",
        )


def _forbidden_character(ch: str) -> bool:
    return unicodedata.category(ch) in _FORBIDDEN_CATEGORIES and ch not in KEPT_FORMAT_CHARACTERS


def _is_device_name(segment: str) -> bool:
    # Windows ignores the extension and spaces before it: "nul.txt", "CON .m4a".
    return segment.split(".", 1)[0].rstrip(" ").upper() in _DEVICE_NAMES


def _problem(key: object, *, partial_last: bool = False) -> str | None:
    if not isinstance(key, str) or not key:
        return "empty"
    if len(key.encode("utf-8", "surrogatepass")) > MAX_KEY_BYTES:
        return f"longer than {MAX_KEY_BYTES} UTF-8 bytes"
    if key.startswith("/"):
        return "not a relative path"
    if any(_forbidden_character(ch) for ch in key):
        return "contains control, format or line-separator characters"
    if strip_stray_tags(key, allow_open_end=partial_last) != key:
        return "has tag characters outside an emoji tag sequence (U+1F3F4 ... U+E007F)"
    if not unicodedata.is_normalized("NFC", key):
        return "not NFC-normalised"
    parts = key.split("/")
    for index, part in enumerate(parts):
        complete = not (partial_last and index == len(parts) - 1)
        if problem := _segment_problem(part, complete=complete):
            return problem
    return None


def _segment_problem(part: str, *, complete: bool) -> str | None:
    if part == "":
        return "has an empty segment"
    if len(part.encode("utf-8")) > MAX_SEGMENT_BYTES:
        return f"has a segment longer than {MAX_SEGMENT_BYTES} UTF-8 bytes"
    if reserved := sorted(set(part) & _RESERVED_CHARACTERS):
        return f"uses {' '.join(reserved)}, which Windows and SMB forbid in names"
    if not complete:  # the start of a longer name: only its characters matter
        return None
    if part in (".", ".."):
        return "has a '.' or '..' segment"
    if part.endswith((".", " ")):
        return "has a segment ending in '.' or a space, which Windows strips"
    if _is_device_name(part):
        return f"has a segment Windows reserves for a device ({part!r})"
    if _is_reserved(part):
        return "uses a name reserved for Boardtape's own trash and temp files"
    return None


def _truncate(text: str, limit: int) -> str:
    """Cut ``text`` to ``limit`` UTF-8 bytes on a character, preferably a grapheme, boundary."""
    if len(text.encode("utf-8")) <= limit:
        return text
    cut = len(text.encode("utf-8")[:limit].decode("utf-8", "ignore"))  # whole characters
    boundary = cut
    while boundary > 0 and _extends_grapheme(text, boundary):
        boundary -= 1
    return text[:boundary] if boundary > 0 else text[:cut]


def _extends_grapheme(text: str, index: int) -> bool:
    """Best effort: does ``text[index]`` belong to the grapheme before it?"""
    ch, before = text[index], text[index - 1]
    if unicodedata.category(ch) in ("Mn", "Mc", "Me") or ch in KEPT_FORMAT_CHARACTERS:
        return True  # accents, variation selectors, ZWNJ/ZWJ, tag characters
    if before == _ZWJ or 0x1F3FB <= ord(ch) <= 0x1F3FF:  # emoji ZWJ sequence, skin tone
        return True
    if unicodedata.combining(before) == 9 and ch.isalpha():  # virama: Indic conjunct
        return True
    if _regional_indicator(ch):  # a flag is a pair: don't keep half of one
        run = 0
        while index - run - 1 >= 0 and _regional_indicator(text[index - run - 1]):
            run += 1
        return run % 2 == 1
    return False


def _regional_indicator(ch: str) -> bool:
    return 0x1F1E6 <= ord(ch) <= 0x1F1FF
