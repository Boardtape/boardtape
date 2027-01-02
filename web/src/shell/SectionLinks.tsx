// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The links between a screen's own sections, as tabs: the Archive's two, and
// each group of the Settings screen's. Each section has an address of its own
// (UI-5), so they are links in a <nav className="section-nav">, not a tab list.

import { Link } from "../router/router";

export interface SectionLink {
  to: string;
  title: string;
  current: boolean;
}

export function SectionLinks({ links, labelledBy }: { links: readonly SectionLink[]; labelledBy?: string }) {
  return (
    // list-style: none drops list semantics in WebKit/VoiceOver; role restores them.
    <ul role="list" aria-labelledby={labelledBy}>
      {links.map((link) => (
        <li key={link.to}>
          <Link to={link.to} aria-current={link.current ? "page" : undefined}>
            {link.title}
          </Link>
        </li>
      ))}
    </ul>
  );
}
