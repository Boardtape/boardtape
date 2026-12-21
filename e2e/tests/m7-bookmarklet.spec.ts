// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The bookmarklet made in Settings (PRD-0001 CFG-7), used: the link the real
// server makes for an address the operator confirms runs on a tracklist page
// and opens the Ingest screen with the page's tracklist. The page is a
// synthetic one, answered by the test under 1001tracklists' name, which is the
// only name the bookmarklet runs on; nothing reaches the network.
//
// And the same through Home Assistant (HA-11, HA-12; ADR-0023 decisions 22 to
// 24): the link opens Home Assistant's own address and panel path, the export is
// read from that address and leaves it, and one that Home Assistant's sign-in
// dropped is explained. Home Assistant is a stand-in (harness/home-assistant.ts),
// not the real one.

import { mkdir } from "node:fs/promises";
import { join } from "node:path";

import type { BrowserContext, Page } from "@playwright/test";

import { expect, test } from "../harness/fixtures";
import { frameOf, LIGHT, openInHomeAssistant, PANEL, serveHomeAssistant } from "../harness/home-assistant";
import type { Instance } from "../harness/instance";

const TRACKLIST = "https://www.1001tracklists.com/tracklist/synthetic/synthetic-set.html";
const row = (id: number, number: string, cue: string, name: string) =>
  `<div class="tlpItem"><span id="tlp${id}_tracknumber_value">${number}</span><div class="cue">${cue}</div>
   <meta itemprop="name" content="${name}"></div>`;
const PAGE = `<!doctype html><html lang="en"><title>Synthetic</title>
  <div id="tlTab"><meta itemprop="name" content="Synthetic Set"><meta itemprop="author" content="Synthetic DJ"></div>
  ${row(1, "01", "0:00", "Synthetic One - First Tune")}${row(2, "02", "4:30", "Synthetic Two - Second Tune")}
  <iframe data-src="https://www.youtube.com/embed/SyntheticC3"></iframe>
  <script type="application/ld+json">{"embedUrl":"https://www.youtube.com/embed/SyntheticC3"}</script></html>`;

// Ingest previews a tracklist for a library.
async function createLibrary(page: Page, instance: Instance): Promise<void> {
  const root = join(instance.dataDir, "library");
  await mkdir(root);
  const storage = await page.request.post("/api/v1/plugins/instances", {
    data: { kind: "storage", plugin: "local", name: "Synthetic Sets", config: { root } },
  });
  const { id } = (await storage.json()) as { id: number };
  const library = await page.request.post("/api/v1/libraries", { data: { name: "Synthetic Sets", storage_instance_id: id } });
  expect(library.status(), await library.text()).toBe(201);
}

// Clicks the bookmarklet on the tracklist's page, and returns the tab it opens.
// A bookmark runs in the page with the click's activation; a link pressed in the
// page does the same.
async function clickBookmarklet(context: BrowserContext, link: string): Promise<Page> {
  await context.route(TRACKLIST, (route) => route.fulfill({ contentType: "text/html", body: PAGE }));
  const tracklist = await context.newPage();
  await tracklist.goto(TRACKLIST);
  await tracklist.evaluate((href) => {
    const bookmark = document.body.appendChild(document.createElement("a"));
    bookmark.href = href;
    bookmark.textContent = "The bookmark";
  }, link);
  const opened = context.waitForEvent("page");
  await tracklist.getByRole("link", { name: "The bookmark" }).click();
  return opened;
}

