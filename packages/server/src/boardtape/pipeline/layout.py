# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Path layouts: where a performance's files go in its library (PUB-6, PUB-7, PUB-9).

**The template** is a library setting (LIB-1): a relative path with ``/``
between folders, ending in ``.m4a``, with fields in braces. The fields are a
fixed set:

==============  ===============================================  =================
Field           Value                                            When it is absent
==============  ===============================================  =================
``performer``   the performance's performer                      ``Unknown Artist``
``title``       the performance's title                          ``Untitled``
``date``        the date it was performed, ``YYYY-MM-DD``        ``Undated``
``source_id``   the source item's identifier (a video id)        ``Unknown Source``
==============  ===============================================  =================

The default is ``{performer}/{date} {title}/{performer} - {title}.m4a``: one
folder per set (``DEFAULT_LAYOUT``). ``parse_layout`` checks a template and
raises ``LayoutInvalid``, naming what is wrong, when it has an unknown field, a
format specification (``{date:%Y}``), a brace that does not close, no field at
all, no name before ``.m4a``, more than seven folders, or literal text that no
library could hold: an absolute path, an empty, ``.`` or ``..`` folder, one of
``\\ : * ? " < > |``, a name ending in a dot or a space, a Windows device
name, or a name Boardtape keeps for itself (``.boardtape-...``).

**Rendering** (``render_key``) fills each folder and the file name with the
fields' values, then makes it a valid name with the SDK's ``sanitize_segment``,
whatever the values hold: a ``/`` in a title cannot add a folder, ``..``
cannot climb out of the library, characters Windows and SMB refuse are
replaced, trailing dots and spaces go, device names are escaped, and each name
is cut to fit 255 UTF-8 bytes (less when a template has so many folders that
the whole key would pass 1024). A name left empty becomes ``Untitled``, and a
name that would start with a dot, and so be hidden, starts with ``_``. The
result always passes ``boardtape_sdk.check_key``, so it is valid on a local
filesystem and on an SMB share and stays inside the library (PUB-6).
``preview_layout`` renders a template for ``SAMPLE``, for Settings to show
before saving.

**Letter case** (PUB-9, ADR-0020). Two paths that differ only in letter case
are one path on most of the filesystems a library lives on. ``fold_key`` is
the form Boardtape compares paths in, the same as the local driver's: NFC,
then ``str.casefold``. ``case_normalised`` keeps folders consistent: when a
folder of the new key is already in the library under another spelling
(``DJ Example/`` and ``Dj Example/``), the new key uses the spelling already
there, so the core never makes two folders that differ only by case. A file
name that differs from another performance's only by case is the same path,
and ``check_paths_free`` refuses it.

**Collisions** (PUB-7). ``check_paths_free`` refuses, before anything is
written, a path that another performance of the library already publishes
to, trashed files included (their path is kept for a restore, REC-8), and
names both performances (``PathTaken``). ``publication_files``' unique
``(library_id, key_folded)`` is the backstop for two publishes at once.
"""

from __future__ import annotations

import datetime as dt
import string
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import (
    MAX_KEY_BYTES,
    MAX_SEGMENT_BYTES,
    InvalidKeyError,
    check_key,
    clean_text,
    sanitize_segment,
)

from ..db.models import FileStatus, Performance, Publication, PublicationFile
from ..errors import BoardtapeError

__all__ = [
    "AUDIO_SUFFIX",
    "DEFAULT_LAYOUT",
    "FIELDS",
    "SAMPLE",
    "Layout",
    "LayoutFields",
    "LayoutInvalid",
    "PathTaken",
    "case_normalised",
    "check_paths_free",
    "fold_key",
    "normalise_case",
    "parse_layout",
    "preview_layout",
    "publication_keys",
    "render_key",
]

#: The default path layout (PUB-6), one folder per set.
DEFAULT_LAYOUT: Final = "{performer}/{date} {title}/{performer} - {title}.m4a"
#: What every template ends with: the audio file's extension.
AUDIO_SUFFIX: Final = ".m4a"
#: The other renditions (PUB-1) sit next to the audio, with its name and their extension.
SIDECAR_SUFFIXES: Final[Mapping[str, str]] = {"cue": ".cue", "cover": ".jpg"}
#: The longest template accepted, in characters.
MAX_TEMPLATE_LENGTH: Final = 1024
#: The most names a key may have, folders and file: each then has room for 127 bytes.
MAX_DEPTH: Final = 8


@dataclass(frozen=True, slots=True)
class LayoutFields:
    """The values a template is filled with. ``None`` is an absent value."""

    performer: str | None = None
    title: str | None = None
    date: dt.date | None = None
    source_id: str | None = None

    def values(self) -> dict[str, str]:
        """Each field's text, with the stand-in for an absent value."""
        return {
            "performer": self.performer or "",
            "title": self.title or "",
            "date": self.date.isoformat() if self.date is not None else "",
            "source_id": self.source_id or "",
        }


