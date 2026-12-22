import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { Health } from "../types/api";
import { StatusChip } from "./StatusChip";

export function SystemStatus() {
  const { data, isError } = useQuery({
    queryKey: ["health"],
    queryFn: () => api<Health>("/health"),
    refetchInterval: 15000,
  });
  if (isError) return <StatusChip label="Backend unreachable" tone="error" />;
  if (!data) return <span className="text-xs text-slate-500">Checking…</span>;
  const llmOk = (data.ollama === "ok" || data.ollama === "scripted") && data.model_present;
  return (
    <div className="flex flex-wrap items-center gap-2" aria-label="System status">
      <StatusChip label={`Model: ${data.model ?? "?"}`} tone={llmOk ? "ok" : "error"} />
      <StatusChip
        label={`Tools: ${data.tool_calling ?? "unknown"}`}
        tone={data.tool_calling ? "ok" : "warn"}
      />
      <StatusChip label="Browser" tone={data.browser === "ok" ? "ok" : "error"} />
      <StatusChip label="Demo site" tone={data.demo_site === "ok" ? "ok" : "warn"} />
    </div>
  );
}
