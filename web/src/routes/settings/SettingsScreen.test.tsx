// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeAll, expect, test } from "vitest";

import { App } from "../../App";
import { url } from "../../lib/prefix";
import { useRouter } from "../../router/context";
import { RouterProvider } from "../../router/router";
import { pageOf, SETTINGS_GROUPS, SETTINGS_SECTIONS, settingsSectionOf, settingsSectionPath } from "../../router/routes";
import { byText, click, queryText, render, servePage, settle, unmount, violations } from "../../test/dom";
import { mockServer } from "../../test/mock-server";
import { BUILT_SECTIONS, SECTION_FOLDERS, type SettingsSections } from "./sections";
import { SettingsScreen } from "./SettingsScreen";

// The Settings screen's frame (work package 7.1; CFG-1, UI-5): each section's
// address, the navigation between them, and what becomes of one that is not
// built. The frame is given synthetic sections, so that these tests hold
// whichever sections are built; the last ones use the real ones.

const PREFIX = "/boardtape";
const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };

beforeAll(() => servePage(PREFIX));
afterEach(() => unmount());

function Players() {
  const { path } = useRouter();
  return <p>Synthetic players at {path}</p>;
}

const SECTIONS: SettingsSections = {
  // Out of CFG-1's order: the frame puts them in it.
  players: { Component: Players, hasAddress: (path) => path === "settings/players/3" },
  libraries: { Component: () => <p>Synthetic libraries</p> },
};

async function open(at: `/${string}`, sections = SECTIONS) {
  window.history.replaceState(null, "", url(at));
  // The shell's <main>, which the scan expects around a page.
  await render(
    <RouterProvider>
      <main>
        <SettingsScreen sections={sections} />
      </main>
    </RouterProvider>,
  );
}

const h1 = () => document.querySelector("h1")?.textContent;
// The open section's heading, not those of the navigation's groups.
const sectionHeading = () => document.querySelector(".settings-section h2");
const h2 = () => sectionHeading()?.textContent;
const text = () => document.querySelector("main")?.textContent ?? "";
const links = () => [...document.querySelectorAll<HTMLAnchorElement>('nav[aria-label="Settings sections"] a')];
const current = () => links().filter((a) => a.getAttribute("aria-current") === "page").map((a) => a.textContent);

test("the sections are CFG-1's, each with an address of its own (UI-5)", () => {
  expect(SETTINGS_SECTIONS.map((s) => s.title)).toEqual([
    "Libraries",
    "Players",
    "Sources",
    "Bookmarklet",
    "Security",
    "Diagnostics",
    "Plugins",
  ]);
  for (const { id } of SETTINGS_SECTIONS) {
    expect(settingsSectionPath(id)).toBe(`settings/${id}`);
    expect(settingsSectionOf(`settings/${id}`)).toBe(id);
    expect(settingsSectionOf(`settings/${id}/7`)).toBe(id);
    expect(pageOf(`settings/${id}`)).toBe("settings");
  }
  for (const path of ["settings", "settings/unknown", "settings/Players", "archive/players", "players"]) {
    expect(settingsSectionOf(path)).toBeNull();
  }
  expect(pageOf("settings/unknown")).toBe("not-found");
});

test("a section's address opens it, and its title is the tab's and the section's heading", async () => {
  await open("/settings/players");
  expect(h1()).toBe("Settings");
  expect(h2()).toBe("Players");
  expect(text()).toContain("Synthetic players at settings/players");
  expect(document.title).toBe("Players - Settings - Boardtape");
  expect(current()).toEqual(["Players"]);
  // The first page takes no focus: the skip link comes first.
  expect(document.activeElement).toBe(document.body);
  expect(await violations()).toEqual([]);
});

test("Settings alone shows the first section that is built, at its own address", async () => {
  await open("/settings");
  expect(window.location.pathname).toBe(url("/settings"));
  expect(h2()).toBe("Libraries");
  expect(current()).toEqual(["Libraries"]);
});

