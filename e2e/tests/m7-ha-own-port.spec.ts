// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// HA-10's own port (ADR-0023 decision 26, work package 7.18), on the real
// server in app mode: a second listener that serves the UI and the API under
// /boardtape/ with Boardtape's own sign-in. The browser signs in there, moves
// between screens without leaving the prefix, and holds a session cookie whose
// path is /boardtape/; nothing is served outside the prefix; and identity
// headers like the Supervisor's sign no one in. No Home Assistant is involved:
// the administrator is made with `boardtape create-admin` before the server
// starts, as a password set in Settings inside Home Assistant would make one.
//
// The bookmarklet made there opens the own port's address under /boardtape/,
// and Ingest reads the export from it (HA-10: the port is for the bookmarklet).

import { spawn } from "node:child_process";
import { mkdir } from "node:fs/promises";
import { createServer } from "node:net";
import { join } from "node:path";

import type { BrowserContext, Page } from "@playwright/test";

import { expect, test, ADMINISTRATOR } from "../harness/fixtures";
import { serverPython, type Instance } from "../harness/instance";
import { expectSignedIn } from "../harness/shell";

// The own port this test's server was given. Each worker runs its tests one at
// a time, and `prepare` sets it before the test starts.
let ownPortNumber = 0;

function freePort(): Promise<number> {
  return new Promise((found, failed) => {
    const server = createServer();
    server.once("error", failed);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      server.close(() => (typeof address === "object" && address ? found(address.port) : failed(new Error("no port"))));
    });
  });
}

// `python -m boardtape <args>` in `dataDir`, with `input` on stdin.
function boardtape(dataDir: string, args: string[], input = ""): Promise<void> {
  return new Promise((done, failed) => {
    const child = spawn(serverPython(), ["-m", "boardtape", ...args], {
      cwd: dataDir,
      env: { PATH: process.env.PATH ?? "", BOARDTAPE__DATA_DIR: dataDir },
      stdio: ["pipe", "pipe", "pipe"],
    });
    let output = "";
    child.stdout.on("data", (chunk: Buffer) => (output += chunk.toString("utf8")));
    child.stderr.on("data", (chunk: Buffer) => (output += chunk.toString("utf8")));
    child.once("exit", (code) => (code === 0 ? done() : failed(new Error(`boardtape ${args.join(" ")}: ${code}\n${output}`))));
    child.stdin.end(input);
  });
}

test.use({
  instanceOptions: {
    env: { BOARDTAPE__HOME_ASSISTANT__ENABLED: "true" },
    prepare: async (dataDir) => {
      await boardtape(dataDir, ["migrate"]);
      await boardtape(dataDir, ["create-admin", ADMINISTRATOR.username, "--password-stdin"], `${ADMINISTRATOR.password}\n`);
      ownPortNumber = await freePort();
      return { env: { BOARDTAPE__HOME_ASSISTANT__PORT: String(ownPortNumber) } };
    },
  },
});

// http://127.0.0.1:<own port>, once the server answers there. uvicorn logs
// "Uvicorn running on" for each port as it binds it, before the application
// has started, and the harness goes on at the first such line: only an answer
// says the server listens.
async function ownPort(): Promise<string> {
  const own = `http://127.0.0.1:${ownPortNumber}`;
  await expect
    .poll(
      async () => {
        try {
          return (await fetch(`${own}/boardtape/api/v1/system/health`)).status;
        } catch {
          return 0; // not listening yet
        }
      },
      { message: `the own port, ${own}, answers`, timeout: 30_000 },
    )
    .toBe(200);
  return own;
}

