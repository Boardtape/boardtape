// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeAll, expect, test, vi } from "vitest";

import type { PluginInstanceOut } from "../../../api/schema";
import { RouterProvider } from "../../../router/router";
import { FetchContext, type Fetch } from "../../../session/http";
import { SessionProvider } from "../../../session/session";
import { byText, choose, click, field, render, servePage, settle, type, unmount, violations } from "../../../test/dom";
import type { LoadedPlugin } from "./calls";
import { InstanceForm } from "./InstanceForm";
import { lampInstance, lampPlugin } from "./test-support";

// The generated form for a plugin the UI has never seen (CFG-3): every setting
// it declares can be edited, a refusal says why beside its field and loses
// nothing, and a secret is write-only (CFG-6). All data is synthetic.

const SECRET = "synthetic key 0001";

beforeAll(() => servePage(""));
afterEach(() => unmount());

interface Sent {
  method: string;
  path: string;
  body: Record<string, unknown>;
}

let sent: Sent[];
let answer: () => Response;

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const refusal = (code: string, fields: [string, string][] = []) =>
  json(422, {
    code,
    message: "The plugin refused these settings.",
    hint: "Correct the fields listed and save again.",
    retryable: false,
    fields: fields.map(([name, message]) => ({ location: "body", field: name, message, code: "synthetic" })),
  });

const fetchFn: Fetch = async (input, init) => {
  const path = new URL(input, "http://mock.test").pathname;
  if (!path.startsWith("/api/v1/plugins/")) return json(200, { state: "signed_in", user: null });
  sent.push({ method: init?.method ?? "GET", path, body: JSON.parse(String(init?.body)) as Record<string, unknown> });
  return answer();
};

async function open(props: { plugin?: LoadedPlugin; instance?: PluginInstanceOut; onSaved?: () => void; onCancel?: () => void } = {}) {
  sent = [];
  answer = () => json(200, lampInstance());
  await render(
    <FetchContext.Provider value={fetchFn}>
      <RouterProvider>
        <SessionProvider>
          <main>
            <h1>Synthetic</h1>
            <InstanceForm {...props} plugin={props.plugin ?? lampPlugin()} />
          </main>
        </SessionProvider>
      </RouterProvider>
    </FetchContext.Provider>,
  );
}

function control<T extends HTMLElement>(label: string): T {
  return document.getElementById(byText<HTMLLabelElement>("label", label).htmlFor) as T;
}

