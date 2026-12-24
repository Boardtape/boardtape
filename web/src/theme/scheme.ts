// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Whether a background colour is a dark theme's (#482). Inside Home Assistant,
// when its dark mode cannot be read, the UI tells light from dark by the
// background colour of Home Assistant's theme, which it reads anyway
// (ADR-0026 decision 1), rather than by the system's scheme, which may not be
// Home Assistant's: home-assistant.css moves Home Assistant's colours in
// lightness with light-dark(), and the wrong scheme moves them the wrong way.

// The luminance at which white and black text contrast equally with a
// background, (Y + 0.05) / 0.05 = 1.05 / (Y + 0.05): below it, a background
// is dark.
const MIDDLE = Math.sqrt(1.05 * 0.05) - 0.05;

function channel(value: string, scale: number): number {
  if (value === "none") return 0;
  return value.endsWith("%") ? Number(value.slice(0, -1)) / 100 : Number(value) / scale;
}

function linear(c: number): number {
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

function srgbLuminance([r, g, b]: number[]): number {
  return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
}

// The relative luminance of a colour as a browser's getComputedStyle gives it,
// or null for a form this does not read, or a colour more than half
// transparent. The lightness-based spaces give an approximation, which is
// enough to tell light from dark.
export function luminance(serialised: string): number | null {
  const match = /^([a-z]+)\((.*)\)$/i.exec(serialised.trim());
  if (!match) return null;
  const name = match[1].toLowerCase();
  const [body, alpha] = match[2].split(/\//);
  let parts = body.trim().split(/[\s,]+/);
  let opacity = alpha === undefined ? 1 : channel(alpha.trim(), 1);
  if ((name === "rgb" || name === "rgba") && parts.length === 4) {
    opacity = channel(parts[3], 1);
    parts = parts.slice(0, 3);
  }
  if (!(opacity >= 0.5)) return null;
  let y: number;
  if (name === "rgb" || name === "rgba") {
    if (parts.length !== 3) return null;
    y = srgbLuminance(parts.map((p) => channel(p, 255)));
  } else if (name === "color") {
    const [space, ...values] = parts;
    if (values.length !== 3) return null;
    const v = values.map((p) => channel(p, 1));
    if (space === "srgb" || space === "display-p3") y = srgbLuminance(v);
    else if (space === "srgb-linear") y = 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2];
    else if (space === "xyz" || space === "xyz-d65" || space === "xyz-d50") y = v[1];
    else return null;
  } else if (name === "oklch" || name === "oklab") {
    if (parts.length !== 3) return null;
    y = channel(parts[0], 1) ** 3;
  } else if (name === "lab" || name === "lch") {
    if (parts.length !== 3) return null;
    const l = channel(parts[0], 1) * (parts[0].endsWith("%") ? 100 : 1);
    y = l > 8 ? ((l + 16) / 116) ** 3 : l / 903.3;
  } else {
    return null;
  }
  return Number.isFinite(y) ? Math.min(1, Math.max(0, y)) : null;
}

// true for a dark background, false for a light one, null when it cannot be
// told.
export function isDarkBackground(serialised: string): boolean | null {
  const y = luminance(serialised);
  return y === null ? null : y < MIDDLE;
}
