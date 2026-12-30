// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, expect, test } from "vitest";

import type { PluginInfo, PluginInstanceOut } from "../../../api/schema";
import { url } from "../../../lib/prefix";
import { RouterProvider } from "../../../router/router";
import { FetchContext, type Fetch } from "../../../session/http";
import { SessionProvider } from "../../../session/session";
import { byText, click, field, queryText, render, servePage, type, unmount, violations } from "../../../test/dom";
import { lampInstance, lampPlugin } from "../forms/test-support";
import { SettingsScreen } from "../SettingsScreen";
import { placeOf } from "./addresses";

// The plugins' section (CFG-3 to CFG-5), with a plugin the UI has never seen.
// All data is synthetic.

const PREFIX = "/boardtape";

beforeAll(() => servePage(PREFIX));
afterEach(() => unmount());

let plugins: PluginInfo[];
let instances: PluginInstanceOut[];
let requests: string[];
let failing: string | null;
// What deleting instance 5 answers: null for a deletion.
let refusal: string | null;

beforeEach(() => {
  plugins = [lampPlugin()];
  instances = [];
  requests = [];
  failing = null;
  refusal = null;
});

const importer = (): PluginInfo => ({
  ...lampPlugin(),
  kind: "setlist",
  id: "synthetic_importer",
  first_party: true,
  state: "ready",
  secret_fields: [],
  config_schema: { type: "object", properties: {} },
});

const broken = (fields: Partial<PluginInfo> = {}): PluginInfo => ({
  ...lampPlugin(),
  id: "synthetic_broken",
  version: null,
  state: "failed_to_load",
  error: "ImportError: no synthetic module",
  config_schema: null,
  secret_fields: [],
  ...fields,
});

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const fetchFn: Fetch = async (input, init) => {
  const { pathname, searchParams } = new URL(input, "http://mock.test");
  const key = `${init?.method ?? "GET"} ${pathname.slice(PREFIX.length)}`;
  if (!key.includes("/plugins")) return json(200, { state: "signed_in", user: null });
  requests.push(key);
  if (failing === key) {
    return json(500, { code: "synthetic", message: "It broke.", hint: "Try again.", retryable: true, fields: [] });
  }
  if (key === "GET /api/v1/plugins") return json(200, { items: plugins });
  if (key === "GET /api/v1/plugins/instances") {
    // Two pages, when there are two instances.
    const at = Number(searchParams.get("cursor") ?? 0);
    return json(200, { items: instances.slice(at, at + 1), next_cursor: at + 1 < instances.length ? String(at + 1) : null });
  }
  if (key === "POST /api/v1/plugins/instances") {
    instances = [...instances, lampInstance()];
    return json(201, lampInstance());
  }
  if (key === "DELETE /api/v1/plugins/instances/5") {
    if (refusal) {
      return json(409, { code: "plugin_instance.in_use", message: refusal, hint: "Disable it instead.", retryable: false, fields: [] });
    }
    instances = instances.filter((i) => i.id !== 5);
    return new Response(null, { status: 204 });
  }
  if (key === "POST /api/v1/plugins/instances/5/health") {
    const health = { status: "warn", message: "The bulb is old.", hint: "Replace it.", checked_at: "2026-11-02T09:30:00Z" };
    return json(200, lampInstance({ health }));
  }
  return json(404, {});
};

async function open(path: `/${string}` = "/settings/plugins") {
  window.history.replaceState(null, "", url(path));
  await render(
    <FetchContext.Provider value={fetchFn}>
      <RouterProvider>
        <SessionProvider>
          <main>
            <SettingsScreen />
          </main>
        </SessionProvider>
      </RouterProvider>
    </FetchContext.Provider>,
  );
}

const text = () => document.querySelector("main")?.textContent ?? "";
const table = (caption: string) =>
  [...document.querySelectorAll("table")].find((t) => t.caption?.textContent === caption)!;
const row = (caption: string, name: string) =>
  [...table(caption).querySelectorAll("tbody tr")].find((r) => r.textContent?.includes(name))!;
const said = () => document.querySelector('.settings-section > [role="status"]')?.textContent;

