"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { BRAND } from "../../lib/brand";
import Icon, { type IconName } from "./Icon";

const navItems: { href: string; label: string; icon: IconName }[] = [
  { href: "/planning", label: "Planning", icon: "calendar" },
  { href: "/rollup", label: "Capacity Roll-up", icon: "layers" },
  { href: "/ops", label: "Operational Dashboard", icon: "dashboard" },
  { href: "/new-hire", label: "Hiring Cadence", icon: "user-plus" },
  { href: "/dataset", label: "Planner Dataset", icon: "database" },
  { href: "/staffing", label: "Staffing Calculator", icon: "forecast" },
  { href: "/settings", label: "Default Settings", icon: "settings" },
  { href: "/shrinkage", label: "Upload Shrinkage", icon: "upload" },
  { href: "/help", label: "Help & Docs", icon: "info" }
];

/** The menu item a page belongs to: its own, or its parent's ("/plan/12" is under Planning). */
const isUnder = (pathname: string, href: string) =>
  pathname === href || pathname.startsWith(`${href}/`) || (href === "/planning" && pathname.startsWith("/plan/"));

export default function Sidebar({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const pathname = usePathname();
  return (
    <aside id="app-sidebar" className={`sidebar ${collapsed ? "collapsed" : "expanded"}`} aria-label="Main navigation">
      {/* One left-anchored logo: the eagle sits hard-left and never moves; as the
          rail widens the clip reveals the wordmark, so it reads as the
          word sliding out of the eagle. (logo2.png = eagle + wordmark, eagle on
          the far left.) Another organisation shows its own logo or its name (lib/brand.ts). */}
      <div className="brand" aria-label={BRAND.name}>
        {BRAND.logo ? <img src={BRAND.logo} alt={BRAND.name} className="brand-logo" />
          : <span className="brand-name" role="img" aria-label={BRAND.name} title={BRAND.name}>
              {collapsed ? BRAND.initials : BRAND.name}
            </span>}
      </div>
      <nav className="nav-list">
        {navItems.map((item) => (
          <Link
            key={item.href}
            href={item.href}
            className={`nav-item${isUnder(pathname, item.href) ? " active" : ""}`}
            title={item.label}
            aria-current={pathname === item.href ? "page" : isUnder(pathname, item.href) ? true : undefined}
            onClick={onNavigate}
          >
            <span className="nav-icon" aria-hidden>
              <Icon name={item.icon} size={20} />
            </span>
            {/* Always rendered so the label fades/clips with the slide instead
                of popping in and out when the sidebar collapses. */}
            <span className="nav-text">{item.label}</span>
          </Link>
        ))}
      </nav>
    </aside>
  );
}
