// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// A stand-in for Home Assistant's page around the UI, for the tests of how
// Boardtape looks inside Home Assistant (HA-7, UI-3, ADR-0026). It is a page on
// the instance's own origin whose <html> carries a theme's variables, with the
// real UI in a frame under an Ingress path, so the UI reads the theme as it
// does in Home Assistant and a browser computes the colours and the layout.
//
// What it is not: Home Assistant. The server never sees an Ingress request
// (only the Supervisor can send one), so the browser's session is the one the
// `signedIn` fixture made, and the page has none of Home Assistant's own
// toolbar or sidebar. It answers with its panel's path, PANEL. With `address`, it
// also loads the frame at the app's root, whatever its own address, and keeps the
// screen in that address below PANEL, as Home Assistant does (ADR-0023 decision
// 9): a history entry, new or replaced, for each `home-assistant/navigate`, and a
// `home-assistant/properties` for each change, the browser's Back and Forward
// included.

import type { BrowserContext, Frame, Page } from "@playwright/test";

const INGRESS = "/api/hassio_ingress/Synthetic_Token-0123";
export const PANEL = "/stand-in-home-assistant";

export interface HomeAssistantTheme {
  // Home Assistant's dark mode, on hass.themes.darkMode; null leaves it out, as
  // a Home Assistant that has moved it would, so the UI cannot read it.
  dark: boolean | null;
  variables: Record<string, string>;
}

// Home Assistant's default theme: the colours of the frontend release that
// web/src/theme/home-assistant/variables.json names (src/resources/theme/color).
// The lengths and fonts are left out: the UI's fallbacks have the same values.
export const LIGHT: HomeAssistantTheme = {
  dark: false,
  variables: {
    "--primary-background-color": "#fafafa",
    "--secondary-background-color": "#e5e5e5",
    "--card-background-color": "#ffffff",
    "--primary-text-color": "#141414",
    "--secondary-text-color": "#5e5e5e",
    "--divider-color": "rgba(0, 0, 0, 0.12)",
    "--primary-color": "#009ac7",
    "--error-color": "#db4437",
    "--warning-color": "#ffa600",
    "--success-color": "#43a047",
    "--ha-color-focus": "#989898",
    "--ha-color-border-neutral-quiet": "#e6e6e6",
    "--ha-color-border-neutral-loud": "#5e5e5e",
    "--ha-color-form-background": "#f3f3f3",
    "--ha-color-fill-primary-loud-resting": "#009ac7",
    "--ha-color-fill-primary-loud-hover": "#006787",
    "--ha-color-on-primary-loud": "#ffffff",
    "--ha-color-fill-primary-quiet-resting": "#eff9fe",
    "--ha-color-fill-neutral-quiet-hover": "#e6e6e6",
    "--ha-color-on-neutral-quiet": "#7a7a7a",
    "--ha-color-fill-danger-loud-resting": "#dc3146",
    "--ha-color-fill-danger-loud-hover": "#b30532",
    "--ha-color-on-danger-loud": "#ffffff",
  },
};

export const DARK: HomeAssistantTheme = {
  dark: true,
  variables: {
    ...LIGHT.variables,
    "--primary-background-color": "#111111",
    "--secondary-background-color": "#282828",
    "--card-background-color": "#1c1c1c",
    "--primary-text-color": "#e1e1e1",
    "--secondary-text-color": "#9b9b9b",
    "--divider-color": "rgba(225, 225, 225, 0.12)",
    "--ha-color-border-neutral-quiet": "#5e5e5e",
    "--ha-color-border-neutral-loud": "#b1b1b1",
    "--ha-color-form-background": "#363636",
    "--ha-color-fill-primary-quiet-resting": "#001721",
    "--ha-color-fill-neutral-quiet-hover": "#202020",
    "--ha-color-on-neutral-quiet": "#b1b1b1",
    "--ha-color-fill-danger-loud-resting": "#b30532",
    "--ha-color-fill-danger-loud-hover": "#8a132c",
  },
};

// The synthetic themes of issue 263, whose secondary text is below WCAG AA on
// their own backgrounds: one light (2.26:1 on its page), one dark.
export const PALE_SECONDARY_LIGHT: HomeAssistantTheme = {
  dark: false,
  variables: {
    ...LIGHT.variables,
    "--primary-background-color": "#fbf7ef",
    "--card-background-color": "#fffdf8",
    "--secondary-text-color": "#b3a58e",
    "--primary-color": "#b99100",
    "--ha-color-fill-primary-loud-resting": "#b99100",
  },
};

export const DIM_SECONDARY_DARK: HomeAssistantTheme = {
  dark: true,
  variables: {
    ...DARK.variables,
    "--primary-background-color": "#14110c",
    "--card-background-color": "#1f1b14",
    "--secondary-text-color": "#6b5f4a",
  },
};

