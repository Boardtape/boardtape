// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// UI-3 and HA-7 as a browser draws them: every pointer target is at least 44 by
// 44 CSS pixels, standalone and inside Home Assistant, at desktop and phone
// widths; and inside Home Assistant every text meets WCAG AA in its default
// light and dark themes and in themes whose secondary text does not, while the
// surfaces, tables, tabs and fields have Home Assistant's measurements. Home
// Assistant is a stand-in (harness/home-assistant.ts), not the real one.

import type { Frame, Locator, Page } from "@playwright/test";

import { fillArchive, PUBLISHED_WITHIN_MS, type FilledArchive } from "../harness/archive";
import { expect, FAKE_JOBS_ENV, test } from "../harness/fixtures";
import {
  DARK,
  DIM_SECONDARY_DARK,
  LIGHT,
  openInHomeAssistant,
  PALE_SECONDARY_LIGHT,
  type HomeAssistantTheme,
} from "../harness/home-assistant";
import { lowContrast, lowControlContrast, narrowCaptions, selectCaret, smallTargets, textContrast } from "../harness/measure";
import { openIngest } from "../harness/shell";
import { installStandInSource, STAND_IN } from "../harness/stand-in-source";

test.use({ instanceOptions: { env: FAKE_JOBS_ENV, prepare: installStandInSource } });
// Each test fills an archive, which waits up to PUBLISHED_WITHIN_MS for its set to
// be published, then has a minute for its screens: the longest uses half of it
// at six workers (#444).
test.setTimeout(PUBLISHED_WITHIN_MS + 60_000);

const DESKTOP = { width: 1184, height: 900 }; // 1440 less Home Assistant's sidebar
const PHONE = { width: 360, height: 800 };

type Screen = [path: `/${string}`, settled: string];

// Each screen, and a text that is there once it has loaded.
function screens({ libraryId, performanceId, waitingJobId, playerId }: FilledArchive): Screen[] {
  return [
    ["/ingest", "Or paste the tracklist"],
    [`/ingest/attach/${performanceId}`, "Or paste the tracklist"],
    ["/ingest/bookmarklet", "Or paste the tracklist"],
    ["/activity", "Waits for"],
    [`/activity/${waitingJobId}`, "Waits for"],
    ["/archive", "Published"],
    [`/archive/${performanceId}`, "Latest jobs"],
    [`/archive/${performanceId}/editor`, "Chapter plan"],
    ["/settings/subscriptions", "No subscriptions yet"],
    ["/settings/libraries", "{performer}/{date}"],
    ["/settings/libraries/new", "For example"],
    [`/settings/libraries/${libraryId}`, "checked only when you ask"],
    ["/settings/players", "Choose a library source"],
    ["/settings/players/new/music_assistant", "Add Music Assistant"],
    [`/settings/players/${playerId}`, "library sources could not be listed"],
    ["/settings/diagnostics", "Copy the report"],
    ["/settings/sources", "PO-token sidecar address"],
    ["/settings/plugins", "Installed plugins"],
    ["/settings/bookmarklet", "Make bookmarklet"],
    ["/settings/security", "Audit log, newest first"],
    ["/settings/plugins/new/player/webhook", "Set up webhook"],
    ["/settings/plugins/new/source/youtube", "Set up youtube"],
  ];
}

async function settled(where: Page | Frame, text: string): Promise<void> {
  await where.getByText(text).first().waitFor();
  await where.evaluate(() => document.fonts.ready.then(() => undefined));
}

const sideways = (where: Page | Frame) =>
  where.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

