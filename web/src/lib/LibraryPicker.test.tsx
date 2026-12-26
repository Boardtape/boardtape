// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { useState } from "react";
import { afterEach, beforeAll, expect, test } from "vitest";

import { archiveServer, library } from "../routes/archive/test-support";
import { choose, describedError, render, servePage, unmount, violations } from "../test/dom";
import { mockServer } from "../test/mock-server";
import type { LibraryOut } from "./libraries";
import { allLibraries, soleLibrary } from "./libraries";
import { LibraryPicker } from "./LibraryPicker";

// LIB-4: where a screen needs a library and only one exists, it is chosen
// without asking. A filter has nothing to offer then, and is not shown.

beforeAll(() => servePage(""));
afterEach(() => unmount());

let chosen: (number | null)[] = [];

function Picker({ libraries, any, start = null }: { libraries: LibraryOut[]; any?: string; start?: number | null }) {
  const [value, setValue] = useState<number | null>(start);
  return (
    <main>
      <LibraryPicker
        id="picker"
        label="Library"
        libraries={libraries}
        value={value}
        any={any}
        onChange={(id) => {
          chosen.push(id);
          setValue(id);
        }}
      />
      <output>{value === null ? "none" : String(value)}</output>
    </main>
  );
}

afterEach(() => {
  chosen = [];
});

test("a required choice with one library chooses it without asking, and names it", async () => {
  await render(<Picker libraries={[library(4, "Synthetic Only Library")]} />);
  expect(document.querySelector("select")).toBeNull();
  expect(document.querySelector(".library-picker-sole")?.textContent).toBe("Library: Synthetic Only Library");
  expect(chosen).toEqual([4]);
  expect(document.querySelector("output")?.textContent).toBe("4");
  expect(await violations()).toEqual([]);
});

test("a filter with one library is not shown and chooses nothing", async () => {
  await render(<Picker libraries={[library(4)]} any="All libraries" />);
  expect(document.querySelector("main")?.textContent).toBe("none");
  expect(chosen).toEqual([]);
});

test("with no library there is nothing to choose", async () => {
  await render(<Picker libraries={[]} />);
  expect(document.querySelector("main")?.textContent).toBe("none");
  expect(chosen).toEqual([]);
});

test("with several libraries the user chooses, and a required choice starts unchosen", async () => {
  await render(<Picker libraries={[library(1), library(2)]} />);
  const select = document.querySelector("select")!;
  expect([...select.options].map((o) => o.textContent)).toEqual([
    "Choose a library",
    "Synthetic Library 1",
    "Synthetic Library 2",
  ]);
  expect(chosen).toEqual([]);
  await choose(select, "2");
  expect(chosen).toEqual([2]);
  expect([...select.options].map((o) => o.textContent)).toEqual(["Synthetic Library 1", "Synthetic Library 2"]);
  expect(await violations()).toEqual([]);
});

test("an error is tied to the select, as a form field's is (UI-3, #521)", async () => {
  await render(
    <main>
      <LibraryPicker
        id="picker"
        label="Library"
        libraries={[library(1), library(2)]}
        value={null}
        onChange={() => {}}
        error="Choose the library."
      />
    </main>,
  );
  expect(describedError(document.querySelector("select")!)).toBe("Choose the library.");
  expect(await violations()).toEqual([]);
});

test("a filter offers every library and none", async () => {
  await render(<Picker libraries={[library(1), library(2)]} any="All libraries" start={1} />);
  const select = document.querySelector("select")!;
  expect(select.value).toBe("1");
  await choose(select, "");
  expect(chosen).toEqual([null]);
});

test("soleLibrary is the one library, or none", () => {
  expect(soleLibrary([])).toBeNull();
  expect(soleLibrary([library(1)])?.id).toBe(1);
  expect(soleLibrary([library(1), library(2)])).toBeNull();
});

test("allLibraries reads the list through the page's fetch", async () => {
  const session = mockServer();
  const server = archiveServer([], { libraries: [library(1), library(2)], fallback: session.fetch });
  const result = await allLibraries(server.fetch);
  expect(result.ok && result.libraries.map((l) => l.id)).toEqual([1, 2]);
  const refused = await allLibraries(async () => new Response("{}", { status: 500 }));
  expect(refused.ok).toBe(false);
});