// As ha-panel-app.ts does it in the frontend release named above.
const addressScript = (address: boolean) => `
      const frame = document.querySelector("iframe");
      const tell = () => frame.contentWindow.postMessage({
        type: "home-assistant/properties",
        narrow: false,
        route: { prefix: "${PANEL}", path: location.pathname.slice("${PANEL}".length) },
      }, location.origin);
      addEventListener("popstate", tell);
      addEventListener("message", ({ data }) => {
        if (data.type === "home-assistant/navigate") {
          if (!${address}) return;
          history[data.options?.replace ? "replaceState" : "pushState"](null, "", data.path);
        }
        tell();
      });`;

function standInPage(theme: HomeAssistantTheme, path: string, address: boolean): string {
  const style = Object.entries(theme.variables)
    .map(([name, value]) => `${name}: ${value}`)
    .join("; ");
  return `<!doctype html>
<html lang="en" style="${style}">
  <head><meta charset="utf-8"><title>Stand-in for Home Assistant</title>
  <style>body { margin: 0 } iframe { display: block; width: 100vw; height: 100vh; border: 0 }</style></head>
  <body>
    <home-assistant></home-assistant>
    <script>document.querySelector("home-assistant").hass = { themes: ${theme.dark === null ? "{}" : `{ darkMode: ${theme.dark} }`} };</script>
    <iframe title="Boardtape" src="${INGRESS}${address ? "/" : path}"></iframe>
    <script>${addressScript(address)}</script>
  </body>
</html>`;
}

// Answers the stand-in's page and its frame's, in one tab or, for a tab still to
// be opened, in every tab of a context.
export async function serveHomeAssistant(
  where: Page | BrowserContext,
  path: `/${string}`,
  theme: HomeAssistantTheme,
  { address = false }: { address?: boolean } = {},
): Promise<void> {
  await where.route(
    (url) => url.pathname === PANEL || url.pathname.startsWith(`${PANEL}/`),
    (route) => route.fulfill({ contentType: "text/html", body: standInPage(theme, path, address) }),
  );
  await where.route(
    (url) => url.pathname.startsWith(`${INGRESS}/`),
    async (route) => {
      const url = new URL(route.request().url());
      url.pathname = url.pathname.slice(INGRESS.length);
      // Only the page itself is changed, as the server changes it for an
      // Ingress request (api/ui.py): its own files and <meta> take the prefix,
      // and Home Assistant's page may frame it. The rest goes to the server as
      // it is, the live event stream included.
      if (route.request().resourceType() !== "document") {
        await route.continue({ url: url.href });
        return;
      }
      // Playwright may send this on a connection that has been idle for as long as
      // the server keeps one (KEEP_ALIVE_TIMEOUT, cli/serve.py), just as the server
      // closes it: ECONNRESET, the only error maxRetries repeats. The retry comes
      // after the close, on a new connection. A page is a GET, safe to ask for twice.
      const response = await route.fetch({ url: url.href, maxRetries: 1 });
      const body = (await response.text())
        .replace(/(\s(?:src|href)=")\//g, `$1${INGRESS}/`)
        .replace(/<meta name="boardtape-prefix" content="">/, `<meta name="boardtape-prefix" content="${INGRESS}">`);
      const headers = response.headers();
      headers["content-security-policy"] = (headers["content-security-policy"] ?? "").replace(
        "frame-ancestors 'none'",
        "frame-ancestors 'self'",
      );
      headers["x-frame-options"] = "SAMEORIGIN";
      delete headers["content-length"];
      await route.fulfill({ status: response.status(), headers, body });
    },
  );
}

// The UI's frame in the stand-in open in `page`, once a screen shows in it.
export async function frameOf(page: Page): Promise<Frame> {
  await page.locator('iframe[title="Boardtape"]').waitFor();
  const frame = page.frames().find((f) => f.parentFrame() === page.mainFrame());
  if (!frame) throw new Error("the stand-in page has no frame");
  await frame.locator('html[data-host="home-assistant"] h1').waitFor();
  return frame;
}

// Opens the UI at `path` inside the stand-in, with `theme`, and returns its
// frame. The window's size is the frame's.
export async function openInHomeAssistant(
  page: Page,
  path: `/${string}`,
  theme: HomeAssistantTheme,
  options: { address?: boolean } = {},
): Promise<Frame> {
  await page.unrouteAll({ behavior: "ignoreErrors" });
  await serveHomeAssistant(page, path, theme, options);
  await page.goto(options.address ? PANEL + path : PANEL);
  return frameOf(page);
}
