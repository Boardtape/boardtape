// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, expect, test } from "vitest";

import { App } from "./App";
import { url } from "./lib/prefix";
import { mockServer, type MockServer } from "./test/mock-server";
import { THEME_KEY } from "./theme/theme";
import { byText, choose, click, field, queryText, render, servePage, settle, type, unmount } from "./test/dom";

// A standalone install behind a prefix (HA-10's port serves under /boardtape),
// so every address and request is checked to carry it.
const PREFIX = "/boardtape";
const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };

beforeAll(() => servePage(PREFIX));

beforeEach(() => {
  window.history.replaceState(null, "", url("/"));
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
});

afterEach(() => unmount());

function at(path: `/${string}`) {
  window.history.replaceState(null, "", url(path));
}

function heading(): string {
  return document.querySelector("h1")?.textContent ?? "";
}

async function signedIn(server: MockServer = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username })) {
  await render(<App fetch={server.fetch} />);
  return server;
}

// What an empty Archive reads: its libraries, whether there is a player, its
// performances, and whether any are deleted.
const ARCHIVE_READS = [
  "GET api/v1/libraries",
  "GET api/v1/plugins/instances",
  "GET api/v1/performances",
  "GET api/v1/performances",
];

test("the root opens the Archive once signed in, and each screen has its own address", async () => {
  const server = await signedIn();
  expect(window.location.pathname).toBe(url("/archive"));
  expect(heading()).toBe("Archive");
  expect(document.title).toBe("Archive - Boardtape");
  // The session, then the Archive's own (ARCHIVE_READS).
  expect(server.requests).toEqual(["GET api/v1/auth/session", ...ARCHIVE_READS]);

  const nav = document.querySelector('nav[aria-label="Screens"]')!;
  const links = [...nav.querySelectorAll("a")];
  expect(links.map((a) => a.textContent)).toEqual(["Archive", "Add", "Activity", "Settings"]);
  expect(links.map((a) => a.getAttribute("href"))).toEqual(
    ["/archive", "/add", "/activity", "/settings"].map((p) => url(p as `/${string}`)),
  );
  expect(nav.querySelector('[aria-current="page"]')?.textContent).toBe("Archive");

  await click(byText("nav a", "Add"));
  expect(window.location.pathname).toBe(url("/add"));
  expect(heading()).toBe("Add");
  expect(nav.querySelector('[aria-current="page"]')?.textContent).toBe("Add");
  // A change of page moves focus to its heading, so it is announced.
  expect(document.activeElement).toBe(document.querySelector("h1"));

  await click(byText("nav a", "Settings"));
  expect(heading()).toBe("Settings");
  await settle();
  window.history.back();
  await settle();
  expect(window.location.pathname).toBe(url("/add"));
  expect(heading()).toBe("Add");
});

test("a reload opens the screen in the address", async () => {
  for (const [path, title] of [
    ["/add", "Add"],
    ["/activity", "Activity"],
    ["/archive", "Archive"],
    ["/settings", "Settings"],
  ] as const) {
    at(path);
    await signedIn();
    expect(heading()).toBe(title);
    expect(window.location.pathname).toBe(url(path));
    // The first page takes no focus: the skip link comes first.
    expect(document.activeElement).toBe(document.body);
  }
});

// A bookmarklet installed before the screen was renamed holds these (PD-2, ADR-0004).
test.each(["/ingest", "/ingest/bookmarklet"] as const)("the bookmarklet's address %s leads to Add", async (path) => {
  at(path);
  const entries = window.history.length;
  await signedIn();
  expect(heading()).toBe("Add");
  expect(window.location.pathname).toBe(url("/add"));
  expect(window.history.length).toBe(entries);
  expect(document.querySelector('nav[aria-label="Screens"] [aria-current="page"]')?.textContent).toBe("Add");
  expect(document.activeElement).toBe(document.body);
});

