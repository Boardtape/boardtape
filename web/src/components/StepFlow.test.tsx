// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom

// The step flow of the guided flows (SETUP-6, SET-10): what a screen reader is
// told, where the focus goes, and that Back keeps what was entered. Where the
// list stands beside the body is layout, which jsdom does not do.

import { act, useEffect, useState } from "react";
import { afterEach, beforeAll, beforeEach, expect, test } from "vitest";

import { useRouter, useUnsavedChanges } from "../router/context";
import { RouterProvider } from "../router/router";
import { byText, click, field, queryText, render, servePage, settle, type, unmount, violations } from "../test/dom";
import type { Check } from "./CheckResult";
import { Step, StepFlow, type FlowStep } from "./StepFlow";

beforeAll(() => servePage(""));
beforeEach(() => window.history.replaceState(null, "", "/"));
afterEach(() => unmount());

const heading = () => [...document.querySelectorAll("h1")].find((h) => !h.closest("[hidden]"))!;
const now = () => document.querySelector(".step-flow-now")!;
const list = () => [...document.querySelectorAll('ol[aria-label="Setup steps"] > li')];
const button = (name: string) =>
  [...document.querySelectorAll("button")].find((b) => !b.closest("[hidden]") && b.textContent === name);

// What the steps of the flow below do, for a test to change from outside.
let finishCheck: (check: Check) => void = () => {};
let saves = 0;

function Library({ onNext }: { onNext(): void }) {
  const [check, setCheck] = useState<Check | null>(null);
  useEffect(() => {
    finishCheck = setCheck;
  }, []);
  const create = () => {
    saves++;
    setCheck({ state: "working", text: "Creating the library" });
  };
  return (
    <Step
      title="Where your recordings go"
      result={check}
      next={
        check?.state === "passed"
          ? { onPress: onNext }
          : { label: "Create library", form: "library-form", busy: check?.state === "working" }
      }
      skip={{ label: "Skip setup", onPress: () => {} }}
    >
      <form
        id="library-form"
        onSubmit={(event) => {
          event.preventDefault();
          create();
        }}
      >
        <label htmlFor="library-name">Name</label>
        <input id="library-name" defaultValue="Library" />
      </form>
    </Step>
  );
}

function Server({ onBack, onNext }: { onBack(): void; onNext(): void }) {
  const [address, setAddress] = useState("");
  useUnsavedChanges(address !== "");
  return (
    <Step title="Connect a media server" onBack={onBack} next={{ onPress: onNext }}>
      <label htmlFor="server-address">Address</label>
      <input id="server-address" value={address} onChange={(e) => setAddress(e.target.value)} />
    </Step>
  );
}

// A welcome page, two steps, a part of the second one, and a last step.
function Setup({ start = "library" }: { start?: string }) {
  const [current, setCurrent] = useState(start);
  const steps: FlowStep[] = [
    {
      id: "welcome",
      content: <Step title="Set up Boardtape" next={{ label: "Start setup", onPress: () => setCurrent("library") }} />,
    },
    {
      id: "library",
      name: "Library",
      state: current === "library" ? undefined : "done",
      note: current === "library" ? undefined : "/library",
      content: <Library onNext={() => setCurrent("server")} />,
    },
    {
      id: "server",
      name: "Media server",
      content: <Server onBack={() => setCurrent("library")} onNext={() => setCurrent("server-folder")} />,
    },
    {
      id: "server-folder",
      partOf: "server",
      content: (
        <Step title="Choose the folder" onBack={() => setCurrent("server")} next={{ onPress: () => setCurrent("done") }} />
      ),
    },
    { id: "done", name: "Listen", content: <Step title="Your recording is saved" /> },
  ];
  return <StepFlow label="Setup steps" steps={steps} current={current} />;
}

const show = (start?: string) =>
  render(
    <RouterProvider>
      <main>
        <Setup start={start} />
      </main>
    </RouterProvider>,
  );

async function passLibrary() {
  await click(button("Create library")!);
  await act(async () => finishCheck({ state: "passed", text: "Library created.", evidence: "/library is ready." }));
  await click(button("Next")!);
}

test("the open step is named in the line, marked in the list, and is the page's heading", async () => {
  await show();
  expect(now().textContent).toBe("Step 1 of 3: Library");
  expect(now().getAttribute("role")).toBe("status");
  expect(list().map((li) => [li.textContent?.trim(), li.getAttribute("aria-current")])).toEqual([
    ["Library Now", "step"],
    ["Media server Not started", null],
    ["Listen Not started", null],
  ]);
  expect(heading().textContent).toBe("Where your recordings go");
  expect(document.title).toBe("Where your recordings go - Boardtape");
  // It opened with the page: the focus is the page's to give.
  expect(document.activeElement).toBe(document.body);
  expect(await violations()).toEqual([]);
});

test("a finished step says so and what it settled, and a skipped one that it was skipped", async () => {
  const steps: FlowStep[] = [
    { id: "a", name: "Library", state: "done", note: "/library", content: <Step title="A" /> },
    { id: "b", name: "Media server", state: "skipped", content: <Step title="B" /> },
    { id: "c", name: "First recording", content: <Step title="C" /> },
  ];
  await render(
    <RouterProvider>
      <main>
        <StepFlow label="Setup steps" steps={steps} current="c" />
      </main>
    </RouterProvider>,
  );
  // Resumed at the third step: those before it are not drawn.
  expect([...document.querySelectorAll("h1")].map((h) => h.textContent)).toEqual(["C"]);
  expect(list().map((li) => li.textContent?.trim())).toEqual(["Library Done /library", "Media server Skipped", "First recording Now"]);
  expect(await violations()).toEqual([]);
});

