// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Where the webhook's settings for each media server are written down (PLY-4,
// #619). Both forms that set a webhook up lead there: Players and Plugins.

import type { ReactNode } from "react";

import type { PluginInfo } from "../../../api/schema";
import { isWebhook } from "./names";

const GUIDE = "https://docs.boardtape.org/users/how-to/notify-a-media-server/";

function mediaServerGuide(): ReactNode {
  return (
    <p>
      For Jellyfin, Plex or Navidrome, copy the settings from{" "}
      <a href={GUIDE} rel="noopener noreferrer" target="_blank">
        Notify Jellyfin, Plex or Navidrome
      </a>{" "}
      in the documentation.
    </p>
  );
}

// What an InstanceForm of this plugin starts with, if anything.
export function guideOf(plugin: Pick<PluginInfo, "id">): (() => ReactNode) | undefined {
  return isWebhook(plugin) ? mediaServerGuide : undefined;
}
