# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import os
from pathlib import Path

import pytest

from boardtape.storage import atomic
from boardtape.storage.atomic import (
    DEFAULT_MODE,
    TMP_SUFFIX,
    StagedFile,
    UnsafePathError,
    atomic_write_bytes,
    find_staged,
    make_tmp_sibling,
    move_into,
    remove_staged,
    stage_copy,
    staging_as,
    sweep_stale_tmp,
    tmp_owner,
    write_if_changed,
)


def test_tmp_sibling_is_hidden_suffixed_and_unpredictable(tmp_path: Path):
    a, b = make_tmp_sibling(tmp_path / "a.cue"), make_tmp_sibling(tmp_path / "a.cue")
    assert a != b and a.parent == tmp_path
    assert a.name.startswith(".a.cue.") and a.name.endswith(TMP_SUFFIX)
    assert TMP_SUFFIX == ".boardtape-tmp"


def test_write_if_changed_only_writes_on_change(tmp_path: Path):
    target = tmp_path / "x.cue"
    assert write_if_changed(target, b"one", root=tmp_path) is True
    mtime = target.stat().st_mtime_ns
    assert write_if_changed(target, b"one", root=tmp_path) is False
    assert target.stat().st_mtime_ns == mtime
    assert write_if_changed(target, b"two", root=tmp_path) is True
    assert target.read_bytes() == b"two"


def test_atomic_write_cleans_up_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        atomic_write_bytes(tmp_path / "x", b"data", root=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_move_into_never_clobbers(tmp_path: Path):
    (tmp_path / "dest").mkdir()
    (tmp_path / "dest" / "a.json").write_text("old")
    src = tmp_path / "a.json"
    src.write_text("new")
    moved = move_into(src, tmp_path / "dest", root=tmp_path)
    assert moved != tmp_path / "dest" / "a.json"
    assert (tmp_path / "dest" / "a.json").read_text() == "old"
    assert moved.read_text() == "new"


def test_stage_copy_stages_in_destination_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    src = tmp_path / "work" / "set.m4a"
    src.parent.mkdir()
    src.write_bytes(b"audio" * 1000)
    os.chmod(src, 0o640)
    dest = tmp_path / "library" / "Artist" / "Set.m4a"

    renames: list[tuple[str, str, dict]] = []
    real_replace = os.replace

    def spy(a, b, **kw):
        renames.append((a, b, kw))
        real_replace(a, b, **kw)

    monkeypatch.setattr(os, "replace", spy)
    stage_copy(src, dest, root=tmp_path)
    assert dest.read_bytes() == src.read_bytes()
    assert src.exists()  # a copy, not a move
    assert dest.stat().st_mode & 0o777 == DEFAULT_MODE  # never the source's 0640
    ((staged, final, kw),) = renames
    # Bare names in one directory fd: never crosses a filesystem (or a symlink).
    assert kw["src_dir_fd"] == kw["dst_dir_fd"] and final == "Set.m4a"
    assert "/" not in staged and staged.startswith(".") and staged.endswith(TMP_SUFFIX)
    assert sorted(p.name for p in dest.parent.iterdir()) == ["Set.m4a"]


def test_stage_copy_failure_leaves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    src = tmp_path / "src.bin"
    src.write_bytes(b"x")
    dest = tmp_path / "lib" / "out.bin"

    def boom(*_a, **_k):
        raise OSError("EXDEV")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        stage_copy(src, dest, root=tmp_path)
    assert list(dest.parent.iterdir()) == []


def test_stage_copy_keeps_an_existing_destination_mode(tmp_path: Path):
    src = tmp_path / "job.m4a"
    src.write_bytes(b"new")
    os.chmod(src, 0o600)
    dest = tmp_path / "lib" / "Set.m4a"
    dest.parent.mkdir()
    dest.write_bytes(b"old")
    os.chmod(dest, 0o664)
    stage_copy(src, dest, root=tmp_path)
    assert dest.read_bytes() == b"new"
    assert dest.stat().st_mode & 0o777 == 0o664
    stage_copy(src, dest, root=tmp_path, mode=0o640)
    assert dest.stat().st_mode & 0o777 == 0o640


def test_atomic_write_never_follows_a_planted_symlink(tmp_path: Path):
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    os.chmod(victim, 0o644)
    target = tmp_path / "lib" / "Set.cue"
    target.parent.mkdir()
    # The old, predictable temp name.
    (target.parent / f".{target.name}{TMP_SUFFIX}").symlink_to(victim)
    atomic_write_bytes(target, b"cue", root=tmp_path)
    stage_copy(victim, target.parent / "Copy.m4a", root=tmp_path)
    assert victim.read_bytes() == b"keep"
    assert victim.stat().st_mode & 0o777 == 0o644
    assert target.read_bytes() == b"cue" and not target.is_symlink()


def test_move_into_names_dotfiles_and_respects_dangling_symlinks(tmp_path: Path):
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / ".hidden.json").symlink_to(tmp_path / "missing")
    src = tmp_path / ".hidden.json"
    src.write_text("x")
    moved = move_into(src, dest, root=tmp_path)
    assert moved.name.startswith(".hidden.") and moved.name.endswith(".json")
    assert (dest / ".hidden.json").is_symlink()  # untouched
    assert moved.read_text() == "x" and not src.exists()


