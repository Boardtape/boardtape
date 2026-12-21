// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Settings screen's diagnostics section: how this server is running. So
// far, the boot-time settings it started with.

import { BootSettings } from "./BootSettings";

export function DiagnosticsSection() {
  return <BootSettings />;
}
