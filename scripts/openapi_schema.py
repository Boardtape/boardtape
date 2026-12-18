#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Print the OpenAPI schema that ``app.openapi()`` builds, as JSON.

The UI's API client is generated from it (``pnpm --dir web generate:api``), and
CI's ``openapi-diff`` job compares it between a pull request and its base::

    uv run python scripts/openapi_schema.py             # to stdout
    uv run python scripts/openapi_schema.py out.json    # to a file

This is the schema itself, not what ``/api/v1/openapi.json`` serves: the route
adds a ``servers`` entry for the request's path prefix, and the client takes
its base from the UI's prefix instead (``web/src/api/client.ts``).

The app is built from default settings in a throwaway data directory, away from
the developer's ``config.yaml``, ``BOARDTAPE__*`` variables and secrets, so the
output is the same on every machine. Building it opens no database and loads no
plugin: both happen in the app's lifespan, which never runs here.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any


def build_schema() -> dict[str, Any]:
    from boardtape.config import settings as settings_module

    with tempfile.TemporaryDirectory(prefix="boardtape-openapi-") as tmp:
        root = Path(tmp)
        for name in list(os.environ):
            if name.startswith(settings_module.ENV_PREFIX):
                del os.environ[name]
        config = root / "config.yaml"
        config.write_text("", encoding="utf-8")
        secrets = root / "secrets"
        secrets.mkdir()
        os.environ[settings_module.CONFIG_ENV] = str(config)
        os.environ[settings_module.SECRETS_ENV] = str(secrets)
        settings_module.get_settings.cache_clear()

        from boardtape.api.app import create_app

        app = create_app(settings_module.Settings(data_dir=root / "data"))
        return app.openapi()


def main(argv: list[str]) -> int:
    if len(argv) > 2:
        print("usage: openapi_schema.py [OUTPUT]", file=sys.stderr)
        return 2
    text = json.dumps(build_schema(), indent=2, ensure_ascii=False) + "\n"
    if len(argv) == 2:
        out = Path(argv[1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
