// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// An address that names no page, shown inside the shell (UI-5).

import { Link } from "../router/router";
import { HOME } from "../router/routes";
import { Page } from "./Page";

export function NotFound() {
  return (
    <Page title="Page not found">
      <p>Nothing in Boardtape has this address. It may have been mistyped, or the page may have moved.</p>
      <p>
        <Link to={HOME}>Go to the Archive</Link>
      </p>
    </Page>
  );
}
