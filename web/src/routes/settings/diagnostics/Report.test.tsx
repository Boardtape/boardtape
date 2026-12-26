// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, expect, test, vi } from "vitest";

import type { DiagnosticCheck, DiagnosticsReport } from "../../../api/schema";
import { RouterProvider } from "../../../router/router";
import { FetchContext, type Fetch } from "../../../session/http";
import { SessionProvider } from "../../../session/session";
import { byText, click, render, servePage, unmount, violations } from "../../../test/dom";
import { DiagnosticsSection } from "./DiagnosticsSection";

// The diagnostics report (7.2; CFG-10, CFG-11, SEC-7). All data is synthetic.

// The page reads its prefix once, so whether it came through Home Assistant is
// answered here; the browser test goes through a real frame.
const homeAssistant = vi.hoisted(() => ({ inside: false }));
vi.mock("../../../lib/home-assistant", async (original) => ({
  ...(await original<object>()),
  insideHomeAssistant: () => homeAssistant.inside,
}));

beforeAll(() => servePage(""));
afterEach(() => {
  unmount();
  vi.unstubAllGlobals();
  homeAssistant.inside = false;
});

const check = (id: string, group: string, fields: Partial<DiagnosticCheck> = {}): DiagnosticCheck => ({
  id,
  group,
  name: id,
  status: "ok",
  value: null,
  message: null,
  hint: null,
  counts: true,
  ...fields,
});

const TEXT = "Boardtape diagnostics, 2026-03-01T12:00:00Z\nResult: failed\n\nTools\n  FAIL     ffmpeg\n";

const REPORT: DiagnosticsReport = {
  generated_at: "2026-03-01T12:00:00Z",
  status: "fail",
  text: TEXT,
  checks: [
    check("version.boardtape", "versions", { name: "Boardtape", value: "9.9.9" }),
    check("tool.ffmpeg", "tools", {
      name: "ffmpeg",
      status: "fail",
      message: "ffmpeg cannot be found or started.",
      hint: "Set tools.ffmpeg.",
    }),
    check("plugin.3", "plugins", { name: "Synthetic Hook", status: "off", message: "It is switched off.", counts: false }),
    check("novel.1", "novel_group", { name: "Something new", status: "novel_status" }),
  ],
};

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

async function open(answer: () => Response) {
  const asked: string[] = [];
  const fetchFn: Fetch = async (input) => {
    const path = new URL(input, "http://mock.test").pathname;
    asked.push(path);
    if (path === "/api/v1/system/diagnostics") return answer();
    if (path === "/api/v1/settings") return json(200, { items: [] });
    return json(200, { state: "signed_in", user: null });
  };
  await render(
    <FetchContext.Provider value={fetchFn}>
      <RouterProvider>
        <SessionProvider>
          <main>
            <h1>Synthetic</h1>
            <h2>Diagnostics</h2>
            <DiagnosticsSection />
          </main>
        </SessionProvider>
      </RouterProvider>
    </FetchContext.Provider>,
  );
  return asked;
}

const row = (name: string) =>
  [...document.querySelectorAll("tbody tr")]
    .find((r) => r.textContent?.includes(name))!
    .querySelectorAll(".data-table-value");

const verdict = () => document.querySelector("h3")?.textContent;

test("the report begins with its verdict, then what is wrong with its hint, before the tables", async () => {
  await open(() =>
    json(200, {
      ...REPORT,
      checks: [
        check("library.1", "storage", { name: "Synthetic Sets", status: "warning", message: "Its disk is nearly full.", hint: "Free some space." }),
        ...REPORT.checks,
        // It is not in use, so the result has it as a warning (CLI-7).
        check("plugin.4", "plugins", { name: "Synthetic Player", status: "fail", message: "It broke.", counts: false }),
      ],
    }),
  );
  expect(verdict()).toBe("1 check failed, with 2 warnings.");
  const list = document.querySelector(".diagnostics-problems")!;
  expect([...list.querySelectorAll("li")].map((li) => li.textContent)).toEqual([
    "Failure ffmpegffmpeg cannot be found or started.Set tools.ffmpeg.",
    "Failure Synthetic PlayerIt broke.",
    "Warning Synthetic SetsIts disk is nearly full.Free some space.",
  ]);
  const before = (a: Element, b: Element) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  const table = document.querySelector("table")!;
  expect(before(document.querySelector("h3")!, list)).toBe(true);
  expect(before(list, table)).toBe(true);
  // The two buttons are side by side, under the verdict.
  const buttons = [...document.querySelectorAll(".settings-actions button")].slice(0, 2);
  expect(buttons.map((b) => b.textContent)).toEqual(["Check again", "Copy the report"]);
  expect(buttons[0].nextElementSibling).toBe(buttons[1]);
  expect(before(buttons[1], table)).toBe(true);
  expect(await violations()).toEqual([]);
});

