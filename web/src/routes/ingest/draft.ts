// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Ingest screen's draft: the address, the library and the preview being
// looked at, kept in this tab's session storage, so that a submission that
// fails because the session expired, or the server was unreachable, leaves it
// on screen, and signing in again brings it back (ING-13). It holds nothing
// secret: an address the operator pasted and two ids. A draft that cannot be
// read is no draft; storage that cannot be written keeps it in the page only.

export interface Draft {
  url: string;
  libraryId: number | null;
  previewId: number | null;
}

export const EMPTY_DRAFT: Draft = { url: "", libraryId: null, previewId: null };

export const DRAFT_KEY = "boardtape.ingest.draft";

// The longest address kept; the server accepts no longer one.
const MAX_URL = 4096;

function id(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0 ? value : null;
}

export function readDraft(storage: Pick<Storage, "getItem"> | null = sessionStorageOrNull()): Draft {
  try {
    const raw = storage?.getItem(DRAFT_KEY);
    if (!raw) return EMPTY_DRAFT;
    const value = JSON.parse(raw) as Record<string, unknown>;
    const address = typeof value.url === "string" ? value.url.slice(0, MAX_URL) : "";
    return { url: address, libraryId: id(value.libraryId), previewId: id(value.previewId) };
  } catch {
    return EMPTY_DRAFT;
  }
}

export function writeDraft(
  draft: Draft,
  storage: Pick<Storage, "setItem" | "removeItem"> | null = sessionStorageOrNull(),
): void {
  try {
    if (draft.url === "" && draft.previewId === null) storage?.removeItem(DRAFT_KEY);
    else storage?.setItem(DRAFT_KEY, JSON.stringify(draft));
  } catch {
    // Storage full or refused: the draft stays in the page.
  }
}

export function clearDraft(storage: Pick<Storage, "removeItem"> | null = sessionStorageOrNull()): void {
  try {
    storage?.removeItem(DRAFT_KEY);
  } catch {
    // Nothing to clear.
  }
}

function sessionStorageOrNull(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.sessionStorage;
  } catch {
    return null;
  }
}
