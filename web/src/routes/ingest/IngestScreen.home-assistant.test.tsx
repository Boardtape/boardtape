// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, expect, test } from "vitest";

import { App } from "../../App";
import { url } from "../../lib/prefix";
import { byText, click, field, render, servePage, settle, type, unmount } from "../../test/dom";
import { mockServer } from "../../test/mock-server";
import { RECOGNISE_DELAY_MS } from "./IngestScreen";
import { ingestServer, ITEM_URL, library } from "./test-support";

// Inside Home Assistant, the end of its session under the Ingest screen (HA-8,
// #506): a request refused with 401 is said by the frame, which offers to
// reload, and what was typed stays. The page is served under the Ingress path;
// nothing here needs Home Assistant's own page.

const INGRESS = "/api/hassio_ingress/Synthetic_Token-0123";

beforeAll(() => servePage(INGRESS));
beforeEach(() => window.sessionStorage.clear());
afterEach(() => unmount());

test("a preview refused because the session ended says so, and keeps the address", async () => {
  const session = mockServer({ prefix: INGRESS, homeAssistantUser: "Synthetic Home Assistant User" });
  const server = ingestServer({ libraries: [library(1)], fallback: session.fetch, prefix: INGRESS });
  window.history.replaceState(null, "", url("/ingest"));
  await render(<App fetch={server.fetch} />);

  await type(field("Address"), ITEM_URL);
  await new Promise((resolve) => setTimeout(resolve, RECOGNISE_DELAY_MS + 25));
  await settle();
  // Home Assistant signed the user out; the Supervisor refuses what comes next.
  server.refuse = 401;
  await click(byText("button", "Preview"));
  await settle();

  // The frame says it, once; the screen itself has nothing to add.
  const alerts = [...document.querySelectorAll('[role="alert"]')];
  expect(alerts.map((a) => a.className)).toEqual(["session-ended"]);
  expect(alerts[0]!.textContent).toContain("Your Home Assistant session has ended.");
  expect(byText("button", "Reload the page")).toBeDefined();
  expect(field("Address").value).toBe(ITEM_URL);
});
