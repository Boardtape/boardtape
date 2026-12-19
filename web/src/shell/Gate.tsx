// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The pages shown outside the shell, before anyone is signed in: the frame of
// the sign-in and setup pages, and the states where Boardtape cannot say who is
// signed in yet.

import type { ReactNode } from "react";

import type { ErrorResponse } from "../api";
import { ErrorSummary } from "../components/FormField";
import { Page } from "./Page";

export function Gate({ children, busy = false }: { children: ReactNode; busy?: boolean }) {
  return (
    <div className="app gate">
      <header className="gate-header">
        <span className="brand-mark" aria-hidden="true" />
        <p className="gate-wordmark">Boardtape</p>
      </header>
      <main id="main" tabIndex={-1} aria-busy={busy || undefined}>
        {children}
      </main>
    </div>
  );
}

export function Loading() {
  return (
    <Gate busy>
      <p className="gate-loading" role="status">
        Loading Boardtape
      </p>
    </Gate>
  );
}

// The server did not say who is signed in: it is down, or answered something
// this page does not understand.
export function Unavailable({ error, onRetry }: { error: ErrorResponse; onRetry(): void }) {
  return (
    <Gate>
      <Page title="Boardtape is not available">
        <ErrorSummary title={error.message}>{error.hint && <p>{error.hint}</p>}</ErrorSummary>
        <p>
          <button type="button" onClick={onRetry}>
            Try again
          </button>
        </p>
      </Page>
    </Gate>
  );
}

// Inside Home Assistant, Home Assistant's sign-in is the only one (ADR-0023
// decision 13). When the server no longer accepts it, Home Assistant's own
// session has ended, and reloading signs in again through Home Assistant.
export function HomeAssistantSignedOut() {
  return (
    <Gate>
      <Page title="Signed out of Home Assistant">
        <p>Your Home Assistant session has ended, so Boardtape cannot tell who you are.</p>
        <p>
          <button type="button" onClick={() => window.location.reload()}>
            Reload
          </button>
        </p>
      </Page>
    </Gate>
  );
}
