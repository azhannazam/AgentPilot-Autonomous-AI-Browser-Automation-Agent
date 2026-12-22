import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import { api } from "../api/client";
import type { Approval, Paged, User } from "../types/api";
import { SystemStatus } from "./SystemStatus";

export function usePendingApprovals() {
  return useQuery({
    queryKey: ["approvals", "pending"],
    queryFn: () => api<Paged<Approval>>("/approvals?status=PENDING&page_size=50"),
    refetchInterval: 5000,
  });
}

const NAV = [
  { to: "/", label: "New task", icon: "＋", end: true },
  { to: "/runs", label: "Runs", icon: "☰", end: false },
  { to: "/approvals", label: "Approvals", icon: "✋", end: false },
];
const MORE_NAV = [
  { to: "/evaluation", label: "Evaluation", icon: "◎", end: false },
  { to: "/audit", label: "Audit log", icon: "⛓", end: false },
];
const SETTINGS = { to: "/settings", label: "Settings", icon: "⚙", end: false };
// Phone bottom bar (spec 8.1): New, Runs, Approvals, More.
const PHONE_NAV = [...NAV, { to: "/more", label: "More", icon: "⋯", end: false }];

function Badge({ n }: { n: number }) {
  if (n <= 0) return null;
  return (
    <span
      className="ml-1 rounded-full bg-red-700 px-1.5 text-xs font-semibold text-white"
      aria-label={`${n} pending`}
    >
      {n}
    </span>
  );
}

/** Persistent banner while any approval is pending (spec 8.1). */
function ApprovalBanner({ items, canDecide }: { items: Approval[]; canDecide: boolean }) {
  const loc = useLocation();
  if (items.length === 0 || loc.pathname.startsWith("/approvals/")) return null;
  const first = items[0];
  return (
    <div role="status" className="border-b border-amber-300 bg-amber-50 px-4 py-2 text-sm text-amber-900">
      <span aria-hidden="true">✋ </span>
      {items.length === 1
        ? `An action is waiting for ${canDecide ? "your " : ""}approval: `
        : `${items.length} actions are waiting: `}
      <Link className="font-semibold underline" to={`/approvals/${first.id}`}>
        {first.action?.description ?? `approval #${first.id}`}
      </Link>
    </div>
  );
}

export function AppShell({
  user,
  onLogout,
  children,
}: {
  user: User;
  onLogout: () => void;
  children: ReactNode;
}) {
  const pending = usePendingApprovals();
  const items = pending.data?.items ?? [];
  const linkCls = ({ isActive }: { isActive: boolean }) =>
    `flex items-center gap-2 rounded px-3 py-2 ${isActive ? "bg-slate-200 font-semibold" : "hover:bg-slate-100"}`;

  return (
    <div className="min-h-screen bg-slate-50 pb-16 lg:pb-0">
      <header className="flex flex-wrap items-center gap-3 border-b bg-white px-4 py-2">
        <Link to="/" className="mr-auto text-lg font-semibold">
          AgentPilot
        </Link>
        <SystemStatus />
        {/* A long name without spaces (an email address) must not widen the page on a phone (QA18). */}
        <span className="flex min-w-0 max-w-full text-sm">
          <span className="truncate" title={user.display_name}>
            {user.display_name}
          </span>
          <span className="ml-1 shrink-0 text-slate-500">({user.role})</span>
        </span>
        <button className="rounded border px-3 py-1 text-sm" onClick={onLogout}>
          Sign out
        </button>
      </header>
      <ApprovalBanner items={items} canDecide={user.role !== "viewer"} />
      <div className="flex">
        <nav aria-label="Main" className="hidden w-52 shrink-0 space-y-1 p-3 lg:block">
          {(user.role === "admin" ? [...NAV, ...MORE_NAV, SETTINGS] : [...NAV, ...MORE_NAV]).map((n) => (
            <NavLink key={n.to} to={n.to} end={n.end} className={linkCls}>
              <span aria-hidden="true">{n.icon}</span>
              {n.label}
              {n.to === "/approvals" && <Badge n={items.length} />}
            </NavLink>
          ))}
        </nav>
        <main className="min-w-0 flex-1 p-3 sm:p-4">{children}</main>
      </div>
      <nav
        aria-label="Main"
        className="fixed inset-x-0 bottom-0 z-30 grid grid-cols-4 border-t bg-white text-xs lg:hidden"
      >
        {PHONE_NAV.map((n) => (
          <NavLink
            key={n.to}
            to={n.to}
            end={n.end}
            className={({ isActive }) => `flex flex-col items-center py-2 ${isActive ? "font-semibold" : ""}`}
          >
            <span aria-hidden="true" className="text-base">
              {n.icon}
            </span>
            <span>
              {n.label}
              {n.to === "/approvals" && <Badge n={items.length} />}
            </span>
          </NavLink>
        ))}
      </nav>
    </div>
  );
}
