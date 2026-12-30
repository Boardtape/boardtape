// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeEach, expect, test } from "vitest";

import { keepFocus } from "./focus";

// Where the focus goes when the control that has it goes away (UI-3): to the
// nearest heading above it, and only when nothing else has taken the focus.

let stop: () => void;

function page(html: string): HTMLElement {
  document.body.innerHTML = `<header><a href="#" id="nav">Elsewhere</a></header><main id="main" tabindex="-1">${html}</main>`;
  const main = document.querySelector<HTMLElement>("main")!;
  stop = keepFocus(main);
  return main;
}

function el<T extends HTMLElement = HTMLElement>(id: string): T {
  return document.getElementById(id) as T;
}

// Longer than the wait that lets a screen move the focus itself first.
const settled = () => new Promise((resolve) => setTimeout(resolve, 120));

const SECTIONS = `
  <h1 id="title">Synthetic page</h1>
  <section><h2 id="first">First</h2><button id="a">A</button></section>
  <section><h2 id="second">Second</h2><p id="holder"><button id="b">B</button></p><button id="c">C</button></section>`;

beforeEach(() => {
  document.body.innerHTML = "";
});
afterEach(() => stop());

test("a control removed while it has the focus hands it to the heading above it", async () => {
  page(SECTIONS);
  el("b").focus();
  el("holder").remove();
  expect(document.activeElement).toBe(document.body);
  await settled();
  expect(document.activeElement).toBe(el("second"));
  // A heading takes the focus, and is not a stop in the tab order.
  expect(el("second").getAttribute("tabindex")).toBe("-1");
});

test("when its section goes with it, the heading before that takes the focus", async () => {
  page(SECTIONS);
  el("b").focus();
  el("second").parentElement!.remove();
  await settled();
  expect(document.activeElement).toBe(el("first"));
});

test("with no heading left above it, the page's heading takes the focus", async () => {
  page(`<button id="early">Early</button><h1 id="title">Synthetic page</h1>`);
  el("early").focus();
  el("early").remove();
  await settled();
  expect(document.activeElement).toBe(el("title"));
});

test("a control that becomes disabled while it has the focus hands it on too", async () => {
  page(SECTIONS);
  el<HTMLButtonElement>("b").focus();
  el<HTMLButtonElement>("b").disabled = true;
  // What a browser that takes the focus off a disabled control does.
  el("b").blur();
  await settled();
  expect(document.activeElement).toBe(el("second"));
});

test("a screen that moves the focus itself is left alone", async () => {
  page(SECTIONS);
  el("b").focus();
  el("holder").remove();
  el("c").focus();
  await settled();
  expect(document.activeElement).toBe(el("c"));
});

test("a user who had moved on is not brought back", async () => {
  page(SECTIONS);
  el("b").focus();
  el("nav").focus();
  el("nav").blur();
  el("holder").remove();
  await settled();
  expect(document.activeElement).toBe(document.body);
});

test("a click elsewhere is leaving the control: nothing follows when it goes", async () => {
  page(SECTIONS);
  el("b").focus();
  el("first").dispatchEvent(new Event("pointerdown", { bubbles: true }));
  el("b").blur();
  el("holder").remove();
  await settled();
  expect(document.activeElement).toBe(document.body);
});

test("a control that is still there keeps what it has", async () => {
  page(SECTIONS);
  el("b").focus();
  el("a").remove();
  await settled();
  expect(document.activeElement).toBe(el("b"));
});

test("a dialog's opener is the control remembered while the dialog is open", async () => {
  page(`
    <h1 id="title">Synthetic page</h1>
    <section><h2 id="keys">Keys</h2><p id="row"><button id="revoke">Revoke</button></p>
      <dialog id="ask" open><h2 id="ask-title">Revoke?</h2><button id="yes">Yes</button></dialog></section>`);
  el("revoke").focus();
  el("yes").focus();
  // The answer is given: the dialog closes and the row is gone.
  el("yes").blur();
  el("ask").removeAttribute("open");
  el("row").remove();
  await settled();
  expect(document.activeElement).toBe(el("keys"));
});

test("once stopped, it does nothing", async () => {
  page(SECTIONS);
  stop();
  el("b").focus();
  el("holder").remove();
  await settled();
  expect(document.activeElement).toBe(document.body);
});