async function write(label: string, value: string) {
  const area = control<HTMLTextAreaElement>(label);
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(area, value);
    area.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

const errorOf = (label: string) => {
  const input = control(label);
  if (input.getAttribute("aria-invalid") !== "true") return null;
  const ids = input.getAttribute("aria-describedby")!.split(" ");
  return ids.map((id) => document.getElementById(id)!).find((e) => e.className === "field-error")?.textContent;
};
const alert = () => document.querySelector('[role="alert"]')?.textContent ?? null;
const said = () => document.querySelector('[role="status"]')?.textContent;
// Everything a page could show or hold of a value: its markup, and what is in its controls.
const page = () =>
  document.documentElement.outerHTML +
  [...document.querySelectorAll<HTMLInputElement>("input, textarea, select")].map((e) => e.value).join("\n");

test("a plugin the UI has never seen is configured, every setting of it", async () => {
  const onSaved = vi.fn();
  await open({ onSaved });
  expect(await violations()).toEqual([]);
  await type(field("Name"), "Synthetic Lamp");
  await type(field("Lamp address"), "lamp.invalid");
  await type(field("Key"), SECRET);
  await type(field("Floors"), "4");
  await type(field("Brightness"), "0.5");
  await click(control("Blinking"));
  await choose(control("Outdoors"), "false");
  await choose(control("Day tone"), '"cold"');
  await write("Rooms", "Hall\nAttic");
  await write("Names", "hall: Blue");
  await write("Note", "Two\nlines");
  await write("Window", '{"start": "20:00"}');
  await write("Limit", '"many"');
  answer = () => json(201, lampInstance());
  await click(byText("button", "Create"));
  expect(sent).toEqual([
    {
      method: "POST",
      path: "/api/v1/plugins/instances",
      body: {
        kind: "player",
        plugin: "synthetic_lamp",
        name: "Synthetic Lamp",
        enabled: true,
        config: {
          address: "lamp.invalid",
          floors: 4,
          brightness: 0.5,
          blinking: true,
          outdoors: false,
          day_tone: "cold",
          rooms: ["Hall", "Attic"],
          names: { hall: "Blue" },
          note: "Two\nlines",
          window: { start: "20:00" },
          limit: "many",
        },
        secrets: { key: SECRET },
      },
    },
  ]);
  expect(said()).toBe("Saved Synthetic Lamp.");
  expect(onSaved).toHaveBeenCalledOnce();
  // From here on it changes what it made.
  expect(byText("button", "Save")).toBeTruthy();
});

test("what is missing or cannot be read is marked, the first focused, and nothing is sent", async () => {
  await open();
  await type(field("Floors"), "many");
  await click(byText("button", "Create"));
  expect(sent).toEqual([]);
  expect(alert()).toBe("Nothing was saved. Correct the fields marked below.");
  expect(errorOf("Name")).toBe("Error: Name it.");
  expect(errorOf("Lamp address")).toBe("Error: This is required.");
  expect(errorOf("Key")).toBe("Error: This is required.");
  expect(errorOf("Floors")).toBe("Error: Enter a whole number.");
  expect(document.activeElement).toBe(field("Name"));
  expect(await violations()).toEqual([]);
  await type(field("Name"), "Synthetic Lamp");
  await click(byText("button", "Create"));
  expect(document.activeElement).toBe(field("Lamp address"));
});

test("a refusal is shown beside its fields, and keeps what was typed (CFG-3)", async () => {
  await open({ instance: lampInstance() });
  await type(field("Floors"), "0");
  await type(field("Backup key"), SECRET);
  answer = () =>
    refusal("plugin_instance.config_invalid", [
      ["config.floors", "Input should be greater than or equal to 1"],
      ["secrets.backup_key", "Value error, too short"],
      ["config", "Value error, one lamp is enough"],
    ]);
  await click(byText("button", "Save"));
  expect(errorOf("Floors")).toBe("Error: Input should be greater than or equal to 1");
  expect(errorOf("Backup key")).toBe("Error: too short");
  expect(alert()).toBe(
    "The plugin refused these settings.one lamp is enoughCorrect the fields listed and save again.",
  );
  expect(document.activeElement).toBe(field("Backup key"));
  expect(field("Floors").value).toBe("0");
  expect(field("Backup key").value).toBe(SECRET);
  expect(said()).toBe("");

  answer = () => refusal("plugin_instance.name_taken");
  await click(byText("button", "Save"));
  expect(errorOf("Name")).toBe("Error: The plugin refused these settings.");
  expect(errorOf("Floors")).toBeNull();
  expect(document.activeElement).toBe(field("Name"));
});

test("a change sends the settings that are set, and the secret only when it was changed", async () => {
  await open({ instance: lampInstance() });
  expect(field("Lamp address").value).toBe("lamp.invalid");
  await type(field("Name"), "Renamed Lamp");
  await click(byText("button", "Save"));
  await type(field("Floors"), "");
  await click(byText("button", "Save"));
  expect(sent.map((s) => [s.method, s.path])).toEqual([
    ["PATCH", "/api/v1/plugins/instances/5"],
    ["PATCH", "/api/v1/plugins/instances/5"],
  ]);
  expect(sent[0].body).toEqual({ name: "Renamed Lamp", enabled: true, secrets: {} });
  expect(sent[1].body).toMatchObject({ config: { address: "lamp.invalid" }, secrets: {} });
});

test("a secret says only whether it is set, and is replaced or cleared; its value is never on the page (CFG-6)", async () => {
  // A server that sent one by mistake.
  const leaking = lampInstance({ config: { address: "lamp.invalid", key: SECRET } });
  await open({ instance: leaking });
  const key = field("Key");
  expect(key.type).toBe("password");
  expect(key.value).toBe("");
  const described = () =>
    key.getAttribute("aria-describedby")!.split(" ").map((id) => document.getElementById(id)?.textContent).join(" ");
  expect(described()).toContain("A value is saved, and is never shown.");
  expect(page()).not.toContain(SECRET);

  // Replaced: gone from the form once it is saved.
  await type(key, SECRET);
  answer = () => json(200, leaking);
  await click(byText("button", "Save"));
  expect(sent[0].body.secrets).toEqual({ key: SECRET });
  expect(field("Key").value).toBe("");
  expect(page()).not.toContain(SECRET);

  // Cleared: a value typed before is not sent.
  await open({ instance: lampInstance({ secrets: [{ name: "key", is_set: true }, { name: "backup_key", is_set: true }] }) });
  await type(field("Backup key"), SECRET);
  await click(control("Clear the saved Backup key"));
  expect(field("Backup key").disabled).toBe(true);
  expect(field("Backup key").value).toBe("");
  expect(await violations()).toEqual([]);
  await click(byText("button", "Save"));
  expect(sent[0].body.secrets).toEqual({ backup_key: null });
});

test("settings that are no longer valid open with why, and what the plugin no longer has is named", async () => {
  const broken = lampInstance({
    config: { address: "lamp.invalid", floors: 0, wattage: 40 },
    state: "invalid_configuration",
    message: "The saved settings are not valid.",
    hint: "Correct them and save.",
    problems: [{ field: "config.floors", message: "Input should be greater than or equal to 1", code: "synthetic" }],
  });
  await open({ instance: broken });
  expect(alert()).toContain("The saved settings are not valid.");
  expect(errorOf("Floors")).toBe("Error: Input should be greater than or equal to 1");
  expect(document.querySelector("main")?.textContent).toContain(
    "Saved settings that this plugin no longer has, which saving removes: wattage.",
  );
  // A save that leaves them so still says so.
  answer = () => json(200, broken);
  await click(byText("button", "Save"));
  expect(alert()).toContain("The saved settings are not valid.");
  expect(errorOf("Floors")).not.toBeNull();
  answer = () => json(200, lampInstance());
  await type(field("Floors"), "2");
  await click(byText("button", "Save"));
  expect(sent[1].body.config).toEqual({ address: "lamp.invalid", floors: 2 });
  expect(alert()).toBeNull();
});

test("a plugin with no settings, and one that cannot describe them, still have a name", async () => {
  await open({ plugin: { ...lampPlugin(), secret_fields: [], config_schema: { type: "object", properties: {} } } });
  expect([...document.querySelectorAll("label")].map((l) => l.textContent)).toEqual(["Name", "Enabled"]);
  const onCancel = vi.fn();
  await open({ plugin: { ...lampPlugin(), secret_fields: [], config_schema: null }, onCancel });
  expect(document.querySelector("main")?.textContent).toContain("This plugin does not describe its settings");
  await click(byText("button", "Cancel"));
  expect(onCancel).toHaveBeenCalledOnce();
  await settle();
  expect(sent).toEqual([]);
});

test("every kind of edit is unsaved until it is saved or undone (#250)", async () => {
  const unsaved = () => {
    const event = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  };
  await open({ instance: lampInstance() });
  expect(unsaved()).toBe(false);
  for (const label of ["Name", "Lamp address"]) {
    const before = field(label).value;
    await type(field(label), "synthetic edit");
    expect(unsaved(), label).toBe(true);
    await type(field(label), before);
    expect(unsaved(), label).toBe(false);
  }
  await click(control("Enabled"));
  expect(unsaved()).toBe(true);
  await click(control("Enabled"));
  expect(unsaved()).toBe(false);
  await type(field("Key"), SECRET);
  expect(unsaved()).toBe(true);
  answer = () => refusal("synthetic");
  await click(byText("button", "Save"));
  expect(unsaved()).toBe(true);
  answer = () => json(200, lampInstance());
  await click(byText("button", "Save"));
  expect(unsaved()).toBe(false);
});
