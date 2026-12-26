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

// The buttons whose edge is below 3:1 against what is behind them (WCAG 2.2
// 1.4.11, UI-3, #452): a button is told apart from the page by its border or by
// its fill, so the larger of the two contrasts counts. A disabled button is
// left out, as the criterion leaves out an inactive control. Colours are
// resolved by the browser, through a canvas, as textContrast's are.
export async function lowControlContrast(where: Page | Frame): Promise<string[]> {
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
    const ratio = (a: number[], b: number[]) => {
      const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x);
      return Math.round(((light + 0.05) / (dark + 0.05)) * 100) / 100;
    };
    const hex = (rgb: number[]) => `#${rgb.map((v) => v.toString(16).padStart(2, "0")).join("")}`;
    const found: string[] = [];
    for (const button of document.querySelectorAll("button")) {
      if (button.disabled || !button.checkVisibility({ visibilityProperty: true })) continue;
      if (button.closest(".visually-hidden, .skip-link")) continue;
      const behind: string[] = [];
      for (let e = button.parentElement; e; e = e.parentElement) behind.unshift(getComputedStyle(e).backgroundColor);
      const style = getComputedStyle(button);
      const page = resolve(behind);
      const fill = resolve([...behind, style.backgroundColor]);
      const bordered = parseFloat(style.borderTopWidth) > 0 && style.borderTopStyle !== "none";
      const edge = bordered ? resolve([...behind, style.borderTopColor]) : fill;
      const best = Math.max(ratio(edge, page), ratio(fill, page));
      if (best >= 3) continue;
      const name = (button.getAttribute("aria-label") ?? button.textContent ?? "").trim().slice(0, 40);
      found.push(`button "${name}": its border ${hex(edge)} and fill ${hex(fill)} on ${hex(page)} reach ${best}:1`);
    }
    return found;
  });
}

// The table captions narrower than their table's frame (#453, HA-7): a caption
// spans its table, also where a narrow screen stacks the table's rows into
// cards. Each line says how wide the caption is, and how wide its frame.
export async function narrowCaptions(where: Page | Frame): Promise<string[]> {
  return where.evaluate(() => {
    const found: string[] = [];
    for (const caption of document.querySelectorAll<HTMLElement>(".data-table caption")) {
      if (!caption.checkVisibility({ visibilityProperty: true })) continue;
      const frame = caption.closest<HTMLElement>(".data-table")!;
      const style = getComputedStyle(frame);
      const room = frame.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
      const width = caption.getBoundingClientRect().width;
      if (width < room - 1) {
        found.push(`caption "${(caption.textContent ?? "").trim().slice(0, 40)}" is ${Math.round(width)}px of ${Math.round(room)}px`);
      }
    }
    return found;
  });
}

// The buttons whose text, while the pointer is over them, is below WCAG AA
// against their hover fill (UI-3, #480): each enabled, visible button is
// hovered in turn, its colour transition is let finish, and its text is
// measured against its fill and what is behind it, resolved by the browser
// through a canvas, as textContrast does. A button whose text is all visually
// hidden is left out, as it has no text to read.
export async function lowHoverContrast(where: Page | Frame): Promise<string[]> {
  const found: string[] = [];
  for (const button of await where.locator("button:visible:enabled").all()) {
    if (!(await button.evaluate((b) => (b as HTMLElement).innerText.trim().length > 0))) continue;
    await button.hover();
    const low = await button.evaluate(async (element) => {
      await Promise.all(element.getAnimations({ subtree: false }).map((a) => a.finished));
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
      const behind: string[] = [];
      for (let e: Element | null = element; e; e = e.parentElement) behind.unshift(getComputedStyle(e).backgroundColor);
      const style = getComputedStyle(element);
      const fill = resolve(behind);
      const ink = resolve([...behind, style.color]);
      const [light, dark] = [luminance(fill), luminance(ink)].sort((a, b) => b - a);
      const ratio = Math.round(((light + 0.05) / (dark + 0.05)) * 100) / 100;
      const size = parseFloat(style.fontSize);
      const needs = size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700) ? 3 : 4.5;
      if (ratio >= needs) return null;
      const name = (element as HTMLElement).innerText.trim().slice(0, 40);
      return `hovered button "${name}": ${hex(ink)} on ${hex(fill)} is ${ratio}:1`;
    });
    if (low) found.push(low);
  }
  return found;
}

