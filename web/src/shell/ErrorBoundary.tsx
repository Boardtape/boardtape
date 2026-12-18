// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// What the user sees when a page throws while rendering: a plain message and a
// way on, never a blank page or a stack trace. The error goes to the browser's
// console and nowhere else (SEC-6: no telemetry). The shell keeps one around
// each page, keyed by its path, so moving to another page clears it, and one
// around the whole UI.

import { Component, type ErrorInfo, type ReactNode } from "react";

interface Props {
  children: ReactNode;
  // Whether the message is the page's main landmark: around the whole UI, where
  // there is no shell's <main> around it.
  landmark?: boolean;
}

export class ErrorBoundary extends Component<Props, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true };
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error("Boardtape: a page failed to render", error, info.componentStack);
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return this.props.landmark ? (
      <main id="main" className="app">
        <ErrorMessage />
      </main>
    ) : (
      <ErrorMessage />
    );
  }
}

// Not <Page>: it may show where no router is.
export function ErrorMessage() {
  return (
    <div className="page" role="alert">
      <h1 className="page-title">Something went wrong</h1>
      <p>
        This page stopped working because of a fault in Boardtape's interface. Reloading usually helps; if it does
        not, the browser's console says more.
      </p>
      <p>
        <button type="button" onClick={() => window.location.reload()}>
          Reload the page
        </button>
      </p>
    </div>
  );
}
