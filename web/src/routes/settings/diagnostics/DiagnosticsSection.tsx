// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Settings screen's diagnostics section: how this server is running. The
// diagnostics report (7.2), which can be copied as text for a bug report, then
// the boot-time settings it started with (7.1).

import { BootSettings } from "./BootSettings";
import { Report } from "./Report";

export function DiagnosticsSection() {
  return (
    <>
      <Report />
      <h3>Boot-time settings</h3>
      <BootSettings />
    </>
  );
}
