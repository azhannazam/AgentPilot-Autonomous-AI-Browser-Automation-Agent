import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api } from "../api/client";
import { ApprovalPanel, useCountdown } from "../components/ApprovalDialog";
import { usePendingApprovals } from "../components/AppShell";
import { ErrorBanner } from "../components/ErrorBanner";
import type { Approval, Paged, User } from "../types/api";

function PendingRow({ ap }: { ap: Approval }) {
  const left = useCountdown(ap.expires_at);
  return (
    <li className="rounded border border-amber-300 bg-amber-50 p-3">
      <Link className="font-semibold text-blue-800 underline" to={`/approvals/${ap.id}`}>
        {ap.action?.description ?? `Approval #${ap.id}`}
      </Link>
      <p className="text-sm text-slate-700">
        Run #{ap.run_id} · {ap.action?.reasons.join(", ")} · expires in {Math.floor(left / 60)}:
        {String(left % 60).padStart(2, "0")}
      </p>
    </li>
  );
}

/** Approval inbox: pending first with countdown, then decided history (spec 8.2 "/approvals"). */
export function ApprovalsPage() {
  const pending = usePendingApprovals();
  const history = useQuery({
    queryKey: ["approvals", "history"],
    queryFn: () => api<Paged<Approval>>("/approvals?page_size=50"),
    refetchInterval: 10000,
  });
  const decided = (history.data?.items ?? []).filter((a) => a.status !== "PENDING");

  return (
    <section className="mx-auto max-w-3xl space-y-4">
      <h1 className="text-2xl font-semibold">Approvals</h1>
      {(pending.isError || history.isError) && <ErrorBanner message="Could not load approvals." />}
      <div>
        <h2 className="font-semibold">Waiting for a decision</h2>
        {pending.isLoading ? (
          <p>Loading…</p>
        ) : (pending.data?.items.length ?? 0) === 0 ? (
          <p className="text-sm text-slate-600">Nothing is waiting for you.</p>
        ) : (
          <ul className="space-y-2">
            {pending.data!.items.map((ap) => (
              <PendingRow key={ap.id} ap={ap} />
            ))}
          </ul>
        )}
      </div>
      <div>
        <h2 className="font-semibold">History</h2>
        {history.isLoading ? (
          <p>Loading…</p>
        ) : decided.length === 0 ? (
          <p className="text-sm text-slate-600">No decisions yet.</p>
        ) : (
          <ul className="divide-y rounded border bg-white">
            {decided.map((ap) => (
              <li key={ap.id} className="p-2 text-sm">
                <Link className="underline" to={`/approvals/${ap.id}`}>
                  {ap.action?.description ?? `#${ap.id}`}
                </Link>{" "}
                — {ap.status.toLowerCase()}
                {ap.decided_by && ` by ${ap.decided_by}`} · run #{ap.run_id}
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}

export function ApprovalPage({ user }: { user: User }) {
  const id = Number(useParams().id);
  const navigate = useNavigate();
  return (
    <section className="mx-auto max-w-2xl space-y-3">
      <Link className="text-sm underline" to="/approvals">
        ← All approvals
      </Link>
      <ApprovalPanel
        approvalId={id}
        canDecide={user.role !== "viewer"}
        onDone={() => navigate("/approvals")}
      />
    </section>
  );
}