test("an unknown address shows the not-found page inside the shell", async () => {
  at("/no-such-screen");
  await signedIn();
  expect(heading()).toBe("Page not found");
  expect(window.location.pathname).toBe(url("/no-such-screen"));
  expect(document.querySelector('nav[aria-label="Screens"] [aria-current]')).toBeNull();
  await click(byText("main a", "Go to the Archive"));
  expect(heading()).toBe("Archive");
});

test("signed out, any screen opens sign-in, and signing in returns to it", async () => {
  at("/archive/subscriptions");
  const server = mockServer({ prefix: PREFIX, administrator: ADMIN });
  await render(<App fetch={server.fetch} />);
  expect(window.location.pathname).toBe(url("/sign-in"));
  expect(heading()).toBe("Sign in");
  expect(document.querySelector("nav")).toBeNull();

  // Both fields are needed, and the first empty one is focused with its error.
  await click(byText("button", "Sign in"));
  expect(document.activeElement).toBe(field("Username"));
  expect(field("Username").getAttribute("aria-invalid")).toBe("true");
  const describedBy = field("Username").getAttribute("aria-describedby")!;
  expect(document.getElementById(describedBy)?.textContent).toBe("Error: Enter your username.");
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("Fill in both fields");

  await type(field("Username"), ADMIN.username);
  await type(field("Password"), "not the password");
  await click(byText("button", "Sign in"));
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("The username or password is not right.");
  expect(field("Password").value).toBe("");
  expect(document.activeElement).toBe(field("Password"));

  await type(field("Password"), ADMIN.password);
  await click(byText("button", "Sign in"));
  expect(window.location.pathname).toBe(url("/archive/subscriptions"));
  expect(heading()).toBe("Archive");
  expect(document.querySelector(".account-user")?.textContent).toBe(`Signed in as ${ADMIN.username}`);
  expect(document.activeElement).toBe(document.querySelector("h1"));
  expect(server.requests).toEqual([
    "GET api/v1/auth/session",
    "POST api/v1/auth/sign-in",
    "POST api/v1/auth/sign-in",
    "GET api/v1/auth/session",
    // The tab's libraries and subscriptions.
    "GET api/v1/libraries",
    "GET api/v1/subscriptions",
  ]);
});

test("signing out returns to sign-in", async () => {
  const server = await signedIn();
  await click(byText("button", "Sign out"));
  expect(server.state.signedIn).toBeNull();
  expect(window.location.pathname).toBe(url("/sign-in"));
  expect(heading()).toBe("Sign in");
  // Signed in through Home Assistant is only for inside it.
  expect(queryText("p", "Signed in through Home Assistant")).toBeUndefined();
});

test("before setup, every page opens setup, which signs in and returns to the screen asked for", async () => {
  at("/add");
  const server = mockServer({ prefix: PREFIX, setupToken: "synthetic-token-0001" });
  await render(<App fetch={server.fetch} />);
  expect(window.location.pathname).toBe(url("/setup"));
  expect(heading()).toBe("Set up Boardtape");

  // The password rule is shown before submission (AUTH-2).
  const hint = document.getElementById(field("Password").getAttribute("aria-describedby")!.split(" ")[0]);
  expect(hint?.textContent).toBe("At least 12 characters, and at most 1,024. Any characters will do.");

  await click(byText("button", "Create the administrator"));
  expect(document.querySelector('[role="alert"]')?.textContent).toBe("3 fields need attention.");
  expect(document.activeElement).toBe(field("Setup token"));

  await type(field("Setup token"), "synthetic-token-9999");
  await type(field("Username"), ADMIN.username);
  await type(field("Password"), ADMIN.password);
  await type(field("Confirm the password"), "something else entirely");
  await click(byText("button", "Create the administrator"));
  expect(document.activeElement).toBe(field("Confirm the password"));
  await type(field("Confirm the password"), ADMIN.password);
  await click(byText("button", "Create the administrator"));
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("That setup token is not valid.");
  expect(server.state.administrator).toBeNull();

  await type(field("Setup token"), " synthetic-token-0001 ");
  await click(byText("button", "Create the administrator"));
  expect(server.state.administrator).toEqual(ADMIN);
  // Setup signs the administrator in and offers the first library (SETUP-5),
  // which can be skipped; then the screen first asked for opens.
  expect(window.location.pathname).toBe(url("/setup/library"));
  expect(heading()).toBe("Create the first library");
  expect(document.activeElement).toBe(document.querySelector("h1"));
  await click(byText("button", "Skip for now"));
  expect(window.location.pathname).toBe(url("/add"));
  expect(heading()).toBe("Add");
  expect(document.activeElement).toBe(document.querySelector("h1"));
  expect(server.state.libraries).toEqual([]);
  expect(server.state.instances).toEqual([]);
});

