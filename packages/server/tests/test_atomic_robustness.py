# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""storage.atomic under hostile timing and awkward filesystems.

No-replace renames, long collision names, half-finished moves, directory fsync
errors, inherited modes, a sweep that meets an unremovable file, and errors
that name the library destination instead of a temp file.
"""

import errno
import os
import stat
import sys
from pathlib import Path

import pytest

from boardtape.storage import atomic
from boardtape.storage.atomic import (
    DEFAULT_MODE,
    NAME_MAX_BYTES,
    TMP_SUFFIX,
    LibraryWriteError,
    atomic_write_bytes,
    move_into,
    safe_target_mode,
    stage_copy,
    stage_copy_fd,
    sweep_stale_tmp,
    write_if_changed,
)

STAMP = "20261204T000000Z"


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    (tmp_path / "lib" / "Trash").mkdir(parents=True)
    return tmp_path / "lib"


@pytest.fixture
def stamp(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(atomic, "utc_stamp", lambda: STAMP)
    return STAMP


def _no_hard_links(monkeypatch: pytest.MonkeyPatch, code: int = errno.EPERM) -> None:
    def link(*_a, **_k):
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(os, "link", link)


def _no_native_noreplace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(atomic, "_native_rename_noreplace", lambda: None)


def _appears_after_the_check(monkeypatch: pytest.MonkeyPatch, where: Path, name: str, make):
    """Create ``where/name`` right after move_into's own "is it free?" lstat says it is."""
    real_stat = os.stat
    raced: list[str] = []

    def stat_then_race(path, *args, **kw):
        try:
            return real_stat(path, *args, **kw)
        except FileNotFoundError:
            if path == name and kw.get("dir_fd") is not None and not raced:
                raced.append(name)
                make(where / name)
            raise

    monkeypatch.setattr(os, "stat", stat_then_race)
    return raced


def _tmp_files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.name.endswith(TMP_SUFFIX)]


# ---- move_into never replaces a name that appears mid-move ---------------------------


@pytest.mark.parametrize("native", [True, False], ids=["native", "placeholder"])
def test_a_file_appearing_mid_move_is_never_clobbered(
    lib: Path, monkeypatch: pytest.MonkeyPatch, stamp: str, native: bool
):
    """No hard links (FAT/exFAT/SMB): the rename itself must refuse an existing name."""
    if native and atomic._native_rename_noreplace() is None:
        pytest.skip("no native no-replace rename on this platform")
    if not native:
        _no_native_noreplace(monkeypatch)
    _no_hard_links(monkeypatch)
    raced = _appears_after_the_check(
        monkeypatch, lib / "Trash", "a.json", lambda p: p.write_text("someone else's")
    )
    src = lib / "a.json"
    src.write_text("mine")
    moved = move_into(src, lib / "Trash", root=lib)
    assert raced == ["a.json"]
    assert (lib / "Trash" / "a.json").read_text() == "someone else's"
    assert moved == lib / "Trash" / f"a.{stamp}.json"
    assert moved.read_text() == "mine" and not src.exists()


@pytest.mark.parametrize("native", [True, False], ids=["native", "placeholder"])
def test_a_directory_appearing_mid_move_is_never_replaced(
    lib: Path, monkeypatch: pytest.MonkeyPatch, stamp: str, native: bool
):
    """rename(2) silently replaces an empty directory; the move must not."""
    if native and atomic._native_rename_noreplace() is None:
        pytest.skip("no native no-replace rename on this platform")
    if not native:
        _no_native_noreplace(monkeypatch)
    raced = _appears_after_the_check(monkeypatch, lib / "Trash", "Album", Path.mkdir)
    src = lib / "Album"
    src.mkdir()
    (src / "track.m4a").write_bytes(b"audio")
    moved = move_into(src, lib / "Trash", root=lib)
    assert raced == ["Album"]
    assert list((lib / "Trash" / "Album").iterdir()) == []  # the other one, untouched
    assert moved == lib / "Trash" / f"Album.{stamp}"
    assert (moved / "track.m4a").read_bytes() == b"audio" and not src.exists()


def test_a_filesystem_without_a_native_no_replace_rename_uses_the_placeholder(
    lib: Path, monkeypatch: pytest.MonkeyPatch
):
    """renameat2 on cifs and renameatx_np off APFS say "not supported": fall back."""

    def unsupported(*_a):
        raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP))

    monkeypatch.setattr(atomic, "_native_rename_noreplace", lambda: unsupported)
    _no_hard_links(monkeypatch)
    created: list[str] = []
    real_open = os.open

    def spy(path, flags, *args, **kw):
        if flags & os.O_EXCL and not str(path).endswith(TMP_SUFFIX):
            created.append(path)
        return real_open(path, flags, *args, **kw)

    monkeypatch.setattr(os, "open", spy)
    src = lib / "a.json"
    src.write_text("mine")
    moved = move_into(src, lib / "Trash", root=lib)
    assert created == ["a.json"]  # the name was reserved first
    assert moved.read_text() == "mine" and not src.exists()


