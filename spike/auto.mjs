// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
import { open } from "./browser.mjs";
const { browser, page, version } = await open(process.argv[2], { url: "http://127.0.0.1:8199", path: "/?auto=4" });
await page.waitForTimeout(1000);
const frame = page.frames().find((f) => f.parentFrame());
await frame.click("#start"); await frame.waitForFunction(() => /RESULT|FAILED/.test(document.getElementById("state").textContent), null, { timeout: 50000 });
console.log(process.argv[2], version, (await frame.textContent("#state")).replaceAll('{"to"', '\n  {"to"')); await browser.close();
