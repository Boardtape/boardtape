# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The server uses the SDK as a plugin would: through its public surface (ADR-0013)."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import TYPE_CHECKING

import boardtape

SERVER_SRC = Path(boardtape.__file__).parent
#: The SDK's public modules: everything else in it is private.
PUBLIC_MODULES = frozenset(
    {"boardtape_sdk", "boardtape_sdk.testing", "boardtape_sdk.testing.contracts"}
)


def _sdk_imports(path: Path) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.append((node.lineno, node.module))
        elif isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
    return [(line, module) for line, module in found if module.split(".")[0] == "boardtape_sdk"]


def test_the_server_imports_only_public_sdk_modules():
    tests = Path(__file__).parent
    offenders = [
        f"{path.relative_to(path.parents[1])}:{line} imports {module}"
        for path in [*SERVER_SRC.rglob("*.py"), *tests.rglob("*.py")]
        for line, module in _sdk_imports(path)
        if module not in PUBLIC_MODULES
    ]
    assert offenders == []


if TYPE_CHECKING:
    # Static proof that the built-in plugins match the protocols they register
    # under; pyright fails here if a protocol changes and a plugin doesn't follow.
    from boardtape.builtin.player_music_assistant import MusicAssistant
    from boardtape.builtin.player_webhook import Webhook
    from boardtape.builtin.setlist_1001tl import TracklistImporter
    from boardtape.builtin.setlist_manual import ManualImporter
    from boardtape.builtin.setlist_youtube import YouTubeChapters
    from boardtape.builtin.source_youtube import YouTubeSource
    from boardtape.builtin.storage_local import LocalStorage
    from boardtape_sdk import PlayerAdapter, SetlistImporter, SourcePlugin, StorageDriver

    def _conforms(
        source: YouTubeSource,
        storage: LocalStorage,
        tracklists: TracklistImporter,
        chapters: YouTubeChapters,
        manual: ManualImporter,
        music_assistant: MusicAssistant,
        webhook: Webhook,
    ) -> tuple[
        SourcePlugin,
        StorageDriver,
        SetlistImporter,
        SetlistImporter,
        SetlistImporter,
        PlayerAdapter,
        PlayerAdapter,
    ]:
        return source, storage, tracklists, chapters, manual, music_assistant, webhook
