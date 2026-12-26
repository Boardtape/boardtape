// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// For the frame's tests: a form that holds the guard for unsaved edits, in the
// frame as App.tsx puts it together. Never part of a build.

import { useState, type ReactNode } from "react";

import { useUnsavedChanges } from "../router/context";
import { RouterProvider } from "../router/router";
import { FetchContext, type Fetch } from "../session/http";
import { SessionProvider } from "../session/session";
import { ThemeProvider } from "../theme/theme";
import { Page } from "./Page";
import { Shell } from "./Shell";

function Form() {
  const [title, setTitle] = useState("");
  useUnsavedChanges(title !== "");
  return (
    <>
      <label htmlFor="title">Title</label>
      <input id="title" value={title} onChange={(event) => setTitle(event.target.value)} />
    </>
  );
}

function Screen({ children }: { children?: ReactNode }) {
  const [open, setOpen] = useState(true);
  return (
    <Page title="Synthetic form">
      {open && <Form />}
      <button type="button" onClick={() => setOpen(false)}>
        Cancel
      </button>
      {children}
    </Page>
  );
}

export function FormInShell({ fetch, children }: { fetch: Fetch; children?: ReactNode }) {
  return (
    <FetchContext.Provider value={fetch}>
      <ThemeProvider>
        <RouterProvider>
          <SessionProvider>
            <Shell>
              <Screen>{children}</Screen>
            </Shell>
          </SessionProvider>
        </RouterProvider>
      </ThemeProvider>
    </FetchContext.Provider>
  );
}