def test_a_failed_rename_onto_the_placeholder_removes_it(
    lib: Path, monkeypatch: pytest.MonkeyPatch
):
    _no_native_noreplace(monkeypatch)
    _no_hard_links(monkeypatch)

    def replace(*_a, **_k):
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    monkeypatch.setattr(os, "replace", replace)
    src = lib / "a.json"
    src.write_text("mine")
    with pytest.raises(OSError) as info:
        move_into(src, lib / "Trash", root=lib)
    assert info.value.errno == errno.EIO
    assert list((lib / "Trash").iterdir()) == [] and src.read_text() == "mine"


@pytest.mark.parametrize("code", ["EACCES", "ENOSYS"])
def test_more_link_errors_mean_no_hard_links(lib: Path, monkeypatch: pytest.MonkeyPatch, code):
    """Samba on vfat answers link(2) with EACCES; some FUSE filesystems with ENOSYS."""
    _no_hard_links(monkeypatch, getattr(errno, code))
    src = lib.parent / "job.m4a"
    src.write_bytes(b"audio")
    moved = move_into(src, lib / "A", root=lib)
    assert moved == lib / "A" / "job.m4a"
    assert moved.read_bytes() == b"audio" and not src.exists()


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="Linux and macOS only")
def test_linux_and_macos_have_a_native_no_replace_rename():
    assert atomic._native_rename_noreplace() is not None


# ---- move_into: a link that could not be finished is undone -------------------------


def test_a_link_whose_source_cannot_be_unlinked_is_undone(
    lib: Path, monkeypatch: pytest.MonkeyPatch
):
    """Otherwise the file is in two places, and a retry makes a second copy."""
    src = lib / "a.json"
    src.write_text("x")
    real_unlink = os.unlink

    def unlink(path, *, dir_fd=None):
        in_src_dir = dir_fd is not None and os.path.samestat(os.fstat(dir_fd), os.stat(lib))
        if path == "a.json" and in_src_dir:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_unlink(path, dir_fd=dir_fd)

    monkeypatch.setattr(os, "unlink", unlink)
    with pytest.raises(PermissionError):
        move_into(src, lib / "Trash", root=lib)
    assert src.read_text() == "x"
    assert list((lib / "Trash").iterdir()) == []  # the new link is gone again
    monkeypatch.undo()
    assert move_into(src, lib / "Trash", root=lib) == lib / "Trash" / "a.json"
    assert [p.name for p in (lib / "Trash").iterdir()] == ["a.json"]


# ---- move_into: collision names stay within NAME_MAX ---------------------------------


@pytest.mark.parametrize(
    "name",
    ["A" * 251 + ".m4a", "Ж" * 125 + ".m4a", "é" * 127 + "x", ".h" + "i" * 253, "a." + "e" * 253],
)
def test_collision_names_for_long_names_fit_in_255_bytes(lib: Path, stamp: str, name: str):
    assert NAME_MAX_BYTES - 5 <= len(name.encode()) <= NAME_MAX_BYTES
    (lib / "Trash" / name).write_bytes(b"old")
    src = lib.parent / name
    src.write_bytes(b"new")
    moved = move_into(src, lib / "Trash", root=lib)
    assert moved.read_bytes() == b"new" and (lib / "Trash" / name).read_bytes() == b"old"
    assert stamp in moved.name and len(moved.name.encode()) <= NAME_MAX_BYTES
    moved.name.encode("utf-8")  # cut on a character boundary


def test_numbered_collision_names_fit_too(lib: Path, stamp: str):
    name = "Ж" * 125 + ".m4a"
    for taken in [name, *(c for c in list(atomic._candidates(name, stamp))[1:5])]:
        (lib / "Trash" / taken).write_bytes(b"old")
    src = lib.parent / name
    src.write_bytes(b"new")
    moved = move_into(src, lib / "Trash", root=lib)
    assert moved.name.endswith(f".{stamp}-4.m4a")
    assert len(moved.name.encode()) <= NAME_MAX_BYTES and moved.read_bytes() == b"new"


def test_short_names_keep_the_simple_collision_name(stamp: str):
    names = list(atomic._candidates("Set.m4a", stamp))
    assert names[:3] == ["Set.m4a", f"Set.{stamp}.m4a", f"Set.{stamp}-1.m4a"]
    assert len(names) == 1001


# ---- directory fsync: only "unsupported" is ignored ---------------------------------


def _dir_fsync_fails(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(code, os.strerror(code))
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fsync)


