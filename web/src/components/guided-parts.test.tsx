// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom

// The parts of the guided flows that stand inside a step or on a screen: the
// result of a check, a recording's steps, the rows that start a task, and a
// problem with its repair. StepFlow.test.tsx has the flow itself.

import { act, useState, type ReactNode } from "react";
import { afterEach, beforeAll, beforeEach, expect, test } from "vitest";

import { RouterProvider } from "../router/router";
import { byText, click, render, servePage, unmount, violations } from "../test/dom";
import { CheckResult, type Check } from "./CheckResult";
import { ProblemAlert } from "./ProblemAlert";
import { RecordingSteps, type RecordingStep } from "./RecordingSteps";
import { TaskRows } from "./TaskRows";

beforeAll(() => servePage(""));
beforeEach(() => window.history.replaceState(null, "", "/"));
afterEach(() => unmount());

// Shows one thing after another in the same place, as a screen would.
let change: (ui: ReactNode) => Promise<void>;
async function show(first: ReactNode) {
  let set: (ui: ReactNode) => void;
  function Stage() {
    const [ui, setUi] = useState(first);
    set = setUi;
    return (
      <main>
        <h1>Synthetic Set One</h1>
        <button type="button">Elsewhere</button>
        {ui}
      </main>
    );
  }
  change = (ui) => act(async () => set(ui));
  await render(
    <RouterProvider>
      <Stage />
    </RouterProvider>,
  );
}

const tones = (selector: string) =>
  [...document.querySelectorAll(`${selector} .status-badge`)].map((b) => [b.getAttribute("data-tone"), b.textContent]);

test("a check says in place that it works, what it found, or why it failed and the way on", async () => {
  const result = (check: Check | null) => <CheckResult check={check} />;
  await show(result(null));
  // There before it has anything to say, so that what comes is announced.
  const said = document.querySelector(".check-result [role=status]")!;
  expect(said.textContent).toBe("");
  const elsewhere = byText("button", "Elsewhere");
  elsewhere.focus();

  await change(result({ state: "working", text: "Connecting to Music Assistant" }));
  expect(said.textContent).toBe("Working Connecting to Music Assistant");
  expect(tones(".check-result")).toEqual([["active", "Working"]]);
  expect(await violations()).toEqual([]);

  await change(result({ state: "passed", text: "Connected.", evidence: "Music Assistant 2.11.2 answered." }));
  expect(said.textContent).toBe("Done Connected.Music Assistant 2.11.2 answered.");
  expect(tones(".check-result")).toEqual([["success", "Done"]]);
  expect(await violations()).toEqual([]);

  let again = 0;
  const failed = { state: "failed", text: "The token was not accepted.", wayOn: "Create a new one." } as const;
  await change(result({ ...failed, action: { label: "Check again", onPress: () => again++ } }));
  expect(said.textContent).toBe("Failed The token was not accepted.Create a new one.");
  expect(tones(".check-result")).toEqual([["failure", "Failed"]]);
  expect(await violations()).toEqual([]);
  // The same element throughout, the focus where it was, and the button not read out.
  expect(document.querySelector(".check-result [role=status]")).toBe(said);
  expect(document.activeElement).toBe(elsewhere);
  expect(said.querySelector("button")).toBeNull();
  await click(byText("button", "Check again"));
  expect(again).toBe(1);

  await change(result(failed));
  expect(document.querySelector(".check-result button")).toBeNull();
});

const STEPS: RecordingStep[] = [
  { kind: "download", state: "done" },
  { kind: "make", state: "working", note: "About a minute left" },
  { kind: "save", state: "waiting" },
  { kind: "rescan", server: "Music Assistant", state: "waiting" },
  { kind: "notify", server: "Synthetic Server", state: "waiting" },
];

const rows = () =>
  [...document.querySelectorAll(".recording-steps li")].map((li) => [
    li.querySelector(".recording-steps-name")?.textContent,
    li.querySelector(".status-badge")?.textContent,
    li.querySelector(".status-badge")?.getAttribute("data-tone"),
  ]);

test("a recording's steps are a named list, each with its state in words", async () => {
  await show(<RecordingSteps steps={STEPS} />);
  const list = document.querySelector("ol")!;
  expect([list.getAttribute("aria-label"), list.getAttribute("role")]).toEqual(["Progress", "list"]);
  expect(rows()).toEqual([
    ["Download", "Done", "success"],
    ["Make the file", "Working", "active"],
    ["Save to your library", "Waiting", "neutral"],
    ["Ask Music Assistant to rescan", "Waiting", "neutral"],
    ["Notify Synthetic Server", "Waiting", "neutral"],
  ]);
  expect(document.querySelectorAll("li")[1].textContent).toContain("About a minute left");
  expect(await violations()).toEqual([]);

  await change(
    <RecordingSteps
      label="Chapters"
      steps={[
        { kind: "write", state: "done" },
        { kind: "save", state: "done" },
        { kind: "rescan", server: "Music Assistant", state: "done" },
        { kind: "notify", server: "Synthetic Server", state: "failed", note: "It did not answer." },
      ]}
    />,
  );
  // The words of UI-9: Saved, and Delivered or Not delivered.
  expect(rows()).toEqual([
    ["Write the file", "Done", "success"],
    ["Save to your library", "Saved", "success"],
    ["Ask Music Assistant to rescan", "Delivered", "success"],
    ["Notify Synthetic Server", "Not delivered", "failure"],
  ]);

  await change(<RecordingSteps steps={[{ kind: "download", state: "failed" }, { kind: "make", state: "canceled" }]} />);
  expect(rows()).toEqual([
    ["Download", "Failed", "failure"],
    ["Make the file", "Canceled", "warning"],
  ]);
  expect(await violations()).toEqual([]);
});

