import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { api } from "../api/client";
import { ErrorBanner } from "../components/ErrorBanner";

interface ReportJson {
  run: { id: number; instruction: string; status: string; model: string; duration_s: number | null };
  outcome_summary: string | null;
  failure: { code: string; message: string | null } | null;
  computed_facts: Record<string, unknown> | null;
  steps: {
    step_no: number;
    description: string;
    status: string;
    actions: { seq: number; description: string; status: string; error_type: string | null }[];
  }[];
  recoveries: { seq: number | null; level: string; error_type: string | null; resolved: boolean }[];
  approvals: {
    seq: number | null;
    description: string | null;
    reasons: string[];
    status: string;
    decided_by: string | null;
  }[];
  artifacts: { id: number; name: string; kind: string; rows: number | null; download_url: string }[];
  usage: { actions: number; llm_calls: number; retries: number; replans: number };
}

/** Rendered execution report with downloads (spec 8.2 "/runs/:id/report"). */
export function ReportPage() {
  const runId = Number(useParams().id);
  const rep = useQuery({
    queryKey: ["report", runId],
    queryFn: () => api<ReportJson>(`/runs/${runId}/report?format=json`),
  });
  if (rep.isLoading) return <p>Loading report…</p>;
  if (rep.isError || !rep.data) return <ErrorBanner message="The report is not available." />;
  const r = rep.data;
  const base = `/api/v1/runs/${runId}/report`;

  return (
    <article className="mx-auto max-w-4xl space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="mr-auto text-xl font-semibold">Report — run #{runId}</h1>
        <a className="rounded border px-2 py-1 text-sm" href={`${base}?format=md&download=true`}>
          ⬇ Markdown
        </a>
        <a className="rounded border px-2 py-1 text-sm" href={`${base}?format=html&download=true`}>
          ⬇ HTML
        </a>
        <a className="rounded border px-2 py-1 text-sm" href={`${base}?format=json&download=true`}>
          ⬇ JSON
        </a>
        <Link className="rounded border px-2 py-1 text-sm" to={`/runs/${runId}`}>
          Back to run
        </Link>
      </div>
      <section className="rounded border bg-white p-3">
        <p className="text-sm text-slate-600">{r.run.instruction}</p>
        <p className="mt-1">
          <strong>{r.run.status}</strong>
          {r.failure && ` — ${r.failure.code}: ${r.failure.message ?? ""}`} · model {r.run.model}
          {r.run.duration_s != null && ` · ${r.run.duration_s} s`}
        </p>
        <p className="mt-2 whitespace-pre-wrap">{r.outcome_summary ?? "No outcome summary."}</p>
        {r.computed_facts && (
          <div className="mt-2">
            <h2 className="text-sm font-semibold">Verified: computed by code, not by the model</h2>
            <ul className="text-sm">
              {Object.entries(r.computed_facts).map(([k, v]) => (
                <li key={k}>
                  <code>{k}</code>: {String(v)}
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>
      <section>
        <h2 className="font-semibold">Steps</h2>
        <ol className="space-y-2">
          {r.steps.map((s, i) => (
            <li key={i} className="rounded border bg-white p-2 text-sm">
              <p className="font-medium">
                {s.step_no}. {s.description} — {s.status}
              </p>
              <ul className="ml-4 list-disc">
                {s.actions.map((a) => (
                  <li key={a.seq}>
                    #{a.seq} {a.description} — {a.status.toLowerCase()}
                    {a.error_type && ` (${a.error_type})`}
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ol>
      </section>
      <section className="grid gap-4 md:grid-cols-2">
        <div>
          <h2 className="font-semibold">Approvals</h2>
          {r.approvals.length === 0 ? (
            <p className="text-sm">None.</p>
          ) : (
            <ul className="text-sm">
              {r.approvals.map((a, i) => (
                <li key={i}>
                  #{a.seq} {a.description} — {a.status.toLowerCase()}
                  {a.decided_by && ` by ${a.decided_by}`} ({a.reasons.join(", ")})
                </li>
              ))}
            </ul>
          )}
        </div>
        <div>
          <h2 className="font-semibold">Recoveries</h2>
          {r.recoveries.length === 0 ? (
            <p className="text-sm">None.</p>
          ) : (
            <ul className="text-sm">
              {r.recoveries.map((x, i) => (
                <li key={i}>
                  {x.seq != null && `#${x.seq} `}
                  {x.level} after {x.error_type} — {x.resolved ? "resolved" : "not resolved"}
                </li>
              ))}
            </ul>
          )}
        </div>
      </section>
      <section>
        <h2 className="font-semibold">Files</h2>
        {r.artifacts.length === 0 ? (
          <p className="text-sm">None.</p>
        ) : (
          <ul className="text-sm">
            {r.artifacts.map((a) => (
              <li key={a.id}>
                <a className="text-blue-700 underline" href={a.download_url} download>
                  ⬇ {a.name}
                </a>{" "}
                {a.rows != null && `(${a.rows} rows)`}
              </li>
            ))}
          </ul>
        )}
      </section>
      <p className="text-sm text-slate-600">
        Usage: {r.usage.actions} actions · {r.usage.llm_calls} LLM calls · {r.usage.retries} retries ·{" "}
        {r.usage.replans} replans
      </p>
    </article>
  );
}
