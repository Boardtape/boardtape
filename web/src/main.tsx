// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import type { Fetch } from "./session/http";
import "./theme/tokens.css";
import "./styles.css";

// index.html already cut the link back to the bookmarklet's page, from
// cut-opener.js, before this bundle loaded. Again here in case it didn't load.
window.opener = null;

// `VITE_BOARDTAPE_MOCK=1 pnpm dev` answers the setup and sign-in routes from an
// in-memory stand-in until the server has them (session/mock-server.ts). The
// setup token is "synthetic-setup-token". A production build has no such
// branch: import.meta.env.DEV is false there, and the module is left out.
async function devFetch(): Promise<Fetch | undefined> {
  if (import.meta.env.DEV && import.meta.env.VITE_BOARDTAPE_MOCK === "1") {
    const { mockServer } = await import("./session/mock-server");
    return mockServer().fetch;
  }
  return undefined;
}

void devFetch().then((fetch) =>
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <App fetch={fetch} />
    </StrictMode>,
  ),
);
