// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// How far along something is, drawn as the brand's 16-segment LCD meter
// (DESIGN.md), or inside Home Assistant as its plain progress bar. It only
// repeats the words beside it, which carry the value for every reader (UI-3),
// so it is hidden from assistive technology. Neither uses an inline width: the
// Content Security Policy allows no inline style (ADR-0023 decision 11).

import { SEGMENTS, litSegments } from "./meter";

export function ProgressMeter({ fraction }: { fraction: number }) {
  const lit = litSegments(fraction);
  const value = Number.isFinite(fraction) ? Math.min(1, Math.max(0, fraction)) : 0;
  return (
    <span className="meter" aria-hidden="true">
      <span className="meter-segments">
        {Array.from({ length: SEGMENTS }, (_, i) => (
          <span key={i} className="meter-segment" data-lit={i < lit ? "" : undefined} />
        ))}
      </span>
      {/* Home Assistant's continuous bar (home-assistant.css). A value
          attribute, not a style, so the Content Security Policy allows it. */}
      <progress className="meter-bar" value={value} max={1} />
    </span>
  );
}
