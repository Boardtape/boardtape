// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// How the Ingest screen follows a job it queued: it asks for the job's state
// again a little later, until the job has ended. A request that fails (the
// network dropped, the server is restarting) does not end that (#507): it is
// asked again, each time after twice as long, up to RETRY_MAX_MS, so that a
// server that stays down is not asked every second for as long as the tab is
// open. One request that succeeds puts the pace back.

export const RETRY_MAX_MS = 15_000;

// How long to wait before asking again: `every` while the requests succeed,
// and longer after each of `failures` in a row.
export function delayBeforeAsking(every: number, failures: number): number {
  if (failures <= 0) return every;
  return Math.min(every * 2 ** (failures - 1), RETRY_MAX_MS);
}

// The requests for one job's state that failed in a row.
export interface Unread {
  id: number;
  times: number;
}

export function oneMore(unread: Unread | null, id: number): Unread {
  return { id, times: (unread?.id === id ? unread.times : 0) + 1 };
}
