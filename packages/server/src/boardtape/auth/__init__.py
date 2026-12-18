# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Authentication and the authorize() seam (ADR-0003).

- ``authorize``: ``Actor``, ``Action``, the resources and ``authorize()``
  itself (AUTH-6). Routes reach it through ``boardtape.api.deps.require``.
"""
