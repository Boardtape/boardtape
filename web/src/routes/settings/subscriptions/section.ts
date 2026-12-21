// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

import { settingsSubscriptionOf } from "../../../router/routes";
import type { SettingsSection } from "../sections";
import { SubscriptionsSection } from "./SubscriptionsSection";

export const section: SettingsSection = {
  Component: SubscriptionsSection,
  // settings/subscriptions/<id>, a subscription's own address.
  hasAddress: (path) => settingsSubscriptionOf(path) !== null,
};