#: The documented fields, in order, and what stands in for an absent value.
FIELDS: Final[Mapping[str, str]] = {
    "performer": "Unknown Artist",
    "title": "Untitled",
    "date": "Undated",
    "source_id": "Unknown Source",
}

#: The sample performance Settings previews a template with (PUB-6). Synthetic.
SAMPLE: Final = LayoutFields(
    performer="Example Artist",
    title="Live at Example Hall",
    date=dt.date(2026, 5, 1),
    source_id="ExampleId01",
)


class LayoutInvalid(BoardtapeError):
    """A path layout template that cannot be used. The message says why."""

    code = "library.layout_invalid"

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(
            message,
            hint=hint
            or (
                "A layout is a relative path ending in .m4a, with the fields "
                + ", ".join("{" + name + "}" for name in FIELDS)
                + f". The default is {DEFAULT_LAYOUT}"
            ),
        )


type _Part = tuple[str, str | None]  # literal text, then a field name or None


@dataclass(frozen=True, slots=True)
class Layout:
    """A checked template: its folders and its file name, each a list of parts."""

    template: str
    segments: tuple[tuple[_Part, ...], ...]

    @property
    def fields(self) -> frozenset[str]:
        return frozenset(name for segment in self.segments for _, name in segment if name)


def parse_layout(template: str) -> Layout:
    """Check ``template`` and return it parsed; ``LayoutInvalid`` says what is wrong."""
    if not template.strip():
        raise LayoutInvalid("The layout is empty.")
    if len(template) > MAX_TEMPLATE_LENGTH:
        raise LayoutInvalid(f"The layout is longer than {MAX_TEMPLATE_LENGTH} characters.")
    if not template.endswith(AUDIO_SUFFIX):
        raise LayoutInvalid(f"The layout must end in {AUDIO_SUFFIX}: the file is an M4A file.")
    if template.count("/") >= MAX_DEPTH:
        raise LayoutInvalid(f"The layout has more than {MAX_DEPTH - 1} folders.")
    segments = tuple(_parse_segment(text) for text in template.split("/"))
    if not any(name for segment in segments for _, name in segment):
        raise LayoutInvalid(
            "The layout has no field, so every performance would get the same path."
        )
    last = segments[-1]
    stem_parts = _strip_suffix(last)
    if not any(literal or name for literal, name in stem_parts):
        raise LayoutInvalid(f"The file needs a name before {AUDIO_SUFFIX}.")
    # Literal text is checked with every field as a plain letter: anything
    # check_key refuses then comes from the template itself, not from a value.
    probe = "/".join(
        "".join(literal + ("x" if name else "") for literal, name in segment)
        for segment in segments
    )
    try:
        check_key(probe)
    except InvalidKeyError:
        raise LayoutInvalid(_literal_problem(probe)) from None
    return Layout(template, segments)


