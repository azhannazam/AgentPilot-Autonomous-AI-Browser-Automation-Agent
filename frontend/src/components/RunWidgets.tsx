import type { Artifact, RunDetail } from "../types/api";

/** Latest screenshot with URL; the cache key changes whenever a new screenshot artifact appears. */
export function BrowserView({ runId, shotKey, url }: { runId: number; shotKey: number; url: string | null }) {
  return (
    <figure className="space-y-1">
      {url && <figcaption className="truncate font-mono text-xs text-slate-600">{url}</figcaption>}
      {shotKey > 0 ? (
        <img
          src={`/api/v1/runs/${runId}/screenshot/latest?k=${shotKey}`}
          alt="Latest page screenshot from the agent's browser"
          className="w-full rounded border"
        />
      ) : (
        <p className="rounded border border-dashed p-6 text-center text-sm text-slate-500">
          No screenshot yet.
        </p>
      )}
    </figure>
  );
}

export function LimitMeter({ label, used, limit }: { label: string; used: number; limit: number }) {
  const pct = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  return (
    <div className="min-w-[8rem] flex-1">
      <div className="flex justify-between text-xs">
        <span>{label}</span>
        <span>
          {used} / {limit}
        </span>
      </div>
      <div
        className="h-1.5 rounded bg-slate-200"
        role="meter"
        aria-label={label}
        aria-valuenow={used}
        aria-valuemin={0}
        aria-valuemax={limit}
      >
        <div
          className={`h-1.5 rounded ${pct >= 90 ? "bg-red-600" : "bg-blue-600"}`}
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  );
}

export function elapsedSeconds(run: RunDetail, now: number): number {
  if (!run.started_at) return 0;
  const end = run.finished_at ? Date.parse(run.finished_at) : now;
  return Math.max(0, Math.round((end - Date.parse(run.started_at)) / 1000));
}

export function formatDuration(s: number): string {
  const m = Math.floor(s / 60);
  return m > 0 ? `${m} min ${s % 60} s` : `${s} s`;
}

const USER_KINDS = new Set(["CSV", "DOWNLOAD", "REPORT_MD", "REPORT_HTML", "REPORT_JSON"]);

export function ArtifactList({ artifacts, loading = false }: { artifacts: Artifact[]; loading?: boolean }) {
  const files = artifacts.filter((a) => USER_KINDS.has(a.kind));
  if (loading) return <p className="text-sm text-slate-600">Loading files…</p>;
  if (files.length === 0) return <p className="text-sm text-slate-600">No files yet.</p>;
  return (
    <ul className="space-y-1" aria-label="Files produced">
      {files.map((a) => (
        <li key={a.id} className="flex flex-wrap items-center gap-2 text-sm">
          <a className="text-blue-700 underline" href={a.download_url} download>
            ⬇ {a.name}
          </a>
          <span className="text-xs text-slate-600">
            {a.kind.replace("_", " ").toLowerCase()}
            {a.rows != null && ` · ${a.rows} rows`} · {(a.size_bytes / 1024).toFixed(1)} KB
          </span>
        </li>
      ))}
    </ul>
  );
}