// Every visible field whose text is under 16 CSS pixels: Safari on an iPhone
// zooms the page into one when it takes the focus. A checkbox, a radio and a file
// field take no text, and it leaves those alone.
export async function zoomedFields(where: Page | Frame): Promise<string[]> {
  return where.evaluate(() =>
    [...document.querySelectorAll<HTMLElement>("select, textarea, input:not([type=hidden], [type=checkbox], [type=radio], [type=file])")]
      .filter((field) => field.checkVisibility({ visibilityProperty: true }))
      .map((field) => ({ field, size: parseFloat(getComputedStyle(field).fontSize) }))
      .filter(({ size }) => size < 16)
      .map(({ field, size }) => `${field.tagName.toLowerCase()} "${field.getAttribute("name") || field.getAttribute("aria-label") || field.id}" ${size}px`),
  );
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

// What a page draws against Boardtape's design system (UI-1, DESIGN.md), each
// a line a failing test can show, with where it is:
// - "corner": a rounded corner, and "shadow": a box or text shadow; the
//   system is square, with no shadows.
// - "font": a text whose first font is not Overused Grotesk or Commit Mono.
// - "palette": an opaque colour that is none of `palette`, DESIGN.md's colours.
// - "accent": Broadcast Cobalt (OKLCH hue 250 to 270) on an element that
//   `accent` does not match; DESIGN.md names the places it may be.
// - "status": any other saturated colour (OKLCH chroma over 0.04) on an element
//   that `status` does not match.
// A colour is read as the browser paints it, through a canvas, so that every
// engine's way of writing it compares alike.
export interface DesignRules {
  palette: string[];
  accent: string;
  status: string;
}

export async function designFindings(where: Page | Frame, rules: DesignRules): Promise<string[]> {
  return where.evaluate(({ palette, accent, status }) => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 1;
    const paint = canvas.getContext("2d", { willReadFrequently: true })!;
    type Lab = { L: number; A: number; B: number; alpha: number };
    const lab = (css: string): Lab => {
      paint.clearRect(0, 0, 1, 1);
      paint.fillStyle = "#000";
      paint.fillStyle = css;
      paint.fillRect(0, 0, 1, 1);
      const [r8, g8, b8, a8] = paint.getImageData(0, 0, 1, 1).data;
      const lin = (v: number) => {
        const x = v / 255;
        return x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4;
      };
      const [r, g, b] = [lin(r8), lin(g8), lin(b8)];
      const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
      const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
      const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
      return {
        L: 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
        A: 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
        B: 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
        alpha: a8 / 255,
      };
    };
    const known = palette.map(lab);
    // Within what eight-bit channels can tell apart.
    const onPalette = (c: Lab) => known.some((k) => Math.hypot(k.L - c.L, k.A - c.A, k.B - c.B) < 0.012);
    const name = (el: Element) => {
      const id = el.id ? `#${el.id}` : "";
      const cls =
        typeof el.className === "string" && el.className.trim() ? `.${el.className.trim().split(/\s+/).join(".")}` : "";
      const text = (el.textContent ?? "").trim().replace(/\s+/g, " ").slice(0, 30);
      return `${el.tagName.toLowerCase()}${id}${cls}${text ? ` "${text}"` : ""}`;
    };
    const found = new Set<string>();
    for (const el of document.querySelectorAll<HTMLElement>("body *")) {
      if (!el.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue;
      const style = getComputedStyle(el);
      for (const corner of [
        "borderTopLeftRadius",
        "borderTopRightRadius",
        "borderBottomLeftRadius",
        "borderBottomRightRadius",
      ] as const) {
        if (style[corner] !== "0px") found.add(`corner: ${name(el)} has ${style[corner]}`);
      }
      if (style.boxShadow !== "none") found.add(`shadow: ${name(el)} has ${style.boxShadow}`);
      if (style.textShadow !== "none") found.add(`shadow: ${name(el)} has ${style.textShadow}`);
      const ownText = [...el.childNodes].some((n) => n.nodeType === Node.TEXT_NODE && n.textContent!.trim() !== "");
      const field =
        el instanceof HTMLInputElement || el instanceof HTMLSelectElement || el instanceof HTMLTextAreaElement;
      if (ownText || field) {
        const first = style.fontFamily
          .split(",")[0]
          .trim()
          .replace(/^["']|["']$/g, "");
        if (first !== "Overused Grotesk" && first !== "Commit Mono")
          found.add(`font: ${name(el)} is in ${style.fontFamily}`);
      }
      const colours: [string, string][] = [];
      if (ownText || field) colours.push(["color", style.color]);
      colours.push(["background-color", style.backgroundColor]);
      for (const side of ["Top", "Right", "Bottom", "Left"] as const) {
        if (style[`border${side}Style`] !== "none" && parseFloat(style[`border${side}Width`]) > 0) {
          colours.push([`border-${side.toLowerCase()}-color`, style[`border${side}Color`]]);
        }
      }
      if (style.outlineStyle !== "none" && parseFloat(style.outlineWidth) > 0)
        colours.push(["outline-color", style.outlineColor]);
      for (const [property, value] of colours) {
        const c = lab(value);
        if (c.alpha < 0.1) continue;
        if (c.alpha > 0.99 && !onPalette(c)) found.add(`palette: ${name(el)} has ${property} ${value}`);
        const chroma = Math.hypot(c.A, c.B);
        if (chroma <= 0.04) continue;
        const hue = ((Math.atan2(c.B, c.A) * 180) / Math.PI + 360) % 360;
        if (hue >= 250 && hue <= 270) {
          if (!el.matches(accent)) found.add(`accent: ${name(el)} has ${property} ${value}`);
        } else if (!el.matches(status)) {
          found.add(`status: ${name(el)} has ${property} ${value}`);
        }
      }
    }
    return [...found];
  }, rules);
}

// Whether two CSS colours paint the same, to within two levels of each
// eight-bit channel, however each engine writes them.
export async function sameColour(where: Page | Frame, a: string, b: string): Promise<boolean> {
  return where.evaluate(
    ([first, second]) => {
      const canvas = document.createElement("canvas");
      canvas.width = 2;
      canvas.height = 1;
      const paint = canvas.getContext("2d")!;
      paint.fillStyle = first;
      paint.fillRect(0, 0, 1, 1);
      paint.fillStyle = second;
      paint.fillRect(1, 0, 1, 1);
      const d = paint.getImageData(0, 0, 2, 1).data;
      return [0, 1, 2].every((i) => Math.abs(d[i] - d[i + 4]) <= 2);
    },
    [a, b],
  );
}
