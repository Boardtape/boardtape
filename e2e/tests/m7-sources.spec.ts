// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Settings, Sources (PRD-0001 CFG-8, CFG-9, CFG-11, SEC-7) on the real server:
// a fresh install's YouTube source says what it downloads with and that the
// PO-token sidecar does not answer; cookies are taken only once the notice is
// accepted and are never sent back; and a refused option says why, beside its
// field. Nothing here reaches a network: the sidecar's address is a closed port
// on this computer.

import { expect, test } from "../harness/fixtures";

// Port 9, discard: nothing listens there.
test.use({ instanceOptions: { env: { BOARDTAPE__YOUTUBE__POT_BASE_URL: "http://127.0.0.1:9" } } });

const VALUE = "synthetic-cookie-value-0001";
const file = (text: string) => ({ name: "cookies.txt", mimeType: "text/plain", buffer: Buffer.from(text) });
const COOKIES = `# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSYNTHETIC\t${VALUE}\n`;

test("the YouTube source shows what it downloads with, and takes cookies behind their notice", async ({
  page,
  signedIn,
}) => {
  void signedIn;
  const received: string[] = [];
  page.on("response", async (response) => {
    if (response.url().includes("/api/")) received.push(await response.text().catch(() => ""));
  });
  await page.goto("/settings/sources");
  const parts = page.getByRole("table", { name: "What it downloads with" });
  const sidecar = parts.getByRole("row").filter({ hasText: "PO-token sidecar" });
  await expect(sidecar.getByText("Warning")).toBeVisible();
  await expect(sidecar).toContainText("http://127.0.0.1:9");
  await expect(sidecar).toContainText("docker compose --profile youtube up -d");
  const cookies = parts.getByRole("row").filter({ hasText: "Cookies" });
  await expect(cookies.getByText("Not configured")).toBeVisible();
  await expect(page.getByText("Default when empty: http://127.0.0.1:9")).toBeVisible();

  // The notice comes first.
  const chooser = page.getByLabel("Cookies file", { exact: true });
  await expect(chooser).toBeDisabled();
  await expect(page.getByText("Cookies grant access as your account")).toBeVisible();
  await page.getByLabel("I have read this notice about cookies and accept it").check();

  // A file that is not cookies, and an option that runs a program, are refused
  // beside their fields, and nothing is saved.
  await chooser.setInputFiles(file("not cookies\n"));
  const options = page.getByLabel("Extra yt-dlp options");
  await options.fill("--exec\ntrue");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.locator(".field-error", { hasText: "--exec" })).toBeVisible();
  await expect(cookies.getByText("Not configured")).toBeVisible();

  await expect(page.locator(".field-error", { hasText: "line 1 is not a cookie" })).toBeVisible();
  await options.fill("");
  await chooser.setInputFiles(file(COOKIES));
  await page.getByRole("button", { name: "Save" }).click();
  await expect(cookies.getByText("Configured", { exact: true })).toBeVisible();

  await expect(chooser).toHaveValue("");

  // Kept over a reload, and never sent back.
  await page.reload();
  await expect(cookies.getByText("Configured", { exact: true })).toBeVisible();
  await expect(page.getByText("A value is saved, and is never shown.").first()).toBeVisible();
  expect(received.length).toBeGreaterThan(0);
  expect(received.join("\n")).not.toContain(VALUE);
});
