// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
const pw = createRequire(new URL("../e2e/package.json", import.meta.url))("@playwright/test");
export const state = JSON.parse(readFileSync(process.env.STATE));
// chrome is the installed Google Chrome; the others are Playwright's builds.
export async function open(engine, { path = "/api/v1/trial/page.html", url = state.url } = {}) {
  const browser = await (engine === "chrome" ? pw.chromium.launch({ channel: "chrome" }) : pw[engine].launch());
  const context = await browser.newContext();
  const [name, value] = state.cookie.split("=");
  await context.addCookies([{ name, value, url, httpOnly: true, sameSite: "Lax" }]);
  const page = await context.newPage();
  page.on("pageerror", (e) => console.log("pageerror", e.message));
  await page.goto(url + path);
  return { browser, context, page, version: browser.version() };
}
export async function begin(target) {
  await target.click("#start");
  await target.waitForFunction(() => window.trial.ready);
  return target.evaluate(() => window.trial.ready);
}