test("the navigation lists the built sections in CFG-1's order, and moves between them", async () => {
  await open("/settings/libraries");
  expect(links().map((a) => [a.textContent, a.getAttribute("href")])).toEqual([
    ["Libraries", url("/settings/libraries")],
    ["Players", url("/settings/players")],
  ]);
  await click(byText("nav a", "Players"));
  expect(window.location.pathname).toBe(url("/settings/players"));
  expect(h2()).toBe("Players");
  expect(text()).not.toContain("Synthetic libraries");
  expect(document.title).toBe("Players - Settings - Boardtape");
  // The section is announced, not the page's heading, which has not changed (UI-3).
  expect(document.activeElement).toBe(sectionHeading());

  await act(async () => window.history.back());
  await settle();
  expect(h2()).toBe("Libraries");
  expect(document.activeElement).toBe(sectionHeading());
});

test("the sections are grouped under headings that say what a person comes to do (CFG-1)", async () => {
  const Nothing = () => null;
  await open("/settings", Object.fromEntries(SETTINGS_SECTIONS.map((s) => [s.id, { Component: Nothing }])));
  const nav = document.querySelector('nav[aria-label="Settings sections"]')!;
  const groups = [...nav.querySelectorAll("h2")].map((heading) => [
    heading.textContent,
    // Each list is named by its heading, for a screen reader (UI-3).
    [...nav.querySelectorAll(`ul[aria-labelledby="${heading.id}"] a`)].map((a) => a.textContent),
  ]);
  expect(groups).toEqual([
    ["Where recordings go", ["Libraries"]],
    ["Where they play", ["Players"]],
    ["Where they come from", ["Sources", "Bookmarklet"]],
    ["Keeping it safe", ["Security"]],
    ["When something is wrong", ["Diagnostics"]],
    ["Advanced", ["Plugins"]],
  ]);
  expect(groups.map(([title]) => title)).toEqual(SETTINGS_GROUPS.map((g) => g.title));
  expect(await violations()).toEqual([]);

  // A group with nothing in it yet is not named.
  await open("/settings/players");
  expect([...document.querySelectorAll('nav[aria-label="Settings sections"] h2')].map((h) => h.textContent)).toEqual([
    "Where recordings go",
    "Where they play",
  ]);
});

test("a section says which addresses below its own exist", async () => {
  await open("/settings/players/3");
  expect(text()).toContain("Synthetic players at settings/players/3");
  expect(current()).toEqual(["Players"]);
  for (const path of ["/settings/players/4", "/settings/libraries/3"] as const) {
    await open(path);
    expect(h1()).toBe("Page not found");
  }
});

test("a section that is not built is not offered, and its address is not found", async () => {
  await open("/settings/security");
  expect(h1()).toBe("Page not found");
  expect(links()).toEqual([]);
  await open("/settings/players");
  expect(queryText("nav a", "Security")).toBeUndefined();
});

test("every section's folder is named for a section, so none is left out", () => {
  const ids: string[] = SETTINGS_SECTIONS.map((s) => s.id);
  expect(SECTION_FOLDERS.filter((folder) => !ids.includes(folder))).toEqual([]);
  expect(Object.keys(BUILT_SECTIONS).sort()).toEqual([...SECTION_FOLDERS].sort());
  expect(SECTION_FOLDERS).toContain("libraries");
});

test.each(Object.keys(BUILT_SECTIONS))("the %s section opens at its address in the app", async (id) => {
  window.history.replaceState(null, "", url(`/settings/${id}`));
  await render(<App fetch={mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username }).fetch} />);
  expect(h1()).toBe("Settings");
  expect(h2()).toBe(SETTINGS_SECTIONS.find((s) => s.id === id)?.title);
  expect(window.location.pathname).toBe(url(`/settings/${id}`));
  expect(await violations()).toEqual([]);
});

test("in the app, an address in Settings that names nothing is not found, inside the shell", async () => {
  for (const path of ["/settings/unknown", "/settings/subscriptions", "/settings/libraries/x"] as const) {
    window.history.replaceState(null, "", url(path));
    await render(<App fetch={mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username }).fetch} />);
    expect(h1()).toBe("Page not found");
    expect(document.querySelector('nav[aria-label="Screens"]')).not.toBeNull();
  }
});
