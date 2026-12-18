// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// How the Activity screen shows times and statuses.

import { StatusBadge } from "../../components/StatusBadge";
import { statusLabel, statusTone } from "./jobs";

const DATE_TIME = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "medium" });
const TIME = new Intl.DateTimeFormat(undefined, { timeStyle: "medium" });

// A moment from the API, in the browser's own time zone and format.
export function Time({ value, timeOnly = false }: { value: string | null; timeOnly?: boolean }) {
  if (value === null) return <span className="activity-none">Not yet</span>;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return <span>{value}</span>;
  return <time dateTime={value}>{(timeOnly ? TIME : DATE_TIME).format(date)}</time>;
}

export function JobStatus({ status }: { status: string }) {
  return <StatusBadge tone={statusTone(status)}>{statusLabel(status)}</StatusBadge>;
}
