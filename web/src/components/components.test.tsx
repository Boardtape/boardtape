// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { useState } from "react";
import { afterEach, beforeAll, expect, test } from "vitest";

import { ErrorBoundary } from "../shell/ErrorBoundary";
import { byText, click, field, press, render, servePage, settle, unmount, violations } from "../test/dom";
import { ConfirmDialog } from "./ConfirmDialog";
import { DataTable, type Column } from "./DataTable";
import { ErrorSummary, FormField } from "./FormField";
import { SEGMENTS, litSegments } from "./meter";
import { ProgressMeter } from "./ProgressMeter";
import { StatusBadge, type Tone } from "./StatusBadge";

beforeAll(() => servePage(""));
afterEach(() => unmount());

interface Row {
  id: number;
  title: string;
  length: string;
  tone: Tone;
  state: string;
}

const ROWS: Row[] = [
  { id: 1, title: "Synthetic Set One", length: "01:58:12", tone: "success", state: "Published" },
  { id: 2, title: "Synthetic Set Two", length: "00:47:03", tone: "failure", state: "Failed" },
];

const COLUMNS: Column<Row>[] = [
  { key: "title", header: "Title", cell: (r) => r.title },
  { key: "length", header: "Length", cell: (r) => r.length, numeric: true },
  { key: "state", header: "State", cell: (r) => <StatusBadge tone={r.tone}>{r.state}</StatusBadge> },
];

// Each scan runs on a page with one landmark around the component, as a
// screen would show it.
function Main({ children }: { children: React.ReactNode }) {
  return (
    <main>
      <h1>Components</h1>
      {children}
    </main>
  );
}

test("the table is a table, with each cell's column name for the stacked layout", async () => {
  await render(
    <Main>
      <DataTable caption="Synthetic sets" columns={COLUMNS} rows={ROWS} rowKey={(r) => r.id} empty="None yet." />
    </Main>,
  );
  const table = document.querySelector("table")!;
  expect(table.getAttribute("role")).toBe("table");
  expect(table.querySelector("caption")?.textContent).toBe("Synthetic sets");
  expect([...table.querySelectorAll("th")].map((th) => [th.textContent, th.getAttribute("scope")])).toEqual([
    ["Title", "col"],
    ["Length", "col"],
    ["State", "col"],
  ]);
  const cells = [...table.querySelectorAll("tbody tr")[0].querySelectorAll("td")];
  expect(cells.map((td) => td.getAttribute("role"))).toEqual(["cell", "cell", "cell"]);
  // The label is for sight only: in either layout the column header names the cell.
  expect(cells.map((td) => td.querySelector(".data-table-label")?.getAttribute("aria-hidden"))).toEqual([
    "true",
    "true",
    "true",
  ]);
  expect(cells[1].className).toContain("tc");
  expect(await violations()).toEqual([]);
});

test("an empty table says so in one cell across its columns", async () => {
  await render(
    <Main>
      <DataTable caption="Synthetic sets" columns={COLUMNS} rows={[]} rowKey={(r) => r.id} empty="None yet." />
    </Main>,
  );
  const cell = document.querySelector("tbody td")!;
  expect(cell.textContent).toBe("None yet.");
  expect(cell.getAttribute("colspan")).toBe("3");
  expect(await violations()).toEqual([]);
});

test("a status is always in words, with a mark that is not read out", async () => {
  await render(
    <Main>
      {(["neutral", "active", "success", "warning", "failure"] as const).map((tone) => (
        <StatusBadge key={tone} tone={tone}>
          {tone}
        </StatusBadge>
      ))}
    </Main>,
  );
  const badges = [...document.querySelectorAll(".status-badge")];
  expect(badges.map((b) => [b.getAttribute("data-tone"), b.textContent])).toEqual([
    ["neutral", "neutral"],
    ["active", "active"],
    ["success", "success"],
    ["warning", "warning"],
    ["failure", "failure"],
  ]);
  expect(badges.every((b) => b.querySelector(".status-badge-mark")?.getAttribute("aria-hidden") === "true")).toBe(true);
  expect(await violations()).toEqual([]);
});

