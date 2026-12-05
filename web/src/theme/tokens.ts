// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

/** Token names mirrored from tokens.css for use in TS (charts, canvas). */
export const tokens = {
  ink: "var(--bt-ink)",
  paper: "var(--bt-paper)",
  muted: "var(--bt-muted)",
  rule: "var(--bt-rule)",
  tape: "var(--bt-tape)",
  onTape: "var(--bt-on-tape)",
  tapeEdge: "var(--bt-tape-edge)",
  fontSans: "var(--bt-font-sans)",
  fontMono: "var(--bt-font-mono)",
} as const;

export const TAPE_HEX = "#f2c230";
