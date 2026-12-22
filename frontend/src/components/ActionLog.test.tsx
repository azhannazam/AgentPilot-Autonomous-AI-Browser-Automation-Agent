import { render, screen } from "@testing-library/react";
import type { Action } from "../types/api";
import { ActionCard } from "./ActionLog";

const base: Action = {
  id: 1,
  seq: 3,
  plan_step_id: 2,
  tool: "type_text",
  args: { element_id: "e7", text: "{{cred:demo.password}}", text_display: "•••• (credential: demo)" },
  reasoning: "Enter the stored password.",
  target: { role: "textbox", name: "Password" },
  status: "SUCCEEDED",
  is_sensitive: true,
  sensitivity_reasons: ["CREDENTIAL_ENTRY"],
  attempt: 2,
  recovery_level: "L1_RETRY",
  error_type: null,
  error_message: null,
  verification: [{ check: "value_set", passed: true, detail: "" }],
  url_after: "http://localhost:8080/login",
  duration_ms: 180,
  created_at: "2026-01-01T00:00:00.000Z",
};

it("shows masked secrets, labelled reasoning, verified checks and recovery badges", () => {
  render(<ActionCard a={base} />);
  expect(screen.getByText(/Type "•••• \(credential: demo\)" into 'Password'/)).toBeInTheDocument();
  expect(screen.getByText("Agent reasoning:")).toBeInTheDocument();
  expect(screen.getByText(/Verified: value set passed/)).toBeInTheDocument();
  expect(screen.getByText("attempt 2")).toBeInTheDocument();
  expect(screen.getByText(/needs approval: CREDENTIAL_ENTRY/)).toBeInTheDocument();
  expect(document.body.textContent).not.toContain("demo-password");
});