// The administrator exists and is signed in, as setup leaves them, and the
// wizard's second step is open, on its way to `from`.
async function firstLibraryStep(options: Parameters<typeof mockServer>[0] = {}, from = "/archive") {
  at("/setup");
  const server = mockServer({ prefix: PREFIX, setupToken: "synthetic-token-0001", ...options });
  await render(<App fetch={server.fetch} />);
  window.history.replaceState({ from: from.slice(1) }, "", url("/setup"));
  await type(field("Setup token"), "synthetic-token-0001");
  await type(field("Username"), ADMIN.username);
  await type(field("Password"), ADMIN.password);
  await type(field("Confirm the password"), ADMIN.password);
  await click(byText("button", "Create the administrator"));
  expect(heading()).toBe("Create the first library");
  server.requests.length = 0;
  return server;
}

test("the first library is created in the folder offered, through the plugin and library routes", async () => {
  const server = await firstLibraryStep();
  expect(window.location.pathname).toBe(url("/setup/library"));
  expect(field("Name").value).toBe("Library");
  expect(field("Folder").value).toBe("/library");
  // The folder is the path as the server sees it, inside a container (LIB-3).
  const hint = document.getElementById(field("Folder").getAttribute("aria-describedby")!.split(" ")[0]);
  expect(hint?.textContent).toContain("If Boardtape runs in a container, this is the path inside the container");
  expect(hint?.textContent).toContain(".boardtape-library");
  // And which folder on the server that is, with the Compose file (#618).
  expect(hint?.textContent).toContain(
    "With Boardtape's Docker Compose file, /library is the library folder beside compose.yaml, unless BT_LIBRARY names another.",
  );

  await type(field("Name"), "Synthetic Sets");
  await click(byText("button", "Create the library"));
  // Then the Archive opens (ARCHIVE_READS).
  expect(server.requests).toEqual([
    "POST api/v1/plugins/instances",
    "POST api/v1/libraries",
    ...ARCHIVE_READS,
  ]);
  expect(server.state.instances).toEqual([
    { id: 1, kind: "storage", plugin: "local", name: "Synthetic Sets", config: { root: "/library" } },
  ]);
  expect(server.state.libraries).toEqual([{ id: 1, name: "Synthetic Sets", storage_instance_id: 1 }]);
  expect(window.location.pathname).toBe(url("/archive"));
  expect(heading()).toBe("Archive");

  // With a library, the step's address leads on, and so does setup's.
  for (const path of ["/setup/library", "/setup"] as const) {
    unmount();
    at(path);
    await render(<App fetch={server.fetch} />);
    expect(window.location.pathname).toBe(url("/archive"));
  }
});

