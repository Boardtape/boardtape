// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { expect, test } from "vitest";

import {
  HOME_ASSISTANT_RELEASE,
  applyHomeAssistantTheme,
  HOME_ASSISTANT_VARIABLES,
  checkedValue,
  readHomeAssistantTheme,
  watchHomeAssistantTheme,
} from "./home-assistant";
import { PREFIX_META } from "./prefix";

const INGRESS = "/api/hassio_ingress/Synthetic_Token-0123";

// CSS.supports as a browser answers it, for the values these tests use.
const supports = (property: string, value: string) =>
  property === "color"
    ? /^(#[0-9a-f]{3,8}|rgb\([\d\s,./%]+\)|transparent)$/i.test(value)
    : property === "font-family"
      ? true
      : /^(calc\(\d+px \* [\d.]+\)|\d+(px|rem)?|[\d.]+)$/.test(value);

// This frame's window, framed by a stand-in for Home Assistant's page whose
// <html> computes `values`.
function framed(values: Record<string, string>, { prefix = INGRESS, readable = true } = {}) {
  const html = document.createElement("html");
  const meta = document.createElement("meta");
  const page = {
    document: {
      documentElement: html,
      querySelector: (selector: string) => (selector === 'meta[name="color-scheme"]' ? meta : null),
    },
    getComputedStyle: () => {
      if (!readable) throw new Error("blocked");
      return { getPropertyValue: (name: string) => values[name] ?? "" };
    },
  };
  const win = {
    document: {
      querySelector: (selector: string) =>
        selector === `meta[name="${PREFIX_META}"]` ? ({ content: prefix } as HTMLMetaElement) : null,
    },
    CSS: { supports },
    MutationObserver: window.MutationObserver,
  };
  Object.assign(win, { parent: page });
  return { win: win as unknown as Window, html, meta };
}

test("the list names a frontend release and kinds the reader knows", () => {
  expect(HOME_ASSISTANT_RELEASE).toMatch(/^\d{8}\.\d+$/);
  for (const kind of Object.values(HOME_ASSISTANT_VARIABLES)) {
    expect(["color", "length", "font", "number"]).toContain(kind);
  }
});

test("only plain values of the right kind are copied", () => {
  expect(checkedValue("color", " #03a9f4 ", supports)).toBe("#03a9f4");
  expect(checkedValue("length", "calc(14px * 1)", supports)).toBe("calc(14px * 1)");
  expect(checkedValue("font", "Roboto, Noto, sans-serif", supports)).toBe("Roboto, Noto, sans-serif");
  expect(checkedValue("number", "1.6", supports)).toBe("1.6");
  // Anything that could load something, refer elsewhere or end the declaration.
  for (const value of [
    "url(https://example.invalid/x.png)",
    "var(--other)",
    "#fff; background: red",
    "image-set('x.png' 1x)",
    "red /* x */",
    "#fff !important",
    "",
  ]) {
    expect(checkedValue("color", value, () => true)).toBeNull();
  }
  expect(checkedValue("font", "Roboto; x", () => true)).toBeNull();
  expect(checkedValue("color", "not-a-colour", supports)).toBeNull();
  expect(checkedValue("color", "#".padEnd(200, "f"), () => true)).toBeNull();
});

test("it reads the listed variables from Home Assistant's page, and nothing else", () => {
  const { win } = framed({
    "--primary-color": "#03a9f4",
    "--primary-text-color": "#212121",
    "--ha-font-family-body": "Roboto, Noto, sans-serif",
    "--error-color": "url(https://example.invalid/)",
    "--not-listed": "#000000",
  });
  expect(readHomeAssistantTheme(win)).toEqual({
    "--primary-color": "#03a9f4",
    "--primary-text-color": "#212121",
    "--ha-font-family-body": "Roboto, Noto, sans-serif",
  });
});

test("outside Home Assistant, or when the page cannot be read, it reads nothing", () => {
  expect(readHomeAssistantTheme(framed({ "--primary-color": "#03a9f4" }, { prefix: "" }).win)).toBeNull();
  expect(readHomeAssistantTheme(framed({}, { readable: false }).win)).toBeNull();
});

test("the values are copied onto <html>, and removed when Home Assistant no longer has them", () => {
  const root = document.createElement("html");
  applyHomeAssistantTheme(root, { "--primary-color": "#03a9f4", "--divider-color": "#e0e0e0" });
  expect(root.style.getPropertyValue("--primary-color")).toBe("#03a9f4");
  applyHomeAssistantTheme(root, { "--primary-color": "#ff9800" });
  expect(root.style.getPropertyValue("--primary-color")).toBe("#ff9800");
  expect(root.style.getPropertyValue("--divider-color")).toBe("");
  applyHomeAssistantTheme(root, null);
  expect(root.style.getPropertyValue("--primary-color")).toBe("");
});

test("a change to Home Assistant's <html> style or colour scheme is noticed", async () => {
  const { win, html, meta } = framed({});
  let calls = 0;
  const stop = watchHomeAssistantTheme(() => (calls += 1), win);
  html.style.setProperty("--primary-color", "#ff9800");
  await Promise.resolve();
  expect(calls).toBe(1);
  meta.setAttribute("content", "dark");
  await Promise.resolve();
  expect(calls).toBe(2);
  stop();
  html.style.setProperty("--primary-color", "#03a9f4");
  await Promise.resolve();
  expect(calls).toBe(2);
  // Outside Home Assistant there is nothing to watch.
  expect(() => watchHomeAssistantTheme(() => undefined, framed({}, { prefix: "" }).win)()).not.toThrow();
});
