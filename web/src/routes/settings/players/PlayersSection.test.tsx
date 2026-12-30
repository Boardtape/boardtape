// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";

import type {
  FoundMusicAssistant,
  LibraryOut,
  LibrarySource,
  NotificationResult,
  PluginInfo,
  PluginInstanceOut,
} from "../../../api/schema";
import { url } from "../../../lib/prefix";
import { RouterProvider } from "../../../router/router";
import { FetchContext, type Fetch } from "../../../session/http";
import { SessionProvider } from "../../../session/session";
import { byText, click, field, queryText, render, servePage, type, unmount, violations } from "../../../test/dom";
import { lampInstance, lampPlugin } from "../forms/test-support";
import { SettingsScreen } from "../SettingsScreen";
import { placeOf } from "./addresses";

// The players' section (CFG-1, CFG-11, PLY-6, PLY-7), against a stand-in for
// the server that keeps what it is sent. All data is synthetic.

const PREFIX = "/boardtape";
const TOKEN = "synthetic-token-0001";
const FOUND_URL = "http://music-assistant.invalid:8095";

beforeAll(() => servePage(PREFIX));
afterEach(() => unmount());

// Whether the page came through Home Assistant is read once from its address,
// so it is answered here.
const homeAssistant = vi.hoisted(() => ({ inside: false }));
vi.mock("../../../lib/home-assistant", async (original) => ({
  ...(await original<object>()),
  insideHomeAssistant: () => homeAssistant.inside,
}));

let plugins: PluginInfo[];
let players: PluginInstanceOut[];
let libraries: LibraryOut[];
let sources: LibrarySource[];
let found: { searched: boolean; items: FoundMusicAssistant[] };
let notification: NotificationResult;
let requests: { key: string; body: unknown }[];
// What a call answers in place of its own answer.
let refusals: Record<string, { status: number; message: string }>;

const musicAssistant = (): PluginInfo => ({
  kind: "player",
  id: "music_assistant",
  version: "0.1",
  state: "not_configured",
  error: null,
  capabilities: [],
  first_party: true,
  secret_fields: ["token"],
  config_schema: {
    type: "object",
    additionalProperties: false,
    required: ["url", "token"],
    properties: {
      url: { title: "Address", type: "string", description: "Where it is." },
      token: { title: "Token", type: "string", format: "password", writeOnly: true },
      library_source: { title: "Library source", anyOf: [{ type: "string" }, { type: "null" }], default: null },
      timeout_seconds: { title: "Time limit in seconds", type: "number", default: 10 },
    },
  },
});

const musicAssistantPlayer = (config: Record<string, unknown> = {}): PluginInstanceOut =>
  lampInstance({
    id: 7,
    plugin: "music_assistant",
    name: "Music Assistant",
    config: { url: FOUND_URL, ...config },
    secrets: [{ name: "token", is_set: true }],
  });

const library = (id: number, name: string, playerIds: number[] = []): LibraryOut => ({
  id,
  name,
  storage: { id: 100 + id, plugin: "local", name },
  path_layout: "{performer} - {title}.m4a",
  genre: "DJ Set",
  player_instance_ids: playerIds,
  created_at: "2026-11-01T11:00:00Z",
  updated_at: "2026-11-01T11:00:00Z",
});

const source = (fields: Partial<LibrarySource> = {}): LibrarySource => ({
  id: "filesystem_local--synthetic1",
  name: "Synthetic Sets",
  domain: "filesystem_local",
  available: true,
  content_type: "music",
  folders: ["Synthetic Artist One", "Synthetic Artist Two"],
  chosen: false,
  ...fields,
});

const aFound = (fields: Partial<FoundMusicAssistant> = {}): FoundMusicAssistant => ({
  url: FOUND_URL,
  name: "Synthetic House",
  version: "2.10.16",
  base_url: "http://192.0.2.10:8095",
  supported: true,
  ready: true,
  hint: null,
  ...fields,
});