test("a folder the server refuses shows its reason by the field, and the retry reuses the instance", async () => {
  const server = await firstLibraryStep({ folders: { "/srv/taken": "other-library", "/srv/free": "free" } });

  // The folder must not be empty; the server checks the rest.
  await type(field("Folder"), "  ");
  await click(byText("button", "Create the library"));
  expect(document.activeElement).toBe(field("Folder"));
  expect(server.requests).toEqual([]);

  await type(field("Folder"), "relative/path");
  await click(byText("button", "Create the library"));
  expect(document.activeElement).toBe(field("Folder"));
  const described = () => document.getElementById(field("Folder").getAttribute("aria-describedby")!.split(" ")[1]);
  expect(described()?.textContent).toBe("Error: must be an absolute path");
  expect(server.state.instances).toEqual([]);

  // A folder of another library: the driver's message and hint (no adopt step).
  await type(field("Folder"), "/srv/taken");
  await click(byText("button", "Create the library"));
  const alert = document.querySelector('[role="alert"]')?.textContent ?? "";
  expect(alert).toContain("already holds another Boardtape library");
  expect(alert).toContain("remove its .boardtape-library file first");
  expect(described()?.textContent).toBe("Error: This folder holds another Boardtape library.");
  expect(document.activeElement).toBe(field("Folder"));
  expect(server.state.libraries).toEqual([]);

  // A folder that does not exist, on the same instance.
  await type(field("Folder"), "/srv/nowhere");
  await click(byText("button", "Create the library"));
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("Boardtape never creates it.");
  expect(described()?.textContent).toBe("Error: This folder does not exist on the server.");

  server.requests.length = 0;
  await type(field("Folder"), "/srv/free");
  await click(byText("button", "Create the library"));
  expect(server.requests).toEqual([
    "PATCH api/v1/plugins/instances/1",
    "POST api/v1/libraries",
    ...ARCHIVE_READS,
  ]);
  expect(server.state.instances).toHaveLength(1);
  expect(server.state.instances[0].config).toEqual({ root: "/srv/free" });
  expect(server.state.libraries).toEqual([{ id: 1, name: "Library", storage_instance_id: 1 }]);
  expect(heading()).toBe("Archive");
});

test("after a reload, the step finds the storage instance it made before by its name", async () => {
  const server = await firstLibraryStep({ folders: { "/srv/taken": "other-library", "/library": "free" } });
  await type(field("Folder"), "/srv/taken");
  await click(byText("button", "Create the library"));
  expect(server.state.instances).toHaveLength(1);

  unmount();
  at("/setup/library");
  await render(<App fetch={server.fetch} />);
  expect(heading()).toBe("Create the first library");
  server.requests.length = 0;
  await click(byText("button", "Create the library"));
  expect(server.requests).toEqual([
    "POST api/v1/plugins/instances",
    "GET api/v1/plugins/instances",
    "PATCH api/v1/plugins/instances/1",
    "POST api/v1/libraries",
    ...ARCHIVE_READS,
  ]);
  expect(server.state.instances).toHaveLength(1);
  expect(server.state.libraries).toHaveLength(1);
});

test("signed in with no library, the step's address offers it; signed out, it leads to sign-in", async () => {
  at("/setup/library");
  await render(<App fetch={mockServer({ prefix: PREFIX, administrator: ADMIN }).fetch} />);
  expect(window.location.pathname).toBe(url("/sign-in"));
  unmount();
  at("/setup/library");
  await signedIn();
  expect(heading()).toBe("Create the first library");
  await click(byText("button", "Skip for now"));
  expect(window.location.pathname).toBe(url("/archive"));
});

