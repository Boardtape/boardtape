// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A short status, such as a job's: always in words, with a mark whose shape,
// not only its colour, differs by tone (UI-3: status is never colour alone).
// The screens map their own states to a tone; the Activity screen maps a job's.

import type { ReactNode } from "react";

export type Tone = "neutral" | "active" | "success" | "warning" | "failure";

export function StatusBadge({ tone = "neutral", children }: { tone?: Tone; children: ReactNode }) {
  return (
    <span className="status-badge" data-tone={tone}>
      <span className="status-badge-mark" aria-hidden="true" />
      {children}
    </span>
  );
}
