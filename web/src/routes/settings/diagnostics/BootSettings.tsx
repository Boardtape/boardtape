// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The boot-time settings in effect and where each came from, read-only (work
// package 7.1; CFG-2). The server says which there are, so one this UI has
// never heard of is listed too. A secret one says only whether it is set: its
// value is never sent (SEC-7).

import { useEffect, useState } from "react";

import type { BootSetting, ErrorResponse } from "../../../api/schema";
import { DataTable, type Column } from "../../../components/DataTable";
import { ErrorSummary } from "../../../components/FormField";
import { insideHomeAssistant } from "../../../lib/home-assistant";
import { clientFor, useFetch } from "../../../session/http";
import { attempt } from "../../archive/calls";
import { useOnDenied } from "../../archive/performances";

type State = { kind: "loading" } | { kind: "loaded"; rows: BootSetting[] } | { kind: "failed"; error: ErrorResponse };

export function BootSettings() {
  const fetchFn = useFetch();
  const onDenied = useOnDenied();
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    let current = true;
    void attempt(() => clientFor(fetchFn).GET("/api/v1/settings")).then((result) => {
      if (!current) return;
      if (result.ok) setState({ kind: "loaded", rows: result.data.items });
      else if (result.denied) onDenied();
      else setState({ kind: "failed", error: result.error });
    });
    return () => {
      current = false;
    };
  }, [fetchFn, onDenied]);

  return (
    <>
      {/* Inside Home Assistant the user can set no environment variable,
          Docker secret or config.yaml (HA-2): the app sets these, and its
          Configuration tab has two of them (#404). */}
      {insideHomeAssistant() ? (
        <p className="settings-muted">
          What this server started with. Inside Home Assistant the Boardtape app sets these settings. Its Configuration tab
          changes only Boardtape&apos;s own port and the host names for it: change them there, then restart the app. The
          others cannot be changed from Home Assistant.
        </p>
      ) : (
        <p className="settings-muted">
          What this server started with. These settings are not changed here: set the environment variable, a Docker
          secret or the name in config.yaml, then restart Boardtape. An environment variable wins over a Docker secret,
          and a Docker secret over config.yaml.
        </p>
      )}
      {state.kind === "loading" && <p className="empty">Reading the boot-time settings.</p>}
      {state.kind === "failed" && (
        <ErrorSummary title="The boot-time settings could not be read.">
          <p>{state.error.message}</p>
          {state.error.hint && <p>{state.error.hint}</p>}
        </ErrorSummary>
      )}
      {state.kind === "loaded" && (
        <DataTable
          caption="Boot-time settings"
          columns={COLUMNS}
          rows={state.rows}
          rowKey={(s) => s.name}
          empty="The server lists no boot-time settings."
        />
      )}
    </>
  );
}

const COLUMNS: Column<BootSetting>[] = [
  {
    key: "name",
    header: "Setting",
    cell: (s) => (
      <div className="settings-cell">
        <span className="settings-name">{s.name}</span>
        <span className="settings-muted settings-url">{s.environment_variable}</span>
      </div>
    ),
  },
  { key: "value", header: "Value", cell: (s) => <Value setting={s} /> },
  {
    key: "origin",
    header: "Origin",
    cell: (s) => (
      <div className="settings-cell">
        <span>{ORIGINS[s.origin] ?? s.origin}</span>
        {/* The variable's name is beside the setting's, unless another gave it. */}
        {s.origin_name && s.origin_name !== s.environment_variable && (
          <span className="settings-muted settings-url">{s.origin_name}</span>
        )}
      </div>
    ),
  },
];

const ORIGINS: Record<string, string> = {
  default: "Default",
  config_file: "Configuration file",
  secret_file: "Docker secret",
  environment: "Environment variable",
  command_line: "Command line",
  override: "The program that started the server",
};

function Value({ setting }: { setting: BootSetting }) {
  const { value } = setting;
  if (setting.secret) return <span>{setting.is_set ? "Set, and never shown" : "Not set"}</span>;
  const text = textOf(value);
  if (text === "") return <span className="settings-muted">{Array.isArray(value) ? "None" : "Not set"}</span>;
  return <span className="tc settings-url">{text}</span>;
}

function textOf(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (Array.isArray(value)) return value.map(textOf).join(", ");
  return typeof value === "string" ? value : JSON.stringify(value);
}