beforeEach(() => {
  homeAssistant.inside = false;
  plugins = [musicAssistant(), lampPlugin()];
  players = [];
  libraries = [library(1, "Synthetic Sets")];
  sources = [source(), source({ id: "filesystem_smb--synthetic2", name: "Other", available: false, content_type: "sound_effects", folders: [] })];
  found = { searched: false, items: [] };
  notification = {
    delivered: true,
    detail: "It arrived.",
    hint: null,
    retryable: false,
    retry_after_ms: null,
    sent_at: "2026-11-02T09:30:00Z",
  };
  requests = [];
  refusals = {};
});

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const fetchFn: Fetch = async (input, init) => {
  const { pathname } = new URL(input, "http://mock.test");
  const key = `${init?.method ?? "GET"} ${pathname.slice(PREFIX.length)}`;
  if (!/\/(plugins|libraries)/.test(key)) return json(200, { state: "signed_in", user: null });
  const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : undefined;
  requests.push({ key, body });
  const refusal = refusals[key];
  if (refusal) {
    const { status, message } = refusal;
    return json(status, { code: "synthetic", message, hint: "Try something else.", retryable: true, fields: [] });
  }
  const page = (items: unknown[]) => json(200, { items, next_cursor: null });
  if (key === "GET /api/v1/plugins") return json(200, { items: plugins });
  if (key === "GET /api/v1/plugins/instances") return page([lampInstance({ id: 3, kind: "storage", name: "A Folder" }), ...players]);
  if (key === "GET /api/v1/plugins/music-assistant/found") return json(200, found);
  if (key === "GET /api/v1/libraries") return page(libraries);

  const ofLibrary = /^(GET|PATCH) \/api\/v1\/libraries\/(\d+)$/.exec(key);
  if (ofLibrary) {
    const id = Number(ofLibrary[2]);
    if (ofLibrary[1] === "PATCH") libraries = libraries.map((l) => (l.id === id ? { ...l, ...body } : l));
    return json(200, libraries.find((l) => l.id === id));
  }
  if (key === "POST /api/v1/plugins/instances") {
    const { secrets, ...sent } = body as { secrets: object };
    const made = lampInstance({ ...sent, id: 7, secrets: Object.keys(secrets).map((name) => ({ name, is_set: true })) });
    players = [...players, made];
    return json(201, made);
  }
  const deleting = /^DELETE \/api\/v1\/plugins\/instances\/(\d+)$/.exec(key);
  if (deleting) {
    if (!players.some((p) => p.id === Number(deleting[1]))) return json(404, {});
    players = players.filter((p) => p.id !== Number(deleting[1]));
    return new Response(null, { status: 204 });
  }
  const ofPlayer = /^(GET|POST|PATCH) \/api\/v1\/plugins\/instances\/(\d+)(.*)$/.exec(key);
  const player = players.find((p) => p.id === Number(ofPlayer?.[2]));
  if (!ofPlayer || !player) return json(404, {});
  if (ofPlayer[3] === "/library-sources") {
    return json(200, { items: sources.map((s) => ({ ...s, chosen: s.id === player.config.library_source })) });
  }
  if (ofPlayer[3] === "/test-notification") return json(200, notification);
  const saved = { ...player, ...body, secrets: player.secrets, updated_at: `2026-11-03T11:00:${String(requests.length).padStart(2, "0")}Z` };
  players = players.map((p) => (p.id === saved.id ? saved : p));
  return json(200, saved);
};

async function open(path: `/${string}` = "/settings/players") {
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
const alerts = () => [...document.querySelectorAll('[role="alert"]')].map((e) => e.textContent).join(" ");
const row = (name: string) => [...document.querySelectorAll("tbody tr")].find((r) => r.textContent?.includes(name))!;
const sent = (key: string) => requests.filter((r) => r.key === key).map((r) => r.body);
const testButton = (name: string) =>
  document.querySelector<HTMLButtonElement>(`button[aria-label="Send test notification to ${name}"]`)!;
const address = () => window.location.pathname;
const steps = () => [...document.querySelectorAll(".players-steps li")].map((li) => li.textContent);
// Whether one element comes before another in the page.
const before = (a: Element, b: Element) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);

