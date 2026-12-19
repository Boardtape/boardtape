# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Path layouts (work package 4.3): the template fields, sanitising and collisions.

PUB-6: a template over the documented fields gives a path that is valid on a
local filesystem and an SMB share and stays inside the library, whatever the
values. PUB-7: two performances never publish to the same path. PUB-9: paths
that differ only by letter case are the same path. The collision tests run on
SQLite, and on PostgreSQL when ``BOARDTAPE_TEST_DATABASE_URL`` names one. All
data is synthetic.
"""

from __future__ import annotations

import datetime as dt
import os
import random
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Table, delete, insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    Base,
    Library,
    Performance,
    PluginInstance,
    Publication,
    PublicationFile,
)
from boardtape.pipeline.layout import (
    DEFAULT_LAYOUT,
    FIELDS,
    SAMPLE,
    LayoutFields,
    LayoutInvalid,
    PathTaken,
    case_normalised,
    check_paths_free,
    fold_key,
    normalise_case,
    parse_layout,
    preview_layout,
    publication_keys,
    render_key,
)
from boardtape.renditions import DEFAULT_GENRE
from boardtape_sdk import MAX_KEY_BYTES, MAX_SEGMENT_BYTES, check_key

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")


#: Tables a test of libraries may leave rows in, children first. Accounts are kept.
_KEPT = {"users", "sessions", "api_keys", "alembic_version"}


async def clear_libraries(engine: AsyncEngine) -> None:
    """Empty every table but the accounts: PostgreSQL is one database shared by all tests."""
    async with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            if table.name not in _KEPT:
                await conn.execute(delete(table))


FULL = LayoutFields(
    performer="Synthetic Performer",
    title="Synthetic Set",
    date=dt.date(2026, 3, 14),
    source_id="SyntheticA1",
)


# ---------------------------------------------------------------- the fields


def test_the_default_layout_is_one_folder_per_set():
    assert DEFAULT_LAYOUT == "{performer}/{date} {title}/{performer} - {title}.m4a"
    assert render_key(DEFAULT_LAYOUT, FULL) == (
        "Synthetic Performer/2026-03-14 Synthetic Set/Synthetic Performer - Synthetic Set.m4a"
    )


def test_the_model_defaults_are_the_documented_ones():
    columns = cast(Table, Library.__table__).c
    defaults = {
        name: getattr(columns[name].default, "arg", None) for name in ("path_layout", "genre")
    }
    assert defaults == {"path_layout": DEFAULT_LAYOUT, "genre": DEFAULT_GENRE}
    assert DEFAULT_GENRE == "DJ Set"


def test_every_documented_field_is_filled():
    assert list(FIELDS) == ["performer", "title", "date", "source_id"]
    key = render_key("{source_id}/{date}/{performer}/{title}.m4a", FULL)
    assert key == "SyntheticA1/2026-03-14/Synthetic Performer/Synthetic Set.m4a"
    assert parse_layout(DEFAULT_LAYOUT).fields == {"performer", "title", "date"}


def test_an_absent_value_has_a_stand_in():
    key = render_key("{performer}/{date}/{source_id}/{title}.m4a", LayoutFields())
    assert key == "Unknown Artist/Undated/Unknown Source/Untitled.m4a"
    # Text with nothing visible in it counts as absent.
    blank = LayoutFields(performer=" \u200b\t ", title="\x00")
    assert render_key("{performer} - {title}.m4a", blank) == "Unknown Artist - Untitled.m4a"


def test_literal_text_is_kept():
    key = render_key("Sets/{date} - {performer} [{source_id}].m4a", FULL)
    assert key == "Sets/2026-03-14 - Synthetic Performer [SyntheticA1].m4a"


def test_the_sidecars_sit_next_to_the_audio():
    keys = publication_keys("A/B/Set.m4a")
    assert keys == {"audio": "A/B/Set.m4a", "cue": "A/B/Set.cue", "cover": "A/B/Set.jpg"}
    assert preview_layout(DEFAULT_LAYOUT) == publication_keys(render_key(DEFAULT_LAYOUT, SAMPLE))


@pytest.mark.parametrize(
    ("template", "says"),
    [
        ("", "empty"),
        ("   ", "empty"),
        ("{title}.mp3", "must end in .m4a"),
        ("{title}", "must end in .m4a"),
        ("{title}.M4A", "must end in .m4a"),
        ("Sets/Set.m4a", "no field"),
        ("{artist}/{title}.m4a", "unknown field {artist}"),
        ("{}.m4a", "unknown field {}"),
        ("{0}.m4a", "unknown field {0}"),
        ("{title.upper}.m4a", "unknown field"),
        ("{title[0]}.m4a", "unknown field"),
        ("{date:%Y}/{title}.m4a", "has a format"),
        ("{title!r}.m4a", "has a format"),
        ("{title.m4a", "brace"),
        ("{title}}.m4a", "brace"),
        ("{title}/.m4a", "needs a name before .m4a"),
        ("/{performer}/{title}.m4a", "relative path"),
        ("{performer}//{title}.m4a", "folder 2 is empty"),
        ("../{title}.m4a", "folder 1 is empty, '.' or '..'"),
        ("{performer}/./{title}.m4a", "folder 2 is empty, '.' or '..'"),
        ("{performer}\\{title}.m4a", "\\"),
        ("{performer}: {title}.m4a", ":"),
        ("{performer}?/{title}.m4a", "?"),
        ("{performer} /{title}.m4a", "ending in '.' or a space"),
        ("{performer}./{title}.m4a", "ending in '.' or a space"),
        ("CON/{title}.m4a", "device"),
        ("{performer}/nul.m4a", "device"),
        ("{performer}/nul.{title}.m4a", "device"),
        (".boardtape-trash/{title}.m4a", "reserved"),
        ("{title}\u202e.m4a", "control, format"),
        ("/".join(["{title}"] * 9) + ".m4a", "more than 7 folders"),
        ("{title}" * 200 + ".m4a", "longer than 1024 characters"),
    ],
)
def test_a_layout_no_library_could_hold_is_refused(template: str, says: str):
    with pytest.raises(LayoutInvalid) as caught:
        parse_layout(template)
    assert says in caught.value.message
    assert caught.value.code == "library.layout_invalid"
    assert "{performer}" in (caught.value.hint or "")


def test_render_checks_a_template_it_is_given_as_text():
    with pytest.raises(LayoutInvalid):
        render_key("{nope}.m4a", FULL)


# ---------------------------------------------------------------- sanitising


def _check_inside(key: str, template: str) -> None:
    """``key`` is a valid storage key, inside the library, with the template's shape."""
    assert check_key(key) == key
    parts = key.split("/")
    assert len(parts) == template.count("/") + 1
    assert all(part not in ("", ".", "..") and not part.startswith(".") for part in parts)
    assert key.endswith(".m4a") and len(parts[-1]) > len(".m4a")
    assert len(key.encode()) <= MAX_KEY_BYTES
    assert all(len(part.encode()) <= MAX_SEGMENT_BYTES for part in parts)