def test_move_into_same_place_is_a_no_op(tmp_path: Path):
    src = tmp_path / "a.json"
    src.write_text("x")
    assert move_into(src, tmp_path, root=tmp_path) == src
    assert src.read_text() == "x"


def test_sweep_stale_tmp_removes_only_old_temp_files(tmp_path: Path):
    old = tmp_path / "a" / f".Set.m4a.x1{TMP_SUFFIX}"
    old.parent.mkdir()
    old.write_bytes(b"")
    os.utime(old, (0, 0))
    fresh = tmp_path / f".b.cue.x2{TMP_SUFFIX}"
    fresh.write_bytes(b"")
    keep = tmp_path / "Set.m4a"
    keep.write_bytes(b"")
    os.utime(keep, (0, 0))
    assert sweep_stale_tmp(tmp_path) == [old]
    assert fresh.exists() and keep.exists()


def test_a_temp_file_made_inside_staging_as_names_its_owner(tmp_path: Path):
    """PUB-10: ``.<name>.<random>.<owner>.boardtape-tmp``; outside the block, no owner."""
    with staging_as("12-0123456789ab"):
        owned = make_tmp_sibling(tmp_path / "Set.v2.m4a")
        atomic_write_bytes(tmp_path / "x.cue", b"x", root=tmp_path)  # leaves nothing
    plain = make_tmp_sibling(tmp_path / "Set.v2.m4a")
    assert owned.name.startswith(".Set.v2.m4a.")
    assert owned.name.endswith(f".12-0123456789ab{TMP_SUFFIX}")
    assert tmp_owner(owned.name) == "12-0123456789ab"
    assert tmp_owner(plain.name) is None
    assert tmp_owner("Set.m4a") is None
    assert sorted(f.name for f in tmp_path.iterdir()) == sorted([owned.name, plain.name, "x.cue"])


def test_a_long_name_with_an_owner_still_fits(tmp_path: Path):
    with staging_as(f"{10**19}-0123456789ab"):
        tmp = make_tmp_sibling(tmp_path / ("Ж" * 127 + ".m4a"))
    assert len(tmp.name.encode()) <= 255
    assert tmp_owner(tmp.name) == f"{10**19}-0123456789ab"


@pytest.mark.parametrize("owner", ["", "abc-1", "1_2", "1", "1-A", "1-" + "a" * 40, "../1-a"])
def test_staging_as_refuses_an_owner_that_could_not_be_read_back(owner: str):
    with pytest.raises(ValueError), staging_as(owner):
        pass


def test_staging_as_reaches_only_its_own_context(tmp_path: Path):
    import asyncio

    async def main() -> tuple[str | None, str | None]:
        async def inside() -> str | None:
            with staging_as("3-0123456789ab"):
                path = await asyncio.to_thread(make_tmp_sibling, tmp_path / "a.m4a")
                return tmp_owner(path.name)

        mine = await asyncio.create_task(inside())
        after = tmp_owner(make_tmp_sibling(tmp_path / "b.m4a").name)
        return mine, after

    assert asyncio.run(main()) == ("3-0123456789ab", None)


