// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The boot-time settings on the Settings screen, from the real server
// (PRD-0001 CFG-2): each with its value and where it came from. Inside Home
// Assistant, where the user can set no environment variable or config.yaml
// (HA-2), the lead names the app's Configuration tab instead (#404). Home
// Assistant is a stand-in (harness/home-assistant.ts), not the real one.

import { expect, test } from "../harness/fixtures";
import { LIGHT, openInHomeAssistant } from "../harness/home-assistant";

const LEAD = /^What this server started with\./;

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
  await expect(page.getByText(LEAD)).toContainText("set the environment variable, a Docker secret");
});

test("inside Home Assistant, the lead names the app's Configuration tab", async ({ page, signedIn }) => {
  void signedIn;
  const frame = await openInHomeAssistant(page, "/settings/diagnostics", LIGHT, { address: true });
  await expect(frame.getByRole("table", { name: "Boot-time settings" })).toBeVisible();
  const lead = frame.getByText(LEAD);
  await expect(lead).toContainText("Inside Home Assistant the Boardtape app sets these settings.");
  await expect(lead).toContainText("Boardtape's own port and the host names for it");
  await expect(lead).not.toContainText("environment variable");
});
