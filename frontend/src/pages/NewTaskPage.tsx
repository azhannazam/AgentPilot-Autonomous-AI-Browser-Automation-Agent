import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, ApiError } from "../api/client";
import { ErrorBanner } from "../components/ErrorBanner";
import { checkStartUrl } from "../lib/allowlist";
import type { AllowedDomain, CredentialName, Health, Paged, Run, User } from "../types/api";

const MAX = 2000;

export const TEMPLATES = [
  {
    label: "Export pending orders",
    text: "Open the demo website, log in using the provided test account, find all pending orders, export them to CSV and generate a summary.",
    credential: true,
  },
  {
    label: "Shipped orders count",
    text: "Log in to the demo website with the provided test account and tell me how many orders have status Shipped and their total value.",
    credential: true,
  },
  {
    label: "Find a customer",
    text: "Log in to the demo website with the provided test account, open the customers page and find the email address of the customer named Okafor.",
    credential: true,
  },
];

export function NewTaskPage({ user }: { user: User }) {
  const navigate = useNavigate();
  const health = useQuery({ queryKey: ["health"], queryFn: () => api<Health>("/health") });
  const domains = useQuery({
    queryKey: ["allowed-domains"],
    queryFn: () => api<AllowedDomain[]>("/allowed-domains"),
  });
  const canRun = user.role !== "viewer";
  const creds = useQuery({
    queryKey: ["credentials"],
    queryFn: () => api<CredentialName[]>("/credentials"),
    enabled: canRun,
  });
  const active = useQuery({
    queryKey: ["runs", "active"],
    queryFn: () =>
      api<Paged<Run>>(
        "/runs?status=QUEUED,PLANNING,RUNNING,AWAITING_APPROVAL,AWAITING_PLAN_APPROVAL,PAUSED&page_size=10",
      ),
    refetchInterval: 5000,
  });

  const [instruction, setInstruction] = useState("");
  const [startUrl, setStartUrl] = useState("");
  const [credential, setCredential] = useState("");
  const [reviewPlan, setReviewPlan] = useState(false);
  const [showBrowser, setShowBrowser] = useState(false);

  const defaulted = useRef(false);
  useEffect(() => {
    // Prefill the demo site once; never refill after the user clears the field.
    if (!defaulted.current && health.data?.demo_site_url) {
      defaulted.current = true;
      setStartUrl((cur) => cur || health.data.demo_site_url);
    }
  }, [health.data]);

  const patterns = (domains.data ?? []).map((d) => d.host_pattern);
  const urlCheck = domains.data ? checkStartUrl(startUrl, patterns) : { ok: true as const };

  const create = useMutation({
    mutationFn: () =>
      api<{ id: number; queue_position: number }>("/runs", {
        method: "POST",
        body: {
          instruction: instruction.trim(),
          start_url: startUrl.trim() || null,
          credential_name: credential || null,
          review_plan: reviewPlan,
          headless: !showBrowser,
        },
      }),
    onSuccess: (r) => navigate(`/runs/${r.id}`),
  });

  const len = instruction.trim().length;
  const valid = len >= 1 && len <= MAX && urlCheck.ok;
  const busy = active.data?.items ?? [];

  return (
    <section className="mx-auto max-w-3xl space-y-4">
      <h1 className="text-2xl font-semibold">New task</h1>
      {!canRun && <ErrorBanner message="Your role (viewer) can watch runs but not start them." />}
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid && canRun) create.mutate();
        }}
      >
        <div>
          <label htmlFor="instruction" className="block font-medium">
            What should the agent do?
          </label>
          <textarea
            id="instruction"
            className="mt-1 h-40 w-full rounded border p-2"
            value={instruction}
            maxLength={MAX}
            onChange={(e) => setInstruction(e.target.value)}
            placeholder="Describe the browser task in plain language…"
            aria-describedby="instruction-count"
          />
          <p
            id="instruction-count"
            className={`text-right text-xs ${len > MAX ? "text-red-700" : "text-slate-500"}`}
          >
            {len} / {MAX}
          </p>
        </div>

        <fieldset>
          <legend className="text-sm font-medium">Examples</legend>
          <div className="mt-1 flex flex-wrap gap-2">
            {TEMPLATES.map((t) => (
              <button
                key={t.label}
                type="button"
                className="rounded border bg-white px-2 py-1 text-sm hover:bg-slate-100"
                onClick={() => {
                  setInstruction(t.text);
                  if (t.credential && creds.data?.some((c) => c.name === "demo")) setCredential("demo");
                }}
              >
                {t.label}
              </button>
            ))}
          </div>
        </fieldset>

        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="start-url" className="block text-sm font-medium">
              Start URL (optional)
            </label>
            <input
              id="start-url"
              className="mt-1 w-full rounded border px-2 py-2"
              value={startUrl}
              onChange={(e) => setStartUrl(e.target.value)}
              aria-invalid={!urlCheck.ok}
              aria-describedby="start-url-help"
            />
            <p id="start-url-help" className={`text-xs ${urlCheck.ok ? "text-slate-500" : "text-red-700"}`}>
              {urlCheck.ok ? `Allowed sites: ${patterns.join(", ") || "…"}` : urlCheck.message}
            </p>
          </div>
          <div>
            <label htmlFor="credential" className="block text-sm font-medium">
              Credential set (optional)
            </label>
            <select
              id="credential"
              className="mt-1 w-full rounded border px-2 py-2"
              value={credential}
              onChange={(e) => setCredential(e.target.value)}
            >
              <option value="">None</option>
              {(creds.data ?? []).map((c) => (
                <option key={c.id} value={c.name}>
                  {c.name} ({c.host_pattern})
                </option>
              ))}
            </select>
            <p className="text-xs text-slate-500">The agent never sees the password; you approve its use.</p>
          </div>
        </div>

        <div className="flex flex-wrap gap-6">
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={reviewPlan} onChange={(e) => setReviewPlan(e.target.checked)} />
            Review plan before execution
          </label>
          {health.data?.browser_window_available && (
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={showBrowser}
                onChange={(e) => setShowBrowser(e.target.checked)}
              />
              Show the browser window (on the server machine)
            </label>
          )}
        </div>

        {create.isError && (
          <ErrorBanner
            message={
              create.error instanceof ApiError ? create.error.message : "The run could not be created."
            }
          />
        )}
        {busy.length > 0 && (
          <p className="text-sm text-slate-700" role="status">
            {busy.length} run{busy.length > 1 ? "s are" : " is"} active or queued; runs execute one at a time,
            so yours will start after {busy.length > 1 ? "them" : "it"}.
          </p>
        )}
        <button
          type="submit"
          disabled={!valid || !canRun || create.isPending}
          className="w-full rounded bg-blue-700 px-4 py-3 text-base font-semibold text-white disabled:opacity-50 sm:w-auto"
        >
          {create.isPending ? "Starting…" : "▶ Run"}
        </button>
      </form>
    </section>
  );
}
