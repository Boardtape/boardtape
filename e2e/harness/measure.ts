// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// Measurements of a page as the browser drew it, for UI-3: how large each
// pointer target really is, and the contrast of each piece of text. Both run in
// the page and return what fails, in words a failing test can show.

import type { Frame, Locator, Page } from "@playwright/test";

// Every visible pointer target smaller than 44 by 44 CSS pixels. A target is
// measured by where a click lands, not by its box: the middle of the 44 pixel
// square around it, and of each side of that square, must reach it, or its label
// (not the corners, which a round button does not fill). A target near the
// window's edge, or partly covered by its neighbour, therefore fails too. For a
// link that wraps, one of its lines is enough. A disabled control is no target.
export async function smallTargets(where: Page | Frame): Promise<string[]> {
  return where.evaluate(() => {
    const REACH = 21; // half of 44, less a pixel for rounding
    const failures: string[] = [];
    const targets = document.querySelectorAll<HTMLElement>(
      "a[href], button:not(:disabled), select, textarea, input:not([type=hidden]):not(:disabled)",
    );
    const reaches = (target: HTMLElement, x: number, y: number): boolean => {
      const hit = document.elementFromPoint(x, y);
      if (!hit) return false;
      if (target.contains(hit)) return true;
      const labels = target instanceof HTMLInputElement ? [...(target.labels ?? [])] : [];
      return labels.some((label) => label.contains(hit));
    };
    for (const target of targets) {
      // The skip link is off the page until it has the focus.
      if (!target.checkVisibility({ visibilityProperty: true }) || target.classList.contains("skip-link")) continue;
      target.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
      // A checkbox or radio is one target with its label.
      const choice = target instanceof HTMLInputElement && ["checkbox", "radio"].includes(target.type);
      const label = choice ? target.labels?.[0] : undefined;
      const boxes = [...(label ?? target).getClientRects()];
      let missed = "";
      const whole = boxes.some((box) => {
        const x = box.left + box.width / 2;
        const y = box.top + box.height / 2;
        return [[0, 0], [-REACH, 0], [REACH, 0], [0, -REACH], [0, REACH]].every(([dx, dy]) => {
          if (reaches(target, x + dx, y + dy)) return true;
          const hit = document.elementFromPoint(x + dx, y + dy);
          missed = `${dx},${dy} from its middle is ${hit ? `${hit.tagName.toLowerCase()} "${(hit.textContent ?? "").trim().slice(0, 30)}"` : "off the page"}`;
          return false;
        });
      });
      if (!whole) {
        const { width, height } = target.getBoundingClientRect();
        const name = (target.textContent || target.getAttribute("name") || target.id || target.tagName).trim();
        failures.push(`${target.tagName.toLowerCase()} "${name}" ${Math.round(width)}x${Math.round(height)}: ${missed}`);
      }
    }
    window.scrollTo(0, 0);
    return failures;
  });
}

export interface TextContrast {
  text: string;
  selector: string;
  colour: string;
  background: string;
  ratio: number;
  // What WCAG AA asks of it: 3 for large text, 4.5 for the rest.
  needs: number;
}

