// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";

import { RouterProvider } from "../../../router/router";
import { FetchContext, type Fetch } from "../../../session/http";
import { SessionProvider } from "../../../session/session";
import { byText, click, field, queryText, render, servePage, type, unmount, violations } from "../../../test/dom";
import { defaultAddress, onlyThisComputer, opens } from "./address";
import { BookmarkletSection } from "./BookmarkletSection";

// The bookmarklet's section (CFG-7). All data is synthetic, and the link is a
// stand-in: the server's tests hold the real one to the build script's.

beforeAll(() => servePage(""));
afterEach(() => {
  unmount();
  vi.unstubAllGlobals();
});

const LINK = "javascript:void%280%29";
const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

let asked: (string | null)[];
beforeEach(() => {
  asked = [];
});

async function open({ baseUrl = null as string | null, answer = undefined as (() => Response) | undefined } = {}) {
  const fetchFn: Fetch = async (input) => {
    const url = new URL(input, "http://mock.test");
    if (url.pathname === "/api/v1/settings") return json(200, { items: [{ name: "server.base_url", value: baseUrl }] });
    if (url.pathname === "/api/v1/bookmarklet") {
      const origin = url.searchParams.get("origin");
      asked.push(origin);
      return answer?.() ?? json(200, { opens: `${origin}/ingest`, link: LINK });
    }
    return json(200, { state: "signed_in", user: null });
  };
  await render(
    <FetchContext.Provider value={fetchFn}>
      <RouterProvider>
        <SessionProvider>
          <main>
            <h1>Synthetic</h1>
            <h2>Bookmarklet</h2>
            <BookmarkletSection />
          </main>
        </SessionProvider>
      </RouterProvider>
    </FetchContext.Provider>,
  );
}

const make = () => click(byText("button", "Make bookmarklet"));
const page = () => document.querySelector("main")!.textContent!;

test("it starts from server.base_url, shows what it opens, and makes the link only when asked", async () => {
  await open({ baseUrl: "https://bt.example" });
  expect(field("Boardtape's address").value).toBe("https://bt.example");
  expect(page()).toContain("It will open https://bt.example/ingest");
  expect(asked).toEqual([]);
  expect(queryText("a", "Send to Boardtape")).toBeUndefined();

  await make();
  expect(asked).toEqual(["https://bt.example"]);
  expect(byText("a", "Send to Boardtape").getAttribute("href")).toBe(LINK);
  expect(document.activeElement?.textContent).toBe("Install the bookmarklet");
  for (const browser of ["Chrome", "Firefox", "Safari"]) expect(page()).toContain(browser);
  expect(await violations()).toEqual([]);
});

test("with no server.base_url it starts from the address in use", async () => {
  await open();
  expect(field("Boardtape's address").value).toBe(window.location.origin);
});

test("a change of address takes the old link away", async () => {
  await open({ baseUrl: "https://bt.example" });
  await make();
  await type(field("Boardtape's address"), "https://other.example");
  expect(queryText("a", "Send to Boardtape")).toBeUndefined();
  expect(page()).toContain("It will open https://other.example/ingest");
});

test("a refused address is said beside its field, which takes the focus", async () => {
  const message = "Enter only a synthetic address.";
  await open({
    baseUrl: "https://bt.example",
    answer: () =>
      json(422, {
        code: "request.invalid",
        message: "No bookmarklet can be made for this address.",
        hint: null,
        retryable: false,
        fields: [{ location: "query", field: "origin", message, code: "bookmarklet.origin_invalid" }],
      }),
  });
  await make();
  const input = field("Boardtape's address");
  expect(document.activeElement).toBe(input);
  expect(input.getAttribute("aria-invalid")).toBe("true");
  expect(document.getElementById(input.getAttribute("aria-describedby")!.split(" ").at(-1)!)?.textContent).toContain(message);
  expect(await violations()).toEqual([]);
});

test("an address only this computer can reach is warned about", async () => {
  await open({ baseUrl: "http://localhost:8000" });
  expect(page()).toContain("Only this computer can use this address.");
  await type(field("Boardtape's address"), "http://192.0.2.10:8000");
  expect(page()).not.toContain("Only this computer");
});

test("pressing the link runs nothing here and says what to do", async () => {
  await open({ baseUrl: "https://bt.example" });
  await make();
  let prevented: boolean | undefined;
  const after = (event: Event) => {
    prevented = event.defaultPrevented;
  };
  window.addEventListener("click", after);
  await click(byText("a", "Send to Boardtape"));
  window.removeEventListener("click", after);
  expect(prevented).toBe(true);
  expect(document.querySelector('.settings-said[role="status"]')?.textContent).toContain("Drag it to the bookmarks bar.");
});

test("copying says whether it worked, and leaves the link selected when it did not", async () => {
  await open({ baseUrl: "https://bt.example" });
  await make();
  const said = () => document.querySelector('.settings-said[role="status"]')?.textContent;
  const writeText = vi.fn(async () => undefined);
  vi.stubGlobal("navigator", { ...window.navigator, clipboard: { writeText } });
  await click(byText("button", "Copy link"));
  expect(writeText).toHaveBeenCalledWith(LINK);
  expect(said()).toBe("Copied.");

  vi.stubGlobal("navigator", { ...window.navigator, clipboard: undefined }); // plain HTTP
  await click(byText("button", "Copy link"));
  expect(said()).toContain("It could not be copied.");
  const text = document.querySelector("textarea")!;
  expect([text.selectionStart, text.selectionEnd]).toEqual([0, LINK.length]);
});

test("what an address opens is the browser's own reading of it, and nothing for one with more than an origin", () => {
  expect(opens(" HTTP://NAS.local:80/ ")).toBe("http://nas.local/ingest");
  expect(opens("http://ha.example:8123", "/app/a1b2_boardtape")).toBe("http://ha.example:8123/app/a1b2_boardtape/ingest/bookmarklet");
  for (const bad of ["", "nas", "ftp://nas", "https://bt.example/boardtape", "https://u:p@bt.example", "https://bt.example/?q", "https://bt.example/#x"]) {
    expect([bad, opens(bad)]).toEqual([bad, null]);
  }
});

test("loopback names and addresses are only this computer's", () => {
  for (const own of ["http://localhost:8000", "https://bt.localhost", "http://127.0.0.1", "http://127.8.9.1", "http://[::1]:8000"]) {
    expect([own, onlyThisComputer(own)]).toEqual([own, true]);
  }
  for (const other of ["http://nas:8000", "http://192.0.2.10", "https://localhost.example", "http://[2001:db8::1]", "x"]) {
    expect([other, onlyThisComputer(other)]).toEqual([other, false]);
  }
});

test("server.base_url gives its origin, and an unreadable one the address in use", () => {
  const from = (value: unknown) => defaultAddress([{ name: "server.base_url", value } as never], "http://in-use.test");
  expect(from("https://bt.example/")).toBe("https://bt.example");
  expect(from(null)).toBe("http://in-use.test");
  expect(from("nonsense")).toBe("http://in-use.test");
  expect(defaultAddress([], "http://in-use.test")).toBe("http://in-use.test");
});
