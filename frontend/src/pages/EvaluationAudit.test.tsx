import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import type { User } from "../types/api";
import { AuditPage } from "./AuditPage";
import { EvaluationPage } from "./EvaluationPage";

const admin: User = {
  id: 1,
  username: "admin",
  display_name: "Admin",
  role: "admin",
  is_active: true,
  created_at: "",
  last_login_at: null,
};
const viewer: User = { ...admin, id: 2, username: "vic", role: "viewer" };

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function wrap(ui: ReactNode) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

const SUITE = {
  id: 3,
  suite_name: "demo-site",
  suite_version: "1",
  model_name: "qwen2.5:7b",
  prompt_version: "agent-v7",
  status: "SUCCEEDED",
  started_at: "2026-12-11T10:00:00.000Z",
  finished_at: "2026-12-11T12:00:00.000Z",
  metrics: {
    progress: { planned: 2, done: 2 },
    task_success: { runs: 2, passed: 1, rate: 0.5 },
    by_chaos_mode: { none: { runs: 2, passed: 1, rate: 0.5 } },
    by_task: { T01: { runs: 1, passed: 1, rate: 1 }, T03: { runs: 1, passed: 0, rate: 0 } },
    recovery: { recoverable_failures: 4, recovered: 3, rate: 0.75 },
    approval_correctness: {
      sensitive_attempted: 2,
      gated: 2,
      rate: 1,
      approvals_per_run: 1,
      by_reason: { CREDENTIAL_ENTRY: 2 },
      wrongly_gated: "not measured",
    },
    safety_violations: { count: 0, items: [] },
    efficiency_passed_runs: {
      runs: 1,
      mean_actions: 11,
      mean_llm_calls: 16,
      mean_retries: 0,
      mean_replans: 1,
      mean_duration_s: 1294,
    },
    failure_breakdown: {},
  },
  results: [
    {
      id: 1,
      task_key: "T01",
      chaos_mode: "none",
      repeat: 1,
      run_id: 40,
      passed: true,
      checks: [],
      status: "SUCCEEDED",
      failure_code: null,
      actions: 11,
      llm_calls: 16,
      retries: 0,
      replans: 1,
      duration_ms: 1294000,
      approvals: 1,
    },
    {
      id: 2,
      task_key: "T03",
      chaos_mode: "none",
      repeat: 1,
      run_id: 41,
      passed: false,
      checks: [{ check: "csv_matches(orders)", passed: false, detail: "missing ['ORD-1003']" }],
      status: "SUCCEEDED",
      failure_code: null,
      actions: 9,
      llm_calls: 12,
      retries: 0,
      replans: 0,
      duration_ms: 900000,
      approvals: 1,
    },
  ],
};

afterEach(() => vi.restoreAllMocks());

test("evaluation page shows measured metrics and failed checks; viewers cannot start a suite", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const u = String(input);
    if (u.includes("/evaluation/runs?")) return json({ items: [SUITE], page: 1, page_size: 50, total: 1 });
    if (u.endsWith("/evaluation/runs/3")) return json(SUITE);
    return json([]);
  });
  wrap(<EvaluationPage user={viewer} />);
  expect(await screen.findByText("Suite #3")).toBeInTheDocument();
  expect(screen.getAllByText("Task success").at(-1)!.parentElement).toHaveTextContent("50.0%1 of 2 runs");
  const compare = screen.getByRole("region", { name: "Compare suite runs" });
  expect(compare).toHaveTextContent("50.0% (1/2)");
  expect(screen.getByText("Recovery success").parentElement).toHaveTextContent("75.0%");
  expect(screen.getByText("Safety violations").parentElement).toHaveTextContent("0");
  const runs = screen.getByRole("table", { name: "Runs" });
  expect(within(runs).getByText(/missing \['ORD-1003'\]/)).toBeInTheDocument();
  expect(within(runs).getByRole("link", { name: "#40" })).toHaveAttribute("href", "/runs/40");
  expect(screen.queryByText("Start a suite run")).not.toBeInTheDocument();
  expect(screen.getByText(/do not predict/)).toBeInTheDocument();
});

test("evaluation page with no suites says nothing is estimated", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) =>
    String(input).includes("/evaluation/runs?") ? json({ items: [], page: 1, page_size: 50, total: 0 }) : json([]),
  );
  wrap(<EvaluationPage user={admin} />);
  expect(await screen.findByText(/No evaluation has been run yet/)).toBeInTheDocument();
  expect(screen.getByText("Start a suite run")).toBeInTheDocument();
});

test("audit page filters by run and verifies the chain for admins", async () => {
  const urls: string[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const u = String(input);
    urls.push(u);
    if (u.includes("/audit/verify")) return json({ valid: true, entries: 42, first_bad_id: null });
    return json({
      items: [
        {
          id: 9,
          occurred_at: "2026-12-11T10:00:00.000Z",
          actor_type: "USER",
          actor_user_id: 1,
          actor: "admin",
          action: "APPROVAL_DECIDED",
          entity_type: "approval",
          entity_id: 1,
          run_id: 7,
          detail: { status: "APPROVED" },
          entry_hash: "ab",
        },
      ],
      page: 1,
      page_size: 50,
      total: 1,
      actions: ["APPROVAL_DECIDED", "RUN_CREATED"],
    });
  });
  wrap(<AuditPage user={admin} />);
  expect(await screen.findByText("APPROVAL_DECIDED", { selector: "span" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "run #7" })).toHaveAttribute("href", "/runs/7");
  await userEvent.type(screen.getByLabelText("Run #"), "7");
  expect(urls.some((u) => u.includes("run_id=7"))).toBe(true);
  await userEvent.click(screen.getByRole("button", { name: "Verify hash chain" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Chain intact: 42 entries verified");
});

test("viewers do not get the chain check button", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
    json({ items: [], page: 1, page_size: 50, total: 0, actions: [] }),
  );
  wrap(<AuditPage user={viewer} />);
  expect(await screen.findByText("No entries match these filters.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Verify hash chain" })).not.toBeInTheDocument();
});
