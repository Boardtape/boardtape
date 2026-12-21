// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Every page's heading and title. When the user moves to another page (not on
// the first page the UI loads), focus moves to the new page's heading, so a
// screen reader announces the change and keyboard users start from the top of
// the new page (UI-3).

import { useEffect, useRef, type ReactNode } from "react";

import { useRouter } from "../router/context";

export function Page({
  title,
  documentTitle = title,
  children,
  className,
}: {
  title: string;
  // The browser tab's title, where it says more than the heading.
  documentTitle?: string;
  children?: ReactNode;
  className?: string;
}) {
  const { changes } = useRouter();
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    document.title = `${documentTitle} - Boardtape`;
  }, [documentTitle]);

  useEffect(() => {
    if (changes > 0) heading.current?.focus();
  }, [changes]);

  return (
    <div className={className ? `page ${className}` : "page"}>
      <h1 ref={heading} tabIndex={-1} className="page-title">
        {title}
      </h1>
      {children}
    </div>
  );
}
