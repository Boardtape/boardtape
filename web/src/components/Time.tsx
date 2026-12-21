// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The one way the UI shows a moment (UI-7): in the browser's own time zone and
// format, with that zone named on hover. Every screen uses it, and a test
// (time-sources.test.ts) finds any other way of writing a time.
//
// The zone is named three ways, so that no one needs a pointer to learn it:
// - in the text, hidden from sight, so a screen reader reads it with the time;
// - in a hint beside the time while the pointer is over it;
// - in the same hint while the time has focus: each time is a stop in the tab
//   order, as a time with a hint is a thing to look at, not a control.
// The hint follows WCAG 1.4.13: it stays while the pointer moves onto it,
// Escape hides it, and it goes when the pointer or focus leaves. It is a
// popover where the browser has them, so a table that scrolls does not cut it
// off, and it is hidden from assistive technology, which has the zone already.

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { shownTime, type ShownTime } from "../lib/time";

// How long the hint waits after the pointer leaves the time, so the pointer
// can cross the gap onto the hint (WCAG 1.4.13: hoverable).
const LEAVE_MS = 300;

// A moment from the API (an ISO 8601 string, or milliseconds since the
// epoch), or "Not yet" for null.
export function Time({ value, timeOnly = false }: { value: string | number | null; timeOnly?: boolean }) {
  if (value === null) return <span className="time-none">Not yet</span>;
  const shown = shownTime(value, { timeOnly });
  if (shown === null) return <span>{value}</span>;
  return <ZonedTime shown={shown} />;
}

function ZonedTime({ shown }: { shown: ShownTime }) {
  const [open, setOpen] = useState(false);
  const hovered = useRef(false);
  const focused = useRef(false);
  const leaving = useRef<number | undefined>(undefined);
  const trigger = useRef<HTMLSpanElement>(null);
  const hint = useRef<HTMLSpanElement>(null);

  const settle = useCallback(() => {
    window.clearTimeout(leaving.current);
    setOpen(hovered.current || focused.current);
  }, []);

  useLayoutEffect(() => {
    const el = hint.current;
    const anchor = trigger.current;
    if (!open || !el || !anchor) return;
    if (typeof el.showPopover === "function" && !el.matches(":popover-open")) el.showPopover();
    place(el, anchor);
    return () => {
      if (typeof el.hidePopover === "function" && el.matches(":popover-open")) el.hidePopover();
    };
  }, [open]);

  // Escape hides the hint wherever focus is (WCAG 1.4.13: dismissible), and
  // it stays hidden until the pointer or focus comes back.
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      hovered.current = false;
      focused.current = false;
      settle();
    };
    const onMove = () => trigger.current && hint.current && place(hint.current, trigger.current);
    document.addEventListener("keydown", onKey);
    window.addEventListener("scroll", onMove, true);
    window.addEventListener("resize", onMove);
    return () => {
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", onMove, true);
      window.removeEventListener("resize", onMove);
    };
  }, [open, settle]);

  useEffect(() => () => window.clearTimeout(leaving.current), []);

  return (
    <span
      ref={trigger}
      className="time"
      tabIndex={0}
      data-open={open || undefined}
      onPointerEnter={() => {
        hovered.current = true;
        settle();
      }}
      onPointerLeave={() => {
        hovered.current = false;
        window.clearTimeout(leaving.current);
        leaving.current = window.setTimeout(settle, LEAVE_MS);
      }}
      onFocus={() => {
        focused.current = true;
        settle();
      }}
      onBlur={() => {
        focused.current = false;
        settle();
      }}
    >
      <time dateTime={shown.utc}>{shown.text}</time>
      <span className="visually-hidden">, {shown.zone}</span>
      {/* Empty while closed, so the time's text holds its zone once. */}
      <span ref={hint} className="time-zone-hint" popover="manual" aria-hidden="true">
        {open ? shown.zone : null}
      </span>
    </span>
  );
}

// Puts the hint below the time, or above it where the viewport has no room
// below, and inside the viewport across. The hint is fixed, as a popover is,
// so a scrolling table or a clipped cell does not move or cut it.
function place(el: HTMLElement, anchor: HTMLElement) {
  const gap = 4;
  const at = anchor.getBoundingClientRect();
  const size = el.getBoundingClientRect();
  const below = at.bottom + gap;
  const top = below + size.height > window.innerHeight && at.top - gap - size.height >= 0 ? at.top - gap - size.height : below;
  const left = Math.max(gap, Math.min(at.left, window.innerWidth - size.width - gap));
  el.style.top = `${top}px`;
  el.style.left = `${left}px`;
}
