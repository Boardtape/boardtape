// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { act } from "react";
import { afterEach, beforeAll, beforeEach, expect, test } from "vitest";

import type { DownloaderComponent, PluginInfo, PluginInstanceOut } from "../../../api/schema";
import { url } from "../../../lib/prefix";
import { RouterProvider } from "../../../router/router";
import { FetchContext, type Fetch } from "../../../session/http";
import { SessionProvider } from "../../../session/session";
import { byText, click, field, queryText, render, servePage, settle, type, unmount, violations } from "../../../test/dom";
import { lampInstance, lampPlugin } from "../forms/test-support";
import { SettingsScreen } from "../SettingsScreen";

// The YouTube section (CFG-8, CFG-9): what it downloads with, cookies behind
// their notice, the proxy, and why an option is refused. The plugin's settings
// are as the server describes them. All data is synthetic.

const PREFIX = "/boardtape";
const NOTICE = "Synthetic notice. Use cookies only when necessary.";
const ACCEPT = "I have read this notice about cookies and accept it";
const COOKIES = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSYNTHETIC\tsynthetic-cookie-0001\n";

beforeAll(() => servePage(PREFIX));
afterEach(() => unmount());

const secret = (rest: object) => ({
  anyOf: [{ format: "password", type: "string", writeOnly: true }, { type: "null" }],
  default: null,
  ...rest,
});
const optional = (title: string) => ({ anyOf: [{ type: "string" }, { type: "null" }], default: null, title });

const youtubePlugin = (): PluginInfo => ({
  ...lampPlugin(),
  kind: "source",
  id: "youtube",
  first_party: true,
  state: "ready",
  secret_fields: ["cookies", "proxy_password"],
  config_schema: {
    additionalProperties: false,
    type: "object",
    properties: {
      pot_base_url: { default: "http://pot.invalid:4416", title: "PO-token sidecar address", type: "string" },
      cookies_notice_acknowledged: { default: false, description: NOTICE, title: ACCEPT, type: "boolean" },
      cookies: secret({ contentMediaType: "text/plain", title: "Cookies" }),
      proxy: optional("Proxy address"),
      proxy_username: optional("Proxy user name"),
      proxy_password: secret({ title: "Proxy password" }),
      extra_args: { default: [], items: { type: "string" }, title: "Extra yt-dlp options", type: "array" },
    },
  },
});

const youtube = (fields: Partial<PluginInstanceOut> = {}, cookies = false): PluginInstanceOut =>
  lampInstance({
    kind: "source",
    plugin: "youtube",
    name: "Synthetic Tube",
    config: {},
    secrets: [
      { name: "cookies", is_set: cookies },
      { name: "proxy_password", is_set: false },
    ],
    ...fields,
  });

const component = (fields: Partial<DownloaderComponent>): DownloaderComponent => ({
  id: "yt-dlp",
  name: "yt-dlp",
  status: "ok",
  version: "2026.01.02",
  message: null,
  hint: null,
  ...fields,
});

interface Sent {
  method: string;
  body: { config?: Record<string, unknown>; secrets?: Record<string, unknown> };
}

let plugins: PluginInfo[];
let instances: PluginInstanceOut[];
let downloader: () => Response;
let asked: number;
let sent: Sent[];
let answer: () => Response;
let updated: () => Response;
let updates: number;

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

beforeEach(() => {
  plugins = [youtubePlugin()];
  instances = [youtube()];
  downloader = () => json(200, { items: [component({})] });
  asked = 0;
  sent = [];
  answer = () => json(200, youtube({ updated_at: "2026-11-03T11:00:00Z" }));
  updates = 0;
  updated = () =>
    json(200, {
      outcome: "installed",
      newest: "2099.01.02",
      bundled: "2026.01.02",
      used: "2099.01.02",
      replaced: null,
      message: "yt-dlp 2099.01.02 is installed, and the next download uses it.",
    });
});

const fetchFn: Fetch = async (input, init) => {
  const path = new URL(input, "http://mock.test").pathname.slice(PREFIX.length);
  const method = init?.method ?? "GET";
  if (!path.includes("/plugins")) return json(200, { state: "signed_in", user: null });
  if (path === "/api/v1/plugins") return json(200, { items: plugins });
  if (path === "/api/v1/plugins/instances") return json(200, { items: instances, next_cursor: null });
  if (path === "/api/v1/plugins/instances/5/downloader") {
    asked += 1;
    return downloader();
  }
  if (path === "/api/v1/plugins/youtube/yt-dlp/update" && method === "POST") {
    updates += 1;
    return updated();
  }
  if (path === "/api/v1/plugins/instances/5" && method === "PATCH") {
    sent.push({ method, body: JSON.parse(String(init?.body)) as Sent["body"] });
    return answer();
  }
  return json(404, {});
};

