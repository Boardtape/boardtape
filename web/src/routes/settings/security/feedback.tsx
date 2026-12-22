// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What the security section's forms say back: the status line (see said.ts),
// and a refusal that names no field. Shared by SecuritySection.tsx and OwnPort.tsx.

import type { ErrorResponse } from "../../../api/schema";
import { ErrorSummary } from "../../../components/FormField";

export function Said({ children }: { children: string }) {
  return (
    <p className="settings-said" role="status">
      {children}
    </p>
  );
}

export function Refusal({ error }: { error: ErrorResponse }) {
  return <ErrorSummary title={error.message}>{error.hint && <p>{error.hint}</p>}</ErrorSummary>;
}