@pytest.mark.parametrize(
    "value",
    [
        "../../../outside",
        "..",
        ".",
        "/absolute/path",
        "a/b/c",
        "back\\slash",
        "C:\\Windows",
        'quote" <angle> |pipe| *star* ?question?',
        "Series: Part One",
        "trailing dots...",
        "trailing space   ",
        "CON",
        "nul.txt",
        "LPT\u00b9",
        ".hidden",
        ".boardtape-library",
        ".BoardTape-Trash",
        "x.boardtape-tmp",
        "bidi \u202eoverride\u202c and zero\u200bwidth",
        "line\nbreak\rand\ttab",
        "\x00\x01\x7f",
        "Cafe\u0301 decomposed",
        "\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f flag",
        "stray tag \U000e0041",
        "\ud800 lone surrogate",
        "x" * 1000,
        "\u00e9" * 1000,
        "\U0001f600" * 300,
    ],
)
def test_any_value_gives_a_path_inside_the_library(value: str):
    for template in (DEFAULT_LAYOUT, "{title}.m4a", "{performer}/{source_id}/{title}.m4a"):
        fields = LayoutFields(performer=value, title=value, source_id=value)
        _check_inside(render_key(template, fields), template)


def test_a_slash_in_a_value_never_adds_a_folder():
    key = render_key(DEFAULT_LAYOUT, LayoutFields(performer="A/B", title="../C", date=None))
    assert key == "A-B/Undated ..-C/A-B - ..-C.m4a"


def test_names_are_cut_to_fit_and_keep_their_extension():
    long = LayoutFields(performer="p" * 400, title="t" * 400)
    key = render_key(DEFAULT_LAYOUT, long)
    _check_inside(key, DEFAULT_LAYOUT)
    assert [len(part.encode()) for part in key.split("/")] == [255, 255, 255]
    # The sidecars' names are as long as the audio's.
    assert all(len(k.split("/")[-1].encode()) == 255 for k in publication_keys(key).values())
    deep = "/".join(["{performer}"] * 7) + "/{title}.m4a"
    _check_inside(render_key(deep, long), deep)


