// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// *Send test notification*, with its result in place (PLY-7): whether the
// player says it was delivered, what happened and what to do about it. It is
// sent with the saved settings. Give it a `key` that changes when they do, so
// that a result is not taken for one of the new settings.

import { useState } from "react";

import type { ErrorResponse, NotificationResult, PluginInstanceOut } from "../../../api/schema";
import { StatusBadge } from "../../../components/StatusBadge";
import { useFetch } from "../../../session/http";
import { Time } from "../../../components/Time";
import { useOnDenied } from "../../archive/performances";
import { sendTestNotification } from "./calls";

type State =
  | { kind: "none" }
  | { kind: "sending" }
  | { kind: "answered"; result: NotificationResult }
  | { kind: "failed"; error: ErrorResponse };

export function TestNotification({ player }: { player: PluginInstanceOut }) {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [state, setState] = useState<State>({ kind: "none" });

  const send = async () => {
    setState({ kind: "sending" });
    const result = await sendTestNotification(fetchFn, player.id);
    if (result.ok) setState({ kind: "answered", result: result.data });
    else if (result.denied) onDenied();
    else setState({ kind: "failed", error: result.error });
  };

  return (
    <div className="settings-cell">
      <span>
        <button
          type="button"
          onClick={() => void send()}
          disabled={state.kind === "sending"}
          aria-label={`Send test notification to ${player.name}`}
        >
          Send test notification
        </button>
      </span>
      <div className="settings-cell" role="status">
        {state.kind === "sending" && <span className="settings-muted">Sending.</span>}
        {state.kind === "answered" && <Answer {...state.result} />}
        {state.kind === "failed" && (
          <>
            <span>
              <StatusBadge tone="failure">Not sent</StatusBadge>
            </span>
            <Words detail={state.error.message} hint={state.error.hint} />
          </>
        )}
      </div>
    </div>
  );
}

function Answer({ delivered, detail, hint, sent_at }: NotificationResult) {
  return (
    <>
      <span>
        <StatusBadge tone={delivered ? "success" : "failure"}>{delivered ? "Delivered" : "Not delivered"}</StatusBadge>{" "}
        <Time value={sent_at} />
      </span>
      <Words detail={detail} hint={hint} />
    </>
  );
}

function Words({ detail, hint }: { detail: string | null; hint?: string | null }) {
  return (
    <>
      {detail && <span className="settings-url">{detail}</span>}
      {hint && <span className="settings-muted">{hint}</span>}
    </>
  );
}
