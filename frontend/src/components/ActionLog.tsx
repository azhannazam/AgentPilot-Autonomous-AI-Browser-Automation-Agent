import type { Action } from "../types/api";

/** Human wording for an action; secrets are already masked by the server ("text_display"). */
export function actionLabel(a: Action): string {
  const target = a.target?.name ? `'${a.target.name}'` : a.target?.role ? `the ${a.target.role}` : "";
  switch (a.tool) {
    case "navigate":
      return `Open ${String(a.args.url ?? "")}`;
    case "click":
      return `Click ${target}`;
    case "click_and_download":
      return `Click ${target} and save the download`;
    case "type_text":
      return `Type "${a.args.text_display ?? ""}" into ${target}`;
    case "select_option":
      return `Choose '${String(a.args.option ?? a.args.value ?? "")}' in ${target}`;
    case "set_checked":
      return `${a.args.checked ? "Tick" : "Untick"} ${target}`;
    case "press_key":
      return `Press ${String(a.args.key ?? "")}`;
    case "scroll":
      return `Scroll ${String(a.args.direction ?? "down")}`;
    case "go_back":
      return "Go back";
    case "extract_text":
      return target ? `Read the text of ${target}` : "Read the page text";
    case "ask_user":
      return `Ask you: ${String(a.args.question ?? "")}`;
    case "handle_dialog":
      return a.args.accept ? "Accept the dialog" : "Dismiss the dialog";
    case "extract_table":
      return `Read the table${a.args.all_pages ? " (all pages)" : ""}`;
    case "save_csv":
      return `Save ${String(a.args.data_ref ?? "data")} as CSV`;
    case "summarise_data":
      return `Summarise ${String(a.args.data_ref ?? "data")}`;
    case "step_done":
      return "Mark step as done";
    case "give_up":
      return "Give up";
    default:
      return a.tool;
  }
}

const STATUS_ICON: Record<string, string> = {
  SUCCEEDED: "✓",
  FAILED: "✕",
  INVALID: "⚠",
  BLOCKED: "⛔",
  REJECTED: "✋",
  AWAITING_APPROVAL: "✋",
  EXECUTING: "▶",
  PROPOSED: "…",
};

export function ActionCard({ a }: { a: Action }) {
  const ok = a.status === "SUCCEEDED";
  return (
    <li className="rounded border bg-white p-2 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-xs text-slate-500">#{a.seq}</span>
        <span className="font-medium">{actionLabel(a)}</span>
        <span className={`ml-auto text-xs ${ok ? "text-green-800" : "text-slate-800"}`}>
          <span aria-hidden="true">{STATUS_ICON[a.status] ?? "•"} </span>
          {a.status.toLowerCase().replace("_", " ")}
          {a.duration_ms != null && ` · ${a.duration_ms} ms`}
        </span>
      </div>
      <div className="mt-1 flex flex-wrap gap-1">
        {a.attempt > 1 && <Badge>attempt {a.attempt}</Badge>}
        {a.recovery_level && <Badge>recovery {a.recovery_level.replace("_", " ").toLowerCase()}</Badge>}
        {a.is_sensitive && <Badge>needs approval: {a.sensitivity_reasons.join(", ")}</Badge>}
      </div>
      {a.reasoning && (
        <p className="mt-1 text-xs italic text-slate-600">
          <span className="not-italic font-medium">Agent reasoning:</span> {a.reasoning}
        </p>
      )}
      {a.verification.length > 0 && (
        <ul className="mt-1 space-y-0.5" aria-label="Verified checks">
          {a.verification.map((c, i) => (
            <li key={i} className={`text-xs ${c.passed ? "text-green-800" : "text-red-800"}`}>
              <span aria-hidden="true">{c.passed ? "✓" : "✕"} </span>
              Verified: {c.check.replace(/_/g, " ")} {c.passed ? "passed" : "failed"}
              {c.detail ? ` (${c.detail})` : ""}
            </li>
          ))}
        </ul>
      )}
      {a.error_type && (
        <p className="mt-1 text-xs text-red-800">
          {a.error_type}: {a.error_message}
        </p>
      )}
      <details className="mt-1 text-xs text-slate-600">
        <summary className="cursor-pointer">Raw details</summary>
        <pre className="overflow-x-auto whitespace-pre-wrap">
          {JSON.stringify({ tool: a.tool, args: a.args, target: a.target, url_after: a.url_after }, null, 1)}
        </pre>
      </details>
    </li>
  );
}

function Badge({ children }: { children: React.ReactNode }) {
  return <span className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-800">{children}</span>;
}

export function ActionLog({ actions, loading = false }: { actions: Action[]; loading?: boolean }) {
  if (loading) return <p className="text-sm text-slate-600">Loading actions…</p>;
  if (actions.length === 0) return <p className="text-sm text-slate-600">No actions yet.</p>;
  return (
    <ol className="space-y-2" aria-label="Action log">
      {[...actions].reverse().map((a) => (
        <ActionCard key={a.id} a={a} />
      ))}
    </ol>
  );
}
