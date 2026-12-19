// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Settings screen. Its first section is the subscriptions (work package
// 6.4); work package 7.1 builds the plugins, libraries and players around it.

import { Page } from "../../shell/Page";
import { SubscriptionsSection } from "./SubscriptionsSection";

import "./settings.css";

export function SettingsScreen() {
  return (
    <Page title="Settings" className="settings">
      <SubscriptionsSection />
    </Page>
  );
}
