// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// UI-1 (PRD-0001) as a browser draws it, standalone, in light and in dark: on
// every main screen each colour is one of DESIGN.md's, corners are square and
// nothing casts a shadow; Broadcast Cobalt appears only where DESIGN.md puts
// it, and status colours only on status marks, error and warning frames; text
// is in Overused Grotesk or Commit Mono, which Boardtape serves itself. Inside
// Home Assistant the UI follows HA-7 instead, which ui3-ha7-targets-and-theme
// checks. All data is synthetic.

import { readFileSync } from "node:fs";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

import type { Locator } from "@playwright/test";

import { fillArchive, PUBLISHED_WITHIN_MS, type FilledArchive } from "../harness/archive";
import { expect, FAKE_JOBS_ENV, test } from "../harness/fixtures";
import { designFindings, lowControlContrast, narrowCaptions, sameColour, type DesignRules } from "../harness/measure";
import { installStandInSource } from "../harness/stand-in-source";

test.use({ instanceOptions: { env: FAKE_JOBS_ENV, prepare: installStandInSource } });
test.setTimeout(PUBLISHED_WITHIN_MS + 120_000);

// DESIGN.md's colours, from its front matter: the palette the UI draws from.
const DESIGN = readFileSync(fileURLToPath(new URL("../../DESIGN.md", import.meta.url)), "utf8");
const COLOURS = Object.fromEntries(
  [...DESIGN.split("\n---")[0].matchAll(/^ {2}([a-z-]+): "(oklch\([^)]*\))"$/gm)].map((m) => [m[1], m[2]]),
);

const RULES: DesignRules = {
  palette: Object.values(COLOURS),
  // DESIGN.md's Broadcast Cobalt: primary buttons, the active navigation bar,
  // lit meter segments, the running status mark, focus, the brand mark; the
  // skip link is shown only with the focus.
  accent: [
    "button.primary",
    'nav [aria-current="page"]',
    ".meter-segment[data-lit]",
    '.status-badge[data-tone="active"] .status-badge-mark',
    ":focus-visible",
    ".brand-mark",
    ".skip-link",
  ].join(", "),
  // Status colours, always beside their words: status marks, error and warning
  // frames and their text, an invalid field, a destructive button.
  status: [
    ".status-badge, .status-badge *",
    ".error-summary, .error-summary *",
    ".field-error, .field-error *",
    ".field[data-invalid] :is(input, select, textarea)",
    ".archive-problem, .activity-notice, .bookmarklet-warning, .editor-saved",
    "button.danger",
  ].join(", "),
};

type Screen = [path: `/${string}`, settled: string];

function screens({ libraryId, performanceId, waitingJobId, playerId }: FilledArchive): Screen[] {
  return [
    ["/add", "Or paste the tracklist"],
    ["/activity", "Waits for"],
    [`/activity/${waitingJobId}`, "Waits for"],
    ["/archive", "Published"],
    ["/archive/subscriptions", "No subscriptions yet"],
    [`/archive/${performanceId}`, "Latest jobs"],
    [`/archive/${performanceId}/editor`, "Chapter plan"],
    ["/settings/libraries", "{performer}/{date}"],
    [`/settings/libraries/${libraryId}`, "checked only when you ask"],
    [`/settings/players/${playerId}`, "library sources could not be listed"],
    ["/settings/diagnostics", "Copy the report"],
    ["/settings/plugins", "Installed plugins"],
    ["/settings/bookmarklet", "Make bookmarklet"],
    ["/settings/security", "Audit log, newest first"],
  ];
}

