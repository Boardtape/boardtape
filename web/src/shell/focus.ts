// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Where the focus goes when the control that has it goes away (UI-3).
//
// A form closes when it is saved, a job's Cancel button is gone once the job
// has stopped, a key's row is gone once the key is revoked. The browser then
// leaves the focus on the page as a whole: a screen reader's user has lost
// their place, and in some browsers the next Tab starts from the top.
//
// This gives the focus to the nearest heading above where the control was,
// which is still there when the control is not. It acts only when nothing has
// the focus, so a screen that moves the focus itself (a dialog back to the
// button that opened it, a page to its heading) is left alone, and so is a
// user who has moved on.

// Long enough for a screen's own effects to have moved the focus first.
const WAIT_MS = 50;

const HEADINGS = "h1, h2, h3, h4, h5, h6";

function inClosedDialog(element: Element): boolean {
  return element.closest("dialog:not([open])") !== null;
}

function cannotHoldFocus(element: Element): boolean {
  return !element.isConnected || element.matches(":disabled") || inClosedDialog(element);
}

// The headings before `element` in reading order, the nearest first.
function headingsBefore(element: Element, main: HTMLElement): HTMLElement[] {
  const before: HTMLElement[] = [];
  for (const heading of main.querySelectorAll<HTMLElement>(HEADINGS)) {
    if (heading.compareDocumentPosition(element) & Node.DOCUMENT_POSITION_FOLLOWING) before.unshift(heading);
  }
  return before;
}

export function keepFocus(main: HTMLElement): () => void {
  const doc = main.ownerDocument;
  const view = doc.defaultView;
  if (!view) return () => {};

  let last: Element | null = null;
  let homes: HTMLElement[] = [];
  let timer: number | undefined;

  const forget = () => {
    last = null;
    homes = [];
  };

  // A dialog gives the focus back to the control that opened it, so that
  // control stays the one remembered while the dialog is open.
  const inDialog = (target: EventTarget | null) => target instanceof view.Element && target.closest("dialog") !== null;

  const onFocusIn = (event: FocusEvent) => {
    const target = event.target;
    if (inDialog(target)) return;
    if (!(target instanceof view.Element) || target === main || !main.contains(target)) {
      forget();
      return;
    }
    last = target;
    homes = headingsBefore(target, main);
  };

  // A click elsewhere is the user leaving the control: nothing follows it.
  const onPointerDown = (event: Event) => {
    const target = event.target;
    if (inDialog(target)) return;
    if (last && target instanceof view.Node && !last.contains(target)) forget();
  };

  const giveFocusHome = () => {
    timer = undefined;
    if (!last || !cannotHoldFocus(last)) return;
    const active = doc.activeElement;
    if (active && active !== doc.body && active !== doc.documentElement) return;
    const home = homes.find((h) => h.isConnected && !inClosedDialog(h)) ?? main.querySelector<HTMLElement>("h1") ?? main;
    forget();
    if (!home.hasAttribute("tabindex")) home.setAttribute("tabindex", "-1");
    // No scrolling: someone using a pointer has not asked to be moved.
    home.focus({ preventScroll: true });
  };

  const observer = new view.MutationObserver(() => {
    if (last && timer === undefined && cannotHoldFocus(last)) timer = view.setTimeout(giveFocusHome, WAIT_MS);
  });
  observer.observe(main, { childList: true, subtree: true, attributes: true, attributeFilter: ["disabled", "open"] });
  doc.addEventListener("focusin", onFocusIn);
  doc.addEventListener("pointerdown", onPointerDown);

  return () => {
    observer.disconnect();
    doc.removeEventListener("focusin", onFocusIn);
    doc.removeEventListener("pointerdown", onPointerDown);
    if (timer !== undefined) view.clearTimeout(timer);
  };
}
