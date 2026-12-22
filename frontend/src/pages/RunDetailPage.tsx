import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, ApiError } from "../api/client";
import { ActionLog } from "../components/ActionLog";
import { ApprovalDialog } from "../components/ApprovalDialog";
import { ErrorBanner } from "../components/ErrorBanner";
import { PlanTimeline } from "../components/PlanTimeline";
import { RunStatusChip } from "../components/RunStatusChip";
import {
  ArtifactList,
  BrowserView,
  elapsedSeconds,
  formatDuration,
  LimitMeter,
} from "../components/RunWidgets";
import { useRunEvents } from "../hooks/useRunEvents";
import type { Action, Artifact, Paged, Plan, RunDetail, User } from "../types/api";
import { TERMINAL } from "../types/api";

type Tab = "plan" | "log" | "browser";

export function RunDetailPage({ user }: { user: User }) {
  const runId = Number(useParams().id);
  const qc = useQueryClient();
  const navigate = useNavigate();
  const canControl = user.role !== "viewer";

  const run = useQuery({
    queryKey: ["run", runId],
    queryFn: () => api<RunDetail>(`/runs/${runId}`),
    refetchInterval: (q) => (q.state.data && TERMINAL.includes(q.state.data.status) ? false : 5000),
  });
  const terminal = run.data ? TERMINAL.includes(run.data.status) : false;
  const plans = useQuery({
    queryKey: ["run", runId, "plans"],
    queryFn: () => api<Plan[]>(`/runs/${runId}/plan`),
    enabled: !!run.data,
  });
  const actions = useQuery({
    queryKey: ["actions", runId],
    queryFn: () => api<Paged<Action>>(`/runs/${runId}/actions?page_size=200`),
    enabled: !!run.data,
  });
  const artifacts = useQuery({
    queryKey: ["artifacts", runId],
    queryFn: () => api<Artifact[]>(`/runs/${runId}/artifacts`),
    enabled: !!run.data,
  });
  const { connected } = useRunEvents(runId, !!run.data && !terminal);

  const [tab, setTab] = useState<Tab>("plan");
  const [dismissed, setDismissed] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (terminal) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [terminal]);

  const control = useMutation({
    mutationFn: (path: string) =>
      api<{ id: number; status?: string }>(`/runs/${runId}/${path}`, { method: "POST" }),
    onSuccess: (res, path) => {
      if (path === "rerun") navigate(`/runs/${res.id}`);
      void qc.invalidateQueries({ queryKey: ["run", runId] });
    },
  });

  if (run.isLoading) return <p>Loading run…</p>;
  if (run.isError || !run.data)
    return (
      <ErrorBanner
        message={
          run.error instanceof ApiError && run.error.status === 404
            ? "Run not found."
            : "Could not load the run."
        }
      />
    );
  const r = run.data;
  const acts = actions.data?.items ?? [];
  const arts = artifacts.data ?? [];
  const shots = arts.filter((a) => a.kind.endsWith("SCREENSHOT"));
  const lastUrl = [...acts].reverse().find((a) => a.url_after)?.url_after ?? r.start_url;
  const pendingId = r.pending_approval?.id ?? null;
  const showDialog = canControl && pendingId !== null && pendingId !== dismissed;
  const paused = r.status === "PAUSED";

  return (
    <section className="space-y-4">
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-xl font-semibold">Run #{r.id}</h1>
          <span data-testid="run-status">
            <RunStatusChip status={r.status} />
          </span>
          {!terminal && (
            <span className="text-xs text-slate-600" aria-live="polite">
              {connected ? "● live" : "○ reconnecting…"}
            </span>
          )}
          {r.parent_run_id && (
            <Link className="text-xs text-blue-700 underline" to={`/runs/${r.parent_run_id}`}>
              re-run of #{r.parent_run_id}
            </Link>
          )}
        </div>
        <p className="whitespace-pre-wrap text-slate-800">{r.instruction}</p>
        <div className="flex flex-wrap items-center gap-4 rounded border bg-white p-2">
          <LimitMeter label="Actions" used={r.action_count} limit={r.limits.max_actions_per_run} />
          <LimitMeter label="LLM calls" used={r.llm_call_count} limit={r.limits.max_llm_calls_per_run} />
          <span className="text-sm">
            Elapsed {formatDuration(elapsedSeconds(r, now))} / limit{" "}
            {formatDuration(r.limits.max_run_seconds)}
            <span className="block text-xs text-slate-500">time waiting for you is not counted</span>
          </span>
          <span className="text-sm">
            Retries {r.retry_count} · Replans {r.replan_count}
          </span>
        </div>
        {canControl && (
          <div className="flex flex-wrap gap-2">
            {!terminal && !paused && (
              <button className="rounded border px-3 py-2" onClick={() => control.mutate("pause")}>
                ⏸ Pause
              </button>
            )}
            {!terminal && paused && (
              <button className="rounded border px-3 py-2" onClick={() => control.mutate("resume")}>
                ▶ Resume
              </button>
            )}
            {!terminal && (
              <button
                className="rounded border border-red-700 px-3 py-2 text-red-800"
                onClick={() => window.confirm("Cancel this run?") && control.mutate("cancel")}
              >
                ⊘ Cancel
              </button>
            )}
            {terminal && (
              <>
                <Link className="rounded border px-3 py-2" to={`/runs/${r.id}/report`}>
                  View report
                </Link>
                <button className="rounded border px-3 py-2" onClick={() => control.mutate("rerun")}>
                  ↻ Run again
                </button>
              </>
            )}
          </div>
        )}
        {control.isError && (
          <ErrorBanner
            message={control.error instanceof ApiError ? control.error.message : "Request failed."}
          />
        )}
        {r.status === "QUEUED" && (
          <p role="status" className="text-sm">
            Waiting in the queue{r.queue_position > 0 ? ` behind ${r.queue_position} other run(s)` : ""}.
          </p>
        )}
        {r.status === "NEEDS_CLARIFICATION" && canControl && (
          <ClarificationForm runId={r.id} question={r.question} />
        )}
        {r.status === "AWAITING_PLAN_APPROVAL" && canControl && plans.data && (
          <PlanReview runId={r.id} plan={plans.data.find((p) => p.is_current) ?? null} />
        )}
        {terminal && (
          <div
            className={`rounded border p-3 ${r.status === "SUCCEEDED" ? "border-green-300 bg-green-50" : "border-slate-300 bg-white"}`}
          >
            <h2 className="font-semibold">Outcome</h2>
            <p className="whitespace-pre-wrap text-sm">{r.outcome_summary ?? "No outcome summary."}</p>
            {r.failure_code && (
              <p className="mt-1 text-sm text-red-800">
                <span aria-hidden="true">✕ </span>
                {r.failure_code}: {r.failure_message}
              </p>
            )}
            <div className="mt-2">
              <ArtifactList artifacts={arts} loading={artifacts.isLoading} />
            </div>
          </div>
        )}
      </div>

      <div
        role="tablist"
        aria-label="Run views"
        className="grid grid-cols-3 rounded border bg-white lg:hidden"
      >
        {(["plan", "log", "browser"] as Tab[]).map((t) => (
          <button
            key={t}
            role="tab"
            aria-selected={tab === t}
            className={`py-2 text-sm capitalize ${tab === t ? "bg-slate-200 font-semibold" : ""}`}
            onClick={() => setTab(t)}
          >
            {t}
          </button>
        ))}
      </div>
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)_minmax(0,1.2fr)]">
        <div className={`${tab === "plan" ? "" : "hidden"} lg:block`}>
          <h2 className="mb-2 font-semibold">Plan</h2>
          <PlanTimeline plans={plans.data ?? []} />
        </div>
        <div className={`${tab === "log" ? "" : "hidden"} lg:block`}>
          <h2 className="mb-2 font-semibold">Action log</h2>
          <ActionLog actions={acts} loading={actions.isLoading} />
        </div>
        <div className={`${tab === "browser" ? "" : "hidden"} lg:block`}>
          <h2 className="mb-2 font-semibold">Browser</h2>
          <BrowserView runId={r.id} shotKey={shots.length} url={lastUrl} />
        </div>
      </div>

      {showDialog && pendingId !== null && (
        <ApprovalDialog approvalId={pendingId} onClose={() => setDismissed(pendingId)} />
      )}
    </section>
  );
}