test("standalone, every pointer target is at least 44 by 44 pixels", async ({ page, instance, fakeJobs }) => {
  const filled = await fillArchive(page.request, instance, fakeJobs);
  const small: Record<string, string[]> = {};
  for (const size of [DESKTOP, PHONE]) {
    await page.setViewportSize(size);
    for (const [path, text] of screens(filled)) {
      await page.goto(path);
      await settled(page, text);
      const found = await smallTargets(page);
      if (found.length > 0) small[`${path} at ${size.width}`] = found;
      expect.soft(await sideways(page), `${path} at ${size.width} scrolls sideways`).toBe(0);
    }
  }

  // A select's caret stands as far from its edge as its text does.
  await page.goto("/archive");
  await settled(page, "Published");
  for (const select of await page.getByRole("combobox").all()) {
    const { gap, width } = await selectCaret(select);
    expect.soft(gap, "the caret's distance from the right border").toBeGreaterThanOrEqual(8 - 1.5);
    expect.soft(width, "the caret's width").toBeGreaterThan(5);
  }

  // What Ingest shows on the way: the preview, and what adding it did.
  await openIngest(page);
  await page.getByLabel("Address", { exact: true }).fill(STAND_IN.closingSet.url);
  await page.getByRole("button", { name: "Preview" }).click();
  const preview = page.getByRole("region", { name: "Preview" });
  await expect(preview.getByText("Already, as")).toBeVisible();
  small["the preview"] = await smallTargets(page);
  await preview.getByRole("button", { name: "Add to Synthetic Sets" }).click();
  await expect(page.getByRole("region", { name: "Added" })).toBeVisible();
  small["the result"] = await smallTargets(page);

  // The bookmarklet, once it is made.
  await page.goto("/settings/bookmarklet");
  await page.getByRole("button", { name: "Make bookmarklet" }).click();
  await settled(page, "Install the bookmarklet");
  small["the bookmarklet"] = await smallTargets(page);
  expect.soft(await sideways(page), "the bookmarklet scrolls sideways").toBe(0);
  expect(small).toEqual({ "the preview": [], "the result": [], "the bookmarklet": [] });
});

// What the screens show inside Home Assistant in one theme at one width: the
// texts and buttons below WCAG AA, whether a screen scrolls sideways, and in
// the default light theme, whose colours change no size, the small targets
// and the narrow table captions. Each is a record of what was found, by
// screen, which a test expects to be empty.
type Findings = { low: Record<string, string[]>; small: Record<string, string[]>; narrow: Record<string, string[]> };

async function visit(
  page: Page,
  filled: FilledArchive,
  found: Findings,
  name: string,
  theme: HomeAssistantTheme,
  size: typeof PHONE,
): Promise<void> {
  await page.setViewportSize(size);
  for (const [path, text] of screens(filled)) {
    const frame = await openInHomeAssistant(page, path, theme);
    await settled(frame, text);
    const where = `${path}, ${name}, at ${size.width}`;
    const contrast = [...(await lowContrast(frame)), ...(await lowControlContrast(frame))];
    if (contrast.length > 0) found.low[where] = contrast;
    expect.soft(await sideways(frame), `${where} scrolls sideways`).toBe(0);
    if (theme !== LIGHT) continue;
    const targets = await smallTargets(frame);
    if (targets.length > 0) found.small[where] = targets;
    const captions = await narrowCaptions(frame);
    if (captions.length > 0) found.narrow[where] = captions;
  }
}

const nothing = (): Findings => ({ low: {}, small: {}, narrow: {} });

function expectNothing(found: Findings): void {
  expect.soft(found.small, "targets under 44 by 44 pixels").toEqual({});
  expect.soft(found.low, "texts and buttons below WCAG AA").toEqual({});
  expect.soft(found.narrow, "a table's caption spans its table (#453)").toEqual({});
}

// HA-7 inside Home Assistant is four tests, each with an archive of its own,
// so that each has its own time limit and they can run side by side (#444).
// Together they check what one test did before.

test("inside Home Assistant's default light theme, targets, contrast and captions hold at desktop and phone widths", async ({
  page,
  instance,
  fakeJobs,
}) => {
  const filled = await fillArchive(page.request, instance, fakeJobs);
  const found = nothing();
  await visit(page, filled, found, "default light", LIGHT, DESKTOP);
  await visit(page, filled, found, "default light", LIGHT, PHONE);
  expectNothing(found);
});

test("inside Home Assistant's default dark theme, every text and button meets WCAG AA", async ({ page, instance, fakeJobs }) => {
  const filled = await fillArchive(page.request, instance, fakeJobs);
  const found = nothing();
  await visit(page, filled, found, "default dark", DARK, DESKTOP);
  expectNothing(found);
});