@pytest.mark.parametrize("code", ["EINVAL", "ENOTSUP", "EOPNOTSUPP", "EBADF"])
def test_unsupported_directory_fsync_is_ignored(lib: Path, monkeypatch, code: str):
    _dir_fsync_fails(monkeypatch, getattr(errno, code))
    atomic_write_bytes(lib / "a.cue", b"x", root=lib)
    assert (lib / "a.cue").read_bytes() == b"x"


@pytest.mark.parametrize("helper", ["write", "move", "fsync_dir"])
def test_an_io_error_from_directory_fsync_is_raised(lib: Path, monkeypatch, helper: str):
    _dir_fsync_fails(monkeypatch, errno.EIO)
    with pytest.raises(OSError) as info:
        if helper == "write":
            atomic_write_bytes(lib / "a.cue", b"x", root=lib)
        elif helper == "move":
            src = lib.parent / "job.m4a"
            src.write_bytes(b"audio")
            move_into(src, lib / "A", root=lib)
        else:
            atomic.fsync_dir(lib)
    assert info.value.errno == errno.EIO
    if helper != "fsync_dir":
        assert isinstance(info.value, LibraryWriteError)


# ---- modes ------------------------------------------------------------------------


def test_safe_target_mode():
    assert safe_target_mode(None) == DEFAULT_MODE
    mine = os.stat_result((stat.S_IFREG | 0o6775, 0, 0, 1, os.geteuid(), 0, 0, 0, 0, 0))
    assert safe_target_mode(mine) == 0o775  # no setuid/setgid
    theirs = os.stat_result((stat.S_IFREG | 0o666, 0, 0, 1, os.geteuid() + 1, 0, 0, 0, 0, 0))
    assert safe_target_mode(theirs) == DEFAULT_MODE
    fifo = os.stat_result((stat.S_IFIFO | 0o600, 0, 0, 1, os.geteuid(), 0, 0, 0, 0, 0))
    assert safe_target_mode(fifo) == DEFAULT_MODE


def test_setuid_is_not_inherited_from_the_old_file(lib: Path):
    target = lib / "Set.cue"
    target.write_bytes(b"old")
    os.chmod(target, 0o4755)
    if not target.stat().st_mode & stat.S_ISUID:
        pytest.skip("this filesystem drops setuid")
    atomic_write_bytes(target, b"new", root=lib)
    assert stat.S_IMODE(target.stat().st_mode) == 0o755


@pytest.mark.parametrize("helper", ["write", "atomic", "copy"])
def test_a_file_owned_by_someone_else_does_not_lend_its_mode(
    lib: Path, monkeypatch: pytest.MonkeyPatch, helper: str
):
    """A world-writable file planted by another user must not make the new one writable."""
    target = lib / "Set.cue"
    target.write_bytes(b"old")
    os.chmod(target, 0o666)
    monkeypatch.setattr(os, "geteuid", lambda: target.stat().st_uid + 1)
    if helper == "write":
        write_if_changed(target, b"new", root=lib)
    elif helper == "atomic":
        atomic_write_bytes(target, b"new", root=lib)
    else:
        src = lib.parent / "job.cue"
        src.write_bytes(b"new")
        stage_copy(src, target, root=lib)
    assert stat.S_IMODE(target.stat().st_mode) == DEFAULT_MODE


# ---- the sweep goes on past one bad entry -------------------------------------------


def test_sweep_skips_a_file_it_cannot_remove(lib: Path, monkeypatch: pytest.MonkeyPatch):
    stuck = lib / "A" / f".a.cue.x1{TMP_SUFFIX}"
    gone = lib / "B" / f".b.cue.x2{TMP_SUFFIX}"
    for p in (stuck, gone):
        p.parent.mkdir()
        p.write_bytes(b"")
        os.utime(p, (0, 0))
    real_unlink = os.unlink

    def unlink(path, *, dir_fd=None):
        if path == stuck.name:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_unlink(path, dir_fd=dir_fd)

    monkeypatch.setattr(os, "unlink", unlink)
    assert sweep_stale_tmp(lib) == [lib / "B" / gone.name]
    assert stuck.exists() and not gone.exists()


# ---- errors name the library destination --------------------------------------------


def _fail(monkeypatch: pytest.MonkeyPatch, fn: str, code: int) -> None:
    def boom(*_a, **_k):
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(os, fn, boom)


