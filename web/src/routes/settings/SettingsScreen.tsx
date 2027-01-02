// SPDX-FileCopyrightText: 2026 The Boardtape contributors
// SPDX-License-Identifier: AGPL-3.0-or-later

// The Settings screen's frame (work packages 7.1 and 8.8; CFG-1, UI-5): the
// navigation between its sections, grouped under headings that say what a person
// comes to do, and the one its address names, settings/<section>. The
// bare address, settings, shows the first section. Each section is in a folder
// of its own; sections.ts says how to add one, and what becomes of one that is
// not built.

import { useEffect, useRef } from "react";

import { useRouter } from "../../router/context";
import {
  SETTINGS_GROUPS,
  SETTINGS_SECTIONS,
  settingsSectionOf,
  settingsSectionPath,
  type SettingsSectionId,
} from "../../router/routes";
import { NotFound } from "../../shell/NotFound";
import { Page } from "../../shell/Page";
import { SectionLinks } from "../../shell/SectionLinks";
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
  // A group none of whose sections is built has no heading.
  const groups = SETTINGS_GROUPS.map((group) => ({
    title: group.title,
    links: group.sections
      .filter((s) => sections[s.id])
      .map((s) => ({ to: settingsSectionPath(s.id), title: s.title, current: s.id === current })),
  })).filter((group) => group.links.length > 0);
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
      <nav className="section-nav settings-nav" aria-label="Settings sections">
        {groups.map(({ title: name, links }) => {
          const id = `settings-group-${links[0].to.slice("settings/".length)}`;
          return (
            <div key={id} className="settings-group">
              <h2 id={id} className="settings-group-name">
                {name}
              </h2>
              <SectionLinks links={links} labelledBy={id} />
            </div>
          );
        })}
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