def test_find_staged_lists_owners_and_remove_staged_removes_only_what_matches(tmp_path: Path):
    (tmp_path / "a").mkdir()
    with staging_as("5-0123456789ab"):
        owned = make_tmp_sibling(tmp_path / "a" / "Set.m4a")
    plain = make_tmp_sibling(tmp_path / "b.cue")
    keep = tmp_path / "Set.m4a"
    keep.write_bytes(b"x")
    found = find_staged(tmp_path)
    assert {f.path: f.owner for f in found} == {owned: "5-0123456789ab", plain: None}
    # Another owner than the name's, a file that is not a temp file, or one
    # outside the root: nothing goes.
    wrong = [
        StagedFile(owned, "6-0123456789ab", 0.0),
        StagedFile(keep, None, 0.0),
        StagedFile(tmp_path.parent / plain.name, None, 0.0),
    ]
    assert remove_staged(tmp_path, wrong) == []
    assert owned.exists() and plain.exists() and keep.exists()
    assert sorted(remove_staged(tmp_path, found)) == sorted([owned, plain])
    assert not owned.exists() and not plain.exists() and keep.exists()
    assert remove_staged(tmp_path, found) == []  # gone already


def test_sweep_stale_tmp_leaves_a_file_with_an_owner(tmp_path: Path):
    with staging_as("8-0123456789ab"):
        owned = make_tmp_sibling(tmp_path / "Set.m4a")
    os.utime(owned, (0, 0))
    assert sweep_stale_tmp(tmp_path) == []
    assert owned.exists()


# ---- write_if_changed never reads anything but a regular file -------------------


def test_write_if_changed_replaces_a_fifo_without_blocking(tmp_path: Path):
    target = tmp_path / "Set.cue"
    os.mkfifo(target)
    assert write_if_changed(target, b"cue", root=tmp_path) is True  # read() would block
    assert target.read_bytes() == b"cue" and target.is_file()


@pytest.mark.skipif(not Path("/dev/zero").exists(), reason="needs /dev/zero")
def test_write_if_changed_replaces_a_symlink_instead_of_reading_it(tmp_path: Path):
    target = tmp_path / "Set.cue"
    target.symlink_to("/dev/zero")  # read_bytes() would never return
    assert write_if_changed(target, b"cue", root=tmp_path) is True
    assert not target.is_symlink() and target.read_bytes() == b"cue"


def test_write_if_changed_never_follows_a_symlink_to_identical_content(tmp_path: Path):
    victim = tmp_path / "victim.cue"
    victim.write_bytes(b"cue")
    target = tmp_path / "lib" / "Set.cue"
    target.parent.mkdir()
    target.symlink_to(victim)
    assert write_if_changed(target, b"cue", root=tmp_path) is True  # a link is not "unchanged"
    assert not target.is_symlink() and target.read_bytes() == b"cue"
    assert victim.read_bytes() == b"cue"


def test_write_if_changed_with_a_different_size_does_not_read(tmp_path, monkeypatch):
    target = tmp_path / "x.cue"
    target.write_bytes(b"old content")
    real_open = os.open

    def no_open(path, flags, *args, **kw):
        assert str(path) != target.name, "opened a file whose size already differs"
        return real_open(path, flags, *args, **kw)

    monkeypatch.setattr(os, "open", no_open)
    assert write_if_changed(target, b"new", root=tmp_path) is True
    assert target.read_bytes() == b"new"


# ---- long names ------------------------------------------------------------------


@pytest.mark.parametrize("name", ["A" * 240 + ".m4a", "Ж" * 125 + ".m4a", "é" * 125 + "x.cue"])
def test_names_up_to_255_bytes_can_be_staged(tmp_path: Path, name: str):
    assert 231 <= len(name.encode()) <= 255
    target = tmp_path / name
    tmp = make_tmp_sibling(target)
    assert tmp.name.startswith(".") and tmp.name.endswith(TMP_SUFFIX)
    assert len(tmp.name.encode()) <= 255
    tmp.unlink()
    atomic_write_bytes(target, b"data", root=tmp_path)
    assert write_if_changed(target, b"data", root=tmp_path) is False
    stage_copy(target, tmp_path / "copy" / name, root=tmp_path)
    assert {p.name for p in tmp_path.iterdir()} == {"copy", name}