test("inside Home Assistant, a theme's secondary text that falls short of WCAG AA moves only in lightness", async ({
  page,
  instance,
  fakeJobs,
}) => {
  const filled = await fillArchive(page.request, instance, fakeJobs);
  const found = nothing();
  await visit(page, filled, found, "pale secondary text", PALE_SECONDARY_LIGHT, DESKTOP);
  await visit(page, filled, found, "dim secondary text", DIM_SECONDARY_DARK, DESKTOP);
  expectNothing(found);

  // A secondary colour that passes is Home Assistant's own; one that does not
  // keeps its hue and chroma and moves only in lightness.
  const secondary = async (theme: HomeAssistantTheme) => {
    const frame = await openInHomeAssistant(page, "/archive", theme);
    const hint = "None chosen shows every state but Deleted.";
    await settled(frame, hint);
    const shown = (await textContrast(frame)).find((t) => t.text === hint)!.colour;
    // The browser's own conversion of the theme's colour and of the one shown.
    const [own, used] = await frame.getByText(hint).evaluate((element, colour) => {
      const probe = document.body.appendChild(document.createElement("i"));
      probe.style.color = `oklch(from ${colour} l c h)`;
      const both = [getComputedStyle(probe).color, getComputedStyle(element).color];
      probe.remove();
      return both.map((c) => c.match(/[\d.]+/g)!.map(Number));
    }, theme.variables["--secondary-text-color"]);
    return { shown, own, used };
  };
  expect.soft((await secondary(LIGHT)).shown).toBe("#5e5e5e");
  expect.soft((await secondary(DARK)).shown).toBe("#9b9b9b");
  for (const theme of [PALE_SECONDARY_LIGHT, DIM_SECONDARY_DARK]) {
    const { own, used } = await secondary(theme);
    expect.soft(used[0]).not.toBeCloseTo(own[0], 2);
    expect.soft(used[1]).toBeCloseTo(own[1], 3);
    expect.soft(used[2]).toBeCloseTo(own[2], 1);
  }
});

// When Home Assistant's dark mode cannot be read, the UI goes by its theme's
// background, not by the system's scheme, which home-assistant.css would
// otherwise follow and move each colour the wrong way (#482).
test("inside Home Assistant, when its dark mode cannot be read, every text and button meets WCAG AA whatever the system's scheme", async ({
  page,
  instance,
  fakeJobs,
}) => {
  const filled = await fillArchive(page.request, instance, fakeJobs);
  const found = nothing();
  for (const [name, theme, system, scheme] of [
    ["light, its dark mode unread, a dark system", { ...LIGHT, dark: null }, "dark", "light"],
    ["dark, its dark mode unread, a light system", { ...DARK, dark: null }, "light", "dark"],
  ] as const) {
    await page.emulateMedia({ colorScheme: system });
    const frame = await openInHomeAssistant(page, "/archive", theme);
    await settled(frame, "Published");
    expect.soft(await frame.locator("html").getAttribute("data-theme"), name).toBe(scheme);
    await visit(page, filled, found, name, theme, DESKTOP);
  }
  expectNothing(found);
});