def test_random_hostile_values_always_give_a_valid_path():
    alphabet = (
        'aZ09 ./\\:*?"<>|\x00\x1f\x7f\u0301\u200b\u200d\u202e\u2028\ufeff\u00e9\u00df'
        "\U0001f600\U0001f3fb\U000e0067\U000e007f"
    )
    rng = random.Random(4_3)  # deterministic
    templates = [DEFAULT_LAYOUT, "{title}.m4a", "{date}/{source_id} {title}.m4a"]
    for _ in range(2000):
        values = ["".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40))) for _ in "pts"]
        fields = LayoutFields(performer=values[0], title=values[1], source_id=values[2])
        template = rng.choice(templates)
        _check_inside(render_key(template, fields), template)


# ---------------------------------------------------------------- letter case


def test_keys_are_compared_case_folded_and_nfc():
    assert fold_key("Synthetic/SET.m4a") == fold_key("synthetic/set.M4A")
    assert fold_key("Cafe\u0301/Stra\u00dfe.m4a") == fold_key("CAF\u00c9/STRASSE.m4a")


def test_a_folder_keeps_the_spelling_already_in_the_library():
    existing = ["DJ Synthetic/2026-01-01 First/DJ Synthetic - First.m4a"]
    assert normalise_case("Dj synthetic/2026-02-02 Second/Dj synthetic - Second.m4a", existing) == (
        "DJ Synthetic/2026-02-02 Second/Dj synthetic - Second.m4a"
    )
    # The deepest folder that matches wins, with the folders above it.
    assert normalise_case("dj SYNTHETIC/2026-01-01 FIRST/x.m4a", existing) == (
        "DJ Synthetic/2026-01-01 First/x.m4a"
    )
    # The file name keeps its own spelling: a case-only file clash is a collision.
    assert normalise_case("dj synthetic/2026-01-01 first/dj synthetic - first.m4a", existing) == (
        "DJ Synthetic/2026-01-01 First/dj synthetic - first.m4a"
    )
    assert normalise_case("Other/Set.m4a", existing) == "Other/Set.m4a"
    assert normalise_case("Set.m4a", existing) == "Set.m4a"


# ---------------------------------------------------------------- collisions


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'layout.db'}"
    if not PG_URL.startswith("postgresql"):
        pytest.skip("no Postgres test database")
    return PG_URL


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database_url, pool_size=2, max_overflow=0, pool_timeout=2)
    try:
        await migrate.upgrade_async(engine)
        await clear_libraries(engine)
        yield engine
        await clear_libraries(engine)  # leave no performance behind for other files
    finally:
        await engine.dispose()


async def _insert(conn: Any, model: type[Any], **values: Any) -> int:
    table = cast(Table, model.__table__)
    return (await conn.execute(insert(table).values(**values).returning(table.c.id))).scalar_one()


async def _library(conn: Any, name: str) -> int:
    storage = await _insert(
        conn, PluginInstance, kind="storage", plugin="memory", name=f"{name} storage", config={}
    )
    return await _insert(conn, Library, name=name, storage_instance_id=storage)


async def _performance(conn: Any, library_id: int, performer: str, title: str) -> int:
    return await _insert(conn, Performance, library_id=library_id, performer=performer, title=title)


async def _publish(conn: Any, library_id: int, performance_id: int, keys: list[str]) -> None:
    publication = await _insert(
        conn, Publication, library_id=library_id, performance_id=performance_id
    )
    for key in keys:
        await _insert(
            conn,
            PublicationFile,
            library_id=library_id,
            publication_id=publication,
            rendition="audio",
            key=key,
            key_folded=fold_key(key),
            content_hash="sha256:" + "0" * 64,
            size=1,
        )


