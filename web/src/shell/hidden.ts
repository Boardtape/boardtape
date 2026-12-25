// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Whether a page is kept out of sight for now, while the user signs in again
// after their session ended (App.tsx). The tab's title is then another page's.

import { createContext } from "react";

export const HiddenContext = createContext(false);
