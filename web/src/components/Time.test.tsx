// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { act } from "react";
import { afterAll, afterEach, beforeAll, expect, test } from "vitest";

import { press, render, servePage, settle, timesWithoutZone, unmount, violations } from "../test/dom";
import { Time } from "./Time";

// UI-7: a time is shown in the browser's zone, with the zone named on hover,
// and that name is there for a keyboard and a screen reader too (UI-3). The
// browser's zone is set for the test: Node reads TZ again when it changes.

const ZONE = "Pacific/Auckland";
const NAMED = "New Zealand Standard Time (Pacific/Auckland)";
// The tests run in Node, whose environment the UI's types do not describe.
const env = (globalThis as unknown as { process: { env: Record<string, string | undefined> } }).process.env;
const before = env.TZ;

beforeAll(() => {
  env.TZ = ZONE;
  servePage("");
});
afterAll(() => {
  if (before === undefined) delete env.TZ;
  else env.TZ = before;
});
afterEach(() => unmount());

function Main() {
  return (
    <main>
      <h1>Times</h1>
      <p>
        Made <Time value="2026-06-01T00:00:00Z" />.
      </p>
    </main>
  );
}

const trigger = () => document.querySelector<HTMLElement>(".time")!;
const hint = () => document.querySelector<HTMLElement>(".time-zone-hint")!;

async function pointer(type: "pointerover" | "pointerout") {
  await act(async () => {
    trigger().dispatchEvent(new MouseEvent(type, { bubbles: true, relatedTarget: type === "pointerout" ? document.body : null }));
  });
}

test("a time is shown in the browser's zone, which its text names, with its datetime in UTC", async () => {
  expect(Intl.DateTimeFormat().resolvedOptions().timeZone).toBe(ZONE);
  await render(<Main />);
  const time = document.querySelector("time")!;
  expect(time.dateTime).toBe("2026-06-01T00:00:00Z");
  // Midnight UTC is noon in Auckland in June.
  expect(time.textContent).toMatch(/12:00:00/);
  expect(time.textContent).toMatch(/2026/);
  // A screen reader reads the zone with the time; the hint is empty and
  // hidden from it, so the zone is read once.
  expect(trigger().textContent).toBe(`${time.textContent}, ${NAMED}`);
  expect(hint().getAttribute("aria-hidden")).toBe("true");
  expect(hint().textContent).toBe("");
  expect(timesWithoutZone(1)).toEqual([]);
  expect(await violations()).toEqual([]);
});

test("the zone is named on hover, and stays while the pointer crosses onto the hint", async () => {
  await render(<Main />);
  await pointer("pointerover");
  expect(trigger().dataset.open).toBe("true");
  expect(hint().textContent).toBe(NAMED);
  await pointer("pointerout");
  expect(hint().textContent).toBe(NAMED);
  await pointer("pointerover");
  await act(async () => new Promise((resolve) => setTimeout(resolve, 400)));
  expect(hint().textContent).toBe(NAMED);
  await pointer("pointerout");
  await act(async () => new Promise((resolve) => setTimeout(resolve, 400)));
  expect(trigger().dataset.open).toBeUndefined();
  expect(hint().textContent).toBe("");
  expect(await violations()).toEqual([]);
});

test("the zone is named on focus, Escape hides it, and it goes with the focus", async () => {
  await render(<Main />);
  expect(trigger().tabIndex).toBe(0);
  await act(async () => trigger().focus());
  expect(hint().textContent).toBe(NAMED);
  await press(document.activeElement!, "Escape");
  expect(hint().textContent).toBe("");
  await act(async () => trigger().blur());
  await act(async () => trigger().focus());
  expect(hint().textContent).toBe(NAMED);
  await act(async () => trigger().blur());
  await settle();
  expect(hint().textContent).toBe("");
});

test("a time not yet known, and a value that is not a time", async () => {
  await render(
    <main>
      <Time value={null} /> <Time value="not a time" />
    </main>,
  );
  expect(document.querySelector("main")!.textContent).toBe("Not yet not a time");
  expect(document.querySelector("time")).toBeNull();
});
