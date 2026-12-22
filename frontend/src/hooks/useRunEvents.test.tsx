import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { useRunEvents } from "./useRunEvents";

class FakeEventSource {
  static last: FakeEventSource | null = null;
  url: string;
  closed = false;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  listeners = new Map<string, (e: MessageEvent<string>) => void>();
  constructor(url: string) {
    this.url = url;
    FakeEventSource.last = this;
  }
  addEventListener(type: string, fn: (e: MessageEvent<string>) => void) {
    this.listeners.set(type, fn);
  }
  close() {
    this.closed = true;
  }
  emit(type: string, id: number, data: unknown) {
    this.listeners.get(type)?.(
      new MessageEvent(type, { data: JSON.stringify(data), lastEventId: String(id) }),
    );
  }
}

beforeEach(() => vi.stubGlobal("EventSource", FakeEventSource));
afterEach(() => vi.unstubAllGlobals());

it("collects events once each, refreshes queries and closes after report.ready", async () => {
  vi.useFakeTimers();
  const qc = new QueryClient();
  const spy = vi.spyOn(qc, "invalidateQueries");
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
  const { result } = renderHook(() => useRunEvents(12, true), { wrapper });
  const es = FakeEventSource.last!;
  expect(es.url).toBe("/api/v1/runs/12/events");

  act(() => {
    es.onopen?.();
    es.emit("run.status", 1, { status: "PLANNING" });
    es.emit("run.status", 1, { status: "PLANNING" }); // replayed duplicate after reconnect
    es.emit("action.result", 2, { seq: 1, status: "SUCCEEDED" });
  });
  expect(result.current.connected).toBe(true);
  expect(result.current.events.map((e) => e.id)).toEqual([1, 2]);
  act(() => vi.advanceTimersByTime(200));
  expect(spy).toHaveBeenCalledWith({ queryKey: ["run", 12] });

  act(() => es.emit("report.ready", 3, { formats: ["json"] }));
  expect(es.closed).toBe(true);
  vi.useRealTimers();
});

it("does not connect when disabled (finished run)", () => {
  FakeEventSource.last = null;
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>
  );
  renderHook(() => useRunEvents(5, false), { wrapper });
  expect(FakeEventSource.last).toBeNull();
});
