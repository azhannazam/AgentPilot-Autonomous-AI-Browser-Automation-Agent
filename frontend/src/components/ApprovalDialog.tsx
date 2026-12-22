import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api/client";
import type { Approval } from "../types/api";
import { ErrorBanner } from "./ErrorBanner";

const REASON_TEXT: Record<string, string> = {
  CREDENTIAL_ENTRY: "Enters a stored credential",
  DESTRUCTIVE_KEYWORD: "Target looks destructive (delete, remove, pay…)",
  FORM_SUBMIT: "Submits a form",
  DIALOG_ACCEPT: "Accepts a browser dialog",
  DOWNLOAD: "Downloads a file",
  MODEL_FLAGGED: "The agent marked this action as sensitive",
  FIRST_VISIT_NEW_HOST: "First visit to this website in this run",
};

export function useCountdown(expiresAt: string | undefined): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  return expiresAt ? Math.max(0, Math.round((Date.parse(expiresAt) - now) / 1000)) : 0;
}

/** Approval decision (spec 8.2 "/approvals/:id"): plain-language action, reasons, screenshot, large buttons. */
export function ApprovalPanel({
  approvalId,
  onDone,
  canDecide = true,
}: {
  approvalId: number;
  onDone?: () => void;
  /** Viewers see the request but cannot decide it; the server refuses them anyway (403). */
  canDecide?: boolean;
}) {
  const qc = useQueryClient();
  const [note, setNote] = useState("");
  const q = useQuery({
    queryKey: ["approval", approvalId],
    queryFn: () => api<Approval>(`/approvals/${approvalId}`),
  });
  const decide = useMutation({
    mutationFn: (approve: boolean) =>
      api<{ status: string }>(`/approvals/${approvalId}/${approve ? "approve" : "reject"}`, {
        method: "POST",
        body: { note: note.trim() || null },
      }),
    onSettled: async () => {
      await qc.invalidateQueries({ queryKey: ["approval", approvalId] });
      await qc.invalidateQueries({ queryKey: ["approvals"] });
      await qc.invalidateQueries({ queryKey: ["run"] });
    },
    onSuccess: () => onDone?.(),
  });
  const left = useCountdown(q.data?.expires_at);

  if (q.isLoading) return <p>Loading approval…</p>;
  if (q.isError || !q.data) return <ErrorBanner message="Could not load this approval request." />;
  const ap = q.data;
  const pending = ap.status === "PENDING" && left > 0;

  return (
    <div className="space-y-3">
      <h2 className="text-lg font-semibold">{ap.action?.description ?? "Approve action"}</h2>
      <p className="text-sm text-slate-700">
        Run #{ap.run_id}
        {ap.step && ` · step ${ap.step.step_no}: ${ap.step.description}`}
      </p>
      {ap.action && (
        <ul className="space-y-1" aria-label="Why approval is needed">
          {ap.action.reasons.map((r) => (
            <li key={r} className="text-sm">
              <span aria-hidden="true">✋ </span>
              {REASON_TEXT[r] ?? r}
            </li>
          ))}
        </ul>
      )}
      {ap.action?.reasoning && (
        <p className="text-sm italic text-slate-600">
          <span className="not-italic font-medium">Agent reasoning:</span> {ap.action.reasoning}
        </p>
      )}
      {ap.screenshot_url && (
        <img
          src={ap.screenshot_url}
          alt="Page at the time of the request; the target element is outlined"
          className="max-h-[50vh] w-full rounded border object-contain"
        />
      )}
      {pending && !canDecide ? (
        <p className="rounded bg-slate-100 p-2 text-sm">
          Waiting for an operator or admin to decide. Viewers can see requests but not decide them.
        </p>
      ) : pending ? (
        <>
          <p className="text-sm" aria-live="polite">
            Expires in {Math.floor(left / 60)}:{String(left % 60).padStart(2, "0")}
          </p>
          <label className="block text-sm">
            Note (optional)
            <input
              className="mt-1 w-full rounded border px-2 py-2"
              value={note}
              maxLength={500}
              onChange={(e) => setNote(e.target.value)}
            />
          </label>
          {decide.isError && (
            <ErrorBanner
              message={
                decide.error instanceof ApiError ? decide.error.message : "The decision could not be saved."
              }
            />
          )}
          <div className="grid grid-cols-2 gap-3">
            <button
              className="rounded bg-green-700 px-4 py-3 text-base font-semibold text-white disabled:opacity-50"
              disabled={decide.isPending}
              onClick={() => decide.mutate(true)}
            >
              ✓ Approve
            </button>
            <button
              className="rounded bg-red-700 px-4 py-3 text-base font-semibold text-white disabled:opacity-50"
              disabled={decide.isPending}
              onClick={() => decide.mutate(false)}
            >
              ✕ Reject
            </button>
          </div>
        </>
      ) : (
        <p className="rounded bg-slate-100 p-2 text-sm">
          {ap.status === "PENDING" ? "This request has expired." : `Decision: ${ap.status.toLowerCase()}`}
          {ap.decided_by && ` by ${ap.decided_by}`}
          {ap.note && ` — "${ap.note}"`}
        </p>
      )}
    </div>
  );
}

/** Modal wrapper with focus management (spec 8.4). Escape closes without deciding. */
export function ApprovalDialog({ approvalId, onClose }: { approvalId: number; onClose: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    ref.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
        return;
      }
      // Focus trap (QA finding, Phase 2): Tab cycles within the dialog.
      const root = ref.current;
      if (e.key !== "Tab" || !root) return;
      const items = Array.from(
        root.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ),
      );
      if (items.length === 0) return;
      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;
      if (e.shiftKey && (active === first || active === root)) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && (active === last || !root.contains(active))) {
        e.preventDefault();
        first.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      previous?.focus();
    };
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-40 flex items-end justify-center bg-black/40 sm:items-center">
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-label="Approval required"
        tabIndex={-1}
        className="max-h-[95vh] w-full max-w-2xl overflow-y-auto rounded-t-lg bg-white p-4 shadow-xl sm:rounded-lg"
      >
        <div className="mb-2 flex justify-between">
          <span className="text-sm font-semibold uppercase tracking-wide text-amber-800">
            Approval required
          </span>
          <button className="text-sm underline" onClick={onClose}>
            Decide later
          </button>
        </div>
        <ApprovalPanel approvalId={approvalId} onDone={onClose} />
      </div>
    </div>
  );
}