test("on the own port the UI signs in under /boardtape/, and its cookie stays there", async ({
  page,
  context,
  instance,
}) => {
  void instance; // the fixture starts the server
  const own = await ownPort();
  // The fixture aborts every origin but the instance's first port.
  await context.route(
    (url) => url.origin === own,
    (route) => route.continue(),
  );

  const first = await page.goto(`${own}/boardtape/`);
  expect(first?.status()).toBe(200);
  expect(first?.headers()["content-security-policy"]).toContain("frame-ancestors 'none'");
  expect(first?.headers()["x-frame-options"]).toBe("DENY");
  await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();
  await page.getByLabel("Username").fill(ADMINISTRATOR.username);
  await page.getByLabel("Password").fill(ADMINISTRATOR.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expectSignedIn(page, ADMINISTRATOR.username);
  expect(new URL(page.url()).pathname).toMatch(/^\/boardtape\//);

  // The session cookie is scoped to the prefix: never sent to the host's root.
  const session = (await context.cookies()).find((cookie) => cookie.name === "boardtape_session");
  expect(session?.path).toBe("/boardtape/");
  expect(session?.httpOnly).toBe(true);
  expect(session?.sameSite).toBe("Lax");
  expect((await context.cookies(`${own}/boardtape/`)).map((cookie) => cookie.name)).toContain("boardtape_session");
  expect(await context.cookies(`${own}/`)).toEqual([]);

  // Moving between screens stays under the prefix, and a reload keeps the screen.
  await page.getByRole("link", { name: "Settings" }).first().click();
  await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
  expect(new URL(page.url()).pathname).toMatch(/^\/boardtape\/settings/);
  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();

  // Nothing is served outside the prefix.
  expect((await page.request.get(`${own}/`)).status()).toBe(404);
  expect((await page.request.get(`${own}/api/v1/system/health`)).status()).toBe(404);
  expect((await page.request.get(`${own}/boardtape/api/v1/system/health`)).status()).toBe(200);
});

test("on the own port identity headers sign no one in", async ({ playwright, instance }) => {
  void instance; // the fixture starts the server
  const own = await ownPort();
  const request = await playwright.request.newContext({ baseURL: own });
  try {
    const response = await request.get("/boardtape/api/v1/auth/session", {
      headers: {
        "X-Ingress-Path": "/api/hassio_ingress/Synthetic_Token-0123456789",
        "X-Forwarded-Prefix": "/api/hassio_ingress/Synthetic_Token-0123456789",
        "X-Remote-User-Id": "0123456789abcdef0123456789abcdef",
        "X-Remote-User-Name": "synthetic-ha-admin",
        "X-Remote-User-Groups": "system-admin",
      },
    });
    expect(response.status()).toBe(401);
    expect(((await response.json()) as { code: string }).code).toBe("auth.unauthenticated");
  } finally {
    await request.dispose();
  }
});

const TRACKLIST = "https://www.1001tracklists.com/tracklist/synthetic/synthetic-set.html";
const PAGE = `<!doctype html><html lang="en"><title>Synthetic</title>
  <div id="tlTab"><meta itemprop="name" content="Synthetic Set"><meta itemprop="author" content="Synthetic DJ"></div>
  <div class="tlpItem"><span id="tlp1_tracknumber_value">01</span><div class="cue">0:00</div>
   <meta itemprop="name" content="Synthetic One - First Tune"></div>
  <div class="tlpItem"><span id="tlp2_tracknumber_value">02</span><div class="cue">4:30</div>
   <meta itemprop="name" content="Synthetic Two - Second Tune"></div>
  <iframe data-src="https://www.youtube.com/embed/SyntheticC3"></iframe></html>`;

async function signIn(page: Page, own: string): Promise<void> {
  const response = await page.request.post(`${own}/boardtape/api/v1/auth/sign-in`, { data: ADMINISTRATOR });
  expect(response.status(), await response.text()).toBe(204);
}

// Ingest previews a tracklist for a library.
async function createLibrary(page: Page, own: string, instance: Instance): Promise<void> {
  const root = join(instance.dataDir, "library");
  await mkdir(root);
  const storage = await page.request.post(`${own}/boardtape/api/v1/plugins/instances`, {
    data: { kind: "storage", plugin: "local", name: "Synthetic Sets", config: { root } },
  });
  const { id } = (await storage.json()) as { id: number };
  const library = await page.request.post(`${own}/boardtape/api/v1/libraries`, {
    data: { name: "Synthetic Sets", storage_instance_id: id },
  });
  expect(library.status(), await library.text()).toBe(201);
}

// Clicks the bookmarklet on the tracklist's page, and returns the tab it opens.
async function clickBookmarklet(context: BrowserContext, link: string): Promise<Page> {
  await context.route(TRACKLIST, (route) => route.fulfill({ contentType: "text/html", body: PAGE }));
  const tracklist = await context.newPage();
  await tracklist.goto(TRACKLIST);
  await tracklist.evaluate((href) => {
    const bookmark = document.body.appendChild(document.createElement("a"));
    bookmark.href = href;
    bookmark.textContent = "The bookmark";
  }, link);
  const opened = context.waitForEvent("page");
  await tracklist.getByRole("link", { name: "The bookmark" }).click();
  return opened;
}

test("the bookmarklet made on the own port opens it under /boardtape/, and Ingest reads the export", async ({
  page,
  context,
  instance,
}) => {
  const own = await ownPort();
  await context.route(
    (url) => url.origin === own,
    (route) => route.continue(),
  );
  await signIn(page, own);
  await createLibrary(page, own, instance);

  await page.goto(`${own}/boardtape/settings/bookmarklet`);
  await expect(page.getByLabel("Boardtape's address")).toHaveValue(own);
  await expect(page.getByText(`It will open ${own}/boardtape/ingest/bookmarklet`)).toBeVisible();
  await page.getByRole("button", { name: "Make bookmarklet" }).click();
  const link = await page.getByRole("link", { name: "Send to Boardtape" }).getAttribute("href");
  expect(link).toContain(encodeURIComponent(JSON.stringify(`${own}/boardtape`)));

  const ingest = await clickBookmarklet(context, link!);
  await expect(ingest.getByRole("heading", { level: 1, name: "Ingest" })).toBeVisible();
  await expect(ingest.getByText("Second Tune").first()).toBeVisible();
  await expect(ingest.getByText("did not come with the bookmarklet")).toHaveCount(0);
  await expect(ingest).toHaveURL(`${own}/boardtape/ingest`); // the export is out of the address
});
