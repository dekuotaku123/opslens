import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api/client";
import type { InvestigationEvent, Investigation } from "../types/api";

export interface ApiState<T> {
  data: T | undefined;
  error: ApiError | Error | undefined;
  loading: boolean;
  reload: () => void;
}

/** GET with optional polling. Keeps the last good data while refreshing. */
export function useApi<T>(path: string | null, pollMs?: number): ApiState<T> {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<ApiError | Error>();
  const [loading, setLoading] = useState<boolean>(path !== null);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    if (path === null) {
      setLoading(false);
      return;
    }
    const ctrl = new AbortController();
    setLoading(true);
    api
      .get<T>(path, ctrl.signal)
      .then((d) => {
        setData(d);
        setError(undefined);
      })
      .catch((e: Error) => {
        if (e.name !== "AbortError") setError(e);
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => ctrl.abort();
  }, [path, tick]);

  useEffect(() => {
    if (!pollMs || path === null) return;
    const id = window.setInterval(reload, pollMs);
    return () => window.clearInterval(id);
  }, [pollMs, path, reload]);

  return { data, error, loading, reload };
}

/** Live investigation updates over Server-Sent Events (persisted events only - no simulated progress). */
export function useInvestigationStream(incidentId: string | undefined, enabled: boolean) {
  const [events, setEvents] = useState<InvestigationEvent[]>([]);
  const [state, setState] = useState<Investigation>();
  const [connected, setConnected] = useState(false);
  const lastSeq = useRef(0);

  useEffect(() => {
    lastSeq.current = 0;
    setEvents([]);
  }, [incidentId]);

  useEffect(() => {
    if (!incidentId || !enabled) return;
    const source = new EventSource(api.streamUrl(`/incidents/${incidentId}/events/stream?after_seq=${lastSeq.current}`));
    source.onopen = () => setConnected(true);
    source.addEventListener("investigation_event", (msg) => {
      const ev = JSON.parse((msg as MessageEvent).data) as InvestigationEvent;
      lastSeq.current = Math.max(lastSeq.current, ev.seq);
      setEvents((prev) => (prev.some((p) => p.seq === ev.seq) ? prev : [...prev, ev]));
    });
    source.addEventListener("investigation_state", (msg) => setState(JSON.parse((msg as MessageEvent).data)));
    source.addEventListener("end", () => {
      setConnected(false);
      source.close();
    });
    source.onerror = () => setConnected(false);
    return () => source.close();
  }, [incidentId, enabled]);

  return { events, state, connected, setEvents };
}
