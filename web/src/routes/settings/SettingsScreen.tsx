// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Settings screen's frame (work package 7.1; CFG-1, UI-5): the navigation
// between its sections, and the one its address names, settings/<section>. The
// bare address, settings, shows the first section. Each section is in a folder
// of its own; sections.ts says how to add one, and what becomes of one that is
// not built.

import { useEffect, useRef } from "react";

import { useRouter } from "../../router/context";
import { Link } from "../../router/router";
import { SETTINGS_SECTIONS, settingsSectionOf, settingsSectionPath, type SettingsSectionId } from "../../router/routes";
import { NotFound } from "../../shell/NotFound";
import { Page } from "../../shell/Page";
import { BUILT_SECTIONS, type SettingsSections } from "./sections";

import "./settings.css";

export function SettingsScreen({ sections = BUILT_SECTIONS }: { sections?: SettingsSections }) {
  const { path } = useRouter();
  const id = settingsSectionOf(path) ?? SETTINGS_SECTIONS.find((s) => sections[s.id])?.id;
  const section = id && sections[id];
  const ownAddress = path === "settings" || (id !== undefined && path === settingsSectionPath(id));
  if (!section || !(ownAddress || section.hasAddress?.(path))) return <NotFound />;
  return <Frame current={id} sections={sections} />;
}

function Frame({ current, sections }: { current: SettingsSectionId; sections: SettingsSections }) {
  const { changes } = useRouter();
  const built = SETTINGS_SECTIONS.filter((s) => sections[s.id]);
  const title = SETTINGS_SECTIONS.find((s) => s.id === current)?.title ?? "";
  const Component = sections[current]!.Component;

  // On arriving, the page's heading takes the focus (Page.tsx). On moving
  // within Settings the section's does, so that the section is announced
  // (UI-3): this effect runs after the page's.
  const heading = useRef<HTMLHeadingElement>(null);
  const arrived = useRef(changes);
  useEffect(() => {
    if (changes !== arrived.current) heading.current?.focus();
  }, [changes]);

  return (
    <Page title="Settings" documentTitle={`${title} - Settings`} className="settings">
      <nav className="settings-nav" aria-label="Settings sections">
        {/* list-style: none drops list semantics in WebKit/VoiceOver; role restores them. */}
        <ul role="list">
          {built.map((s) => (
            <li key={s.id}>
              <Link to={settingsSectionPath(s.id)} aria-current={s.id === current ? "page" : undefined}>
                {s.title}
              </Link>
            </li>
          ))}
        </ul>
      </nav>
      <section className="settings-section" aria-labelledby="settings-section-heading">
        <h2 id="settings-section-heading" ref={heading} tabIndex={-1}>
          {title}
        </h2>
        <Component />
      </section>
    </Page>
  );
}
