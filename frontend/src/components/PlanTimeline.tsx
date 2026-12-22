import { useState } from "react";
import type { Plan } from "../types/api";
import { StepStatus } from "./RunStatusChip";

/** Plan steps with status, current step highlighted, version switcher (spec 8.2 "Run detail"). */
export function PlanTimeline({ plans }: { plans: Plan[] }) {
  const current = plans.find((p) => p.is_current) ?? plans[plans.length - 1];
  const [version, setVersion] = useState<number | null>(null);
  const shown = plans.find((p) => p.version === version) ?? current;
  if (!shown) return <p className="text-sm text-slate-600">The agent is still planning…</p>;

  return (
    <div className="space-y-2">
      {plans.length > 1 && (
        <label className="flex items-center gap-2 text-sm">
          Plan version
          <select
            className="rounded border px-2 py-1"
            value={shown.version}
            onChange={(e) => setVersion(Number(e.target.value))}
          >
            {plans.map((p) => (
              <option key={p.version} value={p.version}>
                v{p.version} ·{" "}
                {p.reason === "INITIAL" ? "initial" : p.reason === "REPLAN" ? "replan" : "edited"}
                {p.is_current ? " (current)" : ""}
              </option>
            ))}
          </select>
        </label>
      )}
      {shown.reason_detail && <p className="text-xs text-slate-600">Reason: {shown.reason_detail}</p>}
      <ol className="space-y-2">
        {shown.steps.map((st) => (
          <li
            key={st.id}
            aria-current={st.status === "RUNNING" ? "step" : undefined}
            className={`rounded border p-2 ${st.status === "RUNNING" ? "border-blue-500 bg-blue-50" : "bg-white"}`}
          >
            <div className="flex items-start justify-between gap-2">
              <span className="font-medium">
                {st.step_no}. {st.description}
              </span>
              <StepStatus status={st.status} />
            </div>
            <p className="text-xs text-slate-600">Success: {st.success_criteria}</p>
            {st.result_note && <p className="text-xs text-slate-700">Result: {st.result_note}</p>}
          </li>
        ))}
      </ol>
    </div>
  );
}
