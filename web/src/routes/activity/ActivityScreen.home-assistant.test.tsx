// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, expect, test } from "vitest";

import { App } from "../../App";
import { url } from "../../lib/prefix";
import { byText, render, servePage, settle, unmount, violations } from "../../test/dom";
import { mockServer } from "../../test/mock-server";
import { StreamEnvironmentContext } from "./environment";
import { FakeStreamEnvironment, job, jobServer } from "./test-support";

// Inside Home Assistant, the end of its session (ADR-0023 decision 21; HA-8):
// a snapshot refused with 401 or 403 stops the retries, and the screen says
// the Home Assistant session has ended and offers to reload, keeping the last
// known state in view. The page is served under the Ingress path; nothing
// here needs Home Assistant's own page.

const INGRESS = "/api/hassio_ingress/Synthetic_Token-0123";

beforeAll(() => servePage(INGRESS));
afterEach(() => unmount());

test.each([401, 403])("a %i stops the stream and says the Home Assistant session has ended", async (status) => {
  const env = new FakeStreamEnvironment();
  const session = mockServer({ prefix: INGRESS, homeAssistantUser: "Synthetic Home Assistant User" });
  const server = jobServer([job(1, { status: "running" })], session.fetch, INGRESS);
  window.history.replaceState(null, "", url("/activity"));
  await render(
    <StreamEnvironmentContext.Provider value={() => env}>
      <App fetch={server.fetch} />
    </StreamEnvironmentContext.Provider>,
  );
  expect(env.latest.url).toBe(`${INGRESS}/api/v1/events`);
  env.latest.ready();
  await settle();
  expect(document.querySelector(".activity-list")?.textContent).toContain("Running");

  // Home Assistant signed the user out; the Supervisor refuses what comes next.
  server.refuse = status;
  env.latest.fail();
  await settle();
  const alert = document.querySelector('.activity-notice[role="alert"]')!;
  expect(alert.textContent).toContain("Your Home Assistant session has ended.");
  expect(byText("button", "Reload the page")).toBeDefined();
  expect(document.querySelector(".activity-list")?.textContent).toContain("Running");
  expect(env.openSources).toEqual([]);
  env.advance(10 * 60_000);
  expect(env.sources).toHaveLength(1);
  expect(await violations()).toEqual([]);
});