async def test_a_path_another_performance_uses_is_refused_naming_both(engine: AsyncEngine):
    async with engine.begin() as conn:
        library = await _library(conn, "Synthetic Library")
        first = await _performance(conn, library, "Synthetic Performer", "Synthetic Set")
        second = await _performance(conn, library, "Synthetic Performer", "Synthetic Set")
    key = render_key(DEFAULT_LAYOUT, LayoutFields("Synthetic Performer", "Synthetic Set"))
    keys = list(publication_keys(key).values())
    async with AsyncSession(engine) as db:
        await check_paths_free(db, library, first, keys)  # nothing published yet
    async with engine.begin() as conn:
        await _publish(conn, library, first, keys)
    async with AsyncSession(engine) as db:
        await check_paths_free(db, library, first, keys)  # its own paths: a republish
        with pytest.raises(PathTaken) as caught:
            await check_paths_free(db, library, second, keys)
    error = caught.value
    assert error.code == "publish.path_taken"
    assert (error.performance.performance_id, error.owner.performance_id) == (second, first)
    assert error.key == keys[0]
    assert f'Performance {second} ("Synthetic Performer - Synthetic Set")' in error.message
    assert f'performance {first} ("Synthetic Performer - Synthetic Set") already' in (error.message)
    assert error.hint


async def test_paths_that_differ_only_by_case_collide(engine: AsyncEngine):
    async with engine.begin() as conn:
        library = await _library(conn, "Synthetic Library")
        first = await _performance(conn, library, "Synthetic Performer", "Synthetic Set")
        second = await _performance(conn, library, "synthetic performer", "SYNTHETIC SET")
        await _publish(conn, library, first, ["Synthetic Performer/Synthetic Set.m4a"])
    async with AsyncSession(engine) as db:
        with pytest.raises(PathTaken) as caught:
            await check_paths_free(db, library, second, ["synthetic performer/SYNTHETIC SET.m4a"])
    assert caught.value.key == "synthetic performer/SYNTHETIC SET.m4a"
    assert caught.value.owner.performance_id == first


async def test_another_library_and_other_paths_do_not_collide(engine: AsyncEngine):
    async with engine.begin() as conn:
        one = await _library(conn, "Synthetic One")
        two = await _library(conn, "Synthetic Two")
        first = await _performance(conn, one, "Synthetic Performer", "Synthetic Set")
        second = await _performance(conn, two, "Synthetic Performer", "Synthetic Set")
        third = await _performance(conn, one, "Synthetic Performer", "Other Set")
        await _publish(conn, one, first, ["Synthetic Performer/Synthetic Set.m4a"])
    async with AsyncSession(engine) as db:
        await check_paths_free(db, two, second, ["Synthetic Performer/Synthetic Set.m4a"])
        await check_paths_free(db, one, third, ["Synthetic Performer/Other Set.m4a"])
        await check_paths_free(db, one, third, [])


async def test_a_performance_without_a_title_is_named_by_its_id(engine: AsyncEngine):
    async with engine.begin() as conn:
        library = await _library(conn, "Synthetic Library")
        first = await _insert(conn, Performance, library_id=library)
        second = await _insert(conn, Performance, library_id=library)
        await _publish(conn, library, first, ["Unknown Artist/Untitled.m4a"])
    async with AsyncSession(engine) as db:
        with pytest.raises(PathTaken) as caught:
            await check_paths_free(db, library, second, ["Unknown Artist/Untitled.m4a"])
    assert caught.value.message == (
        f"Performance {second} would be published to Unknown Artist/Untitled.m4a, "
        f"which performance {first} already uses."
    )


async def test_new_keys_take_the_folder_spelling_already_published(engine: AsyncEngine):
    async with engine.begin() as conn:
        library = await _library(conn, "Synthetic Library")
        other = await _library(conn, "Synthetic Other")
        first = await _performance(conn, library, "DJ Synthetic", "First")
        await _publish(
            conn, library, first, ["DJ Synthetic/2026-01-01 First/DJ Synthetic - First.m4a"]
        )
        # Wildcards in a folder name are matched as text, not as a pattern.
        await _publish(
            conn,
            library,
            await _performance(conn, library, "100%_Synthetic", "Set"),
            ["100%_Synthetic/Set.m4a"],
        )
    async with AsyncSession(engine) as db:
        key = await case_normalised(db, library, "dj synthetic/2026-02-02 Second/x.m4a")
        assert key == "DJ Synthetic/2026-02-02 Second/x.m4a"
        assert await case_normalised(db, library, "Other/x.m4a") == "Other/x.m4a"
        assert await case_normalised(db, library, "x.m4a") == "x.m4a"
        assert await case_normalised(db, library, "100%_synthetic/y.m4a") == "100%_Synthetic/y.m4a"
        assert await case_normalised(db, library, "100XXsynthetic/y.m4a") == "100XXsynthetic/y.m4a"
        # Another library's folders are not this one's.
        assert await case_normalised(db, other, "dj synthetic/x.m4a") == "dj synthetic/x.m4a"
