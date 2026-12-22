import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AuthPage } from "./AuthPage";

function renderPage(mode: "setup" | "login") {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <AuthPage mode={mode} />
    </QueryClientProvider>,
  );
}

afterEach(() => vi.restoreAllMocks());

it("sends the CSRF header and shows the server's error message", async () => {
  const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(
      JSON.stringify({ error: { code: "NOT_AUTHENTICATED", message: "Incorrect username or password." } }),
      {
        status: 401,
      },
    ),
  );
  renderPage("login");
  await userEvent.type(screen.getByLabelText("Username"), "admin");
  await userEvent.type(screen.getByLabelText("Password"), "wrong");
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Incorrect username or password."));
  const [, init] = fetchMock.mock.calls[0];
  expect((init?.headers as Record<string, string>)["X-Requested-With"]).toBe("agentpilot");
});

it("setup mode asks for a display name and a 10+ character password", () => {
  renderPage("setup");
  expect(screen.getByLabelText("Display name")).toBeInTheDocument();
  expect(screen.getByLabelText("Password")).toHaveAttribute("minLength", "10");
});