test("inside Home Assistant, the Music Assistant found is offered, then its token, then its library sources (PLY-6)", async () => {
  homeAssistant.inside = true;
  found = { searched: true, items: [aFound()] };
  await open();
  expect(text()).toContain("No players yet.");
  await click(byText("a", /Music Assistant/));
  expect(address()).toBe(url("/settings/players/new/music_assistant"));
  expect(text()).toContain("Found Music Assistant, Synthetic House, in this Home Assistant, version 2.10.16.");
  expect(field("Address").value).toBe(FOUND_URL);
  expect(field("Name").value).toBe("Music Assistant");
  // The only library is served without asking (LIB-4).
  expect(field("Synthetic Sets").checked).toBe(true);
  // The form begins with what connecting takes, in Music Assistant and here.
  expect(steps()).toEqual([
    "In Music Assistant's settings, under Music, add a Local files source for the folder Boardtape publishes to, which is /media/boardtape unless you chose another. Music Assistant 2.10 calls it a Filesystem provider.",
    "In Music Assistant, create a token, as Token says below, and paste it there.",
    "Create the player here. Boardtape then lists Music Assistant's library sources: choose the one from step 1.",
  ]);
  expect(before(document.querySelector(".players-steps")!, field("Name"))).toBe(true);
  expect(await violations()).toEqual([]);

  // Only the token is typed.
  await type(field("Token"), TOKEN);
  await click(byText("button", "Create"));
  expect(sent("POST /api/v1/plugins/instances")).toEqual([
    {
      kind: "player",
      plugin: "music_assistant",
      name: "Music Assistant",
      enabled: true,
      config: { url: FOUND_URL },
      secrets: { token: TOKEN },
    },
  ]);
  expect(sent("PATCH /api/v1/libraries/1")).toEqual([{ player_instance_ids: [7] }]);

  // Saved, so its library sources are listed, on the player's own page.
  expect(address()).toBe(url("/settings/players/7"));
  expect(byText('[role="status"]', /Added Music Assistant\. Now choose its library source/)).toBeTruthy();
  // They come first, before the settings that are filled in already.
  const list = () => byText("fieldset", /^Library source/);
  expect(before(list(), field("Name"))).toBe(true);
  expect(before(list(), testButton("Music Assistant"))).toBe(true);
  expect(text()).not.toContain("Ready");
  expect(field("None").checked).toBe(true);
  expect(text()).toContain("Content type: music. Folders in it: Synthetic Artist One, Synthetic Artist Two.");
  expect(text()).toContain("Not available in Music Assistant now. Content type: sound effects. No folders in it yet.");
  expect(await violations()).toEqual([]);

  // How to add the folder is said although there are other sources.
  expect(list().textContent).toContain("If none of these reads the folder Boardtape publishes to, it is still to be added.");
  expect(list().textContent).toContain("add a Local files source for the folder Boardtape publishes to");
  const picker = list();
  await click(byText("label", "Synthetic Sets").closest("div")!.querySelector("input")!);
  expect(picker.querySelectorAll("input:checked")).toHaveLength(1);
  await click(byText("button", "Save"));
  expect(sent("PATCH /api/v1/plugins/instances/7")).toEqual([
    {
      name: "Music Assistant",
      enabled: true,
      config: { url: FOUND_URL, library_source: "filesystem_local--synthetic1" },
      secrets: {},
    },
  ]);
  // Once it is saved, the list is a setting among the others.
  expect(before(field("Name"), list())).toBe(true);
  expect(before(testButton("Music Assistant"), field("Name"))).toBe(true);
  expect(text()).toContain("Ready");
  expect(text()).not.toContain(TOKEN);
});

test("an offer that is left untouched is not an unsaved change", async () => {
  found = { searched: true, items: [aFound()] };
  await open("/settings/players/new/music_assistant");
  await click(byText("button", "Cancel"));
  expect(address()).toBe(url("/settings/players"));
});

test("a Music Assistant that was found but cannot be used yet says what to do", async () => {
  found = { searched: true, items: [aFound({ supported: false, hint: "Update Music Assistant.", name: null })] };
  await open("/settings/players/new/music_assistant");
  expect(text()).toContain("Found Music Assistant in this Home Assistant, version 2.10.16.");
  expect(text()).toContain("Update Music Assistant.");
});

