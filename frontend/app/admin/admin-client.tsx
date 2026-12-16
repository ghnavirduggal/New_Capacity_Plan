"use client";

import FeedsSettings from "../settings/FeedsSettings";
import PeopleSettings from "../settings/PeopleSettings";
import ViewerColumnsSettings from "../settings/ViewerColumnsSettings";

/**
 * Admin: who can use CAP-CONNECT and how other systems connect to it. Kept apart from
 * Settings, which is about how plans are calculated. Tenant administrators make changes
 * here; everyone else sees what applies to them (each section says so).
 */
const ADMIN_NAV: Array<[string, string]> = [["admin-people", "People & access"], ["admin-feeds", "Feeds & API keys"]];

export default function AdminClient() {
  return (
    <div className="settings-layout">
      <nav className="settings-nav" aria-label="Admin sections">
        {ADMIN_NAV.map(([id, label]) => (
          <a key={id} href={`#${id}`} className="settings-nav-link">{label}</a>
        ))}
      </nav>
      <div className="settings-main">
        <section id="admin-people" className="section gauravi settings-block">
          <h2>People &amp; access</h2>
          <PeopleSettings />
          <ViewerColumnsSettings />
        </section>
        <section id="admin-feeds" className="section gauravi settings-block">
          <h2>Feeds &amp; API keys</h2>
          <FeedsSettings />
        </section>
      </div>
    </div>
  );
}