test("each plugin is listed with its kind, version and state, and one that failed with why (CFG-4)", async () => {
  // Two that failed may share an id, and a package that cannot be read has no kind.
  plugins = [
    lampPlugin(),
    importer(),
    { ...lampPlugin(), id: "synthetic_wrong", state: "invalid_configuration" },
    { ...lampPlugin(), id: "synthetic_new", state: "synthetic_state" },
    broken(),
    broken({ error: "duplicate", version: "2.0" }),
    broken({ id: "synthetic.dist-info", kind: null }),
  ];
  await open();
  const lamp = row("Installed plugins", "synthetic_lamp").textContent;
  for (const words of ["Third party", "Player", "0.1", "Not configured", "Set up"]) expect(lamp).toContain(words);
  const alone = row("Installed plugins", "synthetic_importer").textContent;
  for (const words of ["Comes with Boardtape", "Ready", "Works without being set up", "Nothing to set up"]) {
    expect(alone).toContain(words);
  }
  expect(row("Installed plugins", "synthetic_wrong").textContent).toContain("Invalid configuration");
  expect(row("Installed plugins", "synthetic_new").textContent).toContain("synthetic_state");
  const failed = row("Installed plugins", "synthetic_broken");
  for (const words of ["Failed to load", "ImportError: no synthetic module", "Not known", "restart Boardtape"]) {
    expect(failed.textContent).toContain(words);
  }
  expect(failed.querySelector("a")).toBeNull();
  expect(table("Installed plugins").querySelectorAll("tbody tr")).toHaveLength(7);
  expect(text()).toContain("Nothing is set up yet.");
  expect(await violations()).toEqual([]);
});

test("an instance shows its state and last health check, and is checked again on request (CFG-5)", async () => {
  instances = [
    lampInstance({ id: 4, name: "Other Lamp", state: "disabled", message: "The instance is disabled.", hint: "Enable it." }),
    lampInstance(),
  ];
  await open();
  expect(row("Plugin instances", "Other Lamp").textContent).toContain("The instance is disabled.");
  expect(row("Plugin instances", "Synthetic Lamp").textContent).toContain("Not checked yet");
  await click(document.querySelector<HTMLElement>('button[aria-label="Check Synthetic Lamp now"]')!);
  const checked = row("Plugin instances", "Synthetic Lamp");
  for (const words of ["Warning", "The bulb is old.", "Replace it."]) expect(checked.textContent).toContain(words);
  expect(checked.querySelector("time")?.dateTime).toBe("2026-11-02T09:30:00Z");
  expect(said()).toBe("Checked Synthetic Lamp: Warning.");
  expect(row("Installed plugins", "synthetic_lamp").textContent).toContain("Add another");
  expect(await violations()).toEqual([]);

  failing = "POST /api/v1/plugins/instances/5/health";
  await click(document.querySelector<HTMLElement>('button[aria-label="Check Synthetic Lamp now"]')!);
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("Synthetic Lamp could not be checked.");
});

test("a plugin the UI has never seen is set up from the list, and is then in it (CFG-3)", async () => {
  await open();
  await click(row("Installed plugins", "synthetic_lamp").querySelector("a")!);
  expect(window.location.pathname).toBe(url("/settings/plugins/new/player/synthetic_lamp"));
  expect(byText("h3", "Set up synthetic_lamp")).toBeTruthy();
  expect(await violations()).toEqual([]);
  await type(field("Name"), "Synthetic Lamp");
  await type(field("Lamp address"), "lamp.invalid");
  await type(field("Key"), "synthetic key 0001");
  await click(byText("button", "Create"));
  expect(window.location.pathname).toBe(url("/settings/plugins"));
  expect(said()).toBe("Added Synthetic Lamp.");
  expect(row("Plugin instances", "Synthetic Lamp")).toBeTruthy();
  expect(text()).not.toContain("synthetic key 0001");
});

test("an instance is changed at an address of its own (UI-5)", async () => {
  instances = [lampInstance()];
  await open("/settings/plugins/5");
  expect(byText("h3", "Synthetic Lamp")).toBeTruthy();
  expect(field("Lamp address").value).toBe("lamp.invalid");
  expect(text()).toContain("Not checked yet");
  expect(await violations()).toEqual([]);
  await click(byText("button", "Cancel"));
  expect(window.location.pathname).toBe(url("/settings/plugins"));
});

