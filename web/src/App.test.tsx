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

test("the root opens the Archive once signed in, and each screen has its own address", async () => {
  const server = await signedIn();
  expect(window.location.pathname).toBe(url("/archive"));
  expect(heading()).toBe("Archive");
  expect(document.title).toBe("Archive - Boardtape");
  // The session, then the Archive's libraries and its list.
  expect(server.requests).toEqual(["GET api/v1/auth/session", "GET api/v1/libraries", "GET api/v1/performances"]);

  const nav = document.querySelector('nav[aria-label="Screens"]')!;
  const links = [...nav.querySelectorAll("a")];
  expect(links.map((a) => a.textContent)).toEqual(["Ingest", "Activity", "Archive", "Settings"]);
  expect(links.map((a) => a.getAttribute("href"))).toEqual(
    ["/ingest", "/activity", "/archive", "/settings"].map((p) => url(p as `/${string}`)),
  );
  expect(nav.querySelector('[aria-current="page"]')?.textContent).toBe("Archive");

  await click(byText("nav a", "Ingest"));
  expect(window.location.pathname).toBe(url("/ingest"));
  expect(heading()).toBe("Ingest");
  expect(nav.querySelector('[aria-current="page"]')?.textContent).toBe("Ingest");
  // A change of page moves focus to its heading, so it is announced.
  expect(document.activeElement).toBe(document.querySelector("h1"));

  await click(byText("nav a", "Settings"));
  expect(heading()).toBe("Settings");
  await settle();
  window.history.back();
  await settle();
  expect(window.location.pathname).toBe(url("/ingest"));
  expect(heading()).toBe("Ingest");
});

test("a reload opens the screen in the address", async () => {
  for (const [path, title] of [
    ["/ingest", "Ingest"],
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
  at("/settings");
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
  expect(window.location.pathname).toBe(url("/settings"));
  expect(heading()).toBe("Settings");
  expect(document.querySelector(".account-user")?.textContent).toBe(`Signed in as ${ADMIN.username}`);
  expect(document.activeElement).toBe(document.querySelector("h1"));
  expect(server.requests).toEqual([
    "GET api/v1/auth/session",
    "POST api/v1/auth/sign-in",
    "POST api/v1/auth/sign-in",
    "GET api/v1/auth/session",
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
  at("/ingest");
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
  // Setup signs the administrator in, and opens the screen first asked for.
  expect(window.location.pathname).toBe(url("/ingest"));
  expect(heading()).toBe("Ingest");
  expect(document.activeElement).toBe(document.querySelector("h1"));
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
  await signedIn();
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
