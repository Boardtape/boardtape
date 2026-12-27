// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// How the Activity screen shows statuses and progress. Times are shown by
// components/Time.tsx, as on every screen (UI-7).

import { ProgressMeter } from "../../components/ProgressMeter";
import { StatusBadge } from "../../components/StatusBadge";
import { Link } from "../../router/router";
import { progressText, statusLabel, statusTone, targetPath, targetText, type JobSummary } from "./jobs";
import type { Names } from "./names";

export function JobStatus({ status }: { status: string }) {
  return <StatusBadge tone={statusTone(status)}>{statusLabel(status)}</StatusBadge>;
}

// How far along a job is: its words (ACT-1), with the meter when it has said
// what fraction it has done. `brief` is for the list, whose columns are narrow.
export function Progress({ job, brief = false }: { job: Pick<JobSummary, "progress">; brief?: boolean }) {
  const text = progressText(job, brief);
  if (text === null) return <span className="activity-none">Not known</span>;
  const fraction = job.progress?.fraction;
  return (
    <span className="activity-progress">
      {typeof fraction === "number" && <ProgressMeter fraction={fraction} />}
      <span className="tc">{text}</span>
    </span>
  );
}

// What a job works on, linked to its page (ACT-1).
export function JobTarget({
  job,
  names,
}: {
  job: Pick<JobSummary, "performance_id" | "subscription_id">;
  names: Names;
}) {
  const path = targetPath(job);
  const text = targetText(job, names.performances);
  if (path === null) return text;
  return <Link to={path}>{text}</Link>;
}
