// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The fixtures every browser test builds on. Import `test` and `expect` from
// here, not from @playwright/test.
//
// - `instance`: a fresh Boardtape for this test alone (harness/instance.ts),
//   not set up. `baseURL` is its address, so page.goto("/") opens it.
//   `instanceOptions` changes how it starts: test.use({ instanceOptions: { env:
//   { BOARDTAPE__...: "..." } } }).
// - `administrator`: the instance set up through the API with a synthetic
//   administrator; its username and password. The browser is not signed in.
// - `signedIn`: as `administrator`, with the page's browser signed in as it.
//
// Every test's browser reaches only its instance: any other request is
// aborted, so a test never uses the network.

import { test as base, expect, type APIRequestContext } from "@playwright/test";

import { startInstance, type Instance, type InstanceOptions } from "./instance";

export interface Administrator {
  username: string;
  password: string;
}

// Synthetic credentials: no real person's name. The password meets AUTH-2.
export const ADMINISTRATOR: Administrator = {
  username: "synthetic-admin",
  password: "synthetic-password-0123",
};

interface Fixtures {
  instanceOptions: InstanceOptions;
  instance: Instance;
  administrator: Administrator;
  signedIn: Administrator;
}

// POST /api/v1/setup with the token from the log (work package 2.3). It also
// signs `request` in, so it gets a context of its own.
async function setUp(request: APIRequestContext, instance: Instance, who: Administrator): Promise<void> {
  if (!instance.setupToken) throw new Error(`serve printed no setup token:\n${instance.log()}`);
  const response = await request.post(`${instance.url}/api/v1/setup`, {
    data: { token: instance.setupToken, username: who.username, password: who.password },
  });
  expect(response.status(), await response.text()).toBe(201);
}

export const test = base.extend<Fixtures>({
  instanceOptions: [{}, { option: true }],

  instance: async ({ instanceOptions }, use, testInfo) => {
    const instance = await startInstance(instanceOptions);
    try {
      await use(instance);
    } finally {
      await instance.stop();
      await testInfo.attach("serve.log", { body: instance.log(), contentType: "text/plain" });
    }
  },

  baseURL: async ({ instance }, use) => {
    await use(instance.url);
  },

  context: async ({ context, instance }, use) => {
    const origin = new URL(instance.url).origin;
    await context.route(
      (url) => url.origin !== origin,
      (route) => route.abort("blockedbyclient"),
    );
    await use(context);
  },

  administrator: async ({ instance, playwright }, use) => {
    const request = await playwright.request.newContext();
    try {
      await setUp(request, instance, ADMINISTRATOR);
    } finally {
      await request.dispose();
    }
    await use(ADMINISTRATOR);
  },

  signedIn: async ({ administrator, page }, use) => {
    // page.request shares the browser context's cookies.
    const response = await page.request.post("/api/v1/auth/sign-in", { data: administrator });
    expect(response.status(), await response.text()).toBe(204);
    await use(administrator);
  },
});

export { expect };
