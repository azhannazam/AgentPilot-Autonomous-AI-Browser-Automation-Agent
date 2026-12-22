import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import type { RunEvent } from "../types/api";

export const EVENT_TYPES = [
  "run.status",
  "plan.created",
  "plan.replanned",
  "step.started",
  "step.finished",
  "action.proposed",
  "action.invalid",
  "action.blocked",
  "action.result",
  "recovery.started",
  "approval.requested",
  "approval.decided",
  "artifact.created",
  "limit.reached",
  "report.ready",
] as const;

const TERMINAL_STATUSES = new Set(["SUCCEEDED", "FAILED", "CANCELLED"]);
const MAX_EVENTS = 500;

/**
 * Live run events over SSE (spec 7.3, 8.4). The browser's EventSource reconnects by itself and
 * sends Last-Event-ID, so the server replays anything missed. Each event triggers a debounced
 * refetch of the run, its actions and artifacts: the server stays the single source of truth.
 */
export function useRunEvents(runId: number, enabled: boolean) {
  const qc = useQueryClient();
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") return;
    const es = new EventSource(`/api/v1/runs/${runId}/events`);
    const seen = new Set<number>();
    let refreshTimer: ReturnType<typeof setTimeout> | undefined;
    let closeTimer: ReturnType<typeof setTimeout> | undefined;

    const refresh = () => {
      clearTimeout(refreshTimer);
      refreshTimer = setTimeout(() => {
        void qc.invalidateQueries({ queryKey: ["run", runId] });
        void qc.invalidateQueries({ queryKey: ["actions", runId] });
        void qc.invalidateQueries({ queryKey: ["artifacts", runId] });
        void qc.invalidateQueries({ queryKey: ["approvals"] });
      }, 150);
    };

    const handler = (type: string) => (e: MessageEvent<string>) => {
      const id = Number(e.lastEventId);
      if (seen.has(id)) return;
      seen.add(id);
      let data: Record<string, unknown> = {};
      try {
        data = JSON.parse(e.data) as Record<string, unknown>;
      } catch {
        /* keep empty payload */
      }
      setEvents((prev) => [...prev, { id, type, data }].slice(-MAX_EVENTS));
      refresh();
      if (type === "report.ready") {
        es.close();
        setConnected(false);
      } else if (type === "run.status" && TERMINAL_STATUSES.has(String(data.status))) {
        // The report normally follows within a second; stop reconnecting if it never comes.
        closeTimer = setTimeout(() => {
          es.close();
          setConnected(false);
        }, 10000);
      }
    };

    for (const t of EVENT_TYPES) es.addEventListener(t, handler(t) as EventListener);
    es.onopen = () => setConnected(true);
    es.onerror = () => setConnected(false); // the browser retries automatically

    return () => {
      clearTimeout(refreshTimer);
      clearTimeout(closeTimer);
      es.close();
    };
  }, [runId, enabled, qc]);

  return { events, connected };
}