test("the progress meter repeats the words beside it, and is not read out", async () => {
  expect([0, 0.01, 0.5, 0.99, 1, -1, 2, Number.NaN].map(litSegments)).toEqual([0, 1, 8, 15, SEGMENTS, 0, SEGMENTS, 0]);
  await render(
    <Main>
      <p>
        <ProgressMeter fraction={0.5} /> 50%
      </p>
    </Main>,
  );
  const meter = document.querySelector(".meter")!;
  expect(meter.getAttribute("aria-hidden")).toBe("true");
  expect(meter.querySelectorAll(".meter-segment")).toHaveLength(SEGMENTS);
  expect(meter.querySelectorAll(".meter-segment[data-lit]")).toHaveLength(8);
  expect(await violations()).toEqual([]);
});

test("a field's hint and error are its description, and an error marks it invalid", async () => {
  await render(
    <Main>
      <ErrorSummary title="One field needs attention." />
      <FormField label="Library name" hint="Shown in the Archive." error="Enter a name." defaultValue="" />
      <FormField label="Folder" hint="Below the library root." defaultValue="sets" />
    </Main>,
  );
  const name = field("Library name");
  expect(name.getAttribute("aria-invalid")).toBe("true");
  const [hint, error] = name.getAttribute("aria-describedby")!.split(" ").map((id) => document.getElementById(id));
  expect(hint?.textContent).toBe("Shown in the Archive.");
  expect(error?.textContent).toBe("Error: Enter a name.");
  const folder = field("Folder");
  expect(folder.hasAttribute("aria-invalid")).toBe(false);
  expect(document.getElementById(folder.getAttribute("aria-describedby")!)?.textContent).toBe("Below the library root.");
  expect(document.querySelector('[role="alert"]')?.textContent).toBe("One field needs attention.");
  expect(await violations()).toEqual([]);
});

function DeleteSomething({ onDelete }: { onDelete(): void }) {
  const [open, setOpen] = useState(false);
  return (
    <Main>
      <button type="button" onClick={() => setOpen(true)}>
        Delete the performance
      </button>
      <ConfirmDialog
        open={open}
        title="Delete this performance?"
        files="Its recording and chapters move to the library's trash."
        confirmLabel="Delete the performance"
        onConfirm={() => {
          setOpen(false);
          onDelete();
        }}
        onCancel={() => setOpen(false)}
      >
        <p>Synthetic Set One leaves the Archive.</p>
      </ConfirmDialog>
    </Main>
  );
}

test("the confirm dialog says what happens to files, starts on Cancel, and gives focus back", async () => {
  let deleted = 0;
  await render(<DeleteSomething onDelete={() => deleted++} />);
  const opener = byText("main > button", "Delete the performance");
  opener.focus();
  await click(opener);
  const dialog = document.querySelector("dialog")!;
  expect(dialog.open).toBe(true);
  expect(document.getElementById(dialog.getAttribute("aria-labelledby")!)?.textContent).toBe("Delete this performance?");
  expect(document.getElementById(dialog.getAttribute("aria-describedby")!)?.textContent).toContain(
    "Files: Its recording and chapters move to the library's trash.",
  );
  expect(document.activeElement?.textContent).toBe("Cancel");
  expect(await violations()).toEqual([]);

  await click(byText("dialog button", "Cancel"));
  expect(dialog.open).toBe(false);
  expect(document.activeElement).toBe(opener);
  expect(deleted).toBe(0);

  // Escape is the browser's cancel event on a modal dialog.
  await click(opener);
  await press(dialog, "Escape");
  dialog.dispatchEvent(new Event("cancel", { cancelable: true }));
  await settle();
  expect(dialog.open).toBe(false);
  expect(deleted).toBe(0);

  await click(opener);
  await click(byText("dialog button", "Delete the performance"));
  expect(deleted).toBe(1);
  expect(dialog.open).toBe(false);
});

test("a page that throws is replaced by a message that offers a reload", async () => {
  function Broken(): never {
    throw new Error("synthetic failure");
  }
  const original = console.error;
  const logged: unknown[] = [];
  console.error = (...args: unknown[]) => logged.push(args);
  try {
    await render(
      <ErrorBoundary>
        <main>
          <Broken />
        </main>
      </ErrorBoundary>,
    );
  } finally {
    console.error = original;
  }
  expect(document.querySelector("h1")?.textContent).toBe("Something went wrong");
  expect(document.querySelector('[role="alert"] button')?.textContent).toBe("Reload the page");
  expect(document.body.textContent).not.toContain("synthetic failure");
  expect(logged.length).toBeGreaterThan(0);
});
