# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: Apache-2.0

"""The library marker's helpers (ADR-0027, PRD-0001 PUB-8)."""

import json

import pytest

from boardtape_sdk import (
    LIBRARY_MARKER_NAME,
    InvalidKeyError,
    NotALibraryError,
    OtherLibraryError,
    check_key,
    check_library_marker,
    library_marker,
)

MINE = "a" * 32


def test_a_marker_names_its_instance_and_is_accepted():
    content = library_marker(MINE)
    assert json.loads(content) == {"format": 1, "instance": MINE}
    check_library_marker(content, MINE)


def test_no_marker_is_not_a_library():
    with pytest.raises(NotALibraryError) as info:
        check_library_marker(None, MINE, where="the folder /library")
    assert "the folder /library" in info.value.message
    assert info.value.hint and LIBRARY_MARKER_NAME in info.value.hint


@pytest.mark.parametrize(
    "content",
    [
        library_marker("b" * 32),
        b"",
        b"not json",
        b"[]",
        b"null",
        b"{}",
        b'{"instance": 7}',
        b"\xff",
        b"[" * 100_000,
    ],
    ids=["another's", "empty", "text", "list", "null", "object", "number", "bytes", "deep"],
)
def test_any_other_content_is_another_library(content: bytes):
    with pytest.raises(OtherLibraryError) as info:
        check_library_marker(content, MINE)
    assert info.value.hint and f"remove its {LIBRARY_MARKER_NAME} file" in info.value.hint


def test_the_name_is_never_a_key():
    with pytest.raises(InvalidKeyError):
        check_key(LIBRARY_MARKER_NAME)
