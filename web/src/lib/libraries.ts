// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The libraries, for any screen that needs one (LIB-4): useLibraries() reads
// every library from GET /api/v1/libraries; LibraryPicker.tsx lets the user
// choose one.

import { useEffect, useState } from "react";

import type { ErrorResponse, LibraryOut } from "../api/schema";
import { clientFor, errorOf, UNREACHABLE, useFetch, type Fetch } from "../session/http";

export type { LibraryOut };

export type LibrariesState =
  | { kind: "loading" }
  | { kind: "loaded"; libraries: LibraryOut[] }
  | { kind: "failed"; error: ErrorResponse };

// The API's largest page, and how many pages are read at most.
const PAGE_SIZE = 200;
const MAX_PAGES = 10;

// Every library, by id, page by page.
export async function allLibraries(
  fetchFn: Fetch,
): Promise<{ ok: true; libraries: LibraryOut[] } | { ok: false; error: ErrorResponse }> {
  const libraries: LibraryOut[] = [];
  let cursor: string | undefined;
  for (let page = 0; page < MAX_PAGES; page++) {
    try {
      const { data, error, response } = await clientFor(fetchFn).GET("/api/v1/libraries", {
        params: { query: { limit: PAGE_SIZE, cursor } },
      });
      if (!response.ok || data === undefined) return { ok: false, error: errorOf(error) };
      libraries.push(...data.items);
      if (data.next_cursor === null) break;
      cursor = data.next_cursor;
    } catch {
      return { ok: false, error: UNREACHABLE };
    }
  }
  return { ok: true, libraries };
}

export function useLibraries(): LibrariesState {
  const fetchFn = useFetch();
  const [state, setState] = useState<LibrariesState>({ kind: "loading" });
  useEffect(() => {
    let current = true;
    void allLibraries(fetchFn).then((result) => {
      if (!current) return;
      setState(result.ok ? { kind: "loaded", libraries: result.libraries } : { kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn]);
  return state;
}

// The one library, when there is exactly one: a screen that needs a library
// uses it without asking (LIB-4).
export function soleLibrary(libraries: readonly LibraryOut[]): LibraryOut | null {
  return libraries.length === 1 ? libraries[0] : null;
}