def test_truncated_temp_names_are_cut_on_a_character_boundary(tmp_path: Path):
    tmp = make_tmp_sibling(tmp_path / ("Ж" * 125 + ".m4a"))
    kept = tmp.name[1:].split(".")[0]
    assert kept == "Ж" * 50  # 100 bytes, no half character
    assert sweep_stale_tmp(tmp_path, older_than=-10) == [tmp]  # still swept
    # Every name longer than TMP_NAME_BYTES is cut, not only those that would overflow.
    assert atomic._tmp_prefix("a" * 101) == "." + "a" * 100 + "."
    assert atomic._tmp_prefix("a" * 100) == "." + "a" * 100 + "."


# ---- move_into collisions ----------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "stem", "ext"),
    [
        ("DJ X - Live 2024.03.01 Vol. 2.m4a", "DJ X - Live 2024.03.01 Vol. 2", ".m4a"),
        ("a.json", "a", ".json"),
        (".hidden.json", ".hidden", ".json"),
        (".hidden", ".hidden", ""),
        ("noext", "noext", ""),
        ("trailing.", "trailing.", ""),
    ],
)
def test_split_name_uses_the_last_dot(name: str, stem: str, ext: str):
    assert atomic._split_name(name) == (stem, ext)


def test_move_into_collision_keeps_dotted_names_intact(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(atomic, "utc_stamp", lambda: "20261204T000000Z")
    name = "DJ X - Live 2024.03.01 Vol. 2.m4a"
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / name).write_bytes(b"old")
    src = tmp_path / name
    src.write_bytes(b"new")
    moved = move_into(src, dest, root=tmp_path)
    assert moved.name == "DJ X - Live 2024.03.01 Vol. 2.20261204T000000Z.m4a"
    assert moved.read_bytes() == b"new" and (dest / name).read_bytes() == b"old"


# ---- symlinked directories inside the library are never followed ------------------


def test_platform_supports_the_fd_relative_calls():
    for fn in (os.open, os.mkdir, os.stat, os.unlink, os.rename, os.link):
        assert fn in os.supports_dir_fd, fn.__name__
    for fn in (os.stat, os.link):
        assert fn in os.supports_follow_symlinks, fn.__name__
    assert os.scandir in os.supports_fd and hasattr(os, "fwalk")


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    (tmp_path / "lib").mkdir()
    (tmp_path / "outside").mkdir()
    return tmp_path / "lib"


def _plant(lib: Path, depth: int) -> Path:
    """A symlink to ``outside`` at ``depth`` (1 = directly below the root); its path."""
    parent = lib
    for n in range(depth - 1):
        parent = parent / f"real{n}"
        parent.mkdir()
    link = parent / "Artist"
    link.symlink_to(lib.parent / "outside", target_is_directory=True)
    return link


def _write(lib: Path, dest: Path) -> None:
    write_if_changed(dest, b"hi", root=lib)


def _atomic(lib: Path, dest: Path) -> None:
    atomic_write_bytes(dest, b"hi", root=lib)


def _copy(lib: Path, dest: Path) -> None:
    src = lib.parent / "job.m4a"
    src.write_bytes(b"audio")
    stage_copy(src, dest, root=lib)


def _move(lib: Path, dest: Path) -> None:
    src = lib.parent / "job.m4a"
    src.write_bytes(b"audio")
    move_into(src, dest.parent, root=lib)


HELPERS = pytest.mark.parametrize("helper", [_write, _atomic, _copy, _move])


@HELPERS
@pytest.mark.parametrize("depth", [1, 3])
@pytest.mark.parametrize("below", [(), ("new", "deeper")])
def test_a_symlinked_parent_directory_is_refused(lib: Path, helper, depth: int, below):
    link = _plant(lib, depth)
    dest = link.joinpath(*below, "x.cue")
    with pytest.raises(UnsafePathError, match="symlink"):
        helper(lib, dest)
    assert list((lib.parent / "outside").iterdir()) == []  # nothing escaped the root


