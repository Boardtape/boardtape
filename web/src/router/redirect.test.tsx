// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later
// @vitest-environment jsdom
import { useLayoutEffect } from "react";
import { afterEach, beforeAll, beforeEach, expect, test } from "vitest";

import { url } from "../lib/prefix";
import { render, servePage, unmount } from "../test/dom";
import { useRouter } from "./context";
import { Redirect, RouterProvider } from "./router";

// A redirect moves once its page has been drawn. Inside Home Assistant the
// address Home Assistant names can arrive in between: in a browser under load,
// its first answer, once a bookmarklet had opened Home Assistant, landed after
// the page at the frame's root was drawn and before the root's redirect to the
// Archive ran, and the Archive took the place of Ingest. Here the answer is a
// layout effect, which runs after the drawing and before the redirect's effect,
// as that message did.

function Answer({ to }: { to: string }) {
  const { navigate } = useRouter();
  useLayoutEffect(() => navigate(to, { replace: true, quiet: true }), [navigate, to]);
  return null;
}

function Pages({ answer }: { answer?: string }) {
  const { path } = useRouter();
  return (
    <>
      {path === "" && (
        <>
          {answer && <Answer to={answer} />}
          <Redirect to="archive" quiet />
        </>
      )}
      <h1>{path}</h1>
    </>
  );
}

const heading = () => document.querySelector("h1")?.textContent;

beforeAll(() => servePage("/boardtape"));
beforeEach(() => window.history.replaceState(null, "", url("/")));
afterEach(() => unmount());

test("a redirect moves from the page it was drawn on", async () => {
  await render(
    <RouterProvider>
      <Pages />
    </RouterProvider>,
  );
  expect([heading(), window.location.pathname]).toEqual(["archive", url("/archive")]);
});

test("a redirect from a page that the address has left since does nothing", async () => {
  await render(
    <RouterProvider>
      <Pages answer="ingest/bookmarklet" />
    </RouterProvider>,
  );
  expect([heading(), window.location.pathname]).toEqual(["ingest/bookmarklet", url("/ingest/bookmarklet")]);
});