test("the bookmarklet made in Settings hands a tracklist page to Ingest", async ({ page, context, instance, signedIn }) => {
  void signedIn;
  await createLibrary(page, instance);

  await page.goto("/settings/bookmarklet");
  // server.base_url is not set, so it starts from the address in use.
  await expect(page.getByLabel("Boardtape's address")).toHaveValue(instance.url);
  await expect(page.getByText(`It will open ${instance.url}/ingest`)).toBeVisible();
  await expect(page.getByText("Only this computer can use this address.")).toBeVisible();

  await page.getByLabel("Boardtape's address").fill(`${instance.url}/boardtape`);
  await page.getByRole("button", { name: "Make bookmarklet" }).click();
  await expect(page.getByLabel("Boardtape's address")).toHaveAccessibleDescription(/no user name, path, query or fragment/);
  await expect(page.getByRole("link", { name: "Send to Boardtape" })).toHaveCount(0);

  await page.getByLabel("Boardtape's address").fill(instance.url);
  await page.getByRole("button", { name: "Make bookmarklet" }).click();
  const link = await page.getByRole("link", { name: "Send to Boardtape" }).getAttribute("href");
  expect(link).toMatch(/^javascript:void%28/);
  await expect(page.getByLabel("The bookmarklet's link")).toHaveValue(link!);

  const ingest = await clickBookmarklet(context, link!);
  await expect(ingest.getByRole("heading", { level: 1, name: "Ingest" })).toBeVisible();
  await expect(ingest.getByText("Second Tune").first()).toBeVisible();
  expect(ingest.url()).toBe(`${instance.url}/ingest`); // the export is out of the address
});

test("inside Home Assistant, the bookmarklet opens Home Assistant's own address, and Ingest reads the export there", async ({
  page,
  context,
  instance,
  signedIn,
}) => {
  void signedIn;
  await createLibrary(page, instance);
  const settings = await openInHomeAssistant(page, "/settings/bookmarklet", LIGHT, { address: true });
  await expect(settings.getByLabel("Home Assistant's address")).toHaveValue(instance.url);
  await expect(settings.getByText(`It will open ${instance.url}${PANEL}/ingest/bookmarklet`)).toBeVisible();
  await expect(settings.getByText("The browser must be signed in to Home Assistant")).toBeVisible();
  await settings.getByRole("button", { name: "Make bookmarklet" }).click();
  const link = await settings.getByRole("link", { name: "Send to Boardtape" }).getAttribute("href");
  expect(link).toContain(encodeURIComponent(JSON.stringify(instance.url + PANEL)));
  expect(link).not.toContain("hassio_ingress");

  await serveHomeAssistant(context, "/", LIGHT, { address: true });
  const tab = await clickBookmarklet(context, link!);
  const ingest = await frameOf(tab);
  await expect(ingest.getByRole("heading", { level: 1, name: "Ingest" })).toBeVisible();
  await expect(ingest.getByText("Second Tune").first()).toBeVisible();
  await expect(ingest.getByText("did not come with the bookmarklet")).toHaveCount(0);
  await expect(tab).toHaveURL(`${instance.url}${PANEL}/ingest`);
});

test("inside Home Assistant, an export its sign-in dropped is explained once, and Back leaves", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  await createLibrary(page, instance);
  await page.goto("/archive");
  const ingest = await openInHomeAssistant(page, "/ingest/bookmarklet", LIGHT, { address: true });
  const notice = ingest.getByRole("status").filter({ hasText: "The tracklist did not come with the bookmarklet." });
  await expect(notice.getByText("its sign-in page dropped the tracklist")).toBeVisible();
  await expect(notice.getByText("Click the bookmarklet again")).toBeVisible();
  await expect(notice.getByText("If the bookmarklet downloaded a file")).toBeVisible();
  await expect(page).toHaveURL(`${instance.url}${PANEL}/ingest`);

  // The bookmarklet's address left no entry behind to be sent on from.
  await page.goBack();
  await expect(page).toHaveURL(`${instance.url}/archive`);

  await page.goForward();
  await expect(page).toHaveURL(`${instance.url}${PANEL}/ingest`);
  const again = await frameOf(page);
  await expect(again.getByRole("heading", { level: 2, name: "Attach a tracklist" })).toBeVisible();
  await expect(again.getByText("did not come with the bookmarklet")).toHaveCount(0);
});
