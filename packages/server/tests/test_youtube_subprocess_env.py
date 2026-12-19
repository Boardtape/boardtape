# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The yt-dlp subprocess gets a minimal environment with HOME inside the workdir.

The subprocess tests run the installed yt-dlp offline: the input is not a URL
and ``--default-search`` stays at its erroring default, so nothing is fetched.
"""

import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from boardtape.builtin.source_youtube.argv import (
    SUBPROCESS_HOME_NAME,
    DownloadOptions,
    StdoutMarkers,
    download_argv,
    read_only_deno_dir,
    subprocess_env,
)

MARKERS = StdoutMarkers.new()


SERVER_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LANG": "en_US.UTF-8",
    "LC_ALL": "en_US.UTF-8",
    "TZ": "Europe/Amsterdam",
    "HOME": "/data",
    "XDG_CONFIG_HOME": "/data/.config",
    "XDG_CACHE_HOME": "/data/.cache",
    "BOARDTAPE__DATABASE__URL": "postgresql://boardtape:s3cret@db/boardtape",
    "BOARDTAPE__SECRET_KEY": "s3cret",
    "HTTP_PROXY": "http://proxy.invalid:3128",
    "https_proxy": "http://proxy.invalid:3128",
    "ALL_PROXY": "socks5://proxy.invalid:1080",
    "PYTHONPATH": "/data/evil",
    "PYTHONSTARTUP": "/data/evil.py",
    "APPDATA": "/data/appdata",
    "SSL_CERT_FILE": "/data/ca.pem",
    "LD_PRELOAD": "/data/evil.so",
}


def test_only_the_minimal_variables_are_passed(tmp_path: Path):
    workdir = tmp_path / "job"
    env = subprocess_env(workdir, SERVER_ENV)
    home = workdir / SUBPROCESS_HOME_NAME
    assert env == {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
        "TZ": "Europe/Amsterdam",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
    }
    assert not any("s3cret" in value or "/data" in value for value in env.values())


needs_non_root = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can write a 0555 directory"
)


@needs_non_root
def test_a_read_only_deno_dir_is_passed(tmp_path: Path):
    deno = tmp_path / "deno"
    deno.mkdir(mode=0o555)
    try:
        env = subprocess_env(tmp_path / "job", {**SERVER_ENV, "DENO_DIR": str(deno)})
        assert env["DENO_DIR"] == str(deno)
        assert read_only_deno_dir({"DENO_DIR": str(deno)}) == str(deno)
    finally:
        deno.chmod(0o755)


def test_a_writable_missing_or_relative_deno_dir_is_not_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    writable = tmp_path / "deno"
    writable.mkdir()
    monkeypatch.chdir(tmp_path)
    for value in (str(writable), str(tmp_path / "missing"), "deno", ""):
        env = subprocess_env(tmp_path / "job", {**SERVER_ENV, "DENO_DIR": value})
        assert "DENO_DIR" not in env, value
    assert read_only_deno_dir({}) is None


def test_path_keeps_only_absolute_entries():
    env = subprocess_env(Path("/work/job"), {"PATH": f"bin{os.pathsep}{os.pathsep}/usr/bin:."})
    assert env["PATH"] == "/usr/bin"
    assert subprocess_env(Path("/work/job"), {})["PATH"] == os.defpath
    assert subprocess_env(Path("/work/job"), {"PATH": "."})["PATH"] == os.defpath


def test_locale_defaults_and_optional_tz():
    env = subprocess_env(Path("/work/job"), {"PATH": "/usr/bin"})
    assert env["LANG"] == "C.UTF-8" and "LC_ALL" not in env and "TZ" not in env
    assert "LANG" not in subprocess_env(Path("/work/job"), {"LC_ALL": "C.UTF-8"})


def test_relative_workdir_becomes_absolute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    env = subprocess_env(Path("job"), {})
    assert env["HOME"] == str(tmp_path / "job" / SUBPROCESS_HOME_NAME)


# ---- plugins: HOME isolation, and why --no-plugin-dirs is not used --------------


def _plant_plugins(home: Path) -> list[Path]:
    """A plugin in each per-user location yt-dlp searches; each one leaves a marker."""
    planted = []
    for root in (
        home / ".config" / "yt-dlp" / "plugins" / "planted",
        home / ".yt-dlp" / "plugins" / "planted",
        home / "yt-dlp-plugins" / "planted",
    ):
        module = root / "yt_dlp_plugins" / "extractor" / "planted_plugin.py"
        module.parent.mkdir(parents=True)
        marker = root / "loaded"
        module.write_text(f"open({str(marker)!r}, 'w').close()\n")
        planted.append(marker)
    return planted


def test_plugin_search_path_leaves_the_server_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # not in yt_dlp.plugins.__all__, hence the module lookup
    plugins = importlib.import_module("yt_dlp.plugins")

    server_home = tmp_path / "data"
    _plant_plugins(server_home)

    def search_path(environ: dict[str, str]) -> list[Path]:
        for name in list(os.environ):
            monkeypatch.delenv(name)
        for name, value in environ.items():
            monkeypatch.setenv(name, value)
        return list(plugins.default_plugin_paths())

    inherited = search_path({"PATH": os.defpath, "HOME": str(server_home)})
    assert any(server_home in path.parents for path in inherited)  # the threat

    isolated = search_path(subprocess_env(tmp_path / "job", {"HOME": str(server_home)}))
    assert not any(server_home in path.parents for path in isolated)


def _ytdlp() -> Path:
    exe = Path(sys.executable).with_name("yt-dlp")
    if not exe.is_file():
        pytest.skip("the yt-dlp executable is not installed next to this Python")
    return exe


def _run_offline(argv: list[str], env: dict[str, str], cwd: Path) -> str:
    result = subprocess.run(
        [str(_ytdlp()), *argv],
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode != 0  # "notaurl" is refused before any request
    assert "is not a valid URL" in result.stderr
    return result.stdout + result.stderr


def _plugin_dirs_line(output: str) -> str:
    return next(line for line in output.splitlines() if "Plugin directories:" in line)


@pytest.fixture
def job(tmp_path: Path) -> tuple[Path, Path, list[Path], list[str]]:
    server_home = tmp_path / "data"
    planted = _plant_plugins(server_home)
    workdir = tmp_path / "job"
    workdir.mkdir()
    argv = download_argv(
        "notaurl", workdir, DownloadOptions(simulate=True, verbose=True), markers=MARKERS
    )
    return server_home, workdir, planted, argv


def test_ytdlp_with_subprocess_env_loads_only_the_bundled_plugins(job):
    server_home, workdir, planted, argv = job
    base = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(server_home)}
    output = _run_offline(argv, subprocess_env(workdir, base), workdir)
    line = _plugin_dirs_line(output)
    assert "site-packages" in line and "yt_dlp_plugins" in line  # bgutil still loads
    assert str(server_home) not in line
    assert not any(marker.exists() for marker in planted)


def test_ytdlp_with_the_server_home_loads_planted_plugins(job):
    """Sanity check: with the inherited HOME, --ignore-config does not stop plugins."""
    server_home, workdir, planted, argv = job
    assert "--ignore-config" in argv
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(server_home)}
    output = _run_offline(argv, env, workdir)
    assert str(server_home) in _plugin_dirs_line(output)
    assert any(marker.exists() for marker in planted)


def test_no_plugin_dirs_would_disable_the_bundled_provider(job):
    """Why the builder does not pass --no-plugin-dirs: pip-installed plugins go too."""
    _, workdir, _, argv = job
    assert "--no-plugin-dirs" not in argv
    env = subprocess_env(workdir, {"PATH": os.environ.get("PATH", os.defpath)})
    output = _run_offline(["--no-plugin-dirs", *argv], env, workdir)
    assert "none (disabled)" in _plugin_dirs_line(output)
