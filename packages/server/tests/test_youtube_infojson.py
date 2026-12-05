# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""yt-dlp writes cookie values into info.json; scrub_info_json takes them out.

Offline: yt-dlp processes a hand-made info dict (no extractor, no request).
"""

import json
import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from boardtape.builtin.source_youtube.argv import DownloadOptions, StdoutMarkers, download_argv
from boardtape.builtin.source_youtube.infojson import (
    InfoJsonScrubError,
    is_credential_header,
    scrub_cookies,
    scrub_info_json,
)

MARKERS = StdoutMarkers.new()

URL = "https://www.youtube.com/watch?v=SyntheticA1"
YT_SECRET = "YT-COOKIE-VALUE-SYNTHETIC"
GV_SECRET = "GV-COOKIE-VALUE-SYNTHETIC"


def _write_info_json_like_ytdlp(
    workdir: Path, http_headers: dict[str, str] | None = None, extra: dict[str, Any] | None = None
) -> Path:
    """Run yt-dlp's own info.json writer with the builder's cookie and output settings."""
    import yt_dlp

    workdir.mkdir(parents=True, exist_ok=True)
    cookies = workdir / ".cookies.txt"
    cookies.write_text(
        "# Netscape HTTP Cookie File\n"
        f".youtube.com\tTRUE\t/\tTRUE\t2000000000\tSAPISID\t{YT_SECRET}\n"
        f".googlevideo.com\tTRUE\t/\tTRUE\t2000000000\tGV\t{GV_SECRET}\n"
    )
    info: Any = {
        "id": "SyntheticA1",
        "title": "Synthetic",
        "extractor": "youtube",
        "extractor_key": "Youtube",
        "webpage_url": URL,
        "formats": [
            {
                "format_id": "140",
                "url": "https://rr1---sn-synthetic.googlevideo.com/videoplayback?id=1",
                "ext": "m4a",
                "acodec": "mp4a.40.2",
                "vcodec": "none",
            },
            {
                "format_id": "sb0",
                "url": "https://www.youtube.com/sb/synthetic.jpg",
                "ext": "mhtml",
                "acodec": "none",
                "vcodec": "none",
            },
        ],
    }
    params: Any = {
        "cookiefile": str(cookies),
        "writeinfojson": True,
        "skip_download": True,
        "paths": {"home": str(workdir)},
        "outtmpl": {"default": "%(id)s.%(ext)s", "infojson": "%(id)s"},
        "format": "140",
        "quiet": True,
        "no_warnings": True,
    }
    if http_headers is not None:  # what --add-headers sets
        params["http_headers"] = http_headers
    info.update(extra or {})
    with yt_dlp.YoutubeDL(params) as ydl:
        ydl.process_ie_result(info, download=True)
    return workdir / "SyntheticA1.info.json"


def test_ytdlp_writes_cookie_values_and_scrub_removes_them(tmp_path: Path):
    path = _write_info_json_like_ytdlp(tmp_path / "job")
    text = path.read_text(encoding="utf-8")
    assert YT_SECRET in text and GV_SECRET in text  # the finding: yt-dlp leaks them

    removed = scrub_info_json(path)
    assert removed >= 3  # top level plus both formats
    text = path.read_text(encoding="utf-8")
    assert YT_SECRET not in text and GV_SECRET not in text
    data = json.loads(text)
    assert data["id"] == "SyntheticA1" and data["title"] == "Synthetic"
    assert sorted(f["format_id"] for f in data["formats"]) == ["140", "sb0"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(path.parent.glob("*.scrub-partial"))
    assert scrub_info_json(path) == 0  # idempotent


def test_scrub_cookies_reaches_every_depth():
    data = {
        "cookies": "a=1",
        "formats": [{"cookies": "b=2", "http_headers": {"Cookie": "c=3", "Accept": "*/*"}}],
        "requested_downloads": [{"requested_formats": [{"cookies": "d=4"}]}],
        "http_headers": {"set-cookie": "e=5", "COOKIE": "f=6"},
        "tags": ["cookies"],
        "description": "cookies",
    }
    scrubbed, removed = scrub_cookies(data)
    assert removed == 6
    assert scrubbed == {
        "formats": [{"http_headers": {"Accept": "*/*"}}],
        "requested_downloads": [{"requested_formats": [{}]}],
        "http_headers": {},
        "tags": ["cookies"],
        "description": "cookies",
    }
    assert data["cookies"] == "a=1"  # pure: the input is not modified


def test_a_clean_file_is_left_alone(tmp_path: Path):
    path = tmp_path / "x.info.json"
    path.write_text('{"id": "SyntheticA1"}')
    before = path.stat()
    assert scrub_info_json(path) == 0
    after = path.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_symlinks_are_not_followed(tmp_path: Path):
    target = tmp_path / "elsewhere.json"
    target.write_text('{"cookies": "a=1"}')
    link = tmp_path / "x.info.json"
    link.symlink_to(target)
    with pytest.raises(InfoJsonScrubError) as err:
        scrub_info_json(link)
    assert err.value.code == "youtube.info_json_scrub_failed"
    assert target.read_text() == '{"cookies": "a=1"}'
    assert not link.is_symlink()  # the link itself is removed, never its target


def test_invalid_json_raises_and_deletes_the_file(tmp_path: Path):
    path = tmp_path / "x.info.json"
    path.write_bytes(b"\xff not json")
    with pytest.raises(InfoJsonScrubError, match=r"not valid JSON.*it was deleted"):
        scrub_info_json(path)
    assert not path.exists()


def test_a_stale_partial_does_not_block_the_scrub(tmp_path: Path):
    path = tmp_path / "x.info.json"
    path.write_text('{"cookies": "a=1", "id": "SyntheticA1"}')
    stale = tmp_path / "x.info.json.scrub-partial"
    stale.write_text("left over by a crashed run")
    assert scrub_info_json(path) == 1
    assert json.loads(path.read_text()) == {"id": "SyntheticA1"}
    assert not stale.exists()


# ---- the info.json is never attached to the media file ---------------------------


def _metadata_pp(argv: list[str]) -> Mapping[str, Any]:
    import yt_dlp

    pps = yt_dlp.parse_options(argv).ydl_opts.get("postprocessors") or []
    return next(pp for pp in pps if pp["key"] == "FFmpegMetadata")


@pytest.mark.parametrize("extra", [(), ("--remux-video", "mka"), ("--recode-video", "mkv")])
def test_builder_never_embeds_the_info_json(extra: tuple[str, ...]):
    argv = download_argv(URL, Path("/work/job"), DownloadOptions(extra_args=extra), markers=MARKERS)
    assert "--no-embed-info-json" in argv
    assert not _metadata_pp(argv)["add_infojson"]


def test_embed_metadata_alone_would_embed_it():
    """Sanity check: yt-dlp turns --embed-metadata into 'embed info.json if it exists'."""
    argv = download_argv(URL, Path("/work/job"), markers=MARKERS)
    argv.remove("--no-embed-info-json")
    assert _metadata_pp(argv)["add_infojson"] == "if_exists"


def test_embed_info_json_is_denied_in_extra_args():
    with pytest.raises(ValueError, match="is not allowed in extra_args"):
        DownloadOptions(extra_args=("--embed-info-json",))


# ---- failures delete the original; deep nesting; credential headers --------------


def _cookie_file(tmp_path: Path) -> Path:
    path = tmp_path / "x.info.json"
    path.write_text(json.dumps({"id": "SyntheticA1", "cookies": f"SAPISID={YT_SECRET}"}))
    return path


@pytest.mark.parametrize("failing", ["write", "fsync", "replace", "open_partial"])
def test_a_full_disk_deletes_the_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
):
    """ENOSPC while writing the scrubbed copy: the cookie-bearing original must not stay."""
    import errno

    path = _cookie_file(tmp_path)
    enospc = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    def fail(*_args, **_kwargs):
        raise enospc

    if failing == "write":
        real_fdopen = os.fdopen

        def fdopen(fd, mode="r", *args, **kwargs):
            handle = real_fdopen(fd, mode, *args, **kwargs)
            if "w" in mode:
                monkeypatch.setattr(handle, "write", fail)
            return handle

        monkeypatch.setattr(os, "fdopen", fdopen)
    elif failing == "fsync":
        monkeypatch.setattr(os, "fsync", fail)
    elif failing == "replace":
        monkeypatch.setattr(os, "replace", fail)
    else:
        real_open = os.open

        def open_(file, flags, *args):
            if str(file).endswith(".scrub-partial"):
                raise enospc
            return real_open(file, flags, *args)

        monkeypatch.setattr(os, "open", open_)
    with pytest.raises(InfoJsonScrubError) as err:
        scrub_info_json(path)
    assert os.strerror(errno.ENOSPC) in err.value.message
    assert "it was deleted" in err.value.message
    assert YT_SECRET not in str(err.value)
    assert err.value.__cause__ is None and err.value.__suppress_context__
    assert list(tmp_path.iterdir()) == []  # neither the original nor the partial


def test_an_undeletable_original_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import errno

    path = _cookie_file(tmp_path)

    def fail(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(os, "replace", fail)
    monkeypatch.setattr(Path, "unlink", lambda self, missing_ok=False: fail())
    with pytest.raises(InfoJsonScrubError, match="could NOT be deleted"):
        scrub_info_json(path)


def test_an_interrupt_still_deletes_the_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = _cookie_file(tmp_path)

    def interrupt(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "fsync", interrupt)
    with pytest.raises(KeyboardInterrupt):
        scrub_info_json(path)
    assert list(tmp_path.iterdir()) == []


def _nested(depth: int, leaf: object) -> object:
    value = leaf
    for i in range(depth):
        value = {"cookies": "x", "child": value} if i % 2 else [value]
    return value


def test_scrub_cookies_handles_any_depth_without_recursion():
    import sys

    depth = sys.getrecursionlimit() * 5
    scrubbed, removed = scrub_cookies(_nested(depth, {"http_headers": {"Cookie": "y"}}))
    assert removed == depth // 2 + 1
    node: object = scrubbed
    for _ in range(depth):
        node = node["child"] if isinstance(node, dict) else node[0]  # type: ignore[index]
    assert node == {"http_headers": {}}


def test_a_too_deep_file_is_an_error_not_a_recursion_error(tmp_path: Path):
    path = tmp_path / "x.info.json"
    path.write_text("[" * 200_000 + "]" * 200_000)
    with pytest.raises(InfoJsonScrubError, match=r"nested too deeply|not valid JSON"):
        scrub_info_json(path)
    assert not path.exists()


def test_a_deep_but_parseable_file_is_scrubbed(tmp_path: Path):
    path = tmp_path / "x.info.json"
    path.write_text(json.dumps(_nested(400, {"cookies": YT_SECRET})))
    assert scrub_info_json(path) == 201
    assert YT_SECRET not in path.read_text()


@pytest.mark.parametrize(
    "name",
    [
        "Cookie",
        "set-cookie",
        "Cookie2",
        "Authorization",
        "PROXY-AUTHORIZATION",
        "X-Goog-Api-Key",
        "X-YouTube-Identity-Token",
        "X-Goog-Visitor-Id",
        "X-Goog-AuthUser",
        "X-Csrf-Token",
        "X-XSRF-TOKEN",
        "X-Session-Id",
        "X-Amz-Security-Token",
        "x-api-secret",
        "X-Client-Credential",
        " Authorization ",
    ],
)
def test_credential_headers_are_recognised(name: str):
    assert is_credential_header(name)


@pytest.mark.parametrize(
    "name",
    ["User-Agent", "Accept", "Accept-Language", "Sec-Fetch-Mode", "Referer", "Origin", "Range"],
)
def test_ordinary_headers_are_kept(name: str):
    assert not is_credential_header(name)


def test_credential_headers_are_removed_everywhere():
    headers = {"Authorization": "Bearer A", "X-Goog-Api-Key": "K", "User-Agent": "UA"}
    data = {
        "http_headers": dict(headers),
        "formats": [{"format_id": "140", "http_headers": dict(headers)}],
        "requested_formats": [{"http_headers": dict(headers)}],
        "requested_downloads": [{"http_headers": dict(headers)}],
        "thumbnails": [{"url": "https://i.example.invalid/t.jpg", "http_headers": dict(headers)}],
        "subtitles": {"en": [{"ext": "vtt", "http_headers": dict(headers)}]},
        "headers_note": {"Authorization": "not an http_headers mapping: kept"},
    }
    scrubbed, removed = scrub_cookies(data)
    assert removed == 12
    text = json.dumps(scrubbed)
    assert "Bearer A" not in text and '"K"' not in text
    assert text.count('"User-Agent": "UA"') == 6
    assert scrubbed["headers_note"] == data["headers_note"]  # type: ignore[index]


def test_ytdlp_writes_added_headers_and_scrub_removes_them(tmp_path: Path):
    """--add-headers values reach every format's http_headers in yt-dlp's own output."""
    bearer = "SYNTHETIC-BEARER-TOKEN"
    api_key = "SYNTHETIC-API-KEY"
    path = _write_info_json_like_ytdlp(
        tmp_path / "job",
        http_headers={"Authorization": f"Bearer {bearer}", "X-Goog-Api-Key": api_key},
        extra={
            "thumbnails": [
                {
                    "url": "https://i.example.invalid/t.jpg",
                    "http_headers": {"Authorization": f"Bearer {bearer}"},
                }
            ]
        },
    )
    text = path.read_text(encoding="utf-8")
    assert bearer in text and api_key in text and YT_SECRET in text  # yt-dlp writes them
    scrub_info_json(path)
    text = path.read_text(encoding="utf-8")
    for secret in (bearer, api_key, YT_SECRET, GV_SECRET):
        assert secret not in text
    data = json.loads(text)
    assert all("User-Agent" in f["http_headers"] for f in data["formats"])
