# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The stand-in source the browser end-to-end tests install, as a third-party plugin would be.

``harness/stand-in-source.ts`` copies this module into the plugin install
directory of a test's server (``<data_dir>/plugins``, ADR-0015), with a
``.dist-info`` that registers it as the ``fake`` source. It is the SDK's
``FakeSource``: synthetic recordings at ``https://fake.invalid/...``, whose
downloads are generated ``.m4a`` files, so nothing reaches the network. Like a
real source, a download also brings the item's thumbnail, here a small
generated PNG, which the pipeline makes the published cover. All data is
synthetic.
"""

from __future__ import annotations

import io

from PIL import Image

from boardtape_sdk import DownloadedMedia, JobContext, SourceItem
from boardtape_sdk.testing import FakeSource


def _thumbnail() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 36), (40, 90, 200)).save(out, format="PNG")
    return out.getvalue()


class StandInSource(FakeSource):
    """``FakeSource``, whose downloads also bring a thumbnail."""

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        media = await super().download(item, ctx)
        thumbnail = ctx.workdir / f"{item.ref.id}.png"
        thumbnail.write_bytes(_thumbnail())
        return media.model_copy(update={"thumbnail_path": thumbnail})