test("inside Home Assistant, surfaces, tables, tabs and fields have its measurements, and Ingest's dropped export and fewer-chapters question read well", async ({
  page,
  instance,
  fakeJobs,
}) => {
  const filled = await fillArchive(page.request, instance, fakeJobs);
  // What Ingest says when Home Assistant's sign-in dropped the bookmarklet's export.
  const found = nothing();
  await page.setViewportSize(DESKTOP);
  for (const theme of [LIGHT, DARK]) {
    const frame = await openInHomeAssistant(page, "/ingest/bookmarklet", theme, { address: true });
    await settled(frame, "Click the bookmarklet again");
    const where = `the dropped export, ${theme.dark ? "dark" : "light"}`;
    const contrast = [...(await lowContrast(frame)), ...(await lowControlContrast(frame))];
    if (contrast.length > 0) found.low[where] = contrast;
    const targets = await smallTargets(frame);
    if (targets.length > 0) found.small[where] = targets;
  }
  // SET-2's question, for a tracklist that gives the set fewer chapters than
  // the one it has, at both widths, in light and dark. Asking stores nothing.
  const oneChapter = ['TITLE "Synthetic Hand Sheet"', 'FILE "set.wav" WAVE', "  TRACK 01 AUDIO", '    TITLE "Cue Tune"', "    INDEX 01 00:00:00", ""];
  for (const size of [DESKTOP, PHONE]) {
    await page.setViewportSize(size);
    for (const theme of [LIGHT, DARK]) {
      const frame = await openInHomeAssistant(page, `/ingest/attach/${filled.performanceId}`, theme);
      await settled(frame, "Or paste the tracklist");
      await frame.getByLabel("Or paste the tracklist").fill(oneChapter.join("\n"));
      // By keyboard: a pointer left over the page would hover what the measuring scrolls under it.
      await frame.getByRole("button", { name: "Read the pasted tracklist" }).focus();
      await page.keyboard.press("Enter");
      await settled(frame, "This tracklist gives 1 chapter; the tracklist imported before gives 2 chapters.");
      const where = `the fewer-chapters question, ${theme.dark ? "dark" : "light"}, at ${size.width}`;
      const contrast = [...(await lowContrast(frame)), ...(await lowControlContrast(frame))];
      if (contrast.length > 0) found.low[where] = contrast;
      const targets = await smallTargets(frame);
      if (targets.length > 0) found.small[where] = targets;
      expect.soft(await sideways(frame), `${where} scrolls sideways`).toBe(0);
    }
  }
  expectNothing(found);

  await page.setViewportSize(DESKTOP);

  // Home Assistant's own measurements: its divider around tables and cards,
  // its data table, its tabs and its fields.
  const divider = LIGHT.variables["--divider-color"];
  const archive = await openInHomeAssistant(page, "/archive", LIGHT);
  await settled(archive, "Published");
  const table = archive.getByRole("table");
  await expect.soft(table).toHaveCSS("border", `1px solid ${divider}`);
  const head = archive.getByRole("columnheader");
  await expect.soft(head.first()).toHaveCSS("border-bottom", `1px solid ${divider}`);
  await expect.soft(head.first()).toHaveCSS("border-top-left-radius", "11px");
  await expect.soft(head.last()).toHaveCSS("border-top-right-radius", "11px");
  const cell = archive.getByRole("cell").first();
  await expect.soft(cell).toHaveCSS("font-size", "14px");
  await expect.soft(cell).toHaveCSS("padding-left", "16px");
  const height = async (locator: Locator) => Math.round((await locator.boundingBox())!.height);
  expect.soft(await height(head.first())).toBe(57); // 56 and the divider
  expect.soft(await height(cell)).toBe(52);
  expect.soft(await height(archive.getByRole("link", { name: "Archive", exact: true }))).toBe(56);

  const field = archive.getByLabel("Search titles and performers");
  expect.soft(await height(field)).toBe(56);
  await expect.soft(field).toHaveCSS("background-color", "rgb(243, 243, 243)");
  await expect.soft(field).toHaveCSS("border-width", "0px 0px 1px");
  await expect.soft(field).toHaveCSS("border-bottom-color", "rgb(94, 94, 94)");
  const [label, box] = [
    (await archive.getByText("Search titles and performers").boundingBox())!,
    (await field.boundingBox())!,
  ];
  expect.soft(label.y).toBeGreaterThanOrEqual(box.y);
  expect.soft(label.y + label.height).toBeLessThanOrEqual(box.y + box.height);

  const activity = await openInHomeAssistant(page, "/activity", LIGHT);
  await settled(activity, "Waits for");
  const caret = await selectCaret(activity.getByRole("combobox").first());
  expect.soft(caret.gap).toBeGreaterThanOrEqual(16 - 1.5);
  expect.soft(caret.width).toBeGreaterThan(5);

  // The sections of Settings are tabs too, not links in the text.
  const settings = await openInHomeAssistant(page, "/settings/subscriptions", LIGHT);
  const section = settings.getByRole("navigation", { name: "Settings sections" }).getByRole("link").first();
  expect.soft(await height(section)).toBe(56);
  await expect.soft(section).toHaveCSS("margin-left", "0px");
});
