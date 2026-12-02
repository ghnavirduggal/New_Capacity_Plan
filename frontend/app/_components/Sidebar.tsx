"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import clsx from "clsx";
import Icon, { type IconName } from "./Icon";

const navItems: { href: string; label: string; icon: IconName }[] = [
  { href: "/planning", label: "Planning", icon: "calendar" },
  { href: "/rollup", label: "Capacity Roll-up", icon: "layers" },
  { href: "/budget", label: "Budget", icon: "wallet" },
  { href: "/ops", label: "Operational Dashboard", icon: "dashboard" },
  { href: "/new-hire", label: "New Hire Summary", icon: "user-plus" },
  { href: "/roster", label: "Employee Roster", icon: "users" },
  { href: "/dataset", label: "Planner Dataset", icon: "database" },
  { href: "/demand", label: "FTE Demand", icon: "target" },
  { href: "/staffing", label: "Staffing Calculator", icon: "forecast" },
  { href: "/settings", label: "Default Settings", icon: "settings" },
  { href: "/shrinkage", label: "Upload Shrinkage", icon: "upload" },
  { href: "/help", label: "Help & Docs", icon: "info" }
];

export default function Sidebar({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const pathname = usePathname();
  return (
    <aside id="app-sidebar" className={`sidebar ${collapsed ? "collapsed" : "expanded"}`} aria-label="Main navigation">
      {/* One left-anchored logo: the eagle sits hard-left and never moves; as the
          rail widens the clip reveals the "Barclays" wordmark, so it reads as the
          word sliding out of the eagle. (logo2.png = eagle + wordmark, eagle on
          the far left; logo1.png = eagle only, used for the favicon.) */}
      <div className="brand" aria-label="Barclays">
        <img src="/assets/logo2.png" alt="Barclays" className="brand-logo" />
      </div>
      <nav className="nav-list">
        {navItems.map((item) => (
          <Link
            key={item.href}
            href={item.href}
            className={clsx("nav-item", pathname === item.href && "active")}
            title={item.label}
            aria-current={pathname === item.href ? "page" : undefined}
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