test("setup's fields show the server's own refusals", async () => {
  // The mock refuses a password the page let through, as the real rule could.
  const server = mockServer({ prefix: PREFIX });
  const fetch: typeof server.fetch = async (input, init) => {
    if (init?.method === "POST") {
      return new Response(
        JSON.stringify({
          code: "request.invalid",
          message: "Check the fields marked below.",
          hint: null,
          retryable: false,
          fields: [{ location: "body", field: "username", message: "That username is taken.", code: "taken" }],
        }),
        { status: 422, headers: { "Content-Type": "application/json" } },
      );
    }
    return server.fetch(input, init);
  };
  at("/setup");
  await render(<App fetch={fetch} />);
  await type(field("Setup token"), "synthetic-setup-token");
  await type(field("Username"), "synthetic-admin");
  await type(field("Password"), ADMIN.password);
  await type(field("Confirm the password"), ADMIN.password);
  await click(byText("button", "Create the administrator"));
  expect(document.activeElement).toBe(field("Username"));
  const ids = field("Username").getAttribute("aria-describedby")!;
  expect(document.getElementById(ids)?.textContent).toBe("Error: That username is taken.");
});

test("a host the setup page is not served to gets the server's explanation (SETUP-3)", async () => {
  const server = mockServer({ prefix: PREFIX });
  const refused = {
    code: "setup.host_not_allowed",
    message: "Setup is only open on the computer Boardtape runs on.",
    hint: "Set server.base_url, or run boardtape create-admin.",
    retryable: false,
    fields: [],
  };
  const sent: string[] = [];
  at("/setup");
  await render(
    <App
      fetch={async (input, init) => {
        if (init?.method === "POST") {
          sent.push(String(init.body));
          return new Response(JSON.stringify(refused), { status: 403, headers: { "Content-Type": "application/json" } });
        }
        return server.fetch(input, init);
      }}
    />,
  );
  await type(field("Setup token"), "synthetic-setup-token");
  await type(field("Username"), " synthetic-admin ");
  await type(field("Password"), ADMIN.password);
  await type(field("Confirm the password"), ADMIN.password);
  await click(byText("button", "Create the administrator"));
  // The generated client's body: no confirmation, the token in the body only.
  expect(sent.map((b) => JSON.parse(b))).toEqual([
    { token: "synthetic-setup-token", username: " synthetic-admin ", password: ADMIN.password },
  ]);
  const alert = document.querySelector('[role="alert"]')?.textContent;
  expect(alert).toContain(refused.message);
  expect(alert).toContain(refused.hint);
  expect(heading()).toBe("Set up Boardtape");
});

test("once set up, the setup address leads to sign-in, and once signed in to the Archive", async () => {
  at("/setup");
  await render(<App fetch={mockServer({ prefix: PREFIX, administrator: ADMIN }).fetch} />);
  expect(window.location.pathname).toBe(url("/sign-in"));
  at("/setup");
  await signedIn(mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username, libraries: ["Synthetic Sets"] }));
  expect(window.location.pathname).toBe(url("/archive"));
  at("/sign-in");
  await signedIn();
  expect(window.location.pathname).toBe(url("/archive"));
});

test("a server that does not answer gets a page that says so, and a way to try again", async () => {
  let up = false;
  const server = mockServer({ prefix: PREFIX, administrator: ADMIN, signedIn: ADMIN.username });
  await render(
    <App
      fetch={async (input, init) => {
        if (!up) return new Response("<html>Bad gateway</html>", { status: 502, headers: { "Content-Type": "text/html" } });
        return server.fetch(input, init);
      }}
    />,
  );
  expect(heading()).toBe("Boardtape is not available");
  expect(document.querySelector('[role="alert"]')?.textContent).toContain("Boardtape did not answer.");
  up = true;
  await click(byText("button", "Try again"));
  expect(heading()).toBe("Archive");
});

test("the theme follows the system until the user picks light or dark, which is remembered", async () => {
  await signedIn();
  const select = byText<HTMLLabelElement>("label", /Theme/).querySelector("select")!;
  expect(select.value).toBe("system");
  expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  await choose(select, "dark");
  expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  expect(window.localStorage.getItem(THEME_KEY)).toBe("dark");

  unmount();
  await signedIn();
  expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  await choose(byText<HTMLLabelElement>("label", /Theme/).querySelector("select")!, "system");
  expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  expect(window.localStorage.getItem(THEME_KEY)).toBeNull();
});
