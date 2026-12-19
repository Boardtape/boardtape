// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A test receiver for the webhook player's signed JSON (PRD-0001 PLY-3), for
// a test that goes on from a published file to the player's delivery (S2). It
// listens on a free port of 127.0.0.1, where the test's server can reach it
// and nothing else needs to, and checks each delivery as the README's
// *Players* section tells a receiver to, written from that description and
// not from the player's code:
//
// 1. Boardtape-Signature is "v1=" and the hex HMAC-SHA256, keyed with the
//    secret as UTF-8, of Boardtape-Timestamp, a ".", and the raw body, compared
//    in constant time;
// 2. the timestamp is within five minutes of this clock;
// 3. the delivery id has not been accepted before;
// 4. the body's id and timestamp are the headers'.
//
// It answers 204 to a delivery it accepts and 401 to one it rejects, and keeps
// both, so a test can say why a delivery it waited for never came.

import { createHmac, timingSafeEqual } from "node:crypto";
import { createServer, type IncomingHttpHeaders, type Server } from "node:http";

// A synthetic secret, long enough for signed JSON (MIN_SECRET_LENGTH is 16).
export const WEBHOOK_SECRET = "synthetic-webhook-secret-0123456789";

const TOLERANCE_SECONDS = 300;
const PATH = "/hooks/boardtape";

// One change a delivery reports (boardtape_sdk.PublishedChange).
export interface PublishedChange {
  event: string;
  publication_id: string;
  storage_id: string;
  paths: Record<string, string>;
  previous_paths: Record<string, string>;
}

// A delivery's document, once every check has passed.
export interface Delivery {
  id: string;
  type: string;
  timestamp: number;
  changes: PublishedChange[];
}

export interface WebhookReceiver {
  // Where the player should send: http://127.0.0.1:<port>/hooks/boardtape.
  url: string;
  accepted: Delivery[];
  // Why each rejected request was rejected.
  rejected: string[];
  close(): Promise<void>;
}

function header(headers: IncomingHttpHeaders, name: string): string | undefined {
  const value = headers[name];
  return Array.isArray(value) ? value.join(",") : value;
}

// The delivery's document, or the reason it is rejected.
export function verify(
  secret: string,
  headers: IncomingHttpHeaders,
  body: Buffer,
  seen: Set<string>,
  now: number = Date.now() / 1000,
): Delivery | string {
  const delivery = header(headers, "boardtape-delivery");
  const stamp = header(headers, "boardtape-timestamp");
  const signatures = header(headers, "boardtape-signature");
  if (!delivery || !stamp || !/^\d+$/.test(stamp) || !signatures) return "missing or malformed headers";
  const timestamp = Number(stamp);
  const expected = createHmac("sha256", Buffer.from(secret, "utf8"))
    .update(Buffer.concat([Buffer.from(`${stamp}.`, "ascii"), body]))
    .digest();
  const matches = signatures
    .split(",")
    .map((s) => s.trim())
    .filter((s) => s.startsWith("v1=") && /^[0-9a-f]{64}$/.test(s.slice(3)))
    .some((s) => timingSafeEqual(Buffer.from(s.slice(3), "hex"), expected));
  if (!matches) return "bad signature";
  if (Math.abs(now - timestamp) > TOLERANCE_SECONDS) return "stale timestamp";
  if (seen.has(delivery)) return "replayed delivery";
  const document = JSON.parse(body.toString("utf8")) as Delivery;
  if (document.id !== delivery || document.timestamp !== timestamp) return "the body does not match the headers";
  seen.add(delivery);
  return document;
}

export async function startWebhookReceiver(secret: string = WEBHOOK_SECRET): Promise<WebhookReceiver> {
  const accepted: Delivery[] = [];
  const rejected: string[] = [];
  const seen = new Set<string>();
  const server: Server = createServer((request, response) => {
    const chunks: Buffer[] = [];
    request.on("data", (chunk: Buffer) => chunks.push(chunk));
    request.on("end", () => {
      let status = 404;
      if (request.method === "POST" && request.url === PATH) {
        const result = verify(secret, request.headers, Buffer.concat(chunks), seen);
        if (typeof result === "string") {
          rejected.push(result);
          status = 401;
        } else {
          accepted.push(result);
          status = 204;
        }
      }
      response.writeHead(status, { "Content-Length": "0" }).end();
    });
  });
  const port = await new Promise<number>((ready, failed) => {
    server.once("error", failed);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      if (address === null || typeof address === "string") failed(new Error("the receiver has no port"));
      else ready(address.port);
    });
  });
  return {
    url: `http://127.0.0.1:${port}${PATH}`,
    accepted,
    rejected,
    close: () =>
      new Promise((done) => {
        server.closeAllConnections();
        server.close(() => done());
      }),
  };
}
