// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// How the Activity screen shows statuses and progress. Times are shown by
// components/Time.tsx, as on every screen (UI-7).

import { ProgressMeter } from "../../components/ProgressMeter";
import { StatusBadge } from "../../components/StatusBadge";
import { progressText, statusLabel, statusTone, type JobSummary } from "./jobs";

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