test("without a found Music Assistant, its address is entered", async () => {
  await open("/settings/players/new/music_assistant");
  // Outside Home Assistant nothing was looked for, and nothing is said of it.
  expect(text()).not.toContain("Home Assistant");
  expect(steps()[0]).toContain("for the folder Boardtape publishes to. Music Assistant 2.10");
  expect(field("Address").value).toBe("");
  await type(field("Token"), TOKEN);
  await click(byText("button", "Create"));
  expect(sent("POST /api/v1/plugins/instances")).toEqual([]);
  expect(field("Address").getAttribute("aria-invalid")).toBe("true");
  await type(field("Address"), "http://192.0.2.20:8095");
  await click(byText("button", "Create"));
  expect(address()).toBe(url("/settings/players/7"));

  found = { searched: true, items: [] };
  await open("/settings/players/new/music_assistant");
  expect(text()).toContain("No Music Assistant app was found in this Home Assistant.");
  expect(field("Address").value).toBe("");
  // The name is taken by now.
  expect(field("Name").value).toBe("");

  refusals["GET /api/v1/plugins/music-assistant/found"] = { status: 500, message: "It broke." };
  await open("/settings/players/new/music_assistant");
  expect(text()).toContain("could not look for Music Assistant in Home Assistant: It broke.");
  expect(field("Address")).toBeTruthy();
});

test("library sources that cannot be listed say why, keep the chosen one, and are listed again on request", async () => {
  players = [musicAssistantPlayer({ library_source: "filesystem_local--gone" })];
  refusals["GET /api/v1/plugins/instances/7/library-sources"] = { status: 502, message: "The token was refused." };
  await open("/settings/players/7");
  expect(alerts()).toContain("The token was refused.");
  expect(alerts()).toContain("Try something else.");
  expect(alerts()).toContain("filesystem_local--gone, is kept");

  refusals = {};
  await click(byText("button", "List the sources again"));
  expect(alerts()).toBe("");
  expect(field("filesystem_local--gone").checked).toBe(true);
  expect(text()).toContain("Music Assistant no longer has this source");

  await type(field("Address"), "http://192.0.2.30:8095");
  expect(text()).toContain("Save to list them again.");

  sources = [];
  await click(byText("button", "List the sources again"));
  expect(text()).toContain("Music Assistant has no library source that reads files.");
  expect(text()).toContain("add a Local files source for the folder Boardtape publishes to");
});

test("a test notification shows its result in place, and one that fails says why and what to do (PLY-7)", async () => {
  players = [lampInstance(), lampInstance({ id: 6, name: "Other Lamp" })];
  await open();
  await click(testButton("Synthetic Lamp"));
  expect(row("Synthetic Lamp").textContent).toContain("It arrived.");
  expect(row("Synthetic Lamp").querySelector('[role="status"] [data-tone="success"]')?.textContent).toBe("Delivered");
  expect(row("Synthetic Lamp").querySelector("time")?.dateTime).toBe("2026-11-02T09:30:00Z");
  expect(row("Other Lamp").textContent).not.toContain("Delivered");

  notification = { ...notification, delivered: false, detail: "The lamp did not answer.", hint: "Check its address." };
  await click(testButton("Synthetic Lamp"));
  const failed = row("Synthetic Lamp").querySelector('[role="status"]')!;
  expect(failed.querySelector("[data-tone='failure']")?.textContent).toBe("Not delivered");
  expect(failed.textContent).toContain("The lamp did not answer.");
  expect(failed.textContent).toContain("Check its address.");
  expect(failed.textContent).not.toContain("It arrived.");
  expect(await violations()).toEqual([]);

  // The call itself fails: the server is gone, or the player is.
  refusals["POST /api/v1/plugins/instances/5/test-notification"] = { status: 404, message: "There is no such player." };
  await click(testButton("Synthetic Lamp"));
  expect(row("Synthetic Lamp").textContent).toContain("Not sent");
  expect(row("Synthetic Lamp").textContent).toContain("There is no such player.");
  expect(testButton("Synthetic Lamp").disabled).toBe(false);
});