function ClarificationForm({ runId, question }: { runId: number; question: string | null }) {
  const qc = useQueryClient();
  const [answer, setAnswer] = useState("");
  const send = useMutation({
    mutationFn: () =>
      api(`/runs/${runId}/clarification`, { method: "POST", body: { answer: answer.trim() } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["run", runId] }),
  });
  return (
    <form
      className="space-y-2 rounded border border-amber-300 bg-amber-50 p-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (answer.trim()) send.mutate();
      }}
    >
      <label htmlFor="clarify" className="block font-semibold">
        The agent needs an answer: {question}
      </label>
      <input
        id="clarify"
        className="w-full rounded border px-2 py-2"
        value={answer}
        maxLength={500}
        onChange={(e) => setAnswer(e.target.value)}
      />
      {send.isError && <ErrorBanner message="The answer could not be sent." />}
      <button
        className="rounded bg-blue-700 px-3 py-2 text-white"
        disabled={!answer.trim() || send.isPending}
      >
        Send answer
      </button>
    </form>
  );
}

function PlanReview({ runId, plan }: { runId: number; plan: Plan | null }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [steps, setSteps] = useState(() =>
    (plan?.steps ?? []).map((s) => ({ description: s.description, success_criteria: s.success_criteria })),
  );
  const act = useMutation({
    mutationFn: (kind: "approve" | "reject" | "edit") =>
      kind === "edit"
        ? api(`/runs/${runId}/plan`, { method: "PUT", body: { steps } })
        : api(`/runs/${runId}/plan/${kind}`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["run", runId] }),
  });
  const update = (i: number, key: "description" | "success_criteria", v: string) =>
    setSteps(steps.map((s, j) => (j === i ? { ...s, [key]: v } : s)));

  return (
    <div className="space-y-2 rounded border border-amber-300 bg-amber-50 p-3">
      <h2 className="font-semibold">Review the plan before the agent starts</h2>
      {editing && (
        <ol className="space-y-2">
          {steps.map((s, i) => (
            <li key={i} className="space-y-1 rounded border bg-white p-2">
              <label className="block text-xs">
                Step {i + 1}
                <input
                  className="mt-0.5 w-full rounded border px-2 py-1 text-sm"
                  value={s.description}
                  maxLength={300}
                  onChange={(e) => update(i, "description", e.target.value)}
                />
              </label>
              <label className="block text-xs">
                Success criteria
                <input
                  className="mt-0.5 w-full rounded border px-2 py-1 text-sm"
                  value={s.success_criteria}
                  maxLength={300}
                  onChange={(e) => update(i, "success_criteria", e.target.value)}
                />
              </label>
              <button
                type="button"
                className="text-xs text-red-800 underline"
                onClick={() => setSteps(steps.filter((_, j) => j !== i))}
              >
                Remove step
              </button>
            </li>
          ))}
        </ol>
      )}
      {act.isError && (
        <ErrorBanner message={act.error instanceof ApiError ? act.error.message : "Request failed."} />
      )}
      <div className="flex flex-wrap gap-2">
        {editing ? (
          <>
            <button
              className="rounded bg-green-700 px-3 py-2 text-white"
              disabled={
                steps.length === 0 || steps.some((s) => !s.description.trim() || !s.success_criteria.trim())
              }
              onClick={() => act.mutate("edit")}
            >
              Save and approve
            </button>
            {steps.length < 12 && (
              <button
                className="rounded border px-3 py-2"
                onClick={() => setSteps([...steps, { description: "", success_criteria: "" }])}
              >
                Add step
              </button>
            )}
          </>
        ) : (
          <>
            <button
              className="rounded bg-green-700 px-3 py-2 text-white"
              onClick={() => act.mutate("approve")}
            >
              ✓ Approve plan
            </button>
            <button className="rounded border px-3 py-2" onClick={() => setEditing(true)}>
              Edit steps
            </button>
          </>
        )}
        <button
          className="rounded border border-red-700 px-3 py-2 text-red-800"
          onClick={() => act.mutate("reject")}
        >
          ✕ Reject
        </button>
      </div>
    </div>
  );
}