test("standalone, every screen draws from DESIGN.md's palette, square and flat, in its two fonts", async ({
  page,
  instance,
  fakeJobs,
}) => {
  expect(Object.keys(COLOURS).length, "DESIGN.md's colours are read").toBeGreaterThan(20);
  const filled = await fillArchive(page.request, instance, fakeJobs);
  const origin = new URL(instance.url).origin;
  const fonts: string[] = [];
  page.on("request", (request) => {
    if (request.resourceType() === "font") fonts.push(request.url());
  });

  const findings: string[] = [];
  for (const [scheme, canvas, ink] of [
    ["light", "dot-matrix-putty", "graphite-olive-ink"],
    ["dark", "matte-rack-bay", "hardware-silkscreen-ink"],
  ] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    for (const [path, text] of screens(filled)) {
      await page.goto(path);
      await page.getByText(text).first().waitFor();
      await page.evaluate(() => document.fonts.ready.then(() => undefined));
      for (const finding of await designFindings(page, RULES)) findings.push(`${scheme} ${path}: ${finding}`);
      // A button's edge is 3:1 against the page (UI-3, #452).
      for (const finding of await lowControlContrast(page)) findings.push(`${scheme} ${path}: ${finding}`);
      // A table's caption spans its table, also where its rows stack (#453).
      for (const finding of await narrowCaptions(page)) findings.push(`${scheme} ${path}: ${finding}`);
    }
    // The page's own surface and text are the scheme's canvas and ink.
    const drawn = await page.evaluate(() => {
      const style = getComputedStyle(document.body);
      return { canvas: style.backgroundColor, ink: style.color };
    });
    const same = await sameColour(page, drawn.canvas, COLOURS[canvas]);
    expect(same, `${scheme}: the page's background is ${canvas}`).toBe(true);
    const inked = await sameColour(page, drawn.ink, COLOURS[ink]);
    expect(inked, `${scheme}: the page's text is ${ink}`).toBe(true);
  }
  expect(findings).toEqual([]);

  // Both faces were used and loaded, from Boardtape itself.
  const loaded = await page.evaluate(() =>
    [...document.fonts]
      .filter((face) => face.status === "loaded")
      .map((face) => face.family.replace(/^["']|["']$/g, "")),
  );
  expect(new Set(loaded)).toEqual(new Set(["Overused Grotesk", "Commit Mono"]));
  expect(fonts.length).toBeGreaterThan(0);
  expect(fonts.filter((address) => new URL(address).origin !== origin)).toEqual([]);
  // Timecodes are in the mono face; the rest in the sans.
  await page.goto(`/archive/${filled.performanceId}`);
  await expect(page.locator("td.tc").first()).toBeVisible();
  const families = await page.evaluate(() => ({
    body: getComputedStyle(document.body).fontFamily.split(",")[0].trim(),
    timecode: getComputedStyle(document.querySelector("td.tc")!).fontFamily.split(",")[0].trim(),
  }));
  expect(families.body.replace(/"/g, "")).toBe("Overused Grotesk");
  expect(families.timecode.replace(/"/g, "")).toBe("Commit Mono");
});

test("the focus ring is Broadcast Cobalt, and the accent marks the open screen", async ({ page, signedIn }) => {
  void signedIn;
  for (const [scheme, cobalt] of [
    ["light", "broadcast-cobalt"],
    ["dark", "cobalt-on-hardware"],
  ] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    await page.goto("/archive");
    await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();
    // The keyboard's focus, on the first control after the skip link.
    await page.keyboard.press("Tab");
    await page.keyboard.press("Tab");
    const ring = await page.evaluate(() => {
      const el = document.activeElement as HTMLElement;
      const style = getComputedStyle(el);
      return {
        visible: el.matches(":focus-visible"),
        style: style.outlineStyle,
        width: parseFloat(style.outlineWidth),
        colour: style.outlineColor,
      };
    });
    expect(ring.visible).toBe(true);
    expect(ring.style).not.toBe("none");
    expect(ring.width).toBeGreaterThanOrEqual(2);
    const open = await page.evaluate(
      () => getComputedStyle(document.querySelector('nav [aria-current="page"]')!).borderBottomColor,
    );
    for (const [what, value] of [
      ["the focus ring", ring.colour],
      ["the open screen's bar", open],
    ] as const) {
      const same = await sameColour(page, value, COLOURS[cobalt]);
      expect(same, `${scheme}: ${what} is ${cobalt}`).toBe(true);
    }
  }
});

test("a framed notice is a sheet with a full border, and an invalid list has the error's border", async ({
  page,
  instance,
  signedIn,
}) => {
  void signedIn;
  const sheet = async (element: Locator, what: string) => {
    await expect(element, what).toHaveCSS("border-width", "2px");
    const background = await element.evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(await sameColour(page, background, COLOURS["bright-index-sheet"]), `${what} is on a sheet`).toBe(true);
  };
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/settings/bookmarklet");
  await sheet(page.getByRole("paragraph").filter({ hasText: "Only this computer can use this address." }), "the warning");

  await page.goto("/settings/security");
  await page.getByLabel("Name of a new key").fill("Synthetic script");
  await page.getByRole("button", { name: "Create key" }).click();
  await sheet(page.getByRole("region", { name: "Copy the new key Synthetic script now" }), "the new key");

  // The state a refused form puts a list's field in, whatever refused it.
  // A storage that is set up already makes the new library's storage a choice.
  const folder = join(instance.dataDir, "library");
  await mkdir(folder);
  const made = await page.request.post("/api/v1/plugins/instances", {
    data: { kind: "storage", plugin: "local", name: "Synthetic Sets", config: { root: folder } },
  });
  expect(made.status(), await made.text()).toBe(201);
  await page.goto("/settings/libraries/new");
  const storage = page.getByLabel("Storage", { exact: true });
  await expect(storage).toHaveCSS("border-width", "1px");
  await storage.evaluate((el) => el.closest(".field")!.setAttribute("data-invalid", ""));
  await expect(storage).toHaveCSS("border-width", "2px");
});
