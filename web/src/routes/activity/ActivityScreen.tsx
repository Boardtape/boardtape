// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Activity screen's place in the shell. Work package 3.7 (#110) owns this
// folder and replaces this component with the screen; the router and the
// navigation already point here (router/routes.ts, App.tsx).

import { Page } from "../../shell/Page";

export function ActivityScreen() {
  return (
    <Page title="Activity">
      <p className="empty">No activity yet.</p>
    </Page>
  );
}
