// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

import { expect, test } from "vitest";

import { clearDraft, DRAFT_KEY, EMPTY_DRAFT, readDraft, writeDraft } from "./draft";

// The Add screen's draft in session storage (ING-13): it round-trips, an empty one
// is removed, and anything unreadable or refused is no draft, never an error.

function memory(): Storage & { items: Map<string, string> } {
  const items = new Map<string, string>();
  return {
    items,
    get length() {
      return items.size;
    },
    clear: () => items.clear(),
    getItem: (key) => items.get(key) ?? null,
    key: (index) => [...items.keys()][index] ?? null,
    removeItem: (key) => void items.delete(key),
    setItem: (key, value) => void items.set(key, value),
  };
}

test("a draft is kept and read back", () => {
  const storage = memory();
  const draft = { url: "https://fake.invalid/item/SyntheticA1", libraryId: 2, previewId: 501 };
  writeDraft(draft, storage);
  expect(readDraft(storage)).toEqual(draft);
  clearDraft(storage);
  expect(storage.items.has(DRAFT_KEY)).toBe(false);
});

test("an empty draft is removed, not stored", () => {
  const storage = memory();
  storage.setItem(DRAFT_KEY, "{}");
  writeDraft({ url: "", libraryId: 1, previewId: null }, storage);
  expect(storage.items.has(DRAFT_KEY)).toBe(false);
});

test.each([
  ["not JSON", "{not json"],
  ["a list", "[1, 2]"],
  ["wrong types", JSON.stringify({ url: 7, libraryId: "1", previewId: -3 })],
])("a stored draft that is %s reads as none of its fields", (_name, raw) => {
  const storage = memory();
  storage.setItem(DRAFT_KEY, raw);
  const draft = readDraft(storage);
  expect(draft.libraryId).toBeNull();
  expect(draft.previewId).toBeNull();
  expect(typeof draft.url).toBe("string");
});

test("a very long stored address is cut to what the server accepts", () => {
  const storage = memory();
  storage.setItem(DRAFT_KEY, JSON.stringify({ url: "x".repeat(10_000), libraryId: 1, previewId: null }));
  expect(readDraft(storage).url).toHaveLength(4096);
});

test("storage that refuses is no draft, and no error", () => {
  const refusing = {
    getItem: () => {
      throw new Error("denied");
    },
    setItem: () => {
      throw new Error("full");
    },
    removeItem: () => {
      throw new Error("denied");
    },
  };
  expect(readDraft(refusing)).toEqual(EMPTY_DRAFT);
  expect(() => writeDraft({ url: "x", libraryId: null, previewId: null }, refusing)).not.toThrow();
  expect(() => clearDraft(refusing)).not.toThrow();
  expect(readDraft(null)).toEqual(EMPTY_DRAFT);
});
