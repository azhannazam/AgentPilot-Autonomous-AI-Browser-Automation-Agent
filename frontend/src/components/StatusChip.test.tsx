import { render, screen } from "@testing-library/react";
import { StatusChip } from "./StatusChip";

it("conveys status with text and an icon, not colour alone", () => {
  render(<StatusChip label="Browser" tone="error" />);
  expect(screen.getByText("Browser")).toBeInTheDocument();
  expect(screen.getByText("✕")).toHaveAttribute("aria-hidden", "true");
});
