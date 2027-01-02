// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Large rows that each start a task: what it is, and one line on what it needs.
// A task with a page of its own is a link, so that it can be opened in a new
// tab; a choice inside a flow is a button. Its name is the title alone, and the
// line under it is its description.

import { useId } from "react";

import { Link } from "../router/router";
import "./guided.css";

export type Task = {
  title: string;
  needs: string;
} & ({ to: string } | { onPress(): void });

function TaskRow({ task }: { task: Task }) {
  const id = useId();
  const row = {
    className: "task-row",
    "aria-labelledby": `${id}-title`,
    "aria-describedby": `${id}-needs`,
  };
  const words = (
    <>
      <span id={`${id}-title`} className="task-row-title">
        {task.title}
      </span>
      <span id={`${id}-needs`} className="task-row-needs">
        {task.needs}
      </span>
    </>
  );
  return "to" in task ? (
    <Link {...row} to={task.to}>
      {words}
    </Link>
  ) : (
    <button {...row} type="button" onClick={task.onPress}>
      {words}
    </button>
  );
}

// `label` names the list for a screen reader.
export function TaskRows({ label, tasks }: { label: string; tasks: readonly Task[] }) {
  return (
    // list-style: none drops list semantics in WebKit/VoiceOver; role restores them.
    <ul role="list" className="task-rows" aria-label={label}>
      {tasks.map((task) => (
        <li key={task.title}>
          <TaskRow task={task} />
        </li>
      ))}
    </ul>
  );
}
