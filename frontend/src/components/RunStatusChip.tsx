import type { RunStatus } from "../types/api";

/** Run status with icon + text, never colour alone (spec 8.4). */
const STATUS: Record<RunStatus, { icon: string; label: string; cls: string }> = {
  QUEUED: { icon: "⏳", label: "Queued", cls: "bg-slate-100 text-slate-800" },
  PLANNING: { icon: "✎", label: "Planning", cls: "bg-blue-100 text-blue-900" },
  NEEDS_CLARIFICATION: { icon: "?", label: "Needs your answer", cls: "bg-amber-100 text-amber-900" },
  AWAITING_PLAN_APPROVAL: { icon: "☐", label: "Plan awaits review", cls: "bg-amber-100 text-amber-900" },
  RUNNING: { icon: "▶", label: "Running", cls: "bg-blue-100 text-blue-900" },
  AWAITING_APPROVAL: { icon: "✋", label: "Waiting for approval", cls: "bg-amber-100 text-amber-900" },
  PAUSED: { icon: "⏸", label: "Paused", cls: "bg-slate-200 text-slate-900" },
  SUCCEEDED: { icon: "✓", label: "Succeeded", cls: "bg-green-100 text-green-900" },
  FAILED: { icon: "✕", label: "Failed", cls: "bg-red-100 text-red-900" },
  CANCELLED: { icon: "⊘", label: "Cancelled", cls: "bg-slate-200 text-slate-900" },
};

export function RunStatusChip({ status }: { status: RunStatus }) {
  const s = STATUS[status] ?? { icon: "•", label: status, cls: "bg-slate-100 text-slate-800" };
  return (
    <span className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-xs font-medium ${s.cls}`}>
      <span aria-hidden="true">{s.icon}</span>
      {s.label}
    </span>
  );
}

const STEP_ICONS: Record<string, { icon: string; label: string }> = {
  PENDING: { icon: "○", label: "Pending" },
  RUNNING: { icon: "▶", label: "In progress" },
  SUCCEEDED: { icon: "✓", label: "Verified" },
  FAILED: { icon: "✕", label: "Failed" },
  SKIPPED: { icon: "–", label: "Skipped" },
  SUPERSEDED: { icon: "↷", label: "Replaced by a new plan" },
};

export function StepStatus({ status }: { status: string }) {
  const s = STEP_ICONS[status] ?? { icon: "•", label: status };
  return (
    <span className="inline-flex items-center gap-1 text-xs text-slate-700">
      <span aria-hidden="true">{s.icon}</span>
      {s.label}
    </span>
  );
}
