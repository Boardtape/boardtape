// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The boot-time settings on the Settings screen, from the real server
// (PRD-0001 CFG-2): each with its value and where it came from.

import { expect, test } from "../harness/fixtures";

test.use({ instanceOptions: { env: { BOARDTAPE__SERVER__ALLOWED_HOSTS: "synthetic.example.test" } } });

test("the boot-time settings are listed with their values and origins", async ({ page, signedIn }) => {
  void signedIn;
  await page.goto("/settings/diagnostics");
  const settings = page.getByRole("table", { name: "Boot-time settings" });
  const hosts = settings.getByRole("row", { name: /server\.allowed_hosts/ });
  await expect(hosts).toContainText("synthetic.example.test");
  await expect(hosts).toContainText("Environment variable");
  // The harness starts it with serve --port, for any free port.
  const port = settings.getByRole("row", { name: /server\.port/ });
  await expect(port).toContainText("Command line");
  await expect(port).toContainText("--port");
  await expect(settings.getByRole("row", { name: /tools\.ffprobe/ })).toContainText("Default");
});