@HELPERS
def test_a_dangling_symlinked_parent_is_refused_not_created(lib: Path, helper):
    (lib / "Artist").symlink_to(lib.parent / "nowhere")
    with pytest.raises(UnsafePathError):
        helper(lib, lib / "Artist" / "x.cue")
    assert not (lib.parent / "nowhere").exists()


@HELPERS
@pytest.mark.parametrize("dest", ["../outside/x.cue", "Artist/../../outside/x.cue"])
def test_dot_dot_is_refused(lib: Path, helper, dest: str):
    with pytest.raises(UnsafePathError, match=r"'\.\.'"):
        helper(lib, lib / dest)
    assert list((lib.parent / "outside").iterdir()) == []


@HELPERS
def test_a_destination_outside_the_root_is_refused(lib: Path, helper):
    with pytest.raises(UnsafePathError, match="not inside the library root"):
        helper(lib, lib.parent / "outside" / "x.cue")
    assert list((lib.parent / "outside").iterdir()) == []


def test_the_root_itself_is_not_a_file(lib: Path):
    with pytest.raises(UnsafePathError):
        write_if_changed(lib, b"hi", root=lib)


def test_a_missing_root_is_never_created(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        write_if_changed(tmp_path / "unmounted" / "A" / "x.cue", b"hi", root=tmp_path / "unmounted")
    assert not (tmp_path / "unmounted").exists()


def test_a_symlinked_root_still_works(tmp_path: Path):
    real = tmp_path / "volume"
    real.mkdir()
    root = tmp_path / "library"
    root.symlink_to(real, target_is_directory=True)
    assert write_if_changed(root / "Artist" / "Set.cue", b"cue", root=root) is True
    assert write_if_changed(root / "Artist" / "Set.cue", b"cue", root=root) is False
    atomic_write_bytes(root / "Artist" / "Other.cue", b"x", root=root)
    job = tmp_path / "job.m4a"
    job.write_bytes(b"audio")
    stage_copy(job, root / "Artist" / "Set.m4a", root=root)
    moved = move_into(job, root / ".boardtape-trash", root=root)
    assert moved == root / ".boardtape-trash" / "job.m4a"
    assert (real / "Artist" / "Set.cue").read_bytes() == b"cue"
    assert (real / "Artist" / "Other.cue").read_bytes() == b"x"
    assert (real / "Artist" / "Set.m4a").read_bytes() == b"audio"
    assert (real / ".boardtape-trash" / "job.m4a").read_bytes() == b"audio"
    stale = real / "Artist" / f".Set.cue.x1{TMP_SUFFIX}"
    stale.write_bytes(b"")
    assert sweep_stale_tmp(root, older_than=-10) == [root / "Artist" / stale.name]


def test_a_relative_path_is_resolved_like_the_root(lib: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(lib.parent)
    assert write_if_changed(Path("lib/A/x.cue"), b"hi", root=Path("lib")) is True
    assert (lib / "A" / "x.cue").read_bytes() == b"hi"


def test_a_library_source_is_walked_too(lib: Path):
    """A soft delete moves a library file: its directory must not be a symlink either."""
    _plant(lib, 1)
    secret = lib.parent / "outside" / "secret.db"
    secret.write_bytes(b"secret")
    with pytest.raises(UnsafePathError, match="symlink"):
        move_into(lib / "Artist" / "secret.db", lib / ".boardtape-trash", root=lib)
    assert secret.read_bytes() == b"secret"
    assert not (lib / ".boardtape-trash").exists() or not any((lib / ".boardtape-trash").iterdir())


def test_a_library_source_moves_within_the_root(lib: Path):
    (lib / "Artist").mkdir()
    src = lib / "Artist" / "Set.m4a"
    src.write_bytes(b"audio")
    moved = move_into(src, lib / ".boardtape-trash", root=lib)
    assert moved == lib / ".boardtape-trash" / "Set.m4a"
    assert moved.read_bytes() == b"audio" and not src.exists()


def test_a_parent_swapped_for_a_symlink_mid_write_is_not_followed(
    lib: Path, monkeypatch: pytest.MonkeyPatch
):
    """The temp file and the rename are relative to the directory fd, not a path."""
    (lib / "Artist").mkdir()
    real_create = atomic._create_tmp

    def swap(dir_fd: int, name: str):
        (lib / "Artist").rename(lib / "Artist.old")
        (lib / "Artist").symlink_to(lib.parent / "outside", target_is_directory=True)
        return real_create(dir_fd, name)

    monkeypatch.setattr(atomic, "_create_tmp", swap)
    assert write_if_changed(lib / "Artist" / "x.cue", b"hi", root=lib) is True
    assert list((lib.parent / "outside").iterdir()) == []
    assert (lib / "Artist.old" / "x.cue").read_bytes() == b"hi"


def test_new_files_are_0644_whatever_the_umask(lib: Path):
    old = os.umask(0o077)
    try:
        write_if_changed(lib / "A" / "x.cue", b"hi", root=lib)
    finally:
        os.umask(old)
    assert (lib / "A" / "x.cue").stat().st_mode & 0o777 == DEFAULT_MODE


def test_sweep_never_descends_into_a_symlinked_directory(lib: Path):
    victim = lib.parent / "outside" / f".x.cue.x1{TMP_SUFFIX}"
    victim.write_bytes(b"keep")
    os.utime(victim, (0, 0))
    _plant(lib, 2)
    assert sweep_stale_tmp(lib, older_than=-10) == []
    assert victim.exists()


def test_sweep_only_unlinks_regular_files(lib: Path):
    victim = lib.parent / "outside" / "victim"
    victim.write_bytes(b"keep")
    link = lib / f".a.cue.x1{TMP_SUFFIX}"
    link.symlink_to(victim)
    os.utime(link, (0, 0), follow_symlinks=False)
    fifo = lib / f".b.cue.x2{TMP_SUFFIX}"
    os.mkfifo(fifo)
    os.utime(fifo, (0, 0))
    assert sweep_stale_tmp(lib, older_than=-10) == []
    assert link.is_symlink() and fifo.exists() and victim.read_bytes() == b"keep"


# ---- durability: what is fsynced, and when -----------------------------------------


@pytest.fixture
def fsyncs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record ``fsync:file``/``fsync:dir`` and ``replace`` in the order they happen."""
    import stat

    events: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd: int) -> None:
        events.append("fsync:dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "fsync:file")
        real_fsync(fd)

    def replace(*args, **kw) -> None:
        events.append("replace")
        real_replace(*args, **kw)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    return events


@pytest.mark.parametrize("helper", ["write", "atomic", "copy"])
def test_staged_writes_fsync_the_file_then_the_directory(lib: Path, fsyncs: list[str], helper: str):
    dest = lib / "A" / "Set.cue"
    if helper == "write":
        write_if_changed(dest, b"cue", root=lib)
    elif helper == "atomic":
        atomic_write_bytes(dest, b"cue", root=lib)
    else:
        src = lib.parent / "job.cue"
        src.write_bytes(b"cue")
        stage_copy(src, dest, root=lib)
    assert fsyncs == ["fsync:file", "replace", "fsync:dir"]
    assert dest.read_bytes() == b"cue"


def test_fsync_dir_fsyncs_the_directory(tmp_path: Path, fsyncs: list[str]):
    atomic.fsync_dir(tmp_path)
    assert fsyncs == ["fsync:dir"]
    atomic.fsync_dir(tmp_path / "missing")  # a no-op, not an error
    assert fsyncs == ["fsync:dir"]


def test_move_into_fsyncs_the_destination(lib: Path, fsyncs: list[str]):
    src = lib.parent / "job.m4a"
    src.write_bytes(b"audio")
    move_into(src, lib / "A", root=lib)
    assert fsyncs == ["fsync:dir"]


# ---- write_if_changed: the content check opens without following or blocking --------


def test_write_if_changed_opens_the_existing_file_nofollow_nonblocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    target = tmp_path / "Set.cue"
    target.write_bytes(b"cue")
    opened: list[int] = []
    real_open = os.open

    def spy(path, flags, *args, **kw):
        if path == target.name:
            opened.append(flags)
        return real_open(path, flags, *args, **kw)

    monkeypatch.setattr(os, "open", spy)
    assert write_if_changed(target, b"cue", root=tmp_path) is False
    (flags,) = opened
    assert flags & os.O_NOFOLLOW and flags & os.O_NONBLOCK
    assert flags & (os.O_WRONLY | os.O_RDWR) == 0


def test_a_symlink_swapped_in_after_the_check_is_not_read(
    lib: Path, monkeypatch: pytest.MonkeyPatch
):
    """Between the lstat and the open, Set.cue becomes a link to identical content."""
    victim = lib.parent / "outside" / "victim.cue"
    victim.write_bytes(b"cue")
    target = lib / "Set.cue"
    target.write_bytes(b"cue")
    real_stat = os.stat
    swapped: list[bool] = []

    def stat_then_swap(path, *args, **kw):
        result = real_stat(path, *args, **kw)
        if path == target.name and not swapped and kw.get("follow_symlinks") is False:
            swapped.append(True)
            target.unlink()
            target.symlink_to(victim)
        return result

    monkeypatch.setattr(os, "stat", stat_then_swap)
    assert write_if_changed(target, b"cue", root=lib) is True  # a link is never "unchanged"
    assert swapped and not target.is_symlink() and target.read_bytes() == b"cue"
    assert victim.read_bytes() == b"cue"


# ---- modes -----------------------------------------------------------------------


@pytest.mark.parametrize("helper", ["write", "atomic"])
def test_a_non_regular_destination_does_not_lend_its_mode(lib: Path, helper: str):
    target = lib / "Set.cue"
    os.mkfifo(target)
    os.chmod(target, 0o600)
    if helper == "write":
        assert write_if_changed(target, b"cue", root=lib) is True
    else:
        atomic_write_bytes(target, b"cue", root=lib)
    assert target.is_file() and target.stat().st_mode & 0o777 == DEFAULT_MODE


# ---- move_into: link races and filesystems without hard links -----------------------


@pytest.mark.parametrize("code", ["EPERM", "ENOTSUP", "EOPNOTSUPP", "EMLINK"])
def test_move_into_falls_back_to_rename_without_hard_links(
    lib: Path, monkeypatch: pytest.MonkeyPatch, code: str
):
    """SMB and some FUSE mounts refuse link(2); the move must still happen."""
    import errno

    def no_links(*_a, **_k):
        raise OSError(getattr(errno, code), os.strerror(getattr(errno, code)))

    monkeypatch.setattr(os, "link", no_links)
    src = lib.parent / "job.m4a"
    src.write_bytes(b"audio")
    moved = move_into(src, lib / "A", root=lib)
    assert moved == lib / "A" / "job.m4a"
    assert moved.read_bytes() == b"audio" and not src.exists()


def test_move_into_does_not_hide_other_link_errors(lib: Path, monkeypatch: pytest.MonkeyPatch):
    import errno

    def broken(*_a, **_k):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(os, "link", broken)
    src = lib.parent / "job.m4a"
    src.write_bytes(b"audio")
    with pytest.raises(OSError, match="I/O error"):
        move_into(src, lib / "A", root=lib)
    assert src.read_bytes() == b"audio"


def test_move_into_takes_the_next_name_when_one_appears_mid_move(
    lib: Path, monkeypatch: pytest.MonkeyPatch
):
    """The name was free at the stat but taken by the link: never clobber, try the next."""
    monkeypatch.setattr(atomic, "utc_stamp", lambda: "20261204T000000Z")
    real_link = os.link
    raced: list[str] = []

    def racing_link(src, dst, **kw):
        if not raced:
            raced.append(dst)
            (lib / "A" / dst).write_bytes(b"other writer")
            raise FileExistsError(dst)
        return real_link(src, dst, **kw)

    monkeypatch.setattr(os, "link", racing_link)
    (lib / "A").mkdir()
    src = lib.parent / "job.m4a"
    src.write_bytes(b"audio")
    moved = move_into(src, lib / "A", root=lib)
    assert raced == ["job.m4a"]
    assert moved == lib / "A" / "job.20261204T000000Z.m4a"
    assert moved.read_bytes() == b"audio"
    assert (lib / "A" / "job.m4a").read_bytes() == b"other writer"
