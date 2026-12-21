// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The bookmarklet's hand-off to the Ingest screen (ADR-0004, ING-6, ING-7).
// The bookmarklet opens <base>/ingest#tracklist=<payload>, where the payload
// is the export, gzip-compressed and base64url-encoded; or, when it fell back
// to a download, <base>/ingest#paste=<reason>. One made for Home Assistant opens
// <panel>/ingest/bookmarklet instead, and the fragment is then on Home
// Assistant's address, not this frame's (ADR-0023 decision 24). Any site can
// link there, so the fragment is untrusted input:
//
//   - it is taken out of the address, and so out of the browser's history, as
//     soon as the page loads, valid or not (takeHandoff, through
//     takeFragment in home-assistant.ts, the module that may reach Home
//     Assistant's page), before the sign-in page can drop it; what it held
//     waits in this tab's session storage until the Ingest screen reads it
//     (pendingHandoff), so signing in first does not lose it;
//   - it is inflated only up to MAX_BYTES, 2 MiB, however much it would expand
//     to (inflate);
//   - the export is held to the limits the server's parser applies, before
//     anything of it is shown (checkExport): 1,000 rows, 1,000 characters a
//     field, 32 w/ rows under one head;
//   - the screen shows every string of it as text only (React's text nodes),
//     and sends it to the server, which checks it again, only once the
//     operator confirms.
//
// The opener is cut before any of this runs (public/cut-opener.js), so the
// page that opened the tab cannot redirect it afterwards.

import { insideHomeAssistant, openedByBookmarklet, takeFragment } from "./home-assistant";
import { prefix } from "./prefix";

// The parser's limits (boardtape.builtin.setlist_1001tl.parser).
export const MAX_BYTES = 2 * 1024 * 1024;
export const MAX_ROWS = 1_000;
export const MAX_TEXT_CHARS = 1_000;
export const MAX_WITH_ROWS = 32;
export const MAX_MEDIA = 16;
export const SCHEMA_IDS: readonly string[] = ["boardtape.tracklist/1", "superset.tracklist/1"];
// The longest payload read: base64url of MAX_BYTES of gzip, which no export
// the bookmarklet sends comes near (its whole address stops at 200,000).
export const MAX_PAYLOAD_CHARS = Math.ceil((MAX_BYTES * 4) / 3);

export const HANDOFF_KEY = "boardtape.ingest.handoff";

// The fallbacks the bookmarklet names (ADR-0004, ING-7).
export const PASTE_REASONS = ["popup-blocked", "tab-closed", "no-compression", "too-long", "error"] as const;
export type PasteReason = (typeof PASTE_REASONS)[number];

// What the fragment held: an export to read, or why the bookmarklet fell back
// (`reason` null when it gave none, or one this page does not know). "dropped"
// is a bookmarklet's address inside Home Assistant with neither: Home
// Assistant's sign-in keeps the path and drops the fragment (HA-11). A
// payload longer than MAX_PAYLOAD_CHARS is not kept: `payload` is then empty,
// and `length` says how long it was.
export type Handoff =
  | { kind: "tracklist"; payload: string; length: number }
  | { kind: "paste"; reason: PasteReason | null }
  | { kind: "dropped" };

// Why a tracklist is refused, as the server's codes say it (ING-10), without
// their "tracklist." prefix.
export type Refusal = "too_large" | "too_many_rows" | "field_too_long" | "not_an_export" | "damaged" | "invalid";

export class HandoffError extends Error {
  constructor(
    readonly reason: Refusal,
    message: string,
  ) {
    super(message);
    this.name = "HandoffError";
  }
}

// What a fragment holds, or null when it is not a hand-off.
export function parseFragment(hash: string): Handoff | null {
  const fragment = hash.startsWith("#") ? hash.slice(1) : hash;
  if (fragment.startsWith("tracklist=")) {
    const payload = fragment.slice("tracklist=".length);
    return { kind: "tracklist", payload: payload.length > MAX_PAYLOAD_CHARS ? "" : payload, length: payload.length };
  }
  if (fragment === "paste") return { kind: "paste", reason: null };
  if (fragment.startsWith("paste=")) {
    let reason: string;
    try {
      reason = decodeURIComponent(fragment.slice("paste=".length));
    } catch {
      return { kind: "paste", reason: null };
    }
    return { kind: "paste", reason: (PASTE_REASONS as readonly string[]).includes(reason) ? (reason as PasteReason) : null };
  }
  return null;
}

// The bookmarklet's destinations outside Home Assistant: a bare origin's
// (ADR-0004), and one with a path's (ADR-0023 decision 22).
const HANDOFF_PATHS = new Set(["ingest", "ingest/bookmarklet"]);

// Whether the address takeFragment() reads is one a bookmarklet opens.
function atHandoffAddress(win: Window): boolean {
  return insideHomeAssistant() ? openedByBookmarklet(win) : HANDOFF_PATHS.has(pathBelowPrefix(win));
}

type Store = Pick<Storage, "getItem" | "setItem" | "removeItem">;

function sessionStore(): Store | null {
  try {
    return typeof window === "undefined" ? null : window.sessionStorage;
  } catch {
    return null;
  }
}