def _parse_segment(text: str) -> tuple[_Part, ...]:
    try:
        parsed = list(string.Formatter().parse(text))
    except ValueError:
        raise LayoutInvalid(
            "The layout has a brace that does not close. Write fields as {performer}."
        ) from None
    parts: list[_Part] = []
    for literal, name, spec, conversion in parsed:
        if name is None:
            parts.append((literal, None))
            continue
        if name not in FIELDS:
            known = ", ".join("{" + field + "}" for field in FIELDS)
            shown = "{" + name + "}" if name else "{}"
            raise LayoutInvalid(f"The layout has an unknown field {shown}. The fields are {known}.")
        if spec or conversion:
            raise LayoutInvalid(
                f"The field {{{name}}} has a format, which layouts do not support. "
                f"Write it as {{{name}}}."
            )
        parts.append((literal, name))
    return tuple(parts)


def _strip_suffix(segment: tuple[_Part, ...]) -> tuple[_Part, ...]:
    """The file name's parts without the final ``.m4a``, which is always literal."""
    *head, (literal, name) = segment
    assert name is None and literal.endswith(AUDIO_SUFFIX)  # parse_layout checked
    return (*head, (literal[: -len(AUDIO_SUFFIX)], None))


def _literal_problem(probe: str) -> str:
    """Why the template's own text cannot be a path, in words for a person."""
    if probe.startswith("/"):
        return "The layout must be a relative path: it starts with '/'."
    for index, segment in enumerate(probe.split("/")):
        where = "file name" if index == probe.count("/") else f"folder {index + 1}"
        if segment in ("", ".", ".."):
            return f"The layout's {where} is empty, '.' or '..'."
        try:
            check_key(segment)
        except InvalidKeyError as exc:
            reason = exc.message.split(": ", 1)[-1]
            return f"The layout's {where} cannot be a file name: it {reason}."
    return "The layout cannot be a path in a library."  # pragma: no cover - a segment says why


# ---------------------------------------------------------------- rendering


