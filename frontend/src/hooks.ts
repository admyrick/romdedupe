import { useCallback, useEffect, useRef, useState } from "react";
import type { Job } from "./api";
import { useLive } from "./live";
import { toastError } from "./toasts";

/** Server time in seconds, updated every second while `active`. */
export function useNow(active = true): number {
  const { skew } = useLive();
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => window.clearInterval(timer);
  }, [active]);
  return now + skew;
}

export function elapsed(job: Job, now: number): number {
  return job.active_secs + (job.running_since ? Math.max(0, now - job.running_since) : 0);
}

/** Wrap an action so it can't be started twice, and show any error. */
export function useAction<A extends unknown[]>(
  action: (...args: A) => Promise<unknown>,
): [(...args: A) => Promise<boolean>, boolean] {
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const latest = useRef(action);
  latest.current = action;
  const run = useCallback(async (...args: A) => {
    if (running.current) return false;
    running.current = true;
    setBusy(true);
    try {
      await latest.current(...args);
      return true;
    } catch (error) {
      toastError(error);
      return false;
    } finally {
      running.current = false;
      setBusy(false);
    }
  }, []);
  return [run, busy];
}

export function usePageTitle(title: string): void {
  useEffect(() => {
    document.title = `${title} - ROMDedupe`;
  }, [title]);
}
