// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, expect, test } from "vitest";

import { App } from "./App";
import { url } from "./lib/prefix";
import { SCREENS } from "./router/routes";
import { mockServer, type MockOptions } from "./test/mock-server";
import { ErrorBoundary } from "./shell/ErrorBoundary";
import { byText, click, render, servePage, unmount, violations } from "./test/dom";

// An automated accessibility scan of every page the UI has (UI-3), standalone:
// each screen in the shell, the not-found page, sign-in and both steps of
// setup with and without errors, and the states before anyone is signed in. The Home
// Assistant variants are scanned in a11y.home-assistant.test.tsx. The shared
// components are scanned in components/components.test.tsx.

const ADMIN = { username: "synthetic-admin", password: "synthetic password 0001" };
const SIGNED_IN: MockOptions = { administrator: ADMIN, signedIn: ADMIN.username };

beforeAll(() => servePage(""));
beforeEach(() => window.history.replaceState(null, "", url("/")));
afterEach(() => unmount());

async function open(path: `/${string}`, options: MockOptions) {
  window.history.replaceState(null, "", url(path));
  await render(<App fetch={mockServer(options).fetch} />);
}

test.each(SCREENS.map((s) => [s.title, s.id] as const))("the %s screen", async (_title, id) => {
  await open(`/${id}`, SIGNED_IN);
  expect(document.querySelector("h1")?.textContent).toBe(_title);
  expect(await violations()).toEqual([]);
});

test("the not-found page", async () => {
  await open("/no-such-screen", SIGNED_IN);
  expect(document.querySelector("h1")?.textContent).toBe("Page not found");
  expect(await violations()).toEqual([]);
});

test("the sign-in page, and with its errors", async () => {
  await open("/sign-in", { administrator: ADMIN });
  expect(document.querySelector("h1")?.textContent).toBe("Sign in");
  expect(await violations()).toEqual([]);
  await click(byText("button", "Sign in"));
  expect(document.querySelector('[aria-invalid="true"]')).not.toBeNull();
  expect(await violations()).toEqual([]);
});

test("the setup page, and with its errors", async () => {
  await open("/setup", {});
  expect(document.querySelector("h1")?.textContent).toBe("Set up Boardtape");
  expect(await violations()).toEqual([]);
  await click(byText("button", "Create the administrator"));
  expect(document.querySelectorAll('[aria-invalid="true"]')).toHaveLength(3);
  expect(await violations()).toEqual([]);
});

test("the setup wizard's first-library step, and with the server's refusal", async () => {
  await open("/setup/library", { ...SIGNED_IN, folders: { "/library": "other-library" } });
  expect(document.querySelector("h1")?.textContent).toBe("Create the first library");
  expect(await violations()).toEqual([]);
  await click(byText("button", "Create the library"));
  expect(document.querySelector('[aria-invalid="true"]')).not.toBeNull();
  expect(document.querySelector('[role="alert"]')).not.toBeNull();
  expect(await violations()).toEqual([]);
});

test("the page shown while loading, and when the server does not answer", async () => {
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await render(
    <App
      fetch={async () => {
        await held;
        return new Response("", { status: 502 });
      }}
    />,
  );
  expect(document.querySelector('[role="status"]')?.textContent).toBe("Loading Boardtape");
  expect(await violations()).toEqual([]);
  release();
  await render(<App fetch={async () => new Response("", { status: 502 })} />);
  expect(document.querySelector("h1")?.textContent).toBe("Boardtape is not available");
  expect(await violations()).toEqual([]);
});

test("the message a page that fails shows", async () => {
  function Broken(): never {
    throw new Error("synthetic failure");
  }
  const original = console.error;
  console.error = () => {};
  try {
    await render(
      <ErrorBoundary landmark>
        <Broken />
      </ErrorBoundary>,
    );
  } finally {
    console.error = original;
  }
  expect(document.querySelector("h1")?.textContent).toBe("Something went wrong");
  expect(await violations()).toEqual([]);
});