test("the list says which libraries each player serves, and shows a player of a plugin the UI has never seen", async () => {
  libraries = [library(1, "Synthetic Sets", [5]), library(2, "Synthetic Shows", [5])];
  players = [lampInstance(), musicAssistantPlayer(), lampInstance({ id: 6, name: "Broken Lamp", state: "disabled", message: "The instance is disabled.", hint: "Enable it." })];
  await open();
  expect(document.querySelectorAll("tbody tr")).toHaveLength(3);
  expect(row("Synthetic Lamp").textContent).toContain("Synthetic Sets, Synthetic Shows");
  // CFG-11: what is missing is a link to where it is chosen, not "Ready".
  const choose = byText<HTMLAnchorElement>("a", "Choose a library source for Music Assistant");
  expect(row("Music Assistant").contains(choose)).toBe(true);
  expect(choose.getAttribute("href")).toBe(url("/settings/players/7"));
  expect(row("Music Assistant").textContent).toContain("Nothing is rescanned until one is chosen.");
  expect(row("Music Assistant").textContent).not.toContain("Ready");
  expect(row("Synthetic Lamp").textContent).toContain("Ready");
  expect(row("Music Assistant").textContent).toContain("None, so it is told of nothing");
  expect(row("Broken Lamp").textContent).toContain("Enable it.");
  expect(byText("a", "Add synthetic_lamp")).toBeTruthy();
  expect(await violations()).toEqual([]);
});

test("the libraries a player serves are saved with it, and another player's place in them is kept", async () => {
  libraries = [library(1, "Synthetic Sets", [5]), library(2, "Synthetic Shows")];
  players = [lampInstance()];
  await open("/settings/players/5");
  expect(field("Synthetic Sets").checked).toBe(true);
  await click(field("Synthetic Sets"));
  await click(field("Synthetic Shows"));

  // Not left without asking (#250).
  await click(byText("button", "Cancel"));
  await click(byText("dialog button", "Stay"));

  // Another player was added to one since this page was opened.
  libraries = [library(1, "Synthetic Sets", [5, 9]), library(2, "Synthetic Shows")];
  await click(byText("button", "Save"));
  expect(sent("PATCH /api/v1/libraries/1")).toEqual([{ player_instance_ids: [9] }]);
  expect(sent("PATCH /api/v1/libraries/2")).toEqual([{ player_instance_ids: [5] }]);
  expect(text()).toContain("Saved Synthetic Lamp.");
  await click(byText("button", "Cancel"));
  expect(address()).toBe(url("/settings/players"));
  expect(row("Synthetic Lamp").textContent).toContain("Synthetic Shows");
});

test("a library that cannot be changed is named, and stays to be saved again", async () => {
  libraries = [library(1, "Synthetic Sets"), library(2, "Synthetic Shows")];
  players = [lampInstance()];
  await open("/settings/players/5");
  await click(field("Synthetic Sets"));
  await click(field("Synthetic Shows"));
  refusals["PATCH /api/v1/libraries/2"] = { status: 409, message: "Synthetic refusal." };
  await click(byText("button", "Save"));
  expect(alerts()).toContain("Synthetic Lamp was saved, but not every library it serves.");
  expect(alerts()).toContain("Synthetic Shows: Synthetic refusal.");
  expect(field("Synthetic Shows").checked).toBe(true);
  refusals = {};
  await click(byText("button", "Save"));
  expect(alerts()).toBe("");
  expect(sent("PATCH /api/v1/libraries/1")).toHaveLength(1);
  expect(libraries.map((l) => l.player_instance_ids)).toEqual([[5], [5]]);

  // The same when a player is added: it exists, and its page says what is missing.
  players = [];
  libraries = [library(1, "Synthetic Sets")];
  refusals["PATCH /api/v1/libraries/1"] = { status: 409, message: "Synthetic refusal." };
  await open("/settings/players/new/music_assistant");
  await type(field("Address"), FOUND_URL);
  await type(field("Token"), TOKEN);
  await click(byText("button", "Create"));
  expect(address()).toBe(url("/settings/players/7"));
  expect(alerts()).toContain("Music Assistant was saved, but not every library it serves.");
});

