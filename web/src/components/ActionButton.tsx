// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A button for one action. While the action runs the button is marked as
// disabled, not disabled, and ignores a press: so it keeps the focus (UI-3).

export interface Action {
  label: string;
  onPress(): void;
  // The action is running.
  busy?: boolean;
}

export interface ActionButtonProps {
  label: string;
  busy?: boolean;
  primary?: boolean;
  // What the button does when it is pressed, or the id of the form it submits.
  onPress?: () => void;
  form?: string;
  // The id of what says more about it, such as the problem it repairs.
  describedBy?: string;
}

export function ActionButton({ label, busy = false, primary = false, onPress, form, describedBy }: ActionButtonProps) {
  return (
    <button
      type={form === undefined ? "button" : "submit"}
      form={form}
      className={primary ? "primary" : undefined}
      onClick={(event) => {
        if (busy) event.preventDefault();
        else onPress?.();
      }}
      aria-disabled={busy || undefined}
      aria-busy={busy || undefined}
      aria-describedby={describedBy}
    >
      {label}
    </button>
  );
}