async function open() {
  window.history.replaceState(null, "", url("/settings/sources"));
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

async function chooseFile(content: string | Uint8Array<ArrayBuffer>, size?: number) {
  const input = field("Cookies file");
  const file = new File([content], "cookies.txt", { type: "text/plain" });
  if (size !== undefined) Object.defineProperty(file, "size", { value: size });
  await act(async () => {
    Object.defineProperty(input, "files", { value: [file], configurable: true });
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await settle();
}

const control = (label: string) => document.getElementById(byText<HTMLLabelElement>("label", label).htmlFor)!;
const describedBy = (label: string) =>
  (control(label).getAttribute("aria-describedby") ?? "")
    .split(" ")
    .map((id) => document.getElementById(id)?.textContent)
    .join(" ");
const row = (name: string) =>
  [...document.querySelectorAll("tbody tr")].find((r) => r.querySelector(".settings-name")?.textContent === name)!
    .textContent;
const text = () => document.querySelector("main")!.textContent ?? "";
const page = () =>
  document.documentElement.outerHTML +
  [...document.querySelectorAll<HTMLInputElement>("input, textarea, select")].map((e) => e.value).join("\n");
const unsaved = () => {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
};

test("the versions, the sidecar and whether there are cookies are shown in words (CFG-8)", async () => {
  downloader = () =>
    json(200, {
      items: [
        component({ message: "The version that comes with Boardtape." }),
        component({ id: "deno", name: "Deno", status: "fail", version: null, message: "It is missing." }),
        component({
          id: "pot-sidecar",
          name: "PO-token sidecar",
          status: "warn",
          version: "2.1.0",
          message: "It does not match the plugin.",
          hint: "Update the sidecar.",
        }),
        component({ id: "synthetic", name: "Synthetic part", status: "synthetic_state" }),
      ],
    });
  await open();
  for (const words of ["2026.01.02", "OK", "comes with Boardtape"]) expect(row("yt-dlp")).toContain(words);
  for (const words of ["Not known", "Failure", "It is missing."]) expect(row("Deno")).toContain(words);
  for (const words of ["2.1.0", "Warning", "does not match", "Update the sidecar."]) {
    expect(row("PO-token sidecar")).toContain(words);
  }
  expect(row("Synthetic part")).toContain("synthetic_state");
  expect(row("Cookies")).toContain("Not configured");
  expect(await violations()).toEqual([]);

  instances = [youtube({ config: { cookies_notice_acknowledged: true } }, true)];
  await open();
  expect(row("Cookies")).toContain("Configured");
});

test("the check runs again when asked, and after a save", async () => {
  await open();
  expect(asked).toBe(1);
  downloader = () => json(200, { items: [component({ version: "2026.03.04" })] });
  await click(byText("button", /^Check again/));
  expect(asked).toBe(2);
  expect(row("yt-dlp")).toContain("2026.03.04");
  expect(queryText('[role="status"]', "Checked.")).toBeTruthy();
  await type(field("Proxy address"), "http://proxy.invalid:3128");
  await click(byText("button", "Save"));
  expect(sent[0].body).toMatchObject({ config: { proxy: "http://proxy.invalid:3128" }, secrets: {} });
  expect(asked).toBe(3);
});

test("Update yt-dlp now says what it did, and the versions are read again (SRC-8)", async () => {
  await open();
  expect(text()).toContain("never looks for one by itself");
  expect(updates).toBe(0);
  downloader = () =>
    json(200, { items: [component({ version: "2099.01.02", message: "Installed by Update yt-dlp now." })] });
  await click(byText("button", "Update yt-dlp now"));
  expect(updates).toBe(1);
  expect(queryText('[role="status"]', "yt-dlp 2099.01.02 is installed, and the next download uses it.")).toBeTruthy();
  expect(asked).toBe(2);
  expect(row("yt-dlp")).toContain("Installed by Update yt-dlp now.");
  expect(await violations()).toEqual([]);
});

test("an update that is refused says why, and changes nothing on the page", async () => {
  updated = () =>
    json(409, {
      code: "yt_dlp.self_test_failed",
      message: "The new yt-dlp failed its self-test, so it is not used: synthetic.",
      hint: "The yt-dlp in use is unchanged.",
      retryable: false,
      fields: [],
    });
  await open();
  await click(byText("button", "Update yt-dlp now"));
  const alert = document.querySelector('[role="alert"]')!.textContent;
  for (const words of ["yt-dlp was not updated.", "failed its self-test", "is unchanged"]) {
    expect(alert).toContain(words);
  }
  expect(byText<HTMLButtonElement>("button", "Update yt-dlp now").disabled).toBe(false);
  expect(row("yt-dlp")).toContain("2026.01.02");
});

test("a check that fails says so, and leaves the settings usable", async () => {
  downloader = () =>
    json(504, { code: "synthetic", message: "It took too long.", hint: "Try again.", retryable: true, fields: [] });
  await open();
  const alert = document.querySelector('[role="alert"]')!.textContent;
  for (const words of ["could not be checked", "It took too long.", "Try again."]) expect(alert).toContain(words);
  expect(field("Proxy address").disabled).toBe(false);
});

test("no cookies file can be chosen before the notice is accepted (CFG-9)", async () => {
  await open();
  const accept = control(ACCEPT) as HTMLInputElement;
  expect(accept.checked).toBe(false);
  expect(describedBy(ACCEPT)).toContain(NOTICE);
  expect(field("Cookies file").disabled).toBe(true);
  await click(accept);
  expect(field("Cookies file").disabled).toBe(false);

  await chooseFile(COOKIES);
  expect(text()).toContain("cookies.txt is chosen, and not saved yet.");
  expect(unsaved()).toBe(true);
  // Taking the acceptance back forgets the file.
  await click(accept);
  expect(text()).not.toContain("cookies.txt is chosen");
  expect(unsaved()).toBe(false);
});

test("the cookies are sent whole, line breaks included, and never shown", async () => {
  await open();
  await click(control(ACCEPT));
  await chooseFile(COOKIES);
  expect(page()).not.toContain("synthetic-cookie-0001");
  answer = () =>
    json(200, youtube({ config: { cookies_notice_acknowledged: true }, updated_at: "2026-11-03T11:00:00Z" }, true));
  await click(byText("button", "Save"));
  expect(sent).toEqual([
    {
      method: "PATCH",
      body: {
        name: "Synthetic Tube",
        enabled: true,
        config: { cookies_notice_acknowledged: true },
        secrets: { cookies: COOKIES },
      },
    },
  ]);
  expect(page()).not.toContain("synthetic-cookie-0001");
  expect(text()).not.toContain("cookies.txt is chosen");
  expect(row("Cookies")).toContain("Configured");
  expect(describedBy("Cookies file")).toContain("A value is saved, and is never shown. Choose another file");
  expect(unsaved()).toBe(false);

  await click(control("Clear the saved Cookies file"));
  await click(byText("button", "Save"));
  expect(sent[1].body.secrets).toEqual({ cookies: null });
});

test("a file that is empty or far too large is not taken, and an earlier choice is dropped", async () => {
  await open();
  await click(control(ACCEPT));
  await chooseFile(COOKIES);
  await chooseFile("x", 512 * 1024 + 1);
  expect(text()).toContain("cookies.txt was not read: it is larger than 512 KiB.");
  await chooseFile("");
  expect(text()).toContain("cookies.txt is empty.");
  // Opening the chooser and choosing nothing leaves nothing chosen.
  await chooseFile(COOKIES);
  await click(field("Cookies file"));
  expect(text()).not.toContain("cookies.txt is");
  await click(byText("button", "Save"));
  expect(sent[0].body.secrets).toEqual({});
});

test("what the server refuses is said beside its field, cookies and options alike", async () => {
  await open();
  await click(control(ACCEPT));
  await chooseFile("synthetic");
  answer = () =>
    json(422, {
      code: "plugin_instance.invalid_configuration",
      message: "The plugin refused these settings.",
      hint: null,
      retryable: false,
      fields: [
        { location: "body", field: "config.extra_args.0", message: "Value error, --exec is not allowed: it runs programs.", code: "x" },
        { location: "body", field: "secrets.cookies", message: "Value error, Line 1 is not a cookie.", code: "x" },
      ],
    });
  await click(byText("button", "Save"));
  expect(describedBy("Extra yt-dlp options")).toContain("Item 1: --exec is not allowed: it runs programs.");
  expect(describedBy("Cookies file")).toContain("Error: Line 1 is not a cookie.");
  // Nothing typed or chosen is lost.
  expect(unsaved()).toBe(true);
  expect(await violations()).toEqual([]);
});

test("saved settings that are no longer valid open with why", async () => {
  instances = [
    youtube(
      {
        state: "invalid_configuration",
        message: "The saved settings are not valid.",
        problems: [{ field: "secrets.cookies", message: "Accept the notice about cookies first.", code: "x" }],
      },
      true,
    ),
  ];
  await open();
  expect(text()).toContain("Invalid configuration");
  expect(describedBy("Cookies file")).toContain("Accept the notice about cookies first.");
});

test("without a YouTube source, or its plugin, the way to one is shown, and other sources are named", async () => {
  instances = [youtube({ id: 8, plugin: "synthetic_source", name: "Synthetic Other" })];
  await open();
  expect(byText<HTMLAnchorElement>("a", "Set up YouTube").getAttribute("href")).toBe(
    `${PREFIX}/settings/plugins/new/source/youtube`,
  );
  expect(byText<HTMLAnchorElement>("a", "Synthetic Other").getAttribute("href")).toBe(`${PREFIX}/settings/plugins/8`);
  expect(asked).toBe(0);
  expect(await violations()).toEqual([]);

  plugins = [];
  instances = [];
  await open();
  expect(text()).toContain("The YouTube plugin is not loaded.");
});
