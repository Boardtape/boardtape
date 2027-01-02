// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";

import type { CheckScheduleOut, LibraryOut, PluginInfo, PluginInstanceOut } from "../../../api/schema";
import schema from "../../../api/schema.d.ts?raw";
import { url } from "../../../lib/prefix";
import { CONTAINER_LIBRARY_FOLDER, firstLibraryFolder, HOME_ASSISTANT_LIBRARY_FOLDER } from "../../../lib/server-paths";
import { RouterProvider } from "../../../router/router";
import { FetchContext, type Fetch } from "../../../session/http";
import { SessionProvider } from "../../../session/session";
import { byText, choose, click, field, queryText, render, servePage, settle, type, unmount, violations } from "../../../test/dom";
import { lampInstance, lampPlugin } from "../forms/test-support";
import { SettingsScreen } from "../SettingsScreen";
import { placeOf } from "./addresses";
import { freeName } from "./calls";
import { DEFAULT_GENRE, DEFAULT_LAYOUT } from "./defaults";
import { PREVIEW_DELAY_MS } from "./LayoutField";
import { APP_FOLDER_MISSING } from "./LibraryForm";

// The libraries' section (LIB-1 to LIB-5, PUB-6, PUB-12, REC-2), against a
// stand-in for the server that keeps what it is sent. All data is synthetic.

const PREFIX = "/boardtape";
const FOLDER = "/synthetic/sets";
const NEW_LAYOUT = "{date}/{performer} - {title}.m4a";

// The page reads its prefix once, so whether it came through Home Assistant is
// answered here; the browser test goes through a real frame.
const homeAssistant = vi.hoisted(() => ({ inside: false }));
vi.mock("../../../lib/home-assistant", async (original) => ({
  ...(await original<object>()),
  insideHomeAssistant: () => homeAssistant.inside,
}));

let plugins: PluginInfo[];
let instances: PluginInstanceOut[];
let libraries: LibraryOut[];
let schedule: CheckScheduleOut;
let requests: { key: string; body: unknown }[];
// While set, the layout's example is not answered until it resolves.
let held: Promise<void> | null;
// What a call answers in place of its own answer.
let refusals: Record<string, { status: number; code?: string; message: string; hint?: string; fields?: [string, string][] }>;

const local = (): PluginInfo => ({
  kind: "storage",
  id: "local",
  version: "0.1",
  state: "ready",
  error: null,
  capabilities: [],
  first_party: true,
  secret_fields: [],
  config_schema: {
    type: "object",
    additionalProperties: false,
    required: ["root"],
    properties: { root: { title: "Folder", type: "string", format: "path", description: "The library folder." } },
  },
});

const folder = (id: number, name: string, root = FOLDER, fields: Partial<PluginInstanceOut> = {}) =>
  lampInstance({ id, kind: "storage", plugin: "local", name, config: { root }, secrets: [], ...fields });

const library = (id: number, name: string, fields: Partial<LibraryOut> = {}): LibraryOut => ({
  id,
  name,
  storage: { id: 100 + id, plugin: "local", name },
  path_layout: DEFAULT_LAYOUT,
  genre: "DJ Set",
  player_instance_ids: [],
  created_at: "2026-11-01T11:00:00Z",
  updated_at: "2026-11-01T11:00:00Z",
  ...fields,
});

beforeAll(() => servePage(PREFIX));
beforeEach(() => {
  homeAssistant.inside = false;
  plugins = [lampPlugin(), local()];
  instances = [folder(101, "Synthetic Sets"), lampInstance({ id: 7, name: "Synthetic Lamp" })];
  libraries = [library(1, "Synthetic Sets", { player_instance_ids: [7] })];
  schedule = { enabled: false, schedule: null, next_run_at: null, last_run_at: null };
  requests = [];
  refusals = {};
  held = null;
});
afterEach(() => unmount());

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const job = (id: number, kind: string) => ({ id, kind, status: "queued", library_id: 1 });

