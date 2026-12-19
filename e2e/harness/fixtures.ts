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
// - `fakeJobs`: as `signedIn`, and a way to queue the development fake job
//   (packages/server/src/boardtape/jobs/fake.py) through the API, as the
//   browser's own session. The instance must run with FAKE_JOBS_ENV:
//   test.use({ instanceOptions: { env: FAKE_JOBS_ENV } }).
// - `webhookReceiver`: a receiver for the webhook player's signed JSON on
//   127.0.0.1 (harness/webhook-receiver.ts), which the test's server can send
//   to; it keeps the deliveries it accepted and why it rejected any other.
//
// Every test's browser reaches only its instance: any other request is
// aborted, so a test never uses the network.

import { test as base, expect, type APIRequestContext } from "@playwright/test";

import { startInstance, type Instance, type InstanceOptions } from "./instance";
import { startWebhookReceiver, type WebhookReceiver } from "./webhook-receiver";

export interface Administrator {
  username: string;
  password: string;
}

// Synthetic credentials: no real person's name. The password meets AUTH-2.
export const ADMINISTRATOR: Administrator = {
  username: "synthetic-admin",
  password: "synthetic-password-0123",
};

// The setting that turns the fake job on (development.fake_jobs, off by
// default), for a file whose tests queue one.
export const FAKE_JOBS_ENV: Record<string, string> = { BOARDTAPE__DEVELOPMENT__FAKE_JOBS: "true" };

// What a fake job does (boardtape.jobs.fake.FakeJobPayload), and the job it
// waits for. Every field has a default on the server.
export interface FakeJob {
  steps?: number;
  step_seconds?: number;
  fail_runs?: number;
  warn?: boolean;
  depends_on?: number;
}

// The part of a job (JobSummary) the tests read.
export interface QueuedJob {
  id: number;
  kind: string;
  status: string;
}

export interface FakeJobs {
  // POST /api/v1/development/fake-jobs: the job as queued.
  queue(job?: FakeJob): Promise<QueuedJob>;
  // GET /api/v1/jobs/{id}: its state now.
  get(id: number): Promise<QueuedJob & Record<string, unknown>>;
}

interface Fixtures {
  instanceOptions: InstanceOptions;
  instance: Instance;
  administrator: Administrator;
  signedIn: Administrator;
  fakeJobs: FakeJobs;
  webhookReceiver: WebhookReceiver;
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

  fakeJobs: async ({ signedIn, page }, use) => {
    void signedIn;
    await use({
      async queue(job = {}) {
        const response = await page.request.post("/api/v1/development/fake-jobs", { data: job });
        if (response.status() === 404) {
          throw new Error("the fake job is off: test.use({ instanceOptions: { env: FAKE_JOBS_ENV } })");
        }
        expect(response.status(), await response.text()).toBe(201);
        return (await response.json()) as QueuedJob;
      },
      async get(id) {
        const response = await page.request.get(`/api/v1/jobs/${id}`);
        expect(response.status(), await response.text()).toBe(200);
        return (await response.json()) as QueuedJob & Record<string, unknown>;
      },
    });
  },

  webhookReceiver: async ({}, use, testInfo) => {
    const receiver = await startWebhookReceiver();
    try {
      await use(receiver);
    } finally {
      await receiver.close();
      const record = JSON.stringify({ accepted: receiver.accepted, rejected: receiver.rejected }, null, 2);
      await testInfo.attach("webhook-deliveries.json", { body: record, contentType: "application/json" });
    }
  },
});

export { expect };