test("Next and Back give the focus to the heading of the step that opens, and say which step it is", async () => {
  await show();
  await passLibrary();
  expect(document.activeElement).toBe(heading());
  expect(heading().textContent).toBe("Connect a media server");
  expect(document.title).toBe("Connect a media server - Boardtape");
  expect(now().textContent).toBe("Step 2 of 3: Media server");
  expect(list()[0].textContent?.trim()).toBe("Library Done /library");
  expect(await violations()).toEqual([]);

  await click(button("Back")!);
  expect(document.activeElement).toBe(heading());
  expect(heading().textContent).toBe("Where your recordings go");
  expect(document.title).toBe("Where your recordings go - Boardtape");
  expect(now().textContent).toBe("Step 1 of 3: Library");
});

test("a step opens at the top of the page", async () => {
  await show("server");
  const page = document.scrollingElement ?? document.documentElement;
  Object.defineProperty(document, "scrollingElement", { value: page, configurable: true });
  page.scrollTop = 400;
  await click(button("Back")!);
  expect(page.scrollTop).toBe(0);
  Reflect.deleteProperty(document, "scrollingElement");
});

test("Back keeps what was entered, and so does going on again", async () => {
  await show();
  // A field that the browser keeps, and one that the step keeps.
  await type(field("Name"), "Live sets");
  await passLibrary();
  await type(field("Address"), "http://server.example");
  await click(button("Back")!);
  expect(field("Name").value).toBe("Live sets");
  // So is what the step found: its check is not run again.
  expect(queryText(".check-result-text", "Library created.")).toBeDefined();
  await click(button("Next")!);
  expect(field("Address").value).toBe("http://server.example");
});

test("only the open step is shown, and the ones before it are out of reach", async () => {
  await show();
  await passLibrary();
  const bodies = [...document.querySelectorAll<HTMLElement>(".step-flow-body")];
  expect(bodies.map((b) => [b.querySelector("h1")?.textContent, b.hidden])).toEqual([
    ["Where your recordings go", true],
    ["Connect a media server", false],
  ]);
});

test("unsaved edits of a step are still asked about from a later one", async () => {
  function Unsaved() {
    return <output>{useRouter().unsaved ? "unsaved" : "saved"}</output>;
  }
  await render(
    <RouterProvider>
      <Setup start="server" />
      <Unsaved />
    </RouterProvider>,
  );
  await type(field("Address"), "http://server.example");
  await click(button("Next")!);
  expect(heading().textContent).toBe("Choose the folder");
  expect(document.querySelector("output")?.textContent).toBe("unsaved");
});

test("a part of a step counts as that step, and a page outside the list shows no list", async () => {
  await show("server");
  await click(button("Next")!);
  expect(heading().textContent).toBe("Choose the folder");
  expect(now().textContent).toBe("Step 2 of 3: Media server");
  expect(list()[1].getAttribute("aria-current")).toBe("step");

  await show("welcome");
  expect(now().textContent).toBe("");
  expect(list()).toEqual([]);
  expect(await violations()).toEqual([]);
  await click(button("Start setup")!);
  expect(document.activeElement).toBe(heading());
  expect(now().textContent).toBe("Step 1 of 3: Library");
});

test("the main button keeps the focus while it works and as it becomes Next", async () => {
  await show();
  const main = button("Create library")!;
  expect(main.className).toBe("primary");
  main.focus();
  saves = 0;
  await click(main);
  // Marked as disabled and not disabled: a second press does nothing.
  expect([main.getAttribute("aria-disabled"), main.getAttribute("aria-busy"), main.disabled]).toEqual(["true", "true", false]);
  await click(main);
  expect(saves).toBe(1);
  expect(document.querySelector(".check-result [role=status]")?.textContent).toBe("Working Creating the library");
  expect(document.activeElement).toBe(main);

  await act(async () => finishCheck({ state: "passed", text: "Library created." }));
  await settle();
  expect(main.textContent).toBe("Next");
  expect(main.isConnected).toBe(true);
  expect(document.activeElement).toBe(main);
});

test("Enter in a field presses the step's main button, and nothing is offered past a failed check", async () => {
  await show();
  saves = 0;
  const main = button("Create library")!;
  // What a browser does on Enter in a field: it presses the form's submit button.
  const form = field("Name").form!;
  expect([...form.elements]).toContain(main);
  expect((main as HTMLButtonElement).type).toBe("submit");
  await click(main);
  expect(saves).toBe(1);
  await act(async () => finishCheck({ state: "failed", text: "The folder cannot be written.", wayOn: "Change its owner." }));
  expect(button("Next")).toBeUndefined();
  expect(button("Create library")?.hasAttribute("aria-disabled")).toBe(false);
});

test("the buttons are reached in the order shown: Back, Next, and the way past the step", async () => {
  const pressed: string[] = [];
  await render(
    <RouterProvider>
      <main>
        <StepFlow
          label="Steps"
          current="a"
          steps={[
            {
              id: "a",
              name: "A",
              content: (
                <Step
                  title="A"
                  onBack={() => pressed.push("back")}
                  next={{ onPress: () => pressed.push("next") }}
                  skip={{ label: "Set this up later", onPress: () => pressed.push("skip") }}
                />
              ),
            },
          ]}
        />
      </main>
    </RouterProvider>,
  );
  const buttons = [...document.querySelectorAll("button")];
  expect(buttons.map((b) => [b.textContent, b.type, b.tabIndex])).toEqual([
    ["Back", "button", 0],
    ["Next", "button", 0],
    ["Set this up later", "button", 0],
  ]);
  for (const b of buttons) await click(b);
  expect(pressed).toEqual(["back", "next", "skip"]);
  expect(await violations()).toEqual([]);
  expect(byText("button", "Next").className).toBe("primary");
});
