# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""scripts/openapi_schema.py, which the web UI's API client is generated from."""

import json
import os
import subprocess
import sys
from pathlib import Path

from boardtape.api.app import create_app
from boardtape.config import Settings

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "openapi_schema.py"


def run_script(tmp_path: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        env={**os.environ, **env},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_prints_the_schema_app_openapi_builds(tmp_path: Path):
    r = run_script(tmp_path, {})
    assert r.returncode == 0, r.stderr
    schema = json.loads(r.stdout)
    assert schema == create_app(Settings(data_dir=tmp_path / "data")).openapi()
    assert "servers" not in schema  # the served route's addition, not the schema's
    assert {"ErrorResponse", "FieldError"} <= schema["components"]["schemas"].keys()


def test_ignores_the_developers_settings_and_writes_a_file(tmp_path: Path):
    # Settings refuses both, so the script would fail if it read either.
    config = tmp_path / "config.yaml"
    config.write_text("not_a_setting: 1\n")
    env = {"BOARDTAPE_CONFIG": str(config), "BOARDTAPE__SERVER__PORT": "not-a-port"}
    out = tmp_path / "nested" / "openapi.json"
    r = run_script(tmp_path, env, str(out))
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""
    assert json.loads(out.read_text()) == create_app(Settings(data_dir=tmp_path / "d")).openapi()
    assert not (tmp_path / "data").exists()


def test_usage(tmp_path: Path):
    r = run_script(tmp_path, {}, "a.json", "b.json")
    assert r.returncode == 2
    assert "usage" in r.stderr