def render_key(layout: Layout | str, fields: LayoutFields) -> str:
    """The audio file's storage key for ``fields``: always a valid key (PUB-6)."""
    if isinstance(layout, str):
        layout = parse_layout(layout)
    values = {name: clean_text(value) or FIELDS[name] for name, value in fields.values().items()}
    count = len(layout.segments)
    budget = min(MAX_SEGMENT_BYTES, (MAX_KEY_BYTES - (count - 1)) // count)
    names = [_fit(_fill(segment, values), budget) for segment in layout.segments[:-1]]
    stem = _fit(_fill(_strip_suffix(layout.segments[-1]), values), budget - len(AUDIO_SUFFIX))
    return check_key("/".join([*names, stem + AUDIO_SUFFIX]))


def _fill(segment: tuple[_Part, ...], values: Mapping[str, str]) -> str:
    return "".join(literal + (values[name] if name else "") for literal, name in segment)


def _fit(text: str, limit: int) -> str:
    """``text`` as one valid, visible name of at most ``limit`` UTF-8 bytes."""
    name = sanitize_segment(text)
    while len(name.encode()) > limit:
        name = sanitize_segment(name.encode()[:limit].decode("utf-8", "ignore"))
    if name.startswith("."):  # a hidden file or folder, which media servers skip
        name = "_" + name[1:]
    return name


def publication_keys(audio_key: str) -> dict[str, str]:
    """Every rendition's key (PUB-1): the audio's, and its sidecars' next to it."""
    stem = audio_key[: -len(AUDIO_SUFFIX)]
    return {"audio": audio_key} | {
        rendition: stem + suffix for rendition, suffix in SIDECAR_SUFFIXES.items()
    }


def preview_layout(template: str, fields: LayoutFields = SAMPLE) -> dict[str, str]:
    """The keys ``template`` gives a performance, the ``SAMPLE`` one by default (PUB-6)."""
    return publication_keys(render_key(template, fields))


# ---------------------------------------------------------------- letter case


def fold_key(key: str) -> str:
    """``key`` as Boardtape compares paths: NFC, then case-folded (PUB-9)."""
    return unicodedata.normalize("NFC", key).casefold()


def normalise_case(key: str, existing: Iterable[str]) -> str:
    """``key`` with each folder spelled as in ``existing``, where one differs only by case.

    The deepest folder ``existing`` has under another spelling wins, with the
    folders above it; the file name keeps its own spelling.
    """
    spellings: dict[str, str] = {}
    for other in existing:
        parts = other.split("/")
        for depth in range(1, len(parts)):
            prefix = "/".join(parts[:depth])
            spellings.setdefault(fold_key(prefix), prefix)
    parts = key.split("/")
    for depth in range(len(parts) - 1, 0, -1):
        spelled = spellings.get(fold_key("/".join(parts[:depth])))
        if spelled is not None:
            return "/".join([spelled, *parts[depth:]])
    return key


async def case_normalised(db: AsyncSession, library_id: int, key: str) -> str:
    """``key`` with its folders spelled as the library's published files already spell them."""
    parts = key.split("/")
    for depth in range(len(parts) - 1, 0, -1):
        prefix = fold_key("/".join(parts[:depth])) + "/"
        other = await db.scalar(
            select(PublicationFile.key)
            .where(
                PublicationFile.library_id == library_id,
                PublicationFile.key_folded.startswith(prefix, autoescape=True),
            )
            .limit(1)
        )
        if other is not None:
            return normalise_case(key, [other])
    return key


# ---------------------------------------------------------------- collisions


@dataclass(frozen=True, slots=True)
class PathOwner:
    """A performance, as an error names it."""

    performance_id: int
    performer: str | None
    title: str | None

    def __str__(self) -> str:
        names = " - ".join(value for value in (self.performer, self.title) if value)
        return f"performance {self.performance_id}" + (f' ("{names}")' if names else "")


class PathTaken(BoardtapeError):
    """Two performances would publish to the same path; the second is refused (PUB-7)."""

    code = "publish.path_taken"

    def __init__(self, key: str, performance: PathOwner, owner: PathOwner) -> None:
        named = str(performance)
        super().__init__(
            f"{named[0].upper()}{named[1:]} would be published to {key}, "
            f"which {owner} already uses.",
            hint=(
                "Edit the title, performer or date of one of them so their paths differ, "
                "with Edit the details on its page in the Archive, or change the library's "
                "layout, then publish again."
            ),
        )
        self.key = key
        self.performance = performance
        self.owner = owner


async def check_paths_free(
    db: AsyncSession, library_id: int, performance_id: int, keys: Iterable[str]
) -> None:
    """Refuse, with ``PathTaken``, a key another performance of the library publishes to.

    Keys are compared case-folded (PUB-9). Call it before writing anything (PUB-7).
    A file in the trash holds no key: a deleted performance never blocks a new one.
    """
    folded = {fold_key(key): key for key in keys}
    if not folded:
        return
    taken = (
        await db.execute(
            select(
                PublicationFile.key_folded, Performance.id, Performance.performer, Performance.title
            )
            .join(Publication, PublicationFile.publication_id == Publication.id)
            .join(Performance, Publication.performance_id == Performance.id)
            .where(
                PublicationFile.library_id == library_id,
                PublicationFile.key_folded.in_(folded),
                PublicationFile.status != FileStatus.TRASHED,
                Publication.performance_id != performance_id,
            )
            .order_by(PublicationFile.id)
            .limit(1)
        )
    ).first()
    if taken is None:
        return
    mine = (
        await db.execute(
            select(Performance.performer, Performance.title).where(Performance.id == performance_id)
        )
    ).first()
    performer, title = mine if mine is not None else (None, None)
    raise PathTaken(
        folded[taken.key_folded],
        PathOwner(performance_id, performer, title),
        PathOwner(taken.id, taken.performer, taken.title),
    )
