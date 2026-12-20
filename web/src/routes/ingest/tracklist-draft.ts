// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Ingest screen's tracklist draft (work package 5.5): the document the
// operator handed in, by the bookmarklet, a dropped or picked file, or a
// paste, and the library and the performance it is for (ING-9), kept in this
// tab's session storage as draft.ts keeps the address half's, so that a
// submission refused because the session ended, or one the server never
// answered, leaves it on screen, and signing in again brings it back (ING-13).
// The document is kept as the bytes the server is sent, in base64, at most
// the 2 MiB a tracklist may be. A draft that cannot be read is no draft;
// storage that cannot be written keeps it in the page only.

import { MAX_BYTES } from "../../lib/handoff";

export type DocumentFrom = "handoff" | "file" | "paste";

export interface TracklistDocument {
  // The bytes, in base64, as the routes' `content` takes them.
  content: string;
  filename: string | null;
  mediaType: string | null;
  from: DocumentFrom;
}

export interface TracklistDraft {
  libraryId: number | null;
  document: TracklistDocument | null;
  // The performance the operator picked for it, or the address they entered
  // for its recording (ING-9); the picked one wins.
  performanceId: number | null;
  url: string;
}

export const EMPTY_TRACKLIST_DRAFT: TracklistDraft = { libraryId: null, document: null, performanceId: null, url: "" };

export const TRACKLIST_DRAFT_KEY = "boardtape.ingest.tracklist";

// The routes' limits: a 2 MiB document in base64, names of 255 characters, an
// address of 4096.
const MAX_CONTENT = Math.ceil(MAX_BYTES / 3) * 4;
const MAX_NAME = 255;
const MAX_URL = 4096;
const BASE64 = /^[A-Za-z0-9+/]*={0,2}$/;
const FROM: readonly DocumentFrom[] = ["handoff", "file", "paste"];

function id(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0 ? value : null;
}

function name(value: unknown): string | null {
  return typeof value === "string" && value !== "" ? value.slice(0, MAX_NAME) : null;
}

function documentOf(value: unknown): TracklistDocument | null {
  if (typeof value !== "object" || value === null) return null;
  const v = value as Record<string, unknown>;
  if (typeof v.content !== "string" || v.content.length > MAX_CONTENT || !BASE64.test(v.content)) return null;
  const from = FROM.find((f) => f === v.from);
  if (!from) return null;
  return { content: v.content, filename: name(v.filename), mediaType: name(v.mediaType), from };
}

export function readTracklistDraft(storage: Pick<Storage, "getItem"> | null = sessionStorageOrNull()): TracklistDraft {
  try {
    const raw = storage?.getItem(TRACKLIST_DRAFT_KEY);
    if (!raw) return EMPTY_TRACKLIST_DRAFT;
    const value = JSON.parse(raw) as Record<string, unknown>;
    return {
      libraryId: id(value.libraryId),
      document: documentOf(value.document),
      performanceId: id(value.performanceId),
      url: typeof value.url === "string" ? value.url.slice(0, MAX_URL) : "",
    };
  } catch {
    return EMPTY_TRACKLIST_DRAFT;
  }
}

export function writeTracklistDraft(
  draft: TracklistDraft,
  storage: Pick<Storage, "setItem" | "removeItem"> | null = sessionStorageOrNull(),
): void {
  try {
    if (draft.document === null && draft.performanceId === null && draft.url === "") storage?.removeItem(TRACKLIST_DRAFT_KEY);
    else storage?.setItem(TRACKLIST_DRAFT_KEY, JSON.stringify(draft));
  } catch {
    // Storage full or refused: the draft stays in the page.
  }
}

// Remove the draft from storage: once it is confirmed or discarded, a reload
// must not bring it back.
export function clearTracklistDraft(storage: Pick<Storage, "removeItem"> | null = sessionStorageOrNull()): void {
  try {
    storage?.removeItem(TRACKLIST_DRAFT_KEY);
  } catch {
    // Nothing to clear.
  }
}

// Bytes to base64, as the routes' `content` takes them.
export function toBase64(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(binary);
}

// What the operator pasted, as the bytes the server is sent.
export function pastedBytes(text: string): Uint8Array {
  return new TextEncoder().encode(text);
}

function sessionStorageOrNull(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.sessionStorage;
  } catch {
    return null;
  }
}
