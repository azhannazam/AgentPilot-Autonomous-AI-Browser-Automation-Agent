import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { ErrorBanner } from "../components/ErrorBanner";
import type { AuditPage as AuditPageData, ChainCheck, User } from "../types/api";

const PAGE_SIZE = 50;

/** Audit log (spec 8.2 "/audit"): filterable timeline; hash-chain verification for admins. */
export function AuditPage({ user }: { user: User }) {
  const [runId, setRunId] = useState("");
  const [actor, setActor] = useState("");
  const [action, setAction] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [page, setPage] = useState(1);
  const params = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE) });
  if (/^\d+$/.test(runId)) params.set("run_id", runId);
  if (actor.trim()) params.set("actor", actor.trim());
  if (action) params.set("action", action);
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  const q = useQuery({
    queryKey: ["audit", params.toString()],
    queryFn: () => api<AuditPageData>(`/audit?${params.toString()}`),
    placeholderData: keepPreviousData,
  });
  const verify = useQuery({
    queryKey: ["audit-verify"],
    queryFn: () => api<ChainCheck>("/audit/verify"),
    enabled: false,
  });
  const pages = q.data ? Math.max(1, Math.ceil(q.data.total / PAGE_SIZE)) : 1;
  const reset = () => setPage(1);
  const field = "rounded border px-2 py-1";

  return (
    <section className="space-y-3">
      <h1 className="text-2xl font-semibold">Audit log</h1>
      <p className="text-sm text-slate-600">
        Every proposed action, policy decision, approval and system event, in order. Entries cannot be changed
        or deleted, and each one is chained to the previous one by a SHA-256 hash.
      </p>
      {user.role === "admin" && (
        <div className="flex flex-wrap items-center gap-2">
          <button className="rounded border bg-white px-3 py-1 text-sm" onClick={() => verify.refetch()}>
            Verify hash chain
          </button>
          {verify.isFetching && <span className="text-sm">Checking…</span>}
          {verify.data && (
            <span
              role="status"
              className={`text-sm font-semibold ${verify.data.valid ? "text-green-800" : "text-red-800"}`}
            >
              {verify.data.valid
                ? `✓ Chain intact: ${verify.data.entries} entries verified`
                : `✕ Chain broken at entry #${verify.data.first_bad_id} (${verify.data.entries} entries before it are intact)`}
            </span>
          )}
          {verify.isError && <ErrorBanner message="The chain check could not run." />}
        </div>
      )}
      <form className="flex flex-wrap gap-2" role="search" onSubmit={(e) => e.preventDefault()}>
        <label className="flex items-center gap-1 text-sm">
          Run #
          <input
            className={`${field} w-20`}
            inputMode="numeric"
            value={runId}
            onChange={(e) => (setRunId(e.target.value), reset())}
          />
        </label>
        <label className="flex items-center gap-1 text-sm">
          Actor
          <input
            className={`${field} w-36`}
            placeholder="username, AGENT, SYSTEM"
            value={actor}
            onChange={(e) => (setActor(e.target.value), reset())}
          />
        </label>
        <label className="flex items-center gap-1 text-sm">
          Event
          <select className={field} value={action} onChange={(e) => (setAction(e.target.value), reset())}>
            <option value="">All events</option>
            {q.data?.actions.map((a) => (
              <option key={a} value={a}>
                {a}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-1 text-sm">
          From
          <input
            type="date"
            className={field}
            value={from}
            onChange={(e) => (setFrom(e.target.value), reset())}
          />
        </label>
        <label className="flex items-center gap-1 text-sm">
          To
          <input
            type="date"
            className={field}
            value={to}
            onChange={(e) => (setTo(e.target.value), reset())}
          />
        </label>
      </form>
      {q.isError && <ErrorBanner message="Could not load the audit log." />}
      {q.isLoading && <p>Loading…</p>}
      {q.data && q.data.items.length === 0 && (
        <p className="rounded border border-dashed p-6 text-center text-slate-600">
          No entries match these filters.
        </p>
      )}
      {q.data && q.data.items.length > 0 && (
        <ol className="divide-y rounded border bg-white" aria-label="Audit entries">
          {q.data.items.map((e) => (
            <li key={e.id} className="flex flex-wrap gap-x-3 gap-y-1 px-3 py-2 text-sm">
              <time className="font-mono text-xs text-slate-600" dateTime={e.occurred_at}>
                {e.occurred_at.replace("T", " ").replace("Z", "")}
              </time>
              <span className="font-semibold">{e.action}</span>
              <span className="text-slate-700">by {e.actor}</span>
              {e.run_id && (
                <Link className="underline" to={`/runs/${e.run_id}`}>
                  run #{e.run_id}
                </Link>
              )}
              {e.detail && (
                <code className="w-full truncate text-xs text-slate-600" title={JSON.stringify(e.detail)}>
                  {JSON.stringify(e.detail)}
                </code>
              )}
            </li>
          ))}
        </ol>
      )}
      {q.data && pages > 1 && (
        <nav className="flex items-center gap-2 text-sm" aria-label="Pagination">
          <button
            className="rounded border px-2 py-1 disabled:opacity-50"
            disabled={page <= 1}
            onClick={() => setPage(page - 1)}
          >
            ← Newer
          </button>
          <span>
            Page {page} of {pages} ({q.data.total} entries)
          </span>
          <button
            className="rounded border px-2 py-1 disabled:opacity-50"
            disabled={page >= pages}
            onClick={() => setPage(page + 1)}
          >
            Older →
          </button>
        </nav>
      )}
    </section>
  );
}
