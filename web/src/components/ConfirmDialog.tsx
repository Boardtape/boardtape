// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The confirmation every destructive action asks for (UI-6). It says what the
// action does, and always what happens to files: `files` is required. A modal
// <dialog>: focus starts on Cancel, the safe answer, Escape cancels, and focus
// goes back to where it was when the dialog closes.

import { useEffect, useId, useRef, type ReactNode } from "react";

export interface ConfirmDialogProps {
  open: boolean;
  title: string;
  // What the action does.
  children: ReactNode;
  // What happens to files: deleted, moved to the library's trash, or untouched.
  files: ReactNode;
  confirmLabel: string;
  cancelLabel?: string;
  // While the action runs: the buttons are disabled.
  busy?: boolean;
  onConfirm(): void;
  onCancel(): void;
}

export function ConfirmDialog({
  open,
  title,
  children,
  files,
  confirmLabel,
  cancelLabel = "Cancel",
  busy = false,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  const id = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const returnTo = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const d = dialog.current;
    if (!d) return;
    if (open && !d.open) {
      const active = d.ownerDocument.activeElement;
      returnTo.current = active instanceof HTMLElement ? active : null;
      d.showModal();
      cancel.current?.focus();
    } else if (!open && d.open) {
      d.close();
      // WebKit (Linux, Playwright 1.66) keeps the rest of the page inert after
      // close() until its next style update, and a focus() before then does
      // nothing: neither the element below nor a new screen's heading would
      // take it. Reading the layout makes that update now.
      d.ownerDocument.body.getBoundingClientRect();
      returnTo.current?.focus();
      returnTo.current = null;
    }
  }, [open]);

  return (
    <dialog
      ref={dialog}
      className="confirm-dialog"
      aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-body`}
      onCancel={(event) => {
        // Escape: let the parent close it, so `open` stays the truth.
        event.preventDefault();
        if (!busy) onCancel();
      }}
    >
      <h2 id={`${id}-title`}>{title}</h2>
      <div id={`${id}-body`} className="confirm-dialog-body">
        <div>{children}</div>
        <p className="confirm-dialog-files">
          <strong>Files: </strong>
          {files}
        </p>
      </div>
      <div className="confirm-dialog-actions">
        <button ref={cancel} type="button" onClick={onCancel} disabled={busy}>
          {cancelLabel}
        </button>
        <button type="button" className="danger" onClick={onConfirm} disabled={busy} aria-busy={busy || undefined}>
          {confirmLabel}
        </button>
      </div>
    </dialog>
  );
}
