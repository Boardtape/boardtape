# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Authentication and the authorize() seam (ADR-0003).

- ``authorize``: ``Actor``, ``Action``, the resources and ``authorize()``
  itself (AUTH-6). Routes reach it through ``boardtape.api.deps.require``.
- ``passwords``: the password rules of AUTH-2, and Argon2id hashing (AUTH-1).
- ``sessions``: server-side sessions in the ``sessions`` table, and the
  session cookie (AUTH-4, AUTH-5).
- ``throttle``: slowing repeated failed sign-ins (AUTH-3).
- ``keys``: API keys, stored as hashes, and their actor source (AUTH-7).
- ``audit``: the audit log writer (AUTH-8).
- ``setup``: first-run setup: the one-time setup token, whether an
  administrator exists yet, and the host rule (SETUP-1 to SETUP-5).
- ``home_assistant``: Home Assistant's sign-in on Ingress requests: the
  administrators-only rule and one Boardtape user per Home Assistant user
  (HA-8, PD-11, PD-12, ADR-0023).
"""