test("a form with unsaved edits is not left without asking, by a link or by Cancel (#250)", async () => {
  instances = [lampInstance()];
  await open("/settings/plugins/5");
  await type(field("Lamp address"), "other.invalid");
  for (const [selector, words] of [
    ["a", "Subscriptions"],
    ["a", "All plugins"],
    ["button", "Cancel"],
  ]) {
    await click(byText(selector, words));
    await click(byText("dialog button", "Stay"));
    expect(window.location.pathname).toBe(url("/settings/plugins/5"));
    expect(field("Lamp address").value).toBe("other.invalid");
  }
  await click(byText("button", "Cancel"));
  await click(byText("dialog button", "Leave"));
  expect(window.location.pathname).toBe(url("/settings/plugins"));
});

test("an instance is deleted from its page, after a confirmation (CFG-12)", async () => {
  instances = [lampInstance()];
  await open("/settings/plugins/5");
  await click(byText("button", "Delete Synthetic Lamp"));
  expect(byText("dialog h2", "Delete Synthetic Lamp?")).toBeTruthy();
  expect(document.querySelector("dialog")?.textContent).toContain("in that performance's history");
  await click(byText("dialog button", "Cancel"));
  expect(requests.filter((r) => r.startsWith("DELETE"))).toEqual([]);

  await click(byText("button", "Delete Synthetic Lamp"));
  await click(byText("dialog button", "Delete instance"));
  expect(requests).toContain("DELETE /api/v1/plugins/instances/5");
  expect(window.location.pathname).toBe(url("/settings/plugins"));
  expect(said()).toBe("Deleted Synthetic Lamp.");
  expect(text()).toContain("Nothing is set up yet.");
});

test("a deletion the server refuses says what uses the instance, and keeps it (CFG-12)", async () => {
  instances = [lampInstance()];
  refusal = "'Synthetic Lamp' cannot be deleted while it is in use: the library 'Synthetic Sets' notifies it as a player.";
  await open("/settings/plugins/5");
  await click(byText("button", "Delete Synthetic Lamp"));
  await click(byText("dialog button", "Delete instance"));
  const alert = document.querySelector('[role="alert"]')?.textContent ?? "";
  expect(alert).toContain("Synthetic Lamp could not be deleted.");
  expect(alert).toContain("the library 'Synthetic Sets' notifies it as a player");
  expect(window.location.pathname).toBe(url("/settings/plugins/5"));
  expect(await violations()).toEqual([]);
});

test("an instance whose plugin did not load says so, and has no form", async () => {
  plugins = [broken({ id: "synthetic_lamp" })];
  instances = [lampInstance({ state: "plugin_unavailable", message: "The plugin failed to load.", hint: "Reinstall it." })];
  await open("/settings/plugins/5");
  expect(text()).toContain("The plugin failed to load.");
  expect(document.querySelector("form")).toBeNull();
  await open("/settings/plugins/new/player/synthetic_lamp");
  expect(text()).toContain("No player plugin named synthetic_lamp is loaded.");
  await open("/settings/plugins/6");
  expect(text()).toContain("There is no plugin instance 6.");
});

test("a webhook's forms here lead to the settings for each media server too (PLY-4, #619)", async () => {
  plugins = [{ ...lampPlugin(), id: "webhook" }, lampPlugin()];
  instances = [lampInstance({ plugin: "webhook" })];
  for (const path of ["/settings/plugins/new/player/webhook", "/settings/plugins/5"] as const) {
    await open(path);
    expect(byText("a", "Notify Jellyfin, Plex or Navidrome").getAttribute("rel")).toBe("noopener noreferrer");
  }
  await open("/settings/plugins/new/player/synthetic_lamp");
  expect(text()).not.toContain("Notify Jellyfin");
});

test("a list that cannot be read says why", async () => {
  failing = "GET /api/v1/plugins";
  await open();
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("The plugins could not be read.");
  expect(queryText("caption", "Installed plugins")).toBeUndefined();
});

test("only the section's own addresses are its places", () => {
  expect(placeOf("settings/plugins")).toEqual({ at: "lists" });
  expect(placeOf("settings/plugins/12")).toEqual({ at: "instance", id: 12 });
  expect(placeOf("settings/plugins/new/setlist/1001tracklists")).toEqual({
    at: "new",
    kind: "setlist",
    plugin: "1001tracklists",
  });
  for (const path of ["settings/plugins/0", "settings/plugins/x", "settings/plugins/new", "settings/plugins/new/player/A", "settings/pluginsx", "settings/players"]) {
    expect(placeOf(path)).toBeNull();
  }
});