@pytest.mark.parametrize("helper", ["write", "atomic", "copy"])
def test_a_read_only_library_names_the_destination(lib: Path, monkeypatch, helper: str):
    dest = lib / "Artist" / "Set.cue"
    src = lib.parent / "job.cue"
    src.write_bytes(b"cue")
    _fail(monkeypatch, "replace", errno.EROFS)
    with pytest.raises(LibraryWriteError) as info:
        if helper == "write":
            write_if_changed(dest, b"cue", root=lib)
        elif helper == "atomic":
            atomic_write_bytes(dest, b"cue", root=lib)
        else:
            stage_copy(src, dest, root=lib)
    err = info.value
    assert str(err) == "cannot write Artist/Set.cue: read-only file system"
    assert err.errno == errno.EROFS and err.filename == "Artist/Set.cue"
    assert err.hint and "read-only" in err.hint
    assert isinstance(err.__cause__, OSError) and err.__cause__.errno == errno.EROFS
    assert TMP_SUFFIX not in str(err)
    assert _tmp_files(lib) == []  # cleanup still happened


def test_a_full_disk_names_the_destination(lib: Path, monkeypatch: pytest.MonkeyPatch):
    _fail(monkeypatch, "write", errno.ENOSPC)
    with pytest.raises(LibraryWriteError, match=r"^cannot write A/x\.cue: no space left"):
        atomic_write_bytes(lib / "A" / "x.cue", b"data", root=lib)
    assert _tmp_files(lib) == [] and not (lib / "A" / "x.cue").exists()


def test_library_errors_keep_the_builtin_class(lib: Path, monkeypatch: pytest.MonkeyPatch):
    _fail(monkeypatch, "replace", errno.EACCES)
    with pytest.raises(PermissionError) as info:
        atomic_write_bytes(lib / "x.cue", b"data", root=lib)
    assert isinstance(info.value, LibraryWriteError)
    assert str(info.value) == "cannot write x.cue: permission denied"


def test_a_missing_root_says_so(tmp_path: Path):
    with pytest.raises(FileNotFoundError) as info:
        write_if_changed(tmp_path / "gone" / "A" / "x.cue", b"x", root=tmp_path / "gone")
    assert isinstance(info.value, LibraryWriteError)
    assert "cannot write A/x.cue: the library root" in str(info.value)
    assert info.value.hint == "Is the library volume mounted?"


def test_a_missing_copy_source_is_not_blamed_on_the_library(lib: Path):
    with pytest.raises(FileNotFoundError) as info:
        stage_copy(lib.parent / "nope.m4a", lib / "A" / "Set.m4a", root=lib)
    assert not isinstance(info.value, LibraryWriteError)
    assert "nope.m4a" in str(info.value)
    assert not (lib / "A").exists()


def test_move_errors_name_both_sides(lib: Path, monkeypatch: pytest.MonkeyPatch):
    _fail(monkeypatch, "link", errno.EIO)
    src = lib.parent / "job.m4a"
    src.write_bytes(b"audio")
    with pytest.raises(LibraryWriteError) as info:
        move_into(src, lib / "Trash", root=lib)
    assert str(info.value) == "cannot move job.m4a to Trash/job.m4a: input/output error"


def test_control_characters_in_names_stay_on_one_line(lib: Path, monkeypatch):
    _fail(monkeypatch, "replace", errno.EROFS)
    with pytest.raises(LibraryWriteError) as info:
        atomic_write_bytes(lib / "evil\n\x1b[2J.cue", b"x", root=lib)
    assert "\n" not in str(info.value) and "\x1b" not in str(info.value)


# ---- stage_copy_fd -------------------------------------------------------------------


def test_stage_copy_fd_copies_the_open_file_not_the_path(lib: Path):
    src = lib.parent / "import" / "Set.m4a"
    src.parent.mkdir()
    src.write_bytes(b"audio" * 1000)
    fd = os.open(src, os.O_RDONLY)
    try:
        os.read(fd, 10)  # the offset doesn't matter: the whole file is copied
        src.unlink()
        src.symlink_to(lib.parent / "secret")  # the path no longer leads to it
        stage_copy_fd(fd, lib / "A" / "Set.m4a", root=lib)
    finally:
        os.close(fd)
    assert (lib / "A" / "Set.m4a").read_bytes() == b"audio" * 1000
    assert stat.S_IMODE((lib / "A" / "Set.m4a").stat().st_mode) == DEFAULT_MODE


def test_stage_copy_fd_refuses_a_fifo(lib: Path, tmp_path: Path):
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    fd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    try:
        with pytest.raises(OSError) as info:
            stage_copy_fd(fd, lib / "A" / "Set.m4a", root=lib)
    finally:
        os.close(fd)
    assert info.value.errno == errno.EINVAL
    assert not (lib / "A").exists()


def test_stage_copy_does_not_block_on_a_fifo_source(lib: Path, tmp_path: Path):
    fifo = tmp_path / "job.m4a"
    os.mkfifo(fifo)
    with pytest.raises(OSError, match="not a regular file"):
        stage_copy(fifo, lib / "A" / "Set.m4a", root=lib)