test("the webhook's form leads to the settings for each media server, and another player's does not (PLY-4, #619)", async () => {
  plugins = [{ ...lampPlugin(), id: "webhook" }, lampPlugin()];
  await open("/settings/players/new/webhook");
  const guide = byText("a", "Notify Jellyfin, Plex or Navidrome");
  expect(guide.getAttribute("href")).toBe("https://docs.boardtape.org/users/how-to/notify-a-media-server/");
  expect(guide.getAttribute("rel")).toBe("noopener noreferrer");
  expect(await violations()).toEqual([]);
  await open("/settings/players/new/synthetic_lamp");
  expect(text()).not.toContain("Notify Jellyfin");
});

test("with no library, no plugin or no player, the section says so", async () => {
  libraries = [];
  await open("/settings/players/new/synthetic_lamp");
  expect(text()).toContain("There is no library yet.");
  plugins = [{ ...lampPlugin(), state: "failed_to_load", error: "ImportError" }];
  await open("/settings/players/new/synthetic_lamp");
  expect(text()).toContain("No player plugin named synthetic_lamp is loaded.");
  await open("/settings/players/12");
  expect(text()).toContain("There is no player 12.");
  await open();
  expect(text()).toContain("No player plugin is loaded.");
  refusals["GET /api/v1/plugins/instances"] = { status: 500, message: "It broke." };
  await open();
  expect(alerts()).toContain("The players could not be read.");
  expect(queryText("caption", "Players")).toBeUndefined();
});

test("a player is deleted from its page under Players, after a confirmation (CFG-12, #454)", async () => {
  players = [musicAssistantPlayer()];
  await open("/settings/players/7");
  expect(text()).toContain("To delete it, first untick those libraries under Libraries it serves, and save.");
  await click(byText("button", "Delete Music Assistant"));
  expect(byText("dialog h2", "Delete Music Assistant?")).toBeTruthy();
  expect(document.querySelector("dialog")?.textContent).toContain("in that performance's history");
  await click(byText("dialog button", "Cancel"));
  expect(requests.filter((r) => r.key.startsWith("DELETE"))).toEqual([]);

  await click(byText("button", "Delete Music Assistant"));
  await click(byText("dialog button", "Delete instance"));
  expect(requests.map((r) => r.key)).toContain("DELETE /api/v1/plugins/instances/7");
  expect(address()).toBe(url("/settings/players"));
  expect(document.querySelector('.settings-said[role="status"]')?.textContent).toBe("Deleted Music Assistant.");
  expect(text()).toContain("No players yet.");
  expect(await violations()).toEqual([]);
});

test("a player that a library uses is not deleted, and the page says which library (CFG-12, #454)", async () => {
  players = [musicAssistantPlayer()];
  libraries = [library(1, "Synthetic Sets", [7])];
  refusals["DELETE /api/v1/plugins/instances/7"] = {
    status: 409,
    message: "'Music Assistant' cannot be deleted while it is in use: the library 'Synthetic Sets' notifies it as a player.",
  };
  await open("/settings/players/7");
  await click(byText("button", "Delete Music Assistant"));
  await click(byText("dialog button", "Delete instance"));
  expect(alerts()).toContain("Music Assistant could not be deleted.");
  expect(alerts()).toContain("the library 'Synthetic Sets' notifies it as a player");
  expect(address()).toBe(url("/settings/players/7"));
  expect(players.map((p) => p.id)).toEqual([7]);
  expect(await violations()).toEqual([]);
});

test("only the section's own addresses are its places", () => {
  expect(placeOf("settings/players")).toEqual({ at: "list" });
  expect(placeOf("settings/players/12")).toEqual({ at: "player", id: 12 });
  expect(placeOf("settings/players/new/music_assistant")).toEqual({ at: "new", plugin: "music_assistant" });
  for (const path of ["settings/players/0", "settings/players/new", "settings/players/new/A", "settings/players/new/a/b", "settings/playersx", "settings/plugins"]) {
    expect(placeOf(path)).toBeNull();
  }
});
