import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { ErrorBanner } from "../components/ErrorBanner";
import { RunStatusChip } from "../components/RunStatusChip";
import { formatDuration } from "../components/RunWidgets";
import type { Paged, Run, RunStatus, User } from "../types/api";

const STATUSES: RunStatus[] = [
  "QUEUED",
  "PLANNING",
  "RUNNING",
  "AWAITING_APPROVAL",
  "PAUSED",
  "NEEDS_CLARIFICATION",
  "SUCCEEDED",
  "FAILED",
  "CANCELLED",
];
const PAGE_SIZE = 20;

function duration(r: Run): string {
  if (!r.started_at) return "—";
  const end = r.finished_at ? Date.parse(r.finished_at) : Date.now();
  return formatDuration(Math.max(0, Math.round((end - Date.parse(r.started_at)) / 1000)));
}

export function RunsPage({ user }: { user: User }) {
  const [status, setStatus] = useState("");
  const [mine, setMine] = useState(false);
  const [kind, setKind] = useState<"" | "true" | "false">("");
  const [q, setQ] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [page, setPage] = useState(1);

  const params = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE) });
  if (status) params.set("status", status);
  if (q.trim()) params.set("q", q.trim());
  if (from) params.set("from", `${from}T00:00:00.000Z`);
  if (to) params.set("to", `${to}T23:59:59.999Z`);
  if (mine) params.set("created_by", String(user.id));
  if (kind) params.set("is_evaluation", kind);

  const runs = useQuery({
    queryKey: ["runs", params.toString()],
    queryFn: () => api<Paged<Run>>(`/runs?${params.toString()}`),
    placeholderData: keepPreviousData,
    refetchInterval: 5000,
  });
  const pages = runs.data ? Math.max(1, Math.ceil(runs.data.total / PAGE_SIZE)) : 1;
  const reset = () => setPage(1);

  return (
    <section className="space-y-3">
      <h1 className="text-2xl font-semibold">Runs</h1>
      <form className="flex flex-wrap gap-2" role="search" onSubmit={(e) => e.preventDefault()}>
        <label className="sr-only" htmlFor="runs-q">
          Search instructions
        </label>
        <input
          id="runs-q"
          className="min-w-[12rem] flex-1 rounded border px-2 py-1"
          placeholder="Search instructions and summaries"
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            reset();
          }}
        />
        <label className="sr-only" htmlFor="runs-status">
          Status
        </label>
        <select
          id="runs-status"
          className="rounded border px-2 py-1"
          value={status}
          onChange={(e) => {
            setStatus(e.target.value);
            reset();
          }}
        >
          <option value="">All statuses</option>
          {STATUSES.map((s) => (
            <option key={s} value={s}>
              {s.replace(/_/g, " ").toLowerCase()}
            </option>
          ))}
        </select>
        <label className="flex items-center gap-1 text-sm">
          From
          <input
            type="date"
            className="rounded border px-1 py-1"
            value={from}
            onChange={(e) => (setFrom(e.target.value), reset())}
          />
        </label>
        <label className="flex items-center gap-1 text-sm">
          To
          <input
            type="date"
            className="rounded border px-1 py-1"
            value={to}
            onChange={(e) => (setTo(e.target.value), reset())}
          />
        </label>
        <label className="sr-only" htmlFor="runs-kind">
          Run kind
        </label>
        <select
          id="runs-kind"
          className="rounded border px-2 py-1"
          value={kind}
          onChange={(e) => (setKind(e.target.value as "" | "true" | "false"), reset())}
        >
          <option value="">All runs</option>
          <option value="false">My tasks (no evaluation)</option>
          <option value="true">Evaluation runs</option>
        </select>
        <label className="flex items-center gap-1 text-sm">
          <input type="checkbox" checked={mine} onChange={(e) => (setMine(e.target.checked), reset())} />
          Created by me
        </label>
      </form>

      {runs.isError && <ErrorBanner message="Could not load runs." />}
      {runs.isLoading && <p>Loading…</p>}
      {runs.data && runs.data.items.length === 0 && (
        <p className="rounded border border-dashed p-6 text-center text-slate-600">
          No runs match.{" "}
          <Link className="text-blue-700 underline" to="/">
            Start a new task
          </Link>
          .
        </p>
      )}
      {runs.data && runs.data.items.length > 0 && (
        <>
          <table className="hidden w-full border-collapse bg-white text-sm md:table">
            <thead>
              <tr className="border-b text-left">
                <th className="p-2">#</th>
                <th className="p-2">Instruction</th>
                <th className="p-2">Status</th>
                <th className="p-2">Started</th>
                <th className="p-2">Duration</th>
                <th className="p-2">Actions</th>
                <th className="p-2">Retries</th>
              </tr>
            </thead>
            <tbody>
              {runs.data.items.map((r) => (
                <tr key={r.id} className="border-b hover:bg-slate-50">
                  <td className="p-2">{r.id}</td>
                  <td className="max-w-md truncate p-2">
                    <Link className="text-blue-700 underline" to={`/runs/${r.id}`} title={r.instruction}>
                      {r.instruction}
                    </Link>
                  </td>
                  <td className="p-2">
                    <RunStatusChip status={r.status} />
                  </td>
                  <td className="p-2">{r.started_at ? new Date(r.started_at).toLocaleString() : "—"}</td>
                  <td className="p-2">{duration(r)}</td>
                  <td className="p-2">{r.action_count}</td>
                  <td className="p-2">{r.retry_count}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <ul className="space-y-2 md:hidden">
            {runs.data.items.map((r) => (
              <li key={r.id} className="rounded border bg-white p-3">
                <Link className="font-medium text-blue-700 underline" to={`/runs/${r.id}`}>
                  #{r.id} {r.instruction.slice(0, 90)}
                  {r.instruction.length > 90 ? "…" : ""}
                </Link>
                <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-600">
                  <RunStatusChip status={r.status} />
                  <span>{duration(r)}</span>
                  <span>{r.action_count} actions</span>
                </div>
              </li>
            ))}
          </ul>
          <nav className="flex items-center gap-2 text-sm" aria-label="Pagination">
            <button
              className="rounded border px-2 py-1 disabled:opacity-50"
              disabled={page <= 1}
              onClick={() => setPage(page - 1)}
            >
              Previous
            </button>
            <span>
              Page {page} of {pages} · {runs.data.total} runs
            </span>
            <button
              className="rounded border px-2 py-1 disabled:opacity-50"
              disabled={page >= pages}
              onClick={() => setPage(page + 1)}
            >
              Next
            </button>
          </nav>
        </>
      )}
    </section>
  );
}
