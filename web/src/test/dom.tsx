// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Helpers for the tests that render, in jsdom: mount, act, find by label or
// text, type, and the accessibility scan. No testing library: React's act and
// the DOM are enough here.

import axe from "axe-core";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";

import { PREFIX_META } from "../lib/prefix";

declare global {
  var IS_REACT_ACT_ENVIRONMENT: boolean;
}
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

// jsdom has no modal dialog: open and close it as an attribute.
if (typeof HTMLDialogElement !== "undefined" && !HTMLDialogElement.prototype.showModal) {
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
    this.dispatchEvent(new Event("close"));
  };
}

// The page as the server serves it: <html lang>, index.html's title, and the
// prefix in its meta element. Call before the first render: the UI reads the
// prefix once.
export function servePage(prefix: string) {
  document.documentElement.lang = "en";
  document.title = "Boardtape";
  document.head.querySelector(`meta[name="${PREFIX_META}"]`)?.remove();
  const meta = document.createElement("meta");
  meta.name = PREFIX_META;
  meta.content = prefix;
  document.head.append(meta);
}

let mounted: { root: Root; host: HTMLElement } | null = null;

export async function render(ui: ReactNode): Promise<HTMLElement> {
  unmount();
  const host = document.createElement("div");
  host.id = "root";
  document.body.append(host);
  const root = createRoot(host);
  mounted = { root, host };
  await act(async () => root.render(ui));
  await settle();
  return host;
}

export function unmount() {
  if (!mounted) return;
  const { root, host } = mounted;
  act(() => root.unmount());
  host.remove();
  mounted = null;
}

// Let pending fetches, effects and timers run.
export async function settle(rounds = 5) {
  for (let i = 0; i < rounds; i++) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

export function byText<T extends Element = HTMLElement>(selector: string, text: string | RegExp): T {
  const found = [...document.querySelectorAll<T>(selector)].find((el) =>
    typeof text === "string" ? el.textContent?.trim() === text : text.test(el.textContent ?? ""),
  );
  if (!found) throw new Error(`no ${selector} with text ${String(text)}`);
  return found;
}

export function queryText(selector: string, text: string): Element | undefined {
  return [...document.querySelectorAll(selector)].find((el) => el.textContent?.trim() === text);
}

export function field(label: string): HTMLInputElement {
  const element = byText<HTMLLabelElement>("label", label);
  const input = document.getElementById(element.htmlFor);
  if (!(input instanceof HTMLInputElement)) throw new Error(`no input for ${label}`);
  return input;
}

// The error a control is marked with and described by (UI-3), or null when it
// is not marked as invalid.
export function describedError(control: Element): string | null {
  if (control.getAttribute("aria-invalid") !== "true") return null;
  const ids = (control.getAttribute("aria-describedby") ?? "").split(" ").filter(Boolean);
  const errors = ids.map((id) => document.getElementById(id)).filter((el) => el?.classList.contains("field-error"));
  return errors.map((el) => el?.textContent?.replace(/^Error: /, "")).join(" ");
}

export async function type(input: HTMLInputElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

export async function choose(select: HTMLSelectElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!.call(select, value);
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

export async function click(element: Element) {
  await act(async () => {
    (element as HTMLElement).click();
  });
  await settle();
}

export async function press(element: Element, key: string) {
  await act(async () => {
    element.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
  });
}

// The automated accessibility scan (UI-3): axe-core's WCAG 2.0 to 2.2 A and AA
// rules and its best practices, over the whole document. color-contrast is off
// because jsdom does no layout or painting; the tokens' contrast is set in
// tokens.css, and the end-to-end browser tests can scan with it on.
export async function violations(): Promise<string[]> {
  const results = await axe.run(document, {
    runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"] },
    rules: { "color-contrast": { enabled: false } },
    resultTypes: ["violations"],
  });
  return results.violations.flatMap((v) => v.nodes.map((n) => `${v.id}: ${n.target.join(" ")}: ${n.failureSummary ?? v.help}`));
}

// UI-7: the times on the page that do not name their zone, or whose datetime
// is not in UTC, by their text. A time the shared component shows
// (components/Time.tsx) has both. Pass the number of times the page should
// show, so a screen that shows none does not pass by showing nothing.
export function timesWithoutZone(expected: number): string[] {
  const times = [...document.querySelectorAll("time")];
  const missing = times
    .filter((el) => {
      const zone = el.closest(".time")?.querySelector(":scope > .visually-hidden")?.textContent ?? "";
      return !/^, \S/.test(zone) || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?Z$/.test(el.dateTime);
    })
    .map((el) => el.textContent ?? "");
  if (times.length < expected) missing.push(`only ${times.length} of ${expected} times shown`);
  return missing;
}
