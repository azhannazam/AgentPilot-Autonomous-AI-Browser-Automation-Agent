import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Approval } from "../types/api";
import { ApprovalDialog, ApprovalPanel } from "./ApprovalDialog";

const approval: Approval = {
  id: 4,
  run_id: 12,
  action_id: 30,
  status: "PENDING",
  requested_at: new Date().toISOString(),
  expires_at: new Date(Date.now() + 300_000).toISOString(),
  decided_at: null,
  decided_by: null,
  note: null,
  screenshot_url: "/api/v1/artifacts/9/download",
  run_instruction: "Export pending orders",
  step: { step_no: 2, description: "Log in with the provided test account" },
  action: {
    seq: 3,
    tool: "type_text",
    args: { text: "•••• (credential: demo)" },
    target: { role: "textbox", name: "Password" },
    reasoning: "Enter the stored password.",
    reasons: ["CREDENTIAL_ENTRY"],
    description: "Type the stored password (credential: demo) into the textbox 'Password'",
  },
};

afterEach(() => vi.restoreAllMocks());

it("shows the action in plain language and approves with a note and the CSRF header", async () => {
  const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) => {
    if (init?.method === "POST")
      return new Response(JSON.stringify({ id: 4, status: "APPROVED" }), { status: 200 });
    return new Response(JSON.stringify(approval), { status: 200 });
  });
  const done = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ApprovalPanel approvalId={4} onDone={done} />
    </QueryClientProvider>,
  );
  expect(
    await screen.findByRole("heading", { name: /Type the stored password \(credential: demo\)/ }),
  ).toBeInTheDocument();
  expect(screen.getByText("Enters a stored credential")).toBeInTheDocument();
  expect(screen.getByText(/Expires in 4:5\d|Expires in 5:00/)).toBeInTheDocument();
  await userEvent.type(screen.getByLabelText("Note (optional)"), "test account");
  await userEvent.click(screen.getByRole("button", { name: /Approve/ }));
  await waitFor(() => expect(done).toHaveBeenCalled());
  const post = fetchMock.mock.calls.find(([, init]) => init?.method === "POST")!;
  expect(String(post[0])).toBe("/api/v1/approvals/4/approve");
  expect((post[1]?.headers as Record<string, string>)["X-Requested-With"]).toBe("agentpilot");
  expect(JSON.parse(String(post[1]?.body))).toEqual({ note: "test account" });
});

it("shows the decision instead of buttons once decided", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(JSON.stringify({ ...approval, status: "REJECTED", decided_by: "admin" }), { status: 200 }),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ApprovalPanel approvalId={4} />
    </QueryClientProvider>,
  );
  expect(await screen.findByText(/Decision: rejected by admin/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Approve/ })).not.toBeInTheDocument();
});

it("keeps keyboard focus inside the dialog and returns it on close", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify(approval), { status: 200 }));
  const opener = document.createElement("button");
  opener.textContent = "opener";
  document.body.appendChild(opener);
  opener.focus();
  const close = vi.fn();
  const { unmount } = render(
    <QueryClientProvider client={new QueryClient()}>
      <ApprovalDialog approvalId={4} onClose={close} />
    </QueryClientProvider>,
  );
  await screen.findByRole("button", { name: /Approve/ });
  const dialog = screen.getByRole("dialog");
  for (let i = 0; i < 12; i++) {
    await userEvent.tab();
    expect(dialog.contains(document.activeElement)).toBe(true);
  }
  await userEvent.tab({ shift: true });
  expect(dialog.contains(document.activeElement)).toBe(true);
  await userEvent.keyboard("{Escape}");
  expect(close).toHaveBeenCalled();
  unmount();
  expect(document.activeElement).toBe(opener);
  opener.remove();
});

it("shows a viewer the request without decision buttons (QA18)", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(
    async () => new Response(JSON.stringify(approval), { status: 200 }),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ApprovalPanel approvalId={4} canDecide={false} />
    </QueryClientProvider>,
  );
  expect(await screen.findByText(/Viewers can see requests but not decide them/)).toBeInTheDocument();
  expect(screen.getByText("Enters a stored credential")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Approve/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Reject/ })).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Note (optional)")).not.toBeInTheDocument();
});
