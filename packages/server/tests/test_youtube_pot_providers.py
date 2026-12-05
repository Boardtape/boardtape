# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The builder's argv leaves only the bgutil HTTP PO-token provider usable.

Offline: the argv goes through yt-dlp's own option parser and PO-token director;
no request is made and no script runs.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from boardtape.builtin.source_youtube.argv import (
    SCRIPT_POT_DISABLED_HOME,
    DownloadOptions,
    StdoutMarkers,
    download_argv,
)

MARKERS = StdoutMarkers.new()

URL = "https://www.youtube.com/watch?v=SyntheticA1"


@pytest.fixture
def planted_script_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """A bgutil script server at the plugin's default home, and a recorder for Popen.run.

    Without the builder's override the script providers would find these files
    and start a JS runtime; the recorder fakes a supported runtime so they would.
    """
    from yt_dlp.utils import Popen
    from yt_dlp_plugins.extractor.getpot_bgutil import __version__ as plugin_version

    home = tmp_path / "home"
    server = home / "bgutil-ytdlp-pot-provider" / "server"
    for script in (server / "src" / "generate_once.ts", server / "build" / "generate_once.js"):
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("// planted\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)

    calls: list[list[str]] = []

    def fake_run(args, *_, **__):
        calls.append(list(args))
        if args[1:] == ["--version"]:  # the JS runtime itself
            return ("deno 9.0.0" if "deno" in args[0] else "v99.0.0", "", 0)
        return (plugin_version, "", 0)  # the script's --version

    monkeypatch.setattr(Popen, "run", fake_run)
    return calls


def _director_for(argv: list[str]):
    import yt_dlp
    from yt_dlp.extractor.youtube.pot._director import initialize_pot_director

    extractor_args: Mapping[str, Any] = (
        yt_dlp.parse_options(argv).ydl_opts.get("extractor_args") or {}
    )
    ydl = yt_dlp.YoutubeDL({"extractor_args": extractor_args, "quiet": True})
    ie = ydl.get_info_extractor("Youtube")
    return ydl, extractor_args, initialize_pot_director(ie)


def test_script_providers_are_disabled_and_run_nothing(
    tmp_path: Path, planted_script_server: list[list[str]]
):
    from yt_dlp_plugins.extractor.getpot_bgutil_script import BgUtilScriptPTPBase

    argv = download_argv(
        URL, tmp_path / "job", DownloadOptions(pot_base_url="http://pot:4416"), markers=MARKERS
    )
    ydl, extractor_args, director = _director_for(argv)
    with ydl:
        assert extractor_args["youtubepot-bgutilscript"] == {
            "server_home": [SCRIPT_POT_DISABLED_HOME]
        }
        scripts = [p for p in director.providers.values() if isinstance(p, BgUtilScriptPTPBase)]
        assert {type(p).__name__ for p in scripts} == {"BgUtilScriptNodePTP", "BgUtilScriptDenoPTP"}
        for provider in scripts:
            assert provider._script_path.startswith(SCRIPT_POT_DISABLED_HOME + "/")
            assert provider.is_available() is False
        assert planted_script_server == []  # no runtime, no script was started

        # The HTTP sidecar provider is the one left, with the configured URL.
        available = [p for p in director.providers.values() if p.is_available()]
        assert [type(p).__name__ for p in available] == ["BgUtilHTTPPTP"]
        assert getattr(available[0], "_base_url", None) == "http://pot:4416"
        director.close()


def test_the_planted_server_would_run_without_the_override(
    tmp_path: Path, planted_script_server: list[list[str]]
):
    """Sanity check for the test above: drop the override and the script provider runs."""
    argv = download_argv(URL, tmp_path / "job", markers=MARKERS)
    i = argv.index("youtubepot-bgutilscript:server_home=" + SCRIPT_POT_DISABLED_HOME)
    del argv[i - 1 : i + 1]
    ydl, _, director = _director_for(argv)
    with ydl:
        assert director.providers["BgUtilScriptDeno"].is_available() is True
        assert planted_script_server  # the fake runtime was asked for its version
        director.close()


def test_disabled_home_cannot_exist():
    assert SCRIPT_POT_DISABLED_HOME.startswith("/dev/null/")
    assert not Path(SCRIPT_POT_DISABLED_HOME).exists()
    assert Path("/dev/null").exists() and not Path("/dev/null").is_dir()