const fetchFn: Fetch = async (input, init) => {
  const { pathname } = new URL(input, "http://mock.test");
  const key = `${init?.method ?? "GET"} ${pathname.slice(PREFIX.length)}`;
  if (!/\/(plugins|libraries)/.test(key)) return json(200, { state: "signed_in", user: null });
  const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : undefined;
  requests.push({ key, body });
  const refusal = refusals[key];
  if (refusal) {
    const { status, code = "synthetic", message, hint = "Try something else.", fields = [] } = refusal;
    const found = fields.map(([name, text]) => ({ location: "body", field: name, message: text, code: "value_error" }));
    return json(status, { code, message, hint, retryable: false, fields: found });
  }
  const page = (items: unknown[]) => json(200, { items, next_cursor: null });
  if (key === "GET /api/v1/plugins") return json(200, { items: plugins });
  if (key === "GET /api/v1/plugins/instances") return page(instances);
  if (key === "GET /api/v1/libraries") return page(libraries);
  if (key === "POST /api/v1/plugins/instances") {
    const made = lampInstance({ ...body, id: 200 + instances.length, secrets: [] });
    instances = [...instances, made];
    return json(201, made);
  }
  if (key.startsWith("PATCH /api/v1/plugins/instances/")) {
    const id = Number(key.split("/").at(-1));
    instances = instances.map((i) => (i.id === id ? { ...i, ...body, secrets: [] } : i));
    return json(200, instances.find((i) => i.id === id));
  }
  if (key === "POST /api/v1/libraries/layout-preview") {
    if (held) await held;
    const layout = String(body?.path_layout);
    if (!layout.endsWith(".m4a")) {
      const message = "The layout must end in .m4a.";
      const problem = { location: "body", field: "path_layout", message, code: "library.layout_invalid" };
      return json(422, { code: "library.layout_invalid", message: "Refused.", hint: null, retryable: false, fields: [problem] });
    }
    const audio = layout
      .replaceAll("{performer}", "Sample DJ")
      .replaceAll("{title}", "Sample Set")
      .replaceAll("{date}", "2026-05-01");
    const stem = audio.slice(0, -".m4a".length);
    const sample = { performer: "Sample DJ", title: "Sample Set", date: "2026-05-01", source_id: "sample0001" };
    return json(200, { path_layout: layout, sample, audio, cue: `${stem}.cue`, cover: `${stem}.jpg`, fields: [] });
  }
  if (key === "POST /api/v1/libraries") {
    const { storage_instance_id: id, ...details } = body as { storage_instance_id: number };
    const storage = instances.find((i) => i.id === id)!;
    const made = library(5, "", { ...details, storage: { id, plugin: storage.plugin, name: storage.name } });
    libraries = [...libraries, made];
    return json(201, made);
  }
  if (key === "PATCH /api/v1/libraries/1") {
    libraries = libraries.map((l) => (l.id === 1 ? { ...l, ...body } : l));
    return json(200, libraries[0]);
  }
  if (key === "POST /api/v1/libraries/1/relayout") return json(202, job(31, "library.relayout"));
  if (key === "POST /api/v1/libraries/1/check") return json(202, job(32, "library.check"));
  if (key.endsWith("/check-schedule")) {
    if (key.startsWith("PUT")) {
      const { enabled, preset = null, cron = "0 0 * * *", timezone } = body as Record<string, never>;
      const upcoming = ["2026-11-03T00:00:00Z"];
      schedule = {
        ...schedule,
        enabled,
        schedule: { preset, cron, timezone, upcoming },
        next_run_at: enabled ? upcoming[0] : null,
      };
    }
    return json(200, schedule);
  }
  return json(404, {});
};

