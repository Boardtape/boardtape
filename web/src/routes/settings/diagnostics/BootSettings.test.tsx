// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, expect, test } from "vitest";

import type { BootSetting } from "../../../api/schema";
import { RouterProvider } from "../../../router/router";
import { FetchContext, type Fetch } from "../../../session/http";
import { SessionProvider } from "../../../session/session";
import { render, servePage, unmount, violations } from "../../../test/dom";
import { DiagnosticsSection } from "./DiagnosticsSection";

// The boot-time settings (CFG-2, SEC-7). All data is synthetic, and none of
// the settings is one that Boardtape has.

beforeAll(() => servePage(""));
afterEach(() => unmount());

const setting = (name: string, fields: Partial<BootSetting> = {}): BootSetting => ({
  name,
  environment_variable: `BOARDTAPE__${name.replace(".", "__").toUpperCase()}`,
  value: null,
  secret: false,
  is_set: true,
  origin: "default",
  origin_name: null,
  ...fields,
});

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

async function open(answer: () => Response) {
  const fetchFn: Fetch = async (input) =>
    new URL(input, "http://mock.test").pathname === "/api/v1/settings"
      ? answer()
      : json(200, { state: "signed_in", user: null });
  await render(
    <FetchContext.Provider value={fetchFn}>
      <RouterProvider>
        <SessionProvider>
          <main>
            <h1>Synthetic</h1>
            <DiagnosticsSection />
          </main>
        </SessionProvider>
      </RouterProvider>
    </FetchContext.Provider>,
  );
}

const cells = (name: string) =>
  [...[...document.querySelectorAll("tbody tr")].find((r) => r.textContent?.includes(name))!.querySelectorAll(".data-table-value")].map(
    (c) => c.textContent,
  );

test("settings the UI has never heard of are listed, with their values and where they came from", async () => {
  await open(() =>
    json(200, {
      items: [
        setting("novel.flavour", {
          value: "synthetic",
          origin: "environment",
          origin_name: "BOARDTAPE__NOVEL__FLAVOUR",
        }),
        setting("novel.level", { value: 0, origin: "config_file", origin_name: "/data/config.yaml" }),
        setting("novel.on", { value: false, origin: "environment", origin_name: "BOARDTAPE__NOVEL" }),
        setting("novel.names", { value: ["a", "b"], origin: "secret_file", origin_name: "/run/secrets/novel__names" }),
        setting("novel.empty", { value: [], is_set: false }),
        setting("novel.unset", { is_set: false }),
        setting("novel.map", { value: { a: 1 }, origin: "synthetic_origin" }),
      ],
    }),
  );
  expect(cells("novel.flavour")).toEqual(["novel.flavourBOARDTAPE__NOVEL__FLAVOUR", "synthetic", "Environment variable"]);
  expect(cells("novel.level").slice(1)).toEqual(["0", "Configuration file/data/config.yaml"]);
  expect(cells("novel.on").slice(1)).toEqual(["false", "Environment variableBOARDTAPE__NOVEL"]);
  expect(cells("novel.names").slice(1)).toEqual(["a, b", "Docker secret/run/secrets/novel__names"]);
  expect(cells("novel.empty").slice(1)).toEqual(["None", "Default"]);
  expect(cells("novel.unset").slice(1)).toEqual(["Not set", "Default"]);
  expect(cells("novel.map").slice(1)).toEqual(['{"a":1}', "synthetic_origin"]);
  expect(await violations()).toEqual([]);
  // Read-only: nothing to type in or press.
  expect(document.querySelectorAll("main :is(input, select, textarea, button)")).toHaveLength(0);
});

test("a secret says only whether it is set, even if its value were sent", async () => {
  await open(() =>
    json(200, {
      items: [
        setting("novel.key", { secret: true, value: "synthetic key 0001" }),
        setting("novel.other", { secret: true, is_set: false }),
      ],
    }),
  );
  expect(cells("novel.key")[1]).toBe("Set, and never shown");
  expect(cells("novel.other")[1]).toBe("Not set");
  expect(document.documentElement.outerHTML).not.toContain("synthetic key 0001");
});

test("settings that cannot be read say why", async () => {
  await open(() => json(500, { code: "synthetic", message: "It broke.", hint: "Try again.", retryable: true, fields: [] }));
  expect(document.querySelector('[role="alert"]')?.textContent).toBe(
    "The boot-time settings could not be read.It broke.Try again.",
  );
});