test("the verdict is the server's result: a plugin instance not checked is counted beside it", async () => {
  const unchecked = (id: number) =>
    check(`plugin.${id}`, "plugins", { name: `Synthetic ${id}`, status: "unknown", message: "It has not been checked yet." });
  const report = (status: string, ...checks: DiagnosticCheck[]) => open(() => json(200, { ...REPORT, status, checks }));
  const beside = () => document.querySelector("h3")!.nextElementSibling!;

  await report("ok", check("tool.ffmpeg", "tools"), unchecked(1), unchecked(2), unchecked(3));
  expect(verdict()).toBe("Every check passed.");
  expect(beside().textContent).toBe("3 plugin instances have not been checked. Check them in Plugins.");
  expect(beside().querySelector("a")!.getAttribute("href")).toBe("/settings/plugins");
  expect(document.querySelector(".diagnostics-problems")).toBeNull();
  unmount();

  await report("warning", check("library.1", "storage", { status: "warning" }), unchecked(1));
  expect(verdict()).toBe("Passed, with 1 warning.");
  expect(beside().textContent).toBe("1 plugin instance has not been checked. Check it in Plugins.");
  unmount();

  // Something else that could not be told is not for Plugins to check.
  await report("ok", check("jobs.worker", "jobs", { status: "unknown" }));
  expect(beside().textContent).toMatch(/^Made /);
});

test("the report lists each group's checks, with their status in words", async () => {
  await open(() => json(200, REPORT));
  const captions = [...document.querySelectorAll("caption")].map((c) => c.textContent);
  expect(captions).toEqual(["Versions", "Tools", "Plugin instances", "novel_group", "Boot-time settings"]);
  expect([...row("ffmpeg")].map((c) => c.textContent)).toEqual([
    "ffmpeg",
    "Failure",
    "ffmpeg cannot be found or started.Set tools.ffmpeg.",
  ]);
  expect(row("Synthetic Hook")[1].textContent).toBe("Off");
  expect(row("Something new")[1].textContent).toBe("novel_status");
  expect(verdict()).toBe("1 check failed.");
  expect(await violations()).toEqual([]);
});

test("the report's lead names boardtape doctor outside Home Assistant only (HA-2)", async () => {
  const lead = () => byText("p", /^How this installation is doing/).textContent ?? "";
  await open(() => json(200, REPORT));
  expect(lead()).toContain("as boardtape doctor also prints it");
  unmount();
  homeAssistant.inside = true;
  await open(() => json(200, REPORT));
  expect(lead()).toBe(
    "How this installation is doing. It changes nothing, and runs no plugin's health check: each plugin instance shows its last one.",
  );
});

test("the report is copied as the server's text, or selected where there is no clipboard", async () => {
  await open(() => json(200, REPORT));
  const said = () => [...document.querySelectorAll('.settings-said[role="status"]')].map((p) => p.textContent);
  const writeText = vi.fn(async () => undefined);
  vi.stubGlobal("navigator", { ...window.navigator, clipboard: { writeText } });
  await click(byText("button", "Copy the report"));
  expect(writeText).toHaveBeenCalledWith(TEXT);
  expect(said()).toEqual(["Copied.", ""]);

  vi.stubGlobal("navigator", { ...window.navigator, clipboard: undefined }); // plain HTTP
  await click(byText("button", "Copy the report"));
  // Said at the text, where the focus is then.
  expect(said()).toEqual(["", "It could not be copied. The text is selected: copy it from there."]);
  const text = document.querySelector("textarea")!;
  expect(text.value).toBe(TEXT);
  expect([text.selectionStart, text.selectionEnd]).toEqual([0, TEXT.length]);
  expect(document.activeElement).toBe(text);
});

test("check again asks for a new report", async () => {
  let made = 0;
  const asked = await open(() => {
    made += 1;
    return json(200, { ...REPORT, ...(made > 1 && { status: "ok", checks: [check("tool.ffmpeg", "tools")] }) });
  });
  await click(byText("button", "Check again"));
  await vi.waitFor(() => expect(verdict()).toBe("Every check passed."));
  expect(asked.filter((p) => p === "/api/v1/system/diagnostics")).toHaveLength(2);
});

test("a report that cannot be made says why", async () => {
  await open(() => json(500, { code: "synthetic", message: "It broke.", hint: "Try again.", retryable: true, fields: [] }));
  expect(document.querySelector('[role="alert"]')?.textContent).toBe("The report could not be made.It broke.Try again.");
});
