// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A YouTube source's cookies, behind their notice (CFG-9): the notice in full,
// which is the plugin's own description of the box that accepts it, and the
// file, which cannot be chosen before the box is ticked. The server refuses
// cookies without it too, whatever the page does.

import type { ConfigForm } from "../forms/config-form";
import { Check, Secret } from "../forms/ConfigFields";
import { ACKNOWLEDGED, COOKIES } from "./names";

export function CookieFields({ form }: { form: ConfigForm }) {
  const notice = form.fields.find((f) => f.name === ACKNOWLEDGED);
  const cookies = form.fields.find((f) => f.name === COOKIES);
  if (!notice || !cookies) return null;
  const accepted = form.text(ACKNOWLEDGED) === "true";
  return (
    <fieldset className="sources-cookies">
      <legend>Cookies</legend>
      <Check
        ref={form.control(ACKNOWLEDGED)}
        label={notice.label}
        hint={notice.hint}
        error={form.errors[ACKNOWLEDGED]}
        checked={accepted}
        onChange={(checked) => {
          form.set(ACKNOWLEDGED, String(checked));
          // A file chosen while it was ticked is not kept for later.
          if (!checked) form.set(COOKIES, "");
        }}
      />
      <Secret form={form} field={{ ...cookies, label: "Cookies file" }} locked={!accepted} />
    </fieldset>
  );
}
