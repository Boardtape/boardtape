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
  expect(document.querySelector("main p .status-badge")?.textContent).toBe("A check failed");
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
  const said = () => document.querySelector('.settings-said[role="status"]')?.textContent;
  const writeText = vi.fn(async () => undefined);
  vi.stubGlobal("navigator", { ...window.navigator, clipboard: { writeText } });
  await click(byText("button", "Copy as text"));
  expect(writeText).toHaveBeenCalledWith(TEXT);
  expect(said()).toBe("Copied.");

  vi.stubGlobal("navigator", { ...window.navigator, clipboard: undefined }); // plain HTTP
  await click(byText("button", "Copy as text"));
  expect(said()).toContain("It could not be copied.");
  const text = document.querySelector("textarea")!;
  expect(text.value).toBe(TEXT);
  expect([text.selectionStart, text.selectionEnd]).toEqual([0, TEXT.length]);
});

test("check again asks for a new report", async () => {
  let made = 0;
  const asked = await open(() => {
    made += 1;
    return json(200, { ...REPORT, status: made === 1 ? "fail" : "ok" });
  });
  await click(byText("button", "Check again"));
  await vi.waitFor(() => expect(document.querySelector("main p .status-badge")?.textContent).toBe("Every check passed"));
  expect(asked.filter((p) => p === "/api/v1/system/diagnostics")).toHaveLength(2);
});

test("a report that cannot be made says why", async () => {
  await open(() => json(500, { code: "synthetic", message: "It broke.", hint: "Try again.", retryable: true, fields: [] }));
  expect(document.querySelector('[role="alert"]')?.textContent).toBe("The report could not be made.It broke.Try again.");
});
