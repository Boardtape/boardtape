// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The browser end-to-end tests (PRD-0001's browser checks): the real UI, built
// in web/dist, against a real `boardtape serve` that each test starts with its
// own temporary data directory (harness/fixtures.ts). Every test runs in each
// of the three engines (UI-4), at a desktop width and at 360 pixels (UI-2):
// six projects, named <engine> and <engine>-360. See README.md.

import { defineConfig, devices } from "@playwright/test";

const CI = Boolean(process.env.CI);

// The engines and the desktop browser each stands for. CI runs one engine a
// job: `--project='firefox*'`.
const ENGINES = [
  ["chromium", "Desktop Chrome"],
  ["firefox", "Desktop Firefox"],
  ["webkit", "Desktop Safari"],
] as const;

// The narrowest window every screen must work in (PRD-0001 UI-2), as tall as a
// phone's. A window, not an emulated phone: Firefox has no mobile emulation,
// and the three engines are then measured alike.
const NARROW = { width: 360, height: 780 };

export default defineConfig({
  testDir: "tests",
  fullyParallel: true,
  forbidOnly: CI,
  // A test that passes only on a second try is a bug to fix, not to hide.
  retries: 0,
  workers: CI ? 2 : undefined,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: CI ? [["list"], ["github"], ["html", { open: "never" }]] : [["list"], ["html", { open: "never" }]],
  use: {
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: ENGINES.flatMap(([name, device]) => [
    { name, use: { ...devices[device] } },
    { name: `${name}-360`, use: { ...devices[device], viewport: NARROW } },
  ]),
});
