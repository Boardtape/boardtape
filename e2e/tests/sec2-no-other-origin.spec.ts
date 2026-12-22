// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The UI makes no request to a third party (PRD-0001 SEC-2). Every browser test
// fails if it does (the `context` fixture in harness/fixtures.ts); these show
// that the fixture sees both ways a page can try: a request that leaves the
// page, and one that its Content Security Policy stops first.

import { expect, test } from "../harness/fixtures";

// A reserved name, which no resolver answers: the fixture aborts the request
// before any lookup in any case.
const THIRD_PARTY = "http://third-party.invalid";

test("a request to another origin is noted, aborted, and fails the test", async ({ page, signedIn, elsewhere }) => {
  void signedIn;
  await page.goto("/archive");
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();
  expect(elsewhere).toEqual({ requests: [], violations: [] });

  // A navigation is not the page's to refuse, so it reaches the route.
  await expect(page.goto(`${THIRD_PARTY}/page`)).rejects.toThrow();
  expect(elsewhere.requests).toEqual([expect.stringMatching(/^GET http:\/\/third-party\.invalid\/page \(document\) from /)]);
  elsewhere.requests.length = 0;
});

test("what the policy refuses is noted, and fails the test", async ({ page, signedIn, elsewhere }) => {
  void signedIn;
  await page.goto("/archive");
  await expect(page.getByRole("heading", { level: 1, name: "Archive" })).toBeVisible();

  await page.evaluate(async (url) => {
    await fetch(`${url}/api`).catch(() => undefined);
    const image = document.body.appendChild(document.createElement("img"));
    image.src = `${url}/picture.png`;
  }, THIRD_PARTY);
  await expect
    .poll(() => [...elsewhere.violations].sort())
    .toEqual([
      expect.stringMatching(/^connect-src refused http:\/\/third-party\.invalid\/api on http:\/\/127\.0\.0\.1:\d+\/archive( by .+)?$/),
      expect.stringMatching(/^img-src refused http:\/\/third-party\.invalid\/picture\.png on /),
    ]);
  // Refused by the page, so never requested.
  expect(elsewhere.requests).toEqual([]);
  elsewhere.violations.length = 0;
});
