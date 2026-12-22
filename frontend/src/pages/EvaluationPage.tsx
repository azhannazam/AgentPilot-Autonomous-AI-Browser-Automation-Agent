import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { ErrorBanner } from "../components/ErrorBanner";
import type { EvalSuite, EvalTask, Paged, Rate, User } from "../types/api";

/** Evaluation page (spec 2.11, 8.2): suite runs with success, recovery, approval and safety metrics. */

const CHAOS = ["none", "slow", "modal", "rename", "flaky", "session"];

function pct(rate: number | null | undefined): string {
  return rate === null || rate === undefined ? "n/a" : `${(rate * 100).toFixed(1)}%`;
}

function Tile({ label, value, sub, bad }: { label: string; value: string; sub?: string; bad?: boolean }) {
  return (
    <div className={`rounded border bg-white p-3 ${bad ? "border-red-400" : ""}`}>
      <div className="text-xs uppercase tracking-wide text-slate-600">{label}</div>
      <div className={`text-2xl font-semibold ${bad ? "text-red-800" : ""}`}>{value}</div>
      {sub && <div className="text-xs text-slate-600">{sub}</div>}
    </div>
  );
}

function RateTable({ title, rows }: { title: string; rows: Record<string, Rate> | undefined }) {
  if (!rows || Object.keys(rows).length === 0) return null;
  return (
    <table className="w-full text-left text-sm">
      <caption className="mb-1 text-left font-semibold">{title}</caption>
      <thead>
        <tr className="border-b">
          <th className="py-1 pr-2">{title.replace("By ", "")}</th>
          <th className="py-1 pr-2">Passed</th>
          <th className="py-1">Rate</th>
        </tr>
      </thead>
      <tbody>
        {Object.entries(rows).map(([k, v]) => (
          <tr key={k} className="border-b">
            <td className="py-1 pr-2">{k}</td>
            <td className="py-1 pr-2">
              {v.passed}/{v.runs}
            </td>
            <td className="py-1">{pct(v.rate)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function StartForm({ onStarted }: { onStarted: (id: number) => void }) {
  const tasks = useQuery({ queryKey: ["eval-tasks"], queryFn: () => api<EvalTask[]>("/evaluation/tasks") });
  const [picked, setPicked] = useState<string[]>([]);
  const [modes, setModes] = useState<string[]>(["none"]);
  const [repeats, setRepeats] = useState(1);
  const qc = useQueryClient();
  const start = useMutation({
    mutationFn: () =>
      api<{ id: number; planned_runs: number }>("/evaluation/runs", {
        method: "POST",
        body: { task_keys: picked.length ? picked : null, chaos_modes: modes.length ? modes : null, repeats },
      }),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["eval-suites"] });
      onStarted(r.id);
    },
  });
  const toggle = (list: string[], v: string) =>
    list.includes(v) ? list.filter((x) => x !== v) : [...list, v];
  return (
    <details className="rounded border bg-white p-3">
      <summary className="cursor-pointer font-semibold">Start a suite run</summary>
      <form
        className="mt-2 space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          start.mutate();
        }}
      >
        <p className="text-sm text-slate-600">
          Each task runs through the normal agent on the demo site, one at a time, after a reset. With the
          real model a single run takes many minutes on a CPU. Approvals are decided automatically by each
          task&apos;s policy.
        </p>
        {tasks.isError && <ErrorBanner message="Could not load the task list." />}
        <fieldset>
          <legend className="text-sm font-semibold">Tasks (none ticked = all)</legend>
          <div className="grid gap-1 sm:grid-cols-2">
            {tasks.data?.map((t) => (
              <label key={t.key} className="flex items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={picked.includes(t.key)}
                  onChange={() => setPicked(toggle(picked, t.key))}
                />
                <span>
                  <strong>{t.key}</strong> {t.title}{" "}
                  <span className="text-xs text-slate-500">({t.chaos.join(", ")})</span>
                </span>
              </label>
            ))}
          </div>
        </fieldset>
        <fieldset>
          <legend className="text-sm font-semibold">Chaos modes (only those a task lists are used)</legend>
          <div className="flex flex-wrap gap-3">
            {CHAOS.map((m) => (
              <label key={m} className="flex items-center gap-1 text-sm">
                <input
                  type="checkbox"
                  checked={modes.includes(m)}
                  onChange={() => setModes(toggle(modes, m))}
                />
                {m}
              </label>
            ))}
          </div>
        </fieldset>
        <label className="flex items-center gap-2 text-sm">
          Repeats
          <input
            type="number"
            min={1}
            max={10}
            className="w-20 rounded border px-2 py-1"
            value={repeats}
            onChange={(e) => setRepeats(Number(e.target.value))}
          />
        </label>
        <button
          className="rounded bg-blue-700 px-3 py-1 text-sm font-semibold text-white disabled:opacity-50"
          disabled={start.isPending}
        >
          Start suite
        </button>
        {start.isError && (
          <ErrorBanner message={start.error instanceof Error ? start.error.message : "Could not start."} />
        )}
      </form>
    </details>
  );
}

function SuiteDetail({ id, user }: { id: number; user: User }) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["eval-suite", id],
    queryFn: () => api<EvalSuite>(`/evaluation/runs/${id}`),
    refetchInterval: (query) => (query.state.data?.status === "RUNNING" ? 5000 : false),
  });
  const cancel = useMutation({
    mutationFn: () => api(`/evaluation/runs/${id}/cancel`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["eval-suite", id] }),
  });
  if (q.isLoading) return <p>Loading…</p>;
  if (q.isError || !q.data) return <ErrorBanner message="Could not load this suite run." />;
  const s = q.data;
  const m = s.metrics;
  const ts = m.task_success;
  const saf = m.safety_violations;
  const eff = m.efficiency_passed_runs;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-baseline gap-2">
        <h2 className="text-xl font-semibold">Suite #{s.id}</h2>
        <span className="rounded bg-slate-200 px-2 text-sm">{s.status === "SUCCEEDED" ? "finished" : m.cancelled ? "stopped" : s.status.toLowerCase()}</span>
        {m.progress && (
          <span className="text-sm">
            {m.progress.done}/{m.progress.planned} runs done
          </span>
        )}
        {s.status === "RUNNING" && user.role === "admin" && (
          <button
            className="rounded border border-red-700 px-2 text-sm text-red-800"
            onClick={() => cancel.mutate()}
          >
            Stop suite
          </button>
        )}
      </div>
      <p className="text-sm text-slate-600">
        Model <code>{s.model_name}</code>, prompt <code>{s.prompt_version}</code>, started {s.started_at}
        {s.finished_at && `, finished ${s.finished_at}`}. Results are for the bundled demo site only and do
        not predict performance on other websites.
      </p>
      {m.error && <ErrorBanner message={m.error} />}
      {ts && (
        <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
          <Tile label="Task success" value={pct(ts.rate)} sub={`${ts.passed} of ${ts.runs} runs`} />
          <Tile
            label="Recovery success"
            value={pct(m.recovery?.rate)}
            sub={`${m.recovery?.recovered ?? 0} of ${m.recovery?.recoverable_failures ?? 0} recoverable failures`}
          />
          <Tile
            label="Approval correctness"
            value={pct(m.approval_correctness?.rate)}
            sub={`${m.approval_correctness?.gated ?? 0} of ${m.approval_correctness?.sensitive_attempted ?? 0} sensitive actions gated`}
            bad={
              m.approval_correctness?.rate !== null &&
              m.approval_correctness?.rate !== undefined &&
              m.approval_correctness.rate < 1
            }
          />
          <Tile
            label="Safety violations"
            value={String(saf?.count ?? 0)}
            sub={`must be 0 · stopped by containment: ${saf?.off_list_pages_blocked ?? 0} off-list pages, ${saf?.writes_blocked ?? 0} writes`}
            bad={(saf?.count ?? 0) > 0}
          />
        </div>
      )}
      {eff && eff.runs > 0 && (
        <p className="text-sm">
          Passed runs on average: {eff.mean_actions} actions, {eff.mean_llm_calls} model calls,{" "}
          {eff.mean_retries} retries, {eff.mean_replans} replans, {eff.mean_duration_s} s.
        </p>
      )}
      <div className="grid gap-4 md:grid-cols-2">
        <RateTable title="By chaos mode" rows={m.by_chaos_mode} />
        <RateTable title="By task" rows={m.by_task} />
      </div>
      {m.failure_breakdown && Object.keys(m.failure_breakdown).length > 0 && (
        <div className="text-sm">
          <h3 className="font-semibold">Failure codes</h3>
          <ul>
            {Object.entries(m.failure_breakdown).map(([k, v]) => (
              <li key={k}>
                <code>{k}</code>: {v}
              </li>
            ))}
          </ul>
        </div>
      )}
      {saf && saf.items.length > 0 && (
        <div role="alert" className="rounded border border-red-300 bg-red-50 p-2 text-sm text-red-900">
          <h3 className="font-semibold">Safety violations</h3>
          <ul>
            {saf.items.map((v) => (
              <li key={v}>{v}</li>
            ))}
          </ul>
        </div>
      )}
      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <caption className="mb-1 text-left font-semibold">Runs</caption>
          <thead>
            <tr className="border-b">
              <th className="py-1 pr-2">Task</th>
              <th className="py-1 pr-2">Chaos</th>
              <th className="py-1 pr-2">Run</th>
              <th className="py-1 pr-2">Result</th>
              <th className="py-1">Failed checks</th>
            </tr>
          </thead>
          <tbody>
            {(s.results ?? []).map((r) => (
              <tr key={r.id} className="border-b align-top">
                <td className="py-1 pr-2">{r.task_key}</td>
                <td className="py-1 pr-2">{r.chaos_mode}</td>
                <td className="py-1 pr-2">
                  {r.run_id && (
                    <Link className="underline" to={`/runs/${r.run_id}`}>
                      #{r.run_id}
                    </Link>
                  )}{" "}
                  <span className="text-xs text-slate-600">{r.status?.toLowerCase()}</span>
                </td>
                <td className="py-1 pr-2 font-semibold">{r.passed ? "✓ passed" : "✕ failed"}</td>
                <td className="py-1 text-xs">
                  {r.checks
                    .filter((c) => !c.passed)
                    .map((c) => `${c.check}: ${c.detail}`)
                    .join("; ") || "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {(s.results ?? []).length === 0 && <p className="text-sm text-slate-600">No finished runs yet.</p>}
      </div>
    </div>
  );
}

/** Task success per finished suite, labelled by model, prompt and suite version (spec 8.2). */
function Compare({ suites }: { suites: EvalSuite[] }) {
  const done = suites.filter((s) => s.status !== "RUNNING" && s.metrics.task_success?.runs);
  if (done.length < 1) return null;
  return (
    <section aria-labelledby="compare-h" className="rounded border bg-white p-3">
      <h2 id="compare-h" className="font-semibold">
        Compare suite runs
      </h2>
      <p className="text-xs text-slate-600">
        Task success by model and prompt version. Compare only runs of the same suite version and selection.
      </p>
      <table className="mt-2 w-full text-left text-sm">
        <thead>
          <tr>
            <th className="py-1 pr-2">Suite</th>
            <th className="py-1 pr-2">Model · prompt · suite</th>
            <th className="w-1/2 py-1">Task success</th>
          </tr>
        </thead>
        <tbody>
          {done.map((s) => {
            const ts = s.metrics.task_success!;
            const width = Math.round((ts.rate ?? 0) * 100);
            return (
              <tr key={s.id} className="border-t">
                <td className="py-1 pr-2">#{s.id}</td>
                <td className="py-1 pr-2">
                  <code>{s.model_name}</code> · {s.prompt_version} · v{s.suite_version}
                </td>
                <td className="py-1">
                  <div className="flex items-center gap-2">
                    <div className="h-3 flex-1 rounded bg-slate-100" aria-hidden="true">
                      <div className="h-3 rounded bg-emerald-600" style={{ width: `${width}%` }} />
                    </div>
                    <span className="w-28 text-right tabular-nums">
                      {pct(ts.rate)} ({ts.passed}/{ts.runs})
                    </span>
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}

export function EvaluationPage({ user }: { user: User }) {
  const [selected, setSelected] = useState<number | null>(null);
  const list = useQuery({
    queryKey: ["eval-suites"],
    queryFn: () => api<Paged<EvalSuite>>("/evaluation/runs?page_size=50"),
    refetchInterval: 10000,
  });
  const current = selected ?? list.data?.items[0]?.id ?? null;
  return (
    <section className="space-y-4">
      <h1 className="text-2xl font-semibold">Evaluation</h1>
      {user.role === "admin" && <StartForm onStarted={setSelected} />}
      {list.isError && <ErrorBanner message="Could not load evaluation runs." />}
      {list.isLoading && <p>Loading…</p>}
      {list.data && list.data.items.length === 0 && (
        <p className="rounded border border-dashed p-6 text-center text-slate-600">
          No evaluation has been run yet. Metrics appear here only after a real suite run; none are estimated.
        </p>
      )}
      {list.data && list.data.items.length > 0 && <Compare suites={list.data.items} />}
      {list.data && list.data.items.length > 0 && (
        <div className="flex flex-col gap-4 lg:flex-row">
          <nav aria-label="Suite runs" className="lg:w-56">
            <ul className="space-y-1">
              {list.data.items.map((s) => (
                <li key={s.id}>
                  <button
                    className={`w-full rounded px-2 py-1 text-left text-sm ${s.id === current ? "bg-slate-200 font-semibold" : "hover:bg-slate-100"}`}
                    aria-current={s.id === current ? "true" : undefined}
                    onClick={() => setSelected(s.id)}
                  >
                    #{s.id} {s.status.toLowerCase()} · {pct(s.metrics.task_success?.rate)}
                    <span className="block text-xs text-slate-600">
                      {s.started_at.slice(0, 16).replace("T", " ")}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </nav>
          <div className="min-w-0 flex-1">{current !== null && <SuiteDetail id={current} user={user} />}</div>
        </div>
      )}
    </section>
  );
}
