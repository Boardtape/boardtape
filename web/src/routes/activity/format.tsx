// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// How the Activity screen shows times and statuses.

import { ProgressMeter } from "../../components/ProgressMeter";
import { StatusBadge } from "../../components/StatusBadge";
import { progressText, statusLabel, statusTone, type JobSummary } from "./jobs";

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

// How far along a job is: its words (ACT-1), with the meter when it has said
// what fraction it has done.
export function Progress({ job }: { job: Pick<JobSummary, "progress"> }) {
  const text = progressText(job);
  if (text === null) return <span className="activity-none">Not known</span>;
  const fraction = job.progress?.fraction;
  return (
    <span className="activity-progress">
      {typeof fraction === "number" && <ProgressMeter fraction={fraction} />}
      <span className="tc">{text}</span>
    </span>
  );
}
