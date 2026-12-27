# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""scripts/licence_texts.py, with no network, and check_pins' rule for its files."""

from __future__ import annotations

import email.message
import hashlib
import importlib.util
import io
import re
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
URL = "https://raw.githubusercontent.com/denoland/deno/v1.2.3/LICENSE.md"
TEXT = b"Synthetic licence\n"
SHA256 = hashlib.sha256(TEXT).hexdigest()


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def pins() -> ModuleType:
    return load("check_pins")


@pytest.fixture
def texts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The script, on a synthetic repository."""
    module = load("licence_texts")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    (tmp_path / "deploy/docker/licenses").mkdir(parents=True)
    return module


def dockerfile(sha256: str = SHA256) -> str:
    return (
        "FROM scratch\n"
        f"# licence text: {URL} sha256:{sha256}\n"
        "COPY --chmod=644 deploy/docker/licenses/deno-LICENSE.md "
        "/opt/boardtape/licenses/deno/LICENSE.md\n"
        "RUN true\n"
    )


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(URL, code, "synthetic", email.message.Message(), None)


def answers(monkeypatch: pytest.MonkeyPatch, *given: bytes | Exception) -> list[str]:
    """Upstream gives these answers in turn; returns the URLs asked for."""
    asked: list[str] = []
    left = list(given)

    def urlopen(url: str, timeout: float) -> io.BytesIO:
        asked.append(url)
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return asked


def test_the_real_dockerfile_names_both_texts() -> None:
    module = load("licence_texts")
    found = module.licence_texts((ROOT / module.DOCKERFILE).read_text(encoding="utf-8"))
    assert [text.path for text in found] == [
        "deploy/docker/licenses/deno-LICENSE.md",
        "deploy/docker/licenses/bgutil-LICENSE",
    ]


def test_a_server_error_is_tried_again(texts: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = answers(monkeypatch, http_error(503), ConnectionResetError("synthetic"), TEXT)
    waits: list[float] = []
    assert texts.fetch(URL, sleep=waits.append) == TEXT
    assert asked == [URL] * 3 and waits == list(texts.RETRY_AFTER[:2])


def test_it_gives_up_in_the_end(texts: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = len(texts.RETRY_AFTER) + 1
    asked = answers(monkeypatch, *[http_error(503) for _ in range(attempts)])
    with pytest.raises(urllib.error.HTTPError):
        texts.fetch(URL, sleep=lambda _: None)
    assert len(asked) == attempts


@pytest.mark.parametrize(
    "answer", [http_error(404), urllib.error.URLError(ssl.SSLCertVerificationError("synthetic"))]
)
def test_what_another_attempt_cannot_change_is_not_tried_again(
    texts: ModuleType, monkeypatch: pytest.MonkeyPatch, answer: Exception
) -> None:
    asked = answers(monkeypatch, answer)
    with pytest.raises(urllib.error.URLError):
        texts.fetch(URL, sleep=lambda _: None)
    assert asked == [URL]


def test_check_fails_on_another_text_and_changes_nothing(
    texts: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / texts.DOCKERFILE).write_text(dockerfile(), encoding="utf-8")
    file = tmp_path / "deploy/docker/licenses/deno-LICENSE.md"
    file.write_bytes(TEXT)
    answers(monkeypatch, TEXT, b"A new year\n", http_error(404))
    assert texts.main(["--check"]) == 0
    assert texts.main(["--check"]) == 1  # upstream has another text
    assert texts.main(["--check"]) == 1  # and here, none
    assert file.read_bytes() == TEXT
    assert (tmp_path / texts.DOCKERFILE).read_text(encoding="utf-8") == dockerfile()


def test_a_refresh_writes_the_text_and_its_sha256(
    texts: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / texts.DOCKERFILE).write_text(dockerfile("0" * 64), encoding="utf-8")
    answers(monkeypatch, TEXT)
    assert texts.main([]) == 0
    assert (tmp_path / "deploy/docker/licenses/deno-LICENSE.md").read_bytes() == TEXT
    assert (tmp_path / texts.DOCKERFILE).read_text(encoding="utf-8") == dockerfile()


def test_check_pins_accepts_the_pinned_text(pins: ModuleType) -> None:
    copy, rel = pins.DENO_LICENCE_COPY, pins.DENO_LICENCE
    assert pins.licence_text(dockerfile(), copy, rel, TEXT, "1.2.3") == []


@pytest.mark.parametrize(
    ("text", "pinned", "said"),
    [
        (TEXT, "1.2.4", "is for 1.2.3, the pin is 1.2.4"),
        (b"Another text\n", "1.2.3", "does not have the sha256"),
        (None, "1.2.3", "is missing"),
    ],
)
def test_check_pins_refuses_another_version_or_text(
    pins: ModuleType, text: bytes | None, pinned: str, said: str
) -> None:
    copy, rel = pins.DENO_LICENCE_COPY, pins.DENO_LICENCE
    (error,) = pins.licence_text(dockerfile(), copy, rel, text, pinned)
    assert said in error and "scripts/licence_texts.py" in error


def test_check_pins_wants_the_copy_under_its_comment(pins: ModuleType) -> None:
    copy, rel = pins.DENO_LICENCE_COPY, pins.DENO_LICENCE
    without = re.sub(r"^# licence text.*\n", "", dockerfile(), flags=re.M)
    (error,) = pins.licence_text(without, copy, rel, TEXT, "1.2.3")
    assert "expected one COPY" in error
