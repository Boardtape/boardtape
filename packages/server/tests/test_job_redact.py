# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The job log's redaction rules, one by one (work package 3.5; ACT-3, SEC-7).

``test_secrets_in_output.py`` checks the paths end to end; this file checks
what each rule removes and what it leaves. All values are synthetic.
"""

from __future__ import annotations

import pytest

from boardtape.auth.setup import SetupState
from boardtape.jobs.redact import MIN_KNOWN_SECRET, REDACTED, REDACTOR, Redactor, redact

R = "[redacted]"


@pytest.fixture
def redactor() -> Redactor:
    return Redactor()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Credential headers, to the end of the line.
        ("Authorization: Bearer abc.def-ghi", f"Authorization: {R}"),
        ("proxy-authorization: Basic dXNlcjpwYXNz", f"proxy-authorization: {R}"),
        ("Cookie: a=1; b=2\nnext line", f"Cookie: {R}\nnext line"),
        ("Set-Cookie: sid=xyz; Path=/; HttpOnly", f"Set-Cookie: {R}"),
        ("X-Api-Key: k3y-v4lue", f"X-Api-Key: {R}"),
        # Named values in a query string, a command line, a config dump, JSON.
        (
            "GET https://media.example.test/play?id=Abc&pot=P0T0k3n&sig=S1g&itag=140",
            f"GET https://media.example.test/play?id=Abc&pot={R}&sig={R}&itag=140",
        ),
        ("password=hunter22 user=someone", f"password={R} user=someone"),
        ("db_password: 's3 cret'", f"db_password: '{R}'"),
        ('{"api_key": "AbC123", "name": "x"}', f'{{"api_key": "{R}", "name": "x"}}'),
        ("session_id=Q1w2E3; theme=dark", f"session_id={R}; theme=dark"),
        ("webhook_secret=w3bh00k", f"webhook_secret={R}"),
        ("access-key = AKIAEXAMPLE", f"access-key = {R}"),
        ("--session-id=abc", f"--session-id={R}"),
        # Command-line options with a separate argument.
        ("yt-dlp --po-token web+P0T0k3n -f 140", f"yt-dlp --po-token {R} -f 140"),
        ('tool --password "two words" --verbose', f"tool --password {R} --verbose"),
        ("tool --token --other", "tool --token --other"),
        # URL user information.
        ("https://someone:pa55@host.example.test/x", f"https://{R}@host.example.test/x"),
        (
            "git clone https://T0K3N@git.example.test/r.git",
            f"git clone https://{R}@git.example.test/r.git",
        ),
        # Webhook URLs keep their origin only.
        (
            "POST https://hooks.example.test/services/T0/B0/XyZ ok",
            f"POST https://hooks.example.test/{R} ok",
        ),
        (
            "https://chat.example.test/api/webhooks/123/S3cr3t?wait=1",
            f"https://chat.example.test/{R}",
        ),
        # JSON Web Tokens.
        ("token eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl end", f"token {R} end"),
    ],
)
def test_each_rule(redactor: Redactor, text: str, expected: str):
    assert redactor(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Downloaded 50% of 12.3MiB at 1.2MiB/s",
        "Wrote /media/Synthetic Performer/2026-01-01 Synthetic Set/part 1.m4a",
        "Fetching https://media.example.test/watch?v=AbCdEfGhIjK&t=30",
        "sha256 0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c4b5a69788796a5b4c3d2e1f0",
        "Session started; 3 key frames found; the token count is low",
        "Error: the source refused: try again later",
        "https://webhooks-docs.example.test/",
    ],
)
def test_ordinary_text_is_left_alone(redactor: Redactor, text: str):
    assert redactor(text) == text


def test_redaction_is_idempotent(redactor: Redactor):
    text = "pot=abc Authorization: Bearer x https://u:p@h.example.test/"
    once = redactor(text)
    assert redactor(once) == once


def test_a_known_secret_goes_wherever_it_appears(redactor: Redactor):
    redactor.add("pl4inS3cr3t")
    assert redactor("x pl4inS3cr3t y, pl4inS3cr3t.") == f"x {R} y, {R}."
    assert "pl4inS3cr3t" in redactor
    redactor.discard("pl4inS3cr3t")
    assert redactor("x pl4inS3cr3t") == "x pl4inS3cr3t"


def test_a_longer_known_secret_goes_whole(redactor: Redactor):
    redactor.add("abcd")
    redactor.add("abcdefgh")
    assert redactor("abcdefgh") == R


def test_short_or_missing_values_are_not_registered(redactor: Redactor):
    redactor.add("x" * (MIN_KNOWN_SECRET - 1))
    redactor.add("")
    redactor.add(None)
    redactor.discard(None)
    assert redactor("xxx") == "xxx"
    assert Redactor(["s3cr3tv4lue"])("a s3cr3tv4lue") == f"a {R}"


def test_the_setup_token_is_registered_while_it_works():
    setup = SetupState()
    first = setup.issue_token()
    assert first in REDACTOR
    assert redact(f"token {first}") == f"token {REDACTED}"
    second = setup.issue_token()
    assert first not in REDACTOR
    assert second in REDACTOR
    REDACTOR.discard(second)
