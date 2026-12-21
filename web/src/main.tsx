// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import { takeHandoffOnLoad } from "./lib/handoff";
// The brand's tokens (a pinned copy of boardtape.org's), the app's tokens on
// them, the shared styles, then the Home Assistant layer (ADR-0025, ADR-0026).
import "./theme/brand/site-tokens.css";
import "./theme/tokens.css";
import "./styles.css";
import "./theme/home-assistant.css";

// index.html already cut the link back to the bookmarklet's page, from
// cut-opener.js, before this bundle loaded. Again here in case it didn't load.
window.opener = null;

// The bookmarklet's hand-off, taken out of the address before anything else
// runs, and kept for the Ingest screen, so that signing in first loses
// nothing (ADR-0004, ING-6).
takeHandoffOnLoad();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