function pathBelowPrefix(win: Window): string {
  const base = prefix();
  const { pathname } = win.location;
  return (pathname.startsWith(base) ? pathname.slice(base.length) : pathname).replace(/^\/+|\/+$/g, "");
}

// On an address the bookmarklet opens, take the fragment out of the address at
// once and keep a hand-off it held for the screen. Called as the page loads
// (takeHandoffOnLoad), and by the Ingest screen when the fragment changes under
// it. Anything else in the fragment is cleared and dropped. Returns the hand-off.
export function takeHandoff(win: Window = window, store: Store | null = sessionStore()): Handoff | null {
  if (!atHandoffAddress(win)) return null;
  const hash = takeFragment(win);
  if (!hash) return null;
  const handoff = parseFragment(hash);
  return handoff && keep(handoff, store);
}

// The same, as the page loads (main.tsx). Only then does a bookmarklet's address
// inside Home Assistant with no hand-off mean that signing in dropped it: later,
// the fragment is gone because this page took it.
export function takeHandoffOnLoad(win: Window = window, store: Store | null = sessionStore()): Handoff | null {
  const handoff = takeHandoff(win, store);
  return handoff === null && openedByBookmarklet(win) ? keep({ kind: "dropped" }, store) : handoff;
}

function keep(handoff: Handoff, store: Store | null): Handoff {
  pending = handoff;
  try {
    store?.setItem(HANDOFF_KEY, JSON.stringify(handoff));
  } catch {
    // Storage full or refused: the screen reads it from memory instead.
  }
  return handoff;
}

// The hand-off taken from this page's address, in memory, for storage that
// refused it.
let pending: Handoff | null = null;

// The hand-off waiting for the Ingest screen, removed as it is read: each is
// shown once.
export function pendingHandoff(store: Store | null = sessionStore()): Handoff | null {
  let found: Handoff | null = null;
  try {
    const raw = store?.getItem(HANDOFF_KEY);
    store?.removeItem(HANDOFF_KEY);
    if (raw) found = storedHandoff(JSON.parse(raw) as unknown);
  } catch {
    found = null;
  }
  const memory = pending;
  pending = null;
  return found ?? memory;
}

function storedHandoff(value: unknown): Handoff | null {
  if (typeof value !== "object" || value === null) return null;
  const v = value as Record<string, unknown>;
  if (v.kind === "tracklist" && typeof v.payload === "string" && typeof v.length === "number") {
    return { kind: "tracklist", payload: v.payload.slice(0, MAX_PAYLOAD_CHARS), length: v.length };
  }
  if (v.kind === "dropped") return { kind: "dropped" };
  if (v.kind === "paste") {
    const reason = typeof v.reason === "string" && (PASTE_REASONS as readonly string[]).includes(v.reason) ? v.reason : null;
    return { kind: "paste", reason: reason as PasteReason | null };
  }
  return null;
}

const BASE64URL = /^[A-Za-z0-9_-]*$/;
const BASE64URL_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

// base64url (no padding) to bytes, or a refusal: the export was changed on
// its way here.
export function fromBase64Url(text: string): Uint8Array {
  if (!BASE64URL.test(text) || text.length % 4 === 1) {
    throw new HandoffError("damaged", "The tracklist in the address is not in the form the bookmarklet writes.");
  }
  // Decoded by hand, from the base64url alphabet itself, so no character is
  // translated through standard base64.
  const bytes = new Uint8Array(Math.floor((text.length * 3) / 4));
  let bits = 0;
  let held = 0;
  let at = 0;
  for (let i = 0; i < text.length; i++) {
    held = (held << 6) | BASE64URL_ALPHABET.indexOf(text[i]);
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      bytes[at++] = (held >> bits) & 0xff;
    }
  }
  return bytes;
}

// The gzip in `compressed`, inflated, but never past `limit` bytes: reading
// stops, and the rest is never inflated, as soon as the limit is passed.
export async function inflate(compressed: Uint8Array, limit: number = MAX_BYTES): Promise<Uint8Array> {
  if (typeof DecompressionStream === "undefined") {
    throw new HandoffError("damaged", "This browser cannot unpack the tracklist the bookmarklet sent.");
  }
  const source = new ReadableStream<BufferSource>({
    start(controller) {
      controller.enqueue(compressed as Uint8Array<ArrayBuffer>);
      controller.close();
    },
  });
  const stream = source.pipeThrough(new DecompressionStream("gzip"));
  const reader = stream.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > limit) {
        throw new HandoffError(
          "too_large",
          `It unpacks to more than ${limit.toLocaleString("en-GB")} bytes, the limit for a tracklist (2 MiB).`,
        );
      }
      chunks.push(value);
    }
  } catch (error) {
    void reader.cancel().catch(() => undefined);
    if (error instanceof HandoffError) throw error;
    throw new HandoffError("damaged", "It is not complete: it was cut short or changed on its way here.");
  }
  const bytes = new Uint8Array(size);
  let at = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, at);
    at += chunk.byteLength;
  }
  return bytes;
}