// The contrast of every visible text on the page against the colours behind it,
// each resolved to sRGB by the browser itself (a canvas), so oklch() and
// translucent colours are measured as they are shown.
export async function textContrast(where: Page | Frame): Promise<TextContrast[]> {
  return where.evaluate(() => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 1;
    const paint = canvas.getContext("2d", { willReadFrequently: true })!;
    const resolve = (layers: string[]): number[] => {
      paint.fillStyle = "#fff";
      paint.fillRect(0, 0, 1, 1);
      for (const layer of layers) {
        paint.fillStyle = layer;
        paint.fillRect(0, 0, 1, 1);
      }
      return [...paint.getImageData(0, 0, 1, 1).data].slice(0, 3);
    };
    const luminance = (rgb: number[]) => {
      const [r, g, b] = rgb.map((v) => (v / 255 <= 0.04045 ? v / 255 / 12.92 : ((v / 255 + 0.055) / 1.055) ** 2.4));
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const hex = (rgb: number[]) => `#${rgb.map((v) => v.toString(16).padStart(2, "0")).join("")}`;
    const found = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const text = (node.textContent ?? "").trim();
      const element = node.parentElement!;
      if (!text || !element.checkVisibility({ visibilityProperty: true })) continue;
      if (element.closest(".visually-hidden, .skip-link, thead[style], script, option, :disabled")) continue;
      const behind: string[] = [];
      for (let e: Element | null = element; e; e = e.parentElement) behind.unshift(getComputedStyle(e).backgroundColor);
      // A field's label may lie over its field: the field is behind it.
      const field = element instanceof HTMLLabelElement && element.control;
      if (field && !["checkbox", "radio"].includes((field as HTMLInputElement).type)) {
        const [a, b] = [element.getBoundingClientRect(), field.getBoundingClientRect()];
        if (a.top >= b.top - 1 && a.top < b.bottom) behind.push(getComputedStyle(field).backgroundColor);
      }
      const style = getComputedStyle(element);
      const background = resolve(behind);
      const colour = resolve([...behind, style.color]);
      const [light, dark] = [luminance(background), luminance(colour)].sort((a, b) => b - a);
      const size = parseFloat(style.fontSize);
      const large = size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700);
      found.push({
        text: text.slice(0, 60),
        selector: `${element.tagName.toLowerCase()}${element.className ? `.${String(element.className).replaceAll(" ", ".")}` : ""}`,
        colour: hex(colour),
        background: hex(background),
        ratio: Math.round(((light + 0.05) / (dark + 0.05)) * 100) / 100,
        needs: large ? 3 : 4.5,
      });
    }
    return found;
  });
}

// The texts below WCAG AA.
export async function lowContrast(where: Page | Frame): Promise<string[]> {
  return (await textContrast(where))
    .filter((t) => t.ratio < t.needs)
    .map((t) => `${t.selector} "${t.text}": ${t.colour} on ${t.background} is ${t.ratio}:1`);
}

// How far a select's caret is from its right border, and how wide it is, in CSS
// pixels, read from a picture of the field: the browser may draw the caret
// itself, where no style can be read. Only the columns past the text are
// looked at, on the lines around the middle, so the border's corners and a
// label inside the field do not count. A field at a fraction of a pixel loses up
// to 1.5 pixels of the gap to the picture's own rounding.
export async function selectCaret(select: Locator): Promise<{ gap: number; width: number }> {
  const picture = [...(await select.screenshot({ animations: "disabled", timeout: 5_000 }))];
  return select.evaluate(async (element, bytes) => {
    const bitmap = await createImageBitmap(new Blob([new Uint8Array(bytes)], { type: "image/png" }));
    const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
    const paint = canvas.getContext("2d")!;
    paint.drawImage(bitmap, 0, 0);
    const scale = bitmap.width / element.getBoundingClientRect().width;
    const border = Math.ceil(parseFloat(getComputedStyle(element).borderRightWidth) * scale);
    const [top, rows] = [Math.round(bitmap.height / 2 - 4 * scale), Math.round(8 * scale)];
    const { data } = paint.getImageData(0, top, bitmap.width, rows);
    const inner = bitmap.width - border - 1;
    const at = (x: number, y: number) => data.slice((y * bitmap.width + x) * 4, (y * bitmap.width + x) * 4 + 3);
    const drawn = (x: number) =>
      Array.from({ length: rows }, (_, y) => at(x, y)).some((c) => c.some((v, i) => Math.abs(v - at(inner - 1, 0)[i]) > 60));
    let right = inner;
    while (right > 0 && !drawn(right)) right -= 1;
    let left = right;
    while (left > 0 && drawn(left)) left -= 1;
    return { gap: (inner - right) / scale, width: (right - left) / scale };
  }, picture);
}
