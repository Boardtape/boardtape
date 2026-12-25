// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Every page's heading and title. When the user moves to another page (not on
// the first page the UI loads), focus moves to the new page's heading, so a
// screen reader announces the change and keyboard users start from the top of
// the new page (UI-3).

import { useContext, useEffect, useRef, type ReactNode } from "react";

import { useRouter } from "../router/context";
import { HiddenContext } from "./hidden";

export function Page({
  title,
  documentTitle = title,
  announce = false,
  children,
  className,
}: {
  title: string;
  // The browser tab's title, where it says more than the heading.
  documentTitle?: string;
  // The page took another's place without a change of address: focus moves to
  // its heading even on the first page.
  announce?: boolean;
  children?: ReactNode;
  className?: string;
}) {
  const { changes } = useRouter();
  const hidden = useContext(HiddenContext);
  const heading = useRef<HTMLHeadingElement>(null);

  // A page kept out of sight leaves the tab's title to the page shown.
  useEffect(() => {
    if (!hidden) document.title = `${documentTitle} - Boardtape`;
  }, [documentTitle, hidden]);

  useEffect(() => {
    if (changes > 0 || announce) heading.current?.focus();
  }, [changes, announce]);

  return (
    <div className={className ? `page ${className}` : "page"}>
      <h1 ref={heading} tabIndex={-1} className="page-title">
        {title}
      </h1>
      {children}
    </div>
  );
}
