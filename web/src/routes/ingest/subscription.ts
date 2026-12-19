// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Subscribing, as plain data (work package 6.4; SUB-1, SUB-2, SUB-7): the
// choices the form holds, what the server is sent for them, and how they are
// named. Pure functions, so that the rules are tested on their own. The
// Settings screen names a subscription's schedule and backfill with the same
// words as the form that created it.

import type { SubscriptionChoice } from "../../api/schema";

export type Preset = "hourly" | "every_6_hours" | "daily";
export type ScheduleKind = Preset | "cron";
export type Backfill = "new" | "recent" | "all";
export type FilterMode = "none" | "include" | "exclude";

// SUB-1's presets, in the order the form offers them.
export const PRESETS: readonly { value: Preset; label: string }[] = [
  { value: "hourly", label: "Every hour" },
  { value: "every_6_hours", label: "Every six hours" },
  { value: "daily", label: "Every day" },
];

// SUB-2's choices, the default first (PD-7).
export const BACKFILLS: readonly { value: Backfill; label: string; hint: string }[] = [
  { value: "new", label: "New items only", hint: "Nothing it holds now is added: only what appears from here on." },
  { value: "recent", label: "The most recent", hint: "Add this many of its newest items now, then each new one." },
  { value: "all", label: "Everything", hint: "Add every item it holds now, then each new one." },
];

export interface SubscriptionDraft {
  schedule: ScheduleKind;
  cron: string;
  backfill: Backfill;
  // As typed: a whole number of at least 1 for "recent".
  count: string;
  filterMode: FilterMode;
  filterText: string;
}

export const DEFAULT_COUNT = "10";

export function newDraft(): SubscriptionDraft {
  return { schedule: "hourly", cron: "", backfill: "new", count: DEFAULT_COUNT, filterMode: "none", filterText: "" };
}

// The time zone the schedule is read in: the browser's own, else UTC.
export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

// What is wrong with the draft before the server is asked, by field.
export interface DraftErrors {
  cron?: string;
  count?: string;
  filterText?: string;
}

export const MAX_COUNT = 5000;

export function draftErrors(draft: SubscriptionDraft): DraftErrors {
  const errors: DraftErrors = {};
  if (draft.schedule === "cron" && draft.cron.trim() === "") {
    errors.cron = "Enter a cron expression: minute, hour, day of month, month and day of week.";
  }
  if (draft.backfill === "recent") {
    const n = Number(draft.count.trim());
    if (!/^\d+$/.test(draft.count.trim()) || n < 1 || n > MAX_COUNT) {
      errors.count = `Enter a whole number from 1 to ${MAX_COUNT}.`;
    }
  }
  if (draft.filterMode !== "none" && draft.filterText.trim() === "") {
    errors.filterText = "Enter the words to look for in the title.";
  }
  return errors;
}

export function hasErrors(errors: DraftErrors): boolean {
  return Object.values(errors).some(Boolean);
}

export function scheduleOf(draft: SubscriptionDraft, timezone: string): SubscriptionChoice["schedule"] {
  return draft.schedule === "cron"
    ? { cron: draft.cron.trim(), timezone }
    : { preset: draft.schedule, timezone };
}

// What the server is sent for the draft: call only once draftErrors is empty.
export function choiceOf(draft: SubscriptionDraft, timezone: string): SubscriptionChoice {
  const choice: SubscriptionChoice = { schedule: scheduleOf(draft, timezone), backfill: draft.backfill };
  if (draft.backfill === "recent") choice.backfill_count = Number(draft.count.trim());
  if (draft.filterMode !== "none") choice.title_filter = { text: draft.filterText.trim(), mode: draft.filterMode };
  return choice;
}

// When a schedule runs, in words to follow "it is checked": its preset, or its
// cron expression, and the time zone it is read in.
export function scheduleWhen(schedule: { preset: string | null; cron: string; timezone: string }): string {
  const preset = PRESETS.find((p) => p.value === schedule.preset);
  const when = preset ? preset.label.toLowerCase() : `on the cron expression ${schedule.cron}`;
  return `${when} (${schedule.timezone})`;
}

// The same, to stand on its own, as in a table.
export function scheduleText(schedule: { preset: string | null; cron: string; timezone: string }): string {
  const when = scheduleWhen(schedule);
  return when.charAt(0).toUpperCase() + when.slice(1);
}

// How far back a subscription went, in words.
export function backfillText(backfill: string, count: number | null): string {
  if (backfill === "recent") return `The most recent ${count ?? "?"}`;
  return BACKFILLS.find((b) => b.value === backfill)?.label ?? backfill;
}

export function filterText(filter: { text: string; mode: string } | null): string {
  if (!filter) return "No title filter";
  return filter.mode === "include" ? `Only titles containing "${filter.text}"` : `Leaves out titles containing "${filter.text}"`;
}

const COUNT = new Intl.NumberFormat("en-GB");

// "1 recording", "5,000 recordings"; with `atLeast`, "5,000 or more recordings".
export function recordings(n: number, atLeast = false): string {
  return `${COUNT.format(n)}${atLeast ? " or more" : ""} ${n === 1 && !atLeast ? "recording" : "recordings"}`;
}

const LISTING_KINDS: Record<string, string> = { playlist: "Playlist", channel: "Channel" };

// A subscription's name: its title, else its kind and its id at the source.
export function subscriptionName(s: { title: string | null; kind: string; external_id: string }): string {
  return s.title ?? `${LISTING_KINDS[s.kind] ?? s.kind} ${s.external_id}`;
}