test("each step is announced as it ends, its progress is not, and the focus stays", async () => {
  await show(<RecordingSteps steps={STEPS} />);
  const said = document.querySelector(".recording-steps [role=status]")!;
  const elsewhere = byText("button", "Elsewhere");
  elsewhere.focus();
  // What had ended before is there to be read.
  expect(said.textContent).toBe("");

  const at = (...states: RecordingStep["state"][]) => STEPS.map((step, i) => ({ ...step, state: states[i] }));
  await change(<RecordingSteps steps={STEPS.map((s, i) => (i === 1 ? { ...s, note: "A few seconds left" } : s))} />);
  expect(said.textContent).toBe("");
  await change(<RecordingSteps steps={at("done", "done", "working", "waiting", "waiting")} />);
  expect(said.textContent).toBe("Make the file: Done.");
  await change(<RecordingSteps steps={at("done", "done", "done", "working", "working")} />);
  expect(said.textContent).toBe("Save to your library: Saved.");
  // Two at once, and the later one first.
  await change(<RecordingSteps steps={at("done", "done", "done", "working", "failed")} />);
  expect(said.textContent).toBe("Notify Synthetic Server: Not delivered.");
  await change(<RecordingSteps steps={at("done", "done", "done", "done", "working")} />);
  expect(said.textContent).toBe("Ask Music Assistant to rescan: Delivered.");
  expect(document.activeElement).toBe(elsewhere);
});

test("a task's row is named by its title and described by what it needs, as a link or a button", async () => {
  let chosen = 0;
  await show(
    <TaskRows
      label="Other tasks"
      tasks={[
        { title: "Follow a playlist or channel", needs: "Boardtape adds new recordings by itself.", to: "add" },
        { title: "Paste a list", needs: "One track per line.", onPress: () => chosen++ },
      ]}
    />,
  );
  const list = document.querySelector("ul.task-rows")!;
  expect([list.getAttribute("aria-label"), list.getAttribute("role")]).toEqual(["Other tasks", "list"]);
  const text = (el: Element, attribute: string) => document.getElementById(el.getAttribute(attribute)!)?.textContent;
  const [link, choice] = [...list.querySelectorAll<HTMLElement>(".task-row")];
  expect([link.tagName, link.getAttribute("href")]).toEqual(["A", "/add"]);
  expect([choice.tagName, choice.getAttribute("type")]).toEqual(["BUTTON", "button"]);
  // Both are reached with Tab, and the browser presses them with the keyboard.
  expect([link.tabIndex, choice.tabIndex]).toEqual([0, 0]);
  expect([text(link, "aria-labelledby"), text(link, "aria-describedby")]).toEqual([
    "Follow a playlist or channel",
    "Boardtape adds new recordings by itself.",
  ]);
  expect([text(choice, "aria-labelledby"), text(choice, "aria-describedby")]).toEqual(["Paste a list", "One track per line."]);
  expect(await violations()).toEqual([]);
  await click(choice);
  expect(chosen).toBe(1);
  await click(link);
  expect(window.location.pathname).toBe("/add");
});

test("a problem is a region named by what is wrong, with what it affects and its repair", async () => {
  let repairs = 0;
  const problem = (busy: boolean) => (
    <>
      <ProblemAlert
        tone="failure"
        title="The recording could not be downloaded"
        affects="Nothing was saved."
        repair={{ label: "Try again", onPress: () => repairs++, busy }}
      />
      <ProblemAlert
        tone="warning"
        title="Music Assistant did not accept its token"
        affects="Your recordings are saved."
        repair={{ label: "Fix", onPress: () => {} }}
      >
        <ul>
          <li>Synthetic Set One</li>
        </ul>
      </ProblemAlert>
    </>
  );
  await show(problem(false));
  const [first, second] = [...document.querySelectorAll("section")];
  expect(document.getElementById(first.getAttribute("aria-labelledby")!)?.outerHTML).toMatch(
    /^<h2 [^>]*>The recording could not be downloaded<\/h2>$/,
  );
  expect(first.textContent).toContain("Nothing was saved.");
  expect(second.textContent).toContain("Synthetic Set One");
  expect(tones("section")).toEqual([
    ["failure", "Needs attention"],
    ["warning", "Needs attention"],
  ]);
  // Not announced each time the page opens.
  expect(document.querySelector('[role="alert"], section [role="status"]')).toBeNull();
  // Which problem a button repairs is its description.
  const again = byText("button", "Try again");
  expect(document.getElementById(again.getAttribute("aria-describedby")!)?.textContent).toBe(
    "The recording could not be downloaded",
  );
  expect(await violations()).toEqual([]);

  await click(again);
  expect(repairs).toBe(1);
  again.focus();
  await change(problem(true));
  await click(again);
  expect(repairs).toBe(1);
  expect(document.activeElement).toBe(again);
});