// The JSON a hand-off's bytes hold, or a refusal.
export function parseExport(bytes: Uint8Array): unknown {
  if (bytes.byteLength > MAX_BYTES) {
    throw new HandoffError("too_large", `It is ${bytes.byteLength.toLocaleString("en-GB")} bytes, and the limit is 2 MiB.`);
  }
  let text: string;
  try {
    text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(bytes);
  } catch {
    throw new HandoffError("damaged", "It is not text: it was changed on its way here.");
  }
  try {
    return JSON.parse(text) as unknown;
  } catch {
    throw new HandoffError("damaged", "It is not complete JSON.");
  }
}

// Characters as the server counts them (code points), counted only when the
// UTF-16 length could be over the limit.
function tooLong(value: string): boolean {
  if (value.length <= MAX_TEXT_CHARS) return false;
  let count = 0;
  for (let i = 0; i < value.length; i++) {
    const unit = value.charCodeAt(i);
    if (unit >= 0xd800 && unit <= 0xdbff) i++; // a surrogate pair is one character
    if (++count > MAX_TEXT_CHARS) return true;
  }
  return false;
}

function checkText(value: unknown, field: string): void {
  if (value === null || value === undefined) return;
  if (typeof value === "string") {
    if (tooLong(value)) throw new HandoffError("field_too_long", `${field} is longer than ${MAX_TEXT_CHARS} characters.`);
    return;
  }
  if (typeof value === "number") {
    if (String(value).length > MAX_TEXT_CHARS) throw new HandoffError("field_too_long", `${field} is too long.`);
    return;
  }
  throw new HandoffError("invalid", `${field} is not text.`);
}

const HEADER_FIELDS = ["source_url", "set_title", "dj", "extracted_at"] as const;
const ROW_FIELDS = ["number", "artist", "title", "label", "timestamp"] as const;

// Hold an export to the parser's limits before anything of it is shown
// (ING-6). The server checks it again, in full, for the preview and on
// submission; this refuses early what it would refuse for size, and what is
// not an export at all.
export function checkExport(doc: unknown): void {
  if (typeof doc !== "object" || doc === null || Array.isArray(doc)) {
    throw new HandoffError("not_an_export", "It is not a tracklist export.");
  }
  const d = doc as Record<string, unknown>;
  if (typeof d.schema !== "string" || !SCHEMA_IDS.includes(d.schema)) {
    throw new HandoffError("not_an_export", "It does not say it is a tracklist export.");
  }
  for (const field of HEADER_FIELDS) checkText(d[field], field);
  if (d.media !== undefined && d.media !== null) {
    if (!Array.isArray(d.media)) throw new HandoffError("invalid", "media is not a list.");
    if (d.media.length > MAX_MEDIA) throw new HandoffError("invalid", `media has more than ${MAX_MEDIA} entries.`);
    d.media.forEach((entry: unknown, i) => {
      if (typeof entry !== "object" || entry === null) throw new HandoffError("invalid", `media[${i}] is not an object.`);
      const e = entry as Record<string, unknown>;
      checkText(e.id, `media[${i}].id`);
      checkText(e.url, `media[${i}].url`);
    });
  }
  const tracks = d.tracks;
  if (!Array.isArray(tracks) || tracks.length === 0) throw new HandoffError("invalid", "It has no rows.");
  if (tracks.length > MAX_ROWS) {
    throw new HandoffError("too_many_rows", `It has ${tracks.length.toLocaleString("en-GB")} rows, and the limit is ${MAX_ROWS.toLocaleString("en-GB")}.`);
  }
  let withRows = 0;
  let head = false;
  tracks.forEach((track: unknown, i) => {
    if (typeof track !== "object" || track === null || Array.isArray(track)) {
      throw new HandoffError("invalid", `Row ${i + 1} is not an object.`);
    }
    const row = track as Record<string, unknown>;
    for (const field of ROW_FIELDS) checkText(row[field], `Row ${i + 1}: ${field}`);
    if (row.is_with !== undefined && row.is_with !== null && typeof row.is_with !== "boolean") {
      throw new HandoffError("invalid", `Row ${i + 1}: is_with is not true or false.`);
    }
    const isWith = row.is_with === true || (typeof row.number === "string" && row.number.trim().toLowerCase() === "w/");
    if (isWith && head) {
      withRows += 1;
      if (withRows > MAX_WITH_ROWS) {
        throw new HandoffError("too_many_rows", `Row ${i + 1}: more than ${MAX_WITH_ROWS} w/ rows are under one row.`);
      }
    } else {
      withRows = 0;
      head = true;
    }
  });
}

// A hand-off's export, read and checked: its bytes, as the server is sent
// them, or a refusal.
export async function readHandoff(handoff: { payload: string; length: number }): Promise<Uint8Array> {
  if (handoff.length > MAX_PAYLOAD_CHARS) {
    throw new HandoffError(
      "too_large",
      `The address holds ${handoff.length.toLocaleString("en-GB")} characters of tracklist, more than a tracklist export can be.`,
    );
  }
  const bytes = await inflate(fromBase64Url(handoff.payload));
  checkExport(parseExport(bytes));
  return bytes;
}
