// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The bookmarklet's fallbacks on the Ingest screen (work package 5.5, ING-7,
// ADR-0004), through the real UI against a real server. When the bookmarklet
// cannot hand the tracklist over in the address, it downloads the export and
// points its tab at <base>/ingest#paste=<reason>. For each reason it names,
// and for one it does not, the screen takes the fragment out of the address,
// says in plain words what happened, and points at the downloaded file first
// and the paste box second. The downloaded file then gives the same preview
// as the primary route (S3), and asks for the performance when the export
// names none (ING-9). All data is synthetic.

import { mkdir } from "node:fs/promises";
import { join } from "node:path";

import { expect, test } from "../harness/fixtures";

const REASONS: [string, string][] = [
  ["popup-blocked", "Your browser blocked the tab the bookmarklet tried to open"],
  ["tab-closed", "The tab the bookmarklet opened was closed before the tracklist could be handed over."],
  ["no-compression", "This browser cannot pack the tracklist small enough to hand it over in the address."],
  ["too-long", "The tracklist is too long to hand over in the address."],
  ["error", "Something went wrong in the bookmarklet as it handed the tracklist over."],
  ["something-new", "The bookmarklet could not hand the tracklist over."],
];

// What the bookmarklet downloads when it names no recording: tracklist.json.
const DOWNLOADED = {
  schema: "boardtape.tracklist/1",
  media: [],
  set_title: "Synthetic Artist - Warm-up Set",
  dj: "Synthetic DJ",
  tracks: [
    { row: 0, number: "01", is_with: false, artist: "Synthetic One", title: "First Tune", label: null, timestamp: "0:00" },
    { row: 1, number: "w/", is_with: true, artist: "Synthetic Two", title: "Over It", label: null, timestamp: null },
    { row: 2, number: "02", is_with: false, artist: "Synthetic Three", title: "Second Tune", label: null, timestamp: "0:04" },
  ],
};

test("each #paste= reason is explained, the downloaded file first, and the file gives the preview", async ({ page, instance, signedIn }) => {
  void signedIn;
  const folder = join(instance.dataDir, "library");
  await mkdir(folder);
  const storage = await page.request.post("/api/v1/plugins/instances", {
    data: { kind: "storage", plugin: "local", name: "Synthetic Sets", config: { root: folder } },
  });
  expect(storage.status(), await storage.text()).toBe(201);
  const library = await page.request.post("/api/v1/libraries", {
    data: { name: "Synthetic Sets", storage_instance_id: ((await storage.json()) as { id: number }).id },
  });
  expect(library.status(), await library.text()).toBe(201);

  for (const [reason, why] of REASONS) {
    await page.goto(`/ingest#paste=${reason}`);
    await expect(page.getByRole("heading", { level: 1, name: "Ingest" })).toBeVisible();
    const notice = page.getByRole("status").filter({ hasText: "The tracklist did not come with the bookmarklet." });
    await expect(notice.getByText(why)).toBeVisible();
    await expect(notice.getByText("Use the file it downloaded:")).toBeVisible();
    await expect(notice.getByText("paste it in the box below instead")).toBeVisible();
    await expect(notice.getByText("click the bookmarklet again")).toHaveCount(reason === "popup-blocked" ? 1 : 0);
    const said = (await notice.textContent()) ?? "";
    expect(said.indexOf("Use the file it downloaded")).toBeLessThan(said.indexOf("paste it in the box below"));
    // Consumed and cleared, as the export itself is (ING-6).
    await expect.poll(() => page.evaluate(() => window.location.hash)).toBe("");
  }

  // The downloaded file, chosen: its preview, which asks for the performance.
  await page.getByLabel("Tracklist file").setInputFiles({
    name: "tracklist.json",
    mimeType: "application/json",
    buffer: Buffer.from(JSON.stringify(DOWNLOADED)),
  });
  const preview = page.getByRole("region", { name: "The tracklist" });
  await expect(preview.getByText("tracklist.json, from a file.")).toBeVisible();
  await expect(preview.getByRole("cell", { name: "Second Tune" })).toBeVisible();
  await expect(preview.getByText("Merged into chapter 1: played with the row before")).toBeVisible();
  await expect(preview.getByText("The tracklist does not say which recording it is for.")).toBeVisible();
  await expect(preview.getByRole("button", { name: "Attach the tracklist" })).toBeDisabled();
  await expect(preview.getByLabel("Find a performance")).toBeVisible();
  await expect(preview.getByLabel("Or the address of its recording")).toBeVisible();

  // The same file, dropped on the other half of the page, as the notice says it can be (#510).
  await preview.getByRole("button", { name: "Discard" }).click();
  await expect(preview).toHaveCount(0);
  const carried = await page.evaluateHandle((content) => {
    const data = new DataTransfer();
    data.items.add(new File([content], "dropped.json", { type: "application/json" }));
    return data;
  }, JSON.stringify(DOWNLOADED));
  const elsewhere = page.getByRole("heading", { name: "Add from an address" });
  await elsewhere.dispatchEvent("dragover", { dataTransfer: carried });
  await elsewhere.dispatchEvent("drop", { dataTransfer: carried });
  await expect(preview.getByText("dropped.json, from a file.")).toBeVisible();
  await expect(preview.getByRole("cell", { name: "Second Tune" })).toBeVisible();

  // What the bookmarklet copied, pasted: the same preview.
  await preview.getByRole("button", { name: "Discard" }).click();
  await page.getByLabel("Or paste the tracklist").fill(JSON.stringify(DOWNLOADED));
  await page.getByRole("button", { name: "Read the pasted tracklist" }).click();
  await expect(page.getByRole("region", { name: "The tracklist" }).getByText("A tracklist pasted.")).toBeVisible();
  await expect(page.getByRole("region", { name: "The tracklist" }).getByRole("cell", { name: "First Tune" })).toBeVisible();
});
