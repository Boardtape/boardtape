// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// How the UI writes a moment (UI-7): in the browser's zone and format, with
// that zone's name. components/Time.tsx shows it; this is the pure part.

const DATE_TIME: Intl.DateTimeFormatOptions = { dateStyle: "medium", timeStyle: "medium" };
const TIME_ONLY: Intl.DateTimeFormatOptions = { timeStyle: "medium" };

export interface ShownTime {
  // The moment in UTC, for the datetime attribute (UI-7: stored in UTC): the
  // API's own value when it is in UTC already.
  utc: string;
  // The moment as the browser writes it, in its zone.
  text: string;
  // The zone's name at that moment, with its identifier: "Japan Standard
  // Time (Asia/Tokyo)". Summer and winter names differ, so it is per moment.
  zone: string;
}

// A moment in UTC as the API writes it.
const UTC = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?Z$/;

const FORMATS: Record<"date-time" | "time" | "zone", Intl.DateTimeFormatOptions> = {
  "date-time": DATE_TIME,
  time: TIME_ONLY,
  zone: { timeZoneName: "long" },
};

// A table of times would otherwise make two formatters a row.
const FORMATTERS = new Map<string, Intl.DateTimeFormat>();

function formatter(locale: string | undefined, timeZone: string, kind: keyof typeof FORMATS): Intl.DateTimeFormat {
  const key = `${locale ?? ""} ${timeZone} ${kind}`;
  let made = FORMATTERS.get(key);
  if (!made) {
    made = new Intl.DateTimeFormat(locale, { ...FORMATS[kind], timeZone });
    FORMATTERS.set(key, made);
  }
  return made;
}

// The browser's time zone, as an IANA identifier, else UTC.
export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

// A moment from the API, as the UI shows it, or null when it cannot be read.
// The zone and locale are the browser's unless given; tests give them.
export function shownTime(
  value: string | number,
  { timeOnly = false, timeZone, locale }: { timeOnly?: boolean; timeZone?: string; locale?: string } = {},
): ShownTime | null {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  const zoneId = timeZone ?? browserTimeZone();
  const text = formatter(locale, zoneId, timeOnly ? "time" : "date-time").format(date);
  const named = formatter(locale, zoneId, "zone")
    .formatToParts(date)
    .find((p) => p.type === "timeZoneName")?.value;
  const zone = named && named !== zoneId ? `${named} (${zoneId})` : zoneId;
  const utc = typeof value === "string" && UTC.test(value) ? value : date.toISOString();
  return { utc, text, zone };
}