async function open(path: `/${string}` = "/settings/libraries") {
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
const said = () => [...document.querySelectorAll('[role="status"]')].map((e) => e.textContent).join(" ");
const sent = (key: string) => requests.filter((r) => r.key === key).map((r) => r.body);
const button = (label: string) => byText<HTMLButtonElement>("button", label);
const address = () => window.location.pathname.slice(PREFIX.length);
const select = (label: string) =>
  document.getElementById(byText<HTMLLabelElement>("label", label).htmlFor) as HTMLSelectElement;
const previewed = () => vi.waitFor(() => settle().then(() => expect(document.querySelector(".library-preview")).not.toBeNull()));

test("the list says where each library is, its layout and its players (LIB-3)", async () => {
  instances[0] = folder(101, "Synthetic Sets", FOLDER, { state: "ready" });
  libraries.push(library(2, "Quiet Sets", { storage: { id: 999, plugin: "other", name: "Elsewhere" } }));
  await open();
  const rows = [...document.querySelectorAll("tbody tr")].map((r) => r.textContent);
  expect(rows[0]).toContain(FOLDER);
  expect(rows[0]).toContain(DEFAULT_LAYOUT);
  expect(rows[0]).toContain("Synthetic Lamp");
  expect(rows[1]).toContain("Elsewhere");
  expect(rows[1]).toContain("None");
  expect(await violations()).toEqual([]);
  await click(byText("a", "Edit Synthetic Sets"));
  expect(address()).toBe("/settings/libraries/1");
  expect(text()).toContain(`Folder: ${FOLDER}`);
});

test("the first library is made from a name, a folder and the server's defaults (LIB-1, LIB-2)", async () => {
  libraries = [];
  instances = [instances[1]];
  await open();
  await click(byText("a", "Create the first library"));
  expect(field("Name").value).toBe("Library");
  expect(field("Folder").value).toBe(CONTAINER_LIBRARY_FOLDER);
  // Outside Home Assistant nothing is said of its app's folder.
  expect(text()).not.toContain("The Boardtape app makes");
  expect(text()).toContain("/library is the library folder beside compose.yaml"); // #618
  expect(queryText("label", "Storage")).toBeUndefined();
  await previewed();
  expect(text()).toContain("Sample DJ/2026-05-01 Sample Set/Sample DJ - Sample Set.cue");
  expect(await violations()).toEqual([]);
  await type(field("Name"), " First Sets ");
  await type(field("Folder"), FOLDER);
  await click(field("Synthetic Lamp"));
  await click(button("Create the library"));
  expect(sent("POST /api/v1/plugins/instances")).toEqual([
    { kind: "storage", plugin: "local", name: "First Sets", enabled: true, config: { root: FOLDER }, secrets: {} },
  ]);
  expect(sent("POST /api/v1/libraries")).toEqual([
    {
      name: "First Sets",
      storage_instance_id: 201,
      path_layout: DEFAULT_LAYOUT,
      genre: DEFAULT_GENRE,
      player_instance_ids: [7],
    },
  ]);
  expect(address()).toBe("/settings/libraries/5");
  expect(said()).toContain("Created First Sets.");
  expect(byText("a", "Add screen").getAttribute("href")).toBe(`${PREFIX}/add`);
});

test("inside Home Assistant the first library starts from the folder the app makes (HA-3)", async () => {
  homeAssistant.inside = true;
  libraries = [];
  instances = [instances[1]];
  await open("/settings/libraries/new");
  expect(HOME_ASSISTANT_LIBRARY_FOLDER).toBe("/media/boardtape");
  expect(firstLibraryFolder(true)).toBe(HOME_ASSISTANT_LIBRARY_FOLDER);
  expect(field("Name").value).toBe("Library");
  expect(field("Folder").value).toBe(HOME_ASSISTANT_LIBRARY_FOLDER);
  expect(text()).toContain("The Boardtape app makes /media/boardtape each time it starts.");
  expect(text()).not.toContain("compose.yaml");
  expect(text()).toContain("media folder, where Music Assistant and Home Assistant's media browser can read it.");
  await previewed();
  expect(await violations()).toEqual([]);

  // A missing folder is refused in the server's words, with what makes it.
  const message = `The storage instance cannot hold the library: the library folder ${HOME_ASSISTANT_LIBRARY_FOLDER} does not exist`;
  const hint = "Create the folder, or mount the volume, first. Boardtape never creates it.";
  refusals["POST /api/v1/libraries"] = { status: 409, code: "storage.not_a_library", message, hint };
  await click(button("Create the library"));
  expect(alerts()).toContain(message);
  expect(alerts()).toContain(APP_FOLDER_MISSING);
  expect(alerts()).toContain(hint);
  expect(field("Folder").value).toBe(HOME_ASSISTANT_LIBRARY_FOLDER);
  expect(address()).toBe("/settings/libraries/new");

  refusals = {};
  await click(button("Create the library"));
  expect(sent("POST /api/v1/plugins/instances")).toEqual([
    { kind: "storage", plugin: "local", name: "Library", enabled: true, config: { root: HOME_ASSISTANT_LIBRARY_FOLDER }, secrets: {} },
  ]);
  expect(address()).toBe("/settings/libraries/5");
});

test("inside Home Assistant another folder that is missing is refused without the app's line", async () => {
  homeAssistant.inside = true;
  libraries = [];
  instances = [instances[1]];
  await open("/settings/libraries/new");
  await type(field("Folder"), FOLDER);
  refusals["POST /api/v1/libraries"] = {
    status: 409,
    code: "storage.not_a_library",
    message: `The storage instance cannot hold the library: the library folder ${FOLDER} does not exist`,
  };
  await click(button("Create the library"));
  expect(alerts()).toContain(`the library folder ${FOLDER} does not exist`);
  expect(alerts()).not.toContain(APP_FOLDER_MISSING);
});

test("a folder that is refused keeps the form, says why in the server's words, and leaves nothing extra", async () => {
  await open("/settings/libraries/new");
  // There is a library already: its folder is not offered to another.
  expect([field("Name").value, field("Folder").value]).toEqual(["", ""]);
  await type(field("Name"), "More Sets");
  await type(field("Folder"), "/synthetic/taken");
  refusals["POST /api/v1/libraries"] = {
    status: 409,
    code: "storage.other_library",
    message: "The folder belongs to another library.",
    hint: "Choose another folder.",
  };
  await click(button("Create the library"));
  expect(alerts()).toContain("The folder belongs to another library.");
  expect(alerts()).toContain("Choose another folder.");
  expect(document.activeElement).toBe(field("Folder"));
  expect(field("Folder").value).toBe("/synthetic/taken");
  expect(address()).toBe("/settings/libraries/new");
  // The one it made is not offered as another choice.
  expect(queryText("label", "Storage")).toBeUndefined();

  refusals = {};
  await type(field("Folder"), "/synthetic/more");
  await click(button("Create the library"));
  expect(address()).toBe("/settings/libraries/5");
  expect(sent("POST /api/v1/plugins/instances")).toHaveLength(1);
  expect(instances.filter((i) => i.kind === "storage").map((i) => i.config.root)).toEqual([FOLDER, "/synthetic/more"]);
});

test("a name another library has is refused beside the name", async () => {
  await open("/settings/libraries/new");
  await type(field("Name"), "Synthetic Sets");
  await type(field("Folder"), "/synthetic/more");
  refusals["POST /api/v1/libraries"] = { status: 409, code: "library.name_taken", message: "The name is taken." };
  await click(button("Create the library"));
  expect(document.activeElement).toBe(field("Name"));
  expect(field("Folder").getAttribute("aria-invalid")).not.toBe("true");
  // Its storage instance could not have that name either.
  expect(sent("POST /api/v1/plugins/instances")).toMatchObject([{ name: "Synthetic Sets 2" }]);
  expect(freeName("A", ["A", "A 2"])).toBe("A 3");
});

test("a storage instance that holds no library can be chosen for one", async () => {
  instances.push(folder(150, "Spare", "/synthetic/spare"));
  await open("/settings/libraries/new");
  expect([...select("Storage").options].map((o) => o.textContent)).toEqual(["A folder on the server", "Already set up: Spare"]);
  await choose(select("Storage"), "instance:150");
  expect(text()).toContain("Folder: /synthetic/spare");
  await type(field("Name"), "Spare Sets");
  await click(button("Create the library"));
  expect(sent("POST /api/v1/plugins/instances")).toEqual([]);
  expect(sent("POST /api/v1/libraries")).toMatchObject([{ name: "Spare Sets", storage_instance_id: 150 }]);
});

test("a library is renamed, and its genre and players change (LIB-5)", async () => {
  await open("/settings/libraries/1");
  await previewed();
  expect(await violations()).toEqual([]);
  await type(field("Name"), "Renamed Sets");
  await type(field("Genre"), "Live");
  await click(field("Synthetic Lamp"));
  await click(button("Save"));
  expect(sent("PATCH /api/v1/libraries/1")).toEqual([
    { name: "Renamed Sets", genre: "Live", path_layout: DEFAULT_LAYOUT, player_instance_ids: [] },
  ]);
  expect(said()).toContain("Saved Renamed Sets.");
  expect(said()).not.toContain("have not moved");
  expect(byText("h3", "Renamed Sets")).toBeTruthy();
  await type(field("Name"), "");
  await click(button("Save"));
  expect(document.activeElement).toBe(field("Name"));
  expect(sent("PATCH /api/v1/libraries/1")).toHaveLength(1);
});

test("a layout is previewed as it is typed, and one the server refuses says why beside the field (PUB-6)", async () => {
  await open("/settings/libraries/1");
  await type(field("Layout"), "{title}");
  await vi.waitFor(() => settle().then(() => expect(text()).toContain("The layout must end in .m4a.")));
  expect(document.querySelector(".library-preview")).toBeNull();
  await type(field("Layout"), NEW_LAYOUT);
  await previewed();
  expect([...document.querySelectorAll(".library-preview li")].map((e) => e.textContent)).toEqual([
    "2026-05-01/Sample DJ - Sample Set.m4a",
    "2026-05-01/Sample DJ - Sample Set.cue",
    "2026-05-01/Sample DJ - Sample Set.jpg",
  ]);
  expect(text()).not.toContain("must end in");
});

// A hold on the layout's example, and what lets it go.
function hold(): () => void {
  let release!: () => void;
  held = new Promise((resolve) => (release = resolve));
  return () => {
    held = null;
    release();
  };
}

const examples = () => [...document.querySelectorAll(".library-preview li")].map((e) => e.textContent);
const busy = () => document.querySelector(".library-layout [aria-live]")?.getAttribute("aria-busy");
const waited = () => new Promise((resolve) => setTimeout(resolve, PREVIEW_DELAY_MS + 50));

test("a form shows with the example of its layout already in it, so the example does not move its buttons (PUB-6)", async () => {
  const release = hold();
  await open("/settings/libraries/new");
  await settle();
  expect(text()).toContain("Reading the libraries.");
  expect(queryText("button", "Create the library")).toBeUndefined();
  release();
  await vi.waitFor(() => settle().then(() => expect(queryText("button", "Create the library")).toBeDefined()));
  expect(examples()).toContain("Sample DJ/2026-05-01 Sample Set/Sample DJ - Sample Set.m4a");
  // The field does not ask again about the layout it starts with.
  await waited();
  await settle();
  expect(sent("POST /api/v1/libraries/layout-preview")).toEqual([{ path_layout: DEFAULT_LAYOUT }]);
});

test("while the next example is on its way the last one stays, and a save does not open the form again", async () => {
  await open("/settings/libraries/1");
  await previewed();
  const before = examples();
  const release = hold();
  await type(field("Layout"), NEW_LAYOUT);
  await waited();
  await settle();
  expect(examples()).toEqual(before);
  expect(busy()).toBe("true");
  release();
  await vi.waitFor(() => settle().then(() => expect(examples()).toContain("2026-05-01/Sample DJ - Sample Set.m4a")));
  expect(busy()).toBeNull();
  await click(button("Save"));
  expect(said()).toContain("Files that are already published have not moved");
  expect(text()).not.toContain("Reading the libraries.");
  expect(sent("POST /api/v1/libraries/layout-preview")).toEqual([{ path_layout: DEFAULT_LAYOUT }, { path_layout: NEW_LAYOUT }]);
});

test("a library opened again after a save shows the example of its saved layout from the start", async () => {
  await open("/settings/libraries/1");
  await previewed();
  await type(field("Layout"), NEW_LAYOUT);
  await vi.waitFor(() => settle().then(() => expect(examples()).toContain("2026-05-01/Sample DJ - Sample Set.m4a")));
  await click(button("Save"));
  await click(byText("a", "All libraries"));
  const release = hold();
  await click(byText("a", "Edit Synthetic Sets"));
  await settle();
  expect(queryText("button", "Save")).toBeUndefined();
  release();
  await vi.waitFor(() => settle().then(() => expect(queryText("button", "Save")).toBeDefined()));
  expect(examples()).toContain("2026-05-01/Sample DJ - Sample Set.m4a");
  expect(sent("POST /api/v1/libraries/layout-preview").at(-1)).toEqual({ path_layout: NEW_LAYOUT });
});

test("files move to a new layout only when that is pressed, once it is saved (PUB-12)", async () => {
  await open("/settings/libraries/1");
  expect(text()).toContain("nothing moves until you press this button");
  await type(field("Layout"), NEW_LAYOUT);
  expect(button("Move files to new layout").disabled).toBe(true);
  expect(text()).toContain("Save the layout above first.");
  await click(button("Save"));
  expect(said()).toContain("Files that are already published have not moved");
  expect(sent("POST /api/v1/libraries/1/relayout")).toHaveLength(0);
  await click(button("Move files to new layout"));
  expect(sent("POST /api/v1/libraries/1/relayout")).toHaveLength(1);
  expect(byText("a", "The move in Activity").getAttribute("href")).toBe(`${PREFIX}/activity/31`);
});

test("files are checked on request, and a refusal is said in place (REC-2)", async () => {
  await open("/settings/libraries/1");
  await click(button("Check files"));
  expect(byText("a", "The check in Activity").getAttribute("href")).toBe(`${PREFIX}/activity/32`);
  refusals["POST /api/v1/libraries/1/check"] = { status: 409, message: "It is busy." };
  await click(button("Check files"));
  expect(alerts()).toContain("It is busy.");
  expect(queryText("a", "The check in Activity")).toBeUndefined();
});

test("the scheduled check is off until it is turned on, by a preset or a cron expression (REC-2)", async () => {
  const key = "PUT /api/v1/libraries/1/check-schedule";
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  await open("/settings/libraries/1");
  expect(text()).toContain("Off: the library's files are checked only when you ask.");
  await click(field("Check files on a schedule"));
  await click(button("Save the schedule"));
  expect(sent(key)).toEqual([{ enabled: true, preset: "daily", timezone }]);
  expect(text()).toContain("Next check:");

  await choose(select("How often"), "cron");
  await click(button("Save the schedule"));
  expect(text()).toContain("Enter a cron expression");
  await type(field("Cron expression"), "61 * * * *");
  refusals[key] = { status: 422, message: "Refused.", fields: [["cron", "61 is not a minute."]] };
  await click(button("Save the schedule"));
  expect(document.activeElement).toBe(field("Cron expression"));
  expect(text()).toContain("61 is not a minute.");
  refusals = {};
  await type(field("Cron expression"), "30 2 * * 0");
  await click(button("Save the schedule"));
  expect(sent(key).at(-1)).toEqual({ enabled: true, cron: "30 2 * * 0", timezone });
});

test("leaving with unsaved changes asks first", async () => {
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  await open("/settings/libraries/1");
  await click(byText("a", "All libraries"));
  expect(confirm).not.toHaveBeenCalled();
  expect(address()).toBe("/settings/libraries");
  await click(byText("a", "Edit Synthetic Sets"));
  await type(field("Genre"), "Live");
  await click(byText("a", "All libraries"));
  expect(address()).toBe("/settings/libraries/1");
  confirm.mockRestore();
});

test("what cannot be read, and what is not there, is said", async () => {
  await open("/settings/libraries/44");
  expect(text()).toContain("There is no library 44.");
  unmount();
  refusals["GET /api/v1/libraries"] = { status: 503, message: "The database is away." };
  await open();
  expect(alerts()).toContain("The database is away.");
});

test("the section's addresses", () => {
  expect(placeOf("settings/libraries")).toEqual({ at: "list" });
  expect(placeOf("settings/libraries/new")).toEqual({ at: "new" });
  expect(placeOf("settings/libraries/12")).toEqual({ at: "library", id: 12 });
  for (const path of ["settings/libraries/0", "settings/libraries/new/x", "settings/libraries/1/x", "settings/players"]) {
    expect(placeOf(path)).toBeNull();
  }
});

test("the form starts with the server's own defaults", () => {
  expect(schema).toContain(`@default ${DEFAULT_LAYOUT}\n`);
  expect(schema).toContain(`@default ${DEFAULT_GENRE}\n`);
});
