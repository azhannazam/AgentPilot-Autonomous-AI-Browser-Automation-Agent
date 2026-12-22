import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import type { User } from "../types/api";
import { SettingsPage } from "./SettingsPage";

const admin: User = {
  id: 1,
  username: "admin",
  display_name: "Admin",
  role: "admin",
  is_active: true,
  created_at: "",
  last_login_at: null,
};

const SETTINGS = {
  max_actions_per_run: 40,
  max_llm_calls_per_run: 100,
  max_run_seconds: 900,
  action_timeout_ms: 15000,
  navigation_timeout_ms: 30000,
  max_retries_per_action: 2,
  max_alternatives_per_step: 2,
  max_replans_per_run: 3,
  loop_repeat_threshold: 3,
  approval_timeout_seconds: 600,
  observation_token_budget: 3000,
  screenshot_every_action: true,
  record_trace: false,
  sensitive_keywords: ["delete", "pay"],
  approve_credentials_once_per_run: true,
  sensitive_rules: { CREDENTIAL_ENTRY: true, FORM_SUBMIT: true },
  download_sensitive_on_demo_host: false,
  auto_complete_steps: true,
  run_retention_days: 0,
};

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

type Call = { url: string; method: string; body: unknown };

function mockApi(overrides: (c: Call) => Response | undefined = () => undefined) {
  const calls: Call[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const call = {
      url: String(input),
      method: init?.method ?? "GET",
      body: init?.body ? JSON.parse(String(init.body)) : undefined,
    };
    calls.push(call);
    const o = overrides(call);
    if (o) return o;
    const u = call.url;
    if (call.method !== "GET")
      return u.includes("/credentials/") && call.method === "DELETE"
        ? new Response(null, { status: 204 })
        : json(call.body ?? {});
    if (u.endsWith("/allowed-domains"))
      return json([{ id: 1, host_pattern: "localhost:8080", note: "demo" }]);
    if (u.endsWith("/credentials"))
      return json([
        { id: 7, name: "demo", host_pattern: "localhost:8080", note: null, created_at: "", updated_at: "" },
      ]);
    if (u.endsWith("/settings")) return json(SETTINGS);
    if (u.endsWith("/users")) return json([admin]);
    if (u.endsWith("/health")) return json({ model: "qwen2.5:7b" });
    if (u.endsWith("/tools"))
      return json([
        { name: "click", description: "Click an element", parameters: {}, sensitivity_hint: null },
      ]);
    return json({});
  });
  return calls;
}

function renderPage(user: User = admin) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <SettingsPage user={user} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.restoreAllMocks());

test("non-admins see a refusal, not the forms", () => {
  mockApi();
  renderPage({ ...admin, role: "operator" });
  expect(screen.getByRole("alert")).toHaveTextContent("Only administrators");
  expect(screen.queryByText("Allowed domains")).not.toBeInTheDocument();
});

test("adds an allowed domain and shows a server validation error", async () => {
  const calls = mockApi((c) =>
    c.url.endsWith("/allowed-domains") &&
    c.method === "POST" &&
    (c.body as { host_pattern: string }).host_pattern === "*"
      ? json({ error: { code: "VALIDATION_ERROR", message: "a bare '*' is not allowed" } }, 400)
      : undefined,
  );
  renderPage();
  await screen.findByText("localhost:8080", { selector: "code" });
  const section = screen.getByRole("region", { name: "Allowed domains" });
  await userEvent.type(within(section).getByLabelText("Host pattern"), "*");
  await userEvent.click(within(section).getByRole("button", { name: "Add domain" }));
  expect(await within(section).findByRole("alert")).toHaveTextContent("bare '*'");
  await userEvent.clear(within(section).getByLabelText("Host pattern"));
  await userEvent.type(within(section).getByLabelText("Host pattern"), "example.org");
  await userEvent.click(within(section).getByRole("button", { name: "Add domain" }));
  await waitFor(() =>
    expect(
      calls.some(
        (c) => c.method === "POST" && (c.body as { host_pattern: string }).host_pattern === "example.org",
      ),
    ).toBe(true),
  );
});

test("credential edit sends only the fields that were filled in (write-only secrets)", async () => {
  const calls = mockApi();
  renderPage();
  const section = screen.getByRole("region", { name: "Credentials" });
  await userEvent.click(await within(section).findByRole("button", { name: "Edit demo" }));
  const form = within(section).getByRole("form", { name: "Edit demo" });
  // stored secrets are never pre-filled
  expect(within(form).getByLabelText(/^Username/)).toHaveValue("");
  expect(within(form).getByLabelText(/^Password/)).toHaveValue("");
  await userEvent.type(within(form).getByLabelText(/^Password/), "n3w-secret");
  await userEvent.click(within(form).getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
  const put = calls.find((c) => c.method === "PUT")!;
  expect(put.url).toMatch(/\/credentials\/7$/);
  expect(put.body).toEqual({ host_pattern: "localhost:8080", note: null, password: "n3w-secret" });
});

test("saves limits, rule switches and keywords in one PUT", async () => {
  const calls = mockApi();
  renderPage();
  const section = screen.getByRole("region", { name: "Limits and safety rules" });
  const maxRun = await within(section).findByLabelText("Max run time (seconds)");
  await userEvent.clear(maxRun);
  await userEvent.type(maxRun, "1200");
  await userEvent.click(within(section).getByLabelText(/Submitting a form/));
  const kw = within(section).getByLabelText(/Sensitive keywords/);
  await userEvent.type(kw, "\nrefund");
  await userEvent.click(within(section).getByRole("button", { name: "Save settings" }));
  expect(await within(section).findByRole("status")).toHaveTextContent("Saved");
  const put = calls.find((c) => c.url.endsWith("/settings") && c.method === "PUT")!;
  const body = put.body as typeof SETTINGS;
  expect(body.max_run_seconds).toBe(1200);
  expect(body.sensitive_rules).toEqual({ CREDENTIAL_ENTRY: true, FORM_SUBMIT: false });
  expect(body.sensitive_keywords).toEqual(["delete", "pay", "refund"]);
});

test("an admin cannot change their own role or deactivate themselves from the UI", async () => {
  mockApi();
  renderPage();
  expect(await screen.findByLabelText("Role of admin")).toBeDisabled();
  expect(screen.getByLabelText("admin is active")).toBeDisabled();
  expect(await screen.findByText("qwen2.5:7b")).toBeInTheDocument();
});
