import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import type { User } from "../types/api";
import { NewTaskPage } from "./NewTaskPage";

const operator: User = {
  id: 1,
  username: "op",
  display_name: "Op",
  role: "operator",
  is_active: true,
  created_at: "",
  last_login_at: null,
};

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function mockApi(onCreate: (body: Record<string, unknown>) => Response) {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    if (url.endsWith("/health")) return json({ demo_site_url: "http://localhost:8080" });
    if (url.endsWith("/allowed-domains"))
      return json([{ id: 1, host_pattern: "localhost:8080", note: null }]);
    if (url.endsWith("/credentials"))
      return json([{ id: 1, name: "demo", host_pattern: "localhost:8080", note: null }]);
    if (url.includes("/runs?status=")) return json({ items: [], page: 1, page_size: 10, total: 0 });
    if (url.endsWith("/runs") && init?.method === "POST") return onCreate(JSON.parse(String(init.body)));
    return json({});
  });
}

function renderPage() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/"]}>
        <Routes>
          <Route path="/" element={<NewTaskPage user={operator} />} />
          <Route path="/runs/:id" element={<p>run page</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.restoreAllMocks());

it("fills a template, defaults the start URL and creates the run", async () => {
  let sent: Record<string, unknown> | null = null;
  mockApi((body) => {
    sent = body;
    return json({ id: 7, status: "QUEUED", queue_position: 0, events_url: "" }, 201);
  });
  renderPage();
  await waitFor(() =>
    expect(screen.getByLabelText("Start URL (optional)")).toHaveValue("http://localhost:8080"),
  );
  await waitFor(() => expect(screen.getByRole("option", { name: /demo/ })).toBeInTheDocument());
  await userEvent.click(screen.getByRole("button", { name: "Export pending orders" }));
  await userEvent.click(screen.getByRole("checkbox", { name: "Review plan before execution" }));
  await userEvent.click(screen.getByRole("button", { name: /Run/ }));
  await waitFor(() => expect(screen.getByText("run page")).toBeInTheDocument());
  expect(sent).toMatchObject({
    start_url: "http://localhost:8080",
    credential_name: "demo",
    review_plan: true,
    headless: true,
  });
  expect(String(sent!.instruction)).toContain("pending orders");
});

it("blocks a start URL that is not on the allow-list", async () => {
  mockApi(() => json({}, 500));
  renderPage();
  const input = await screen.findByLabelText("Start URL (optional)");
  await waitFor(() => expect(input).toHaveValue("http://localhost:8080"));
  await userEvent.clear(input);
  await userEvent.type(input, "http://evil.test");
  await userEvent.type(screen.getByLabelText("What should the agent do?"), "Do it");
  expect(screen.getByText(/evil.test is not on the allow-list/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Run/ })).toBeDisabled();
});
