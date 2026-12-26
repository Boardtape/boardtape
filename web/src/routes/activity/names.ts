// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The names of what the jobs shown work on (ACT-1). A job carries the ids of
// its performance and its library and no name, so the names are read beside the
// list: the libraries once, and the performances' titles from the Archive's
// newest page, which holds most of those that recent jobs work on, then one by
// one for the rest. Until a name is known, or when it cannot be read, the id
// stands in for it, as it does for a performance that is gone.

import { useEffect, useRef, useState } from "react";

import { useLibraries, type LibraryOut } from "../../lib/libraries";
import { clientFor, useFetch, type Fetch } from "../../session/http";
import { attempt } from "../archive/calls";
import { performanceTitle } from "../archive/performances";
import { MAX_PAGE_SIZE } from "./calls";
import type { JobSummary } from "./jobs";

export interface Names {
  libraries: readonly LibraryOut[];
  // A performance's title, by its id.
  performances: ReadonlyMap<number, string>;
}

type Titled = { id: number; title: string | null };

// Up to this many titles are read one by one, without the page before them.
const FEW = 3;

// Each performance the jobs name, with the last time one of its jobs finished: a
// download gives a performance its title, so a title read before that is old.
function wantedOf(jobs: readonly JobSummary[]): Map<number, string> {
  const wanted = new Map<number, string>();
  for (const { performance_id: id, finished_at: finished } of jobs) {
    if (id === null) continue;
    const before = wanted.get(id) ?? "";
    wanted.set(id, finished !== null && finished > before ? finished : before);
  }
  return wanted;
}

// The titles found, and the ids that could not be read. One that is gone is in
// neither: it stays called by its number.
async function readTitles(fetchFn: Fetch, ids: readonly number[]): Promise<{ found: Titled[]; unread: number[] }> {
  const found: Titled[] = [];
  let left = ids;
  if (ids.length > FEW) {
    const page = await attempt(() =>
      clientFor(fetchFn).GET("/api/v1/performances", { params: { query: { limit: MAX_PAGE_SIZE } } }),
    );
    if (page.ok) found.push(...page.data.items.filter((p) => ids.includes(p.id)));
    left = ids.filter((id) => !found.some((p) => p.id === id));
  }
  for (const [at, id] of left.entries()) {
    const one = await attempt(() =>
      clientFor(fetchFn).GET("/api/v1/performances/{performance_id}", { params: { path: { performance_id: id } } }),
    );
    if (one.ok) found.push(one.data);
    // The session has ended, or the server is away: the rest would fail too.
    else if (one.status !== 404) return { found, unread: left.slice(at) };
  }
  return { found, unread: [] };
}

// `snapshots` is the feed's: titles that could not be read are asked for again
// after each, not with every event.
export function useNames(jobs: readonly JobSummary[], snapshots: number): Names {
  const fetchFn = useFetch();
  const libraries = useLibraries();
  const [performances, setPerformances] = useState<ReadonlyMap<number, string>>(new Map());
  // What each title was read for, so that none is read twice for the same.
  const read = useRef(new Map<number, string>());
  const unread = useRef({ ids: new Set<number>(), snapshots });
  const shown = useRef(true);
  useEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
    };
  }, []);

  useEffect(() => {
    if (unread.current.snapshots !== snapshots) {
      for (const id of unread.current.ids) read.current.delete(id);
      unread.current = { ids: new Set(), snapshots };
    }
    const wanted = [...wantedOf(jobs)].filter(([id, finished]) => read.current.get(id) !== finished);
    if (wanted.length === 0) return;
    for (const [id, finished] of wanted) read.current.set(id, finished);
    void readTitles(
      fetchFn,
      wanted.map(([id]) => id),
    ).then(({ found, unread: left }) => {
      for (const id of left) unread.current.ids.add(id);
      if (!shown.current || found.length === 0) return;
      setPerformances((before) => new Map([...before, ...found.map((p) => [p.id, performanceTitle(p)] as const)]));
    });
  }, [fetchFn, jobs, snapshots]);

  return { libraries: libraries.kind === "loaded" ? libraries.libraries : [], performances };
}
