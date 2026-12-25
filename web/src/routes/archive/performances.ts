// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// How the Archive names what the performance routes return: states, file
// statuses, player results, tracklist and recording origins, and the five
// problems of ARC-5 with each one's next step. Every value is an open string
// (ADR-0007): one this version does not name is shown as the server sent it.

import { useCallback, useLayoutEffect, useRef } from "react";

import type { PerformanceState } from "../../api/schema";
import type { Tone } from "../../components/StatusBadge";
import { insideHomeAssistant } from "../../lib/home-assistant";
import { formatTimecode } from "../../lib/timecode";
import { useSession } from "../../session/context";
import { kindLabel } from "../activity/jobs";

// What a refused call does: signed out, outside Home Assistant, the shell asks
// again and shows sign-in; inside it, Home Assistant's own sign-in has ended.
// The session has usually seen a 401 already (session.tsx), and then there is
// nothing to ask again; a 403 it has not.
// The function stays the same while the session changes, so a screen's fetch
// that depends on it does not run again because of the refresh it caused.
export function useOnDenied(): () => void {
  const session = useSession();
  const current = useRef(session);
  useLayoutEffect(() => {
    current.current = session;
  });
  return useCallback(() => {
    if (!insideHomeAssistant() && !current.current.ended) void current.current.refresh();
  }, []);
}

// A performance's name: its title, or which one it is while it has none.
export function performanceTitle(row: { id: number; title: string | null }): string {
  return row.title ?? `Untitled performance ${row.id}`;
}

// PIPE-1's states, in the order the filter offers them.
export const STATES: readonly PerformanceState[] = [
  "queued",
  "downloading",
  "processing",
  "published",
  "needs_attention",
  "deleted",
];

interface Named {
  label: string;
  tone: Tone;
}

function lookup(table: Record<string, Named>, value: string): Named {
  return Object.hasOwn(table, value) ? table[value] : { label: value, tone: "neutral" };
}

const STATE_NAMES: Record<string, Named> = {
  queued: { label: "Queued", tone: "neutral" },
  downloading: { label: "Downloading", tone: "active" },
  processing: { label: "Processing", tone: "active" },
  published: { label: "Published", tone: "success" },
  needs_attention: { label: "Needs attention", tone: "failure" },
  deleted: { label: "Deleted", tone: "warning" },
};

export function stateName(state: string): Named {
  return lookup(STATE_NAMES, state);
}

// PIPE-1: the step that holds a performance that needs attention, and whether
// it failed or was cancelled.
export function attentionText(attention: { kind: string; status: string }): string {
  const step = kindLabel(attention.kind);
  return attention.status === "cancelled" ? `${step} was cancelled` : `${step} failed`;
}

// What the last reconciliation found for a file (REC-1).
const FILE_STATUS_NAMES: Record<string, Named> = {
  unchecked: { label: "Not checked yet", tone: "neutral" },
  unchanged: { label: "Unchanged", tone: "success" },
  missing: { label: "Missing", tone: "failure" },
  changed: { label: "Changed outside Boardtape", tone: "warning" },
  conflicting: { label: "Path conflict", tone: "failure" },
  trashed: { label: "In the trash", tone: "neutral" },
};

export function fileStatusName(status: string): Named {
  return lookup(FILE_STATUS_NAMES, status);
}

// A player's result for the publication (PLY-2).
const DELIVERY_NAMES: Record<string, Named> = {
  pending: { label: "Pending", tone: "active" },
  delivered: { label: "Delivered", tone: "success" },
  failed: { label: "Failed", tone: "failure" },
};

export function deliveryName(status: string): Named {
  return lookup(DELIVERY_NAMES, status);
}

const TRACKLIST_ORIGINS: Record<string, string> = {
  import: "Imported",
  edit: "Edited",
  source_chapters: "Chapters from the source",
  source_description: "Timestamps in the description",
};

export function tracklistOrigin(origin: string): string {
  return Object.hasOwn(TRACKLIST_ORIGINS, origin) ? TRACKLIST_ORIGINS[origin] : origin;
}

// Which rendition a published file is (PUB-1).
const RENDITIONS: Record<string, string> = {
  audio: "Audio",
  cue: "CUE sheet",
  cover: "Cover",
};

export function renditionName(rendition: string): string {
  return Object.hasOwn(RENDITIONS, rendition) ? RENDITIONS[rendition] : rendition;
}

const RECORDING_ORIGINS: Record<string, string> = {
  download: "Downloaded",
  import: "Imported from a file",
};

export function recordingOrigin(origin: string): string {
  return Object.hasOwn(RECORDING_ORIGINS, origin) ? RECORDING_ORIGINS[origin] : origin;
}

// The five named states of ARC-5, each with its own next step.
export interface ProblemText {
  title: string;
  // What the items listed under it are.
  items: string;
  next: string;
}

const PROBLEMS: Record<string, ProblemText> = {
  files_missing: {
    title: "Missing files",
    items: "Not found in the library",
    next: "Republishing the performance writes these files again from its downloaded audio.",
  },
  files_changed: {
    title: "Changed files",
    items: "Changed outside Boardtape",
    next:
      "Boardtape never overwrites a changed file unless you choose it: choose each one to replace with " +
      "Boardtape's version, then republish. If the change was deliberate, edit the performance in Boardtape " +
      "instead, so a republish keeps it.",
  },
  path_conflict: {
    title: "Path conflict",
    items: "Something else is at",
    next:
      "Something Boardtape did not publish is where the file should be: a file, a folder, or a file whose " +
      "name differs only in letter case. Move or rename it, or change the library's path layout. Then, if " +
      "putting the files back from the trash stopped on it, retry that job; otherwise check the files again.",
  },
  storage_unreachable: {
    title: "Storage unreachable",
    items: "Storage",
    next:
      "The library's storage failed its last health check, which every check of the files runs first. Check " +
      "that its folder or share is mounted and readable by Boardtape, then check again.",
  },
  notification_failed: {
    title: "Notification failed",
    items: "Not told of the latest change",
    next:
      "The files are published; only the player does not know yet. Check the player's settings, " +
      "then send it a test notification.",
  },
};

export function problemText(code: string): ProblemText {
  return Object.hasOwn(PROBLEMS, code)
    ? PROBLEMS[code]
    : { title: code, items: "Concerns", next: "This version of Boardtape has no advice for this problem." };
}

// A length in milliseconds as a timecode, or null when it is not known.
export function durationText(ms: number | null): string | null {
  return ms === null ? null : formatTimecode(ms / 1000);
}

const DATE = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeZone: "UTC" });

// A calendar date from the API ("2026-06-01"), as the browser writes dates.
// It is a date, not a moment, so no time zone moves it to another day.
export function dateText(value: string | null): string | null {
  if (value === null) return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return value;
  return DATE.format(new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]))));
}

const SIZE = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });
const UNITS = ["bytes", "KB", "MB", "GB", "TB"];

// A file size in bytes, in the largest unit that keeps it at 1 or more.
export function sizeText(bytes: number): string {
  let value = bytes;
  let unit = 0;
  while (value >= 1000 && unit < UNITS.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${SIZE.format(value)} ${UNITS[unit]}`;
}

// A link only for a web address: a stored source URL is never followed as
// anything else (a javascript: address, say).
export function webAddress(value: string | null): string | null {
  if (value === null) return null;
  try {
    const parsed = new URL(value);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : null;
  } catch {
    return null;
  }
}
