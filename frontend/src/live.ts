/**
 * One live copy of the job list, shared by every page.
 *
 * It loads the list, then follows the event stream from that exact point. If the stream
 * drops, it polls until the browser reconnects.
 */
import { useSyncExternalStore } from "react";
import { get, type Job, type JobList, type JobState, type LogLine, type Progress } from "./api";
import { notifyFinished } from "./toasts";

const POLL_MS = 4000;
const FINISHED: ReadonlySet<JobState> = new Set<JobState>(["done", "failed", "cancelled"]);

export const isFinished = (job: Job): boolean => FINISHED.has(job.state);

export interface LiveState {
  jobs: Job[];
  more: boolean;
  loaded: boolean;
  connection: "connecting" | "live" | "polling" | "offline";
  /** Add to the browser's clock to get the server's. */
  skew: number;
}

let state: LiveState = {
  jobs: [],
  more: false,
  loaded: false,
  connection: "connecting",
  skew: 0,
};
let lastEvent = 0;
let source: EventSource | null = null;
let pollTimer: number | undefined;
const listeners = new Set<() => void>();
const logListeners = new Set<(line: LogLine) => void>();

function publish(change: Partial<LiveState>): void {
  state = { ...state, ...change };
  for (const listener of listeners) listener();
}

/** Same order as the server: running, then waiting by priority, then finished. */
function inOrder(jobs: Job[]): Job[] {
  return jobs.toSorted((a, b) => {
    const doneA = isFinished(a);
    if (doneA !== isFinished(b)) return doneA ? 1 : -1;
    if (doneA) return b.id - a.id;
    const waitA = a.running_since === null;
    if (waitA !== (b.running_since === null)) return waitA ? 1 : -1;
    return b.priority - a.priority || a.position - b.position || a.id - b.id;
  });
}

function announce(before: Job | undefined, after: Job, all: Job[]): void {
  // Jobs that had already finished when the page loaded are not news.
  if (state.loaded && !(before && isFinished(before)) && isFinished(after)) {
    notifyFinished(after, all);
  }
}

/**
 * Merge jobs from the stream or from a response. A response can arrive after the stream has
 * already reported something newer, so older copies are dropped.
 */
export function mergeJobs(received: Job[]): void {
  const byId = new Map(state.jobs.map((job) => [job.id, job]));
  const incoming = received.filter((job) => job.rev > (byId.get(job.id)?.rev ?? -1));
  if (!incoming.length) return;
  const before = new Map(byId);
  for (const job of incoming) byId.set(job.id, job);
  const jobs = inOrder([...byId.values()]);
  for (const job of incoming) announce(before.get(job.id), job, jobs);
  publish({ jobs });
}

function removeJobs(ids: number[]): void {
  const gone = new Set(ids);
  publish({ jobs: state.jobs.filter((job) => !gone.has(job.id)) });
}

export async function reload(): Promise<void> {
  const list = await get<JobList>("/jobs");
  const before = new Map(state.jobs.map((job) => [job.id, job]));
  if (state.loaded) for (const job of list.jobs) announce(before.get(job.id), job, list.jobs);
  lastEvent = Math.max(lastEvent, list.last_event_id);
  publish({
    jobs: list.jobs,
    more: list.more,
    loaded: true,
    skew: list.server_time - Date.now() / 1000,
  });
}

function startPolling(): void {
  if (pollTimer !== undefined) return;
  const poll = async (): Promise<void> => {
    try {
      await reload();
      if (state.connection !== "live") publish({ connection: "polling" });
    } catch {
      if (state.connection !== "live") publish({ connection: "offline" });
    }
  };
  pollTimer = window.setInterval(poll, POLL_MS);
  void poll();
}

function stopPolling(): void {
  window.clearInterval(pollTimer);
  pollTimer = undefined;
}

function on<T>(kind: string, handle: (data: T) => void): void {
  source?.addEventListener(kind, (event) => {
    const message = event as MessageEvent<string>;
    const id = Number(message.lastEventId);
    if (id <= lastEvent) return; // already included in a list we loaded
    lastEvent = id;
    handle(JSON.parse(message.data) as T);
  });
}

function openStream(): void {
  source?.close();
  source = new EventSource(`/api/events?since=${lastEvent}`);
  source.onopen = () => {
    stopPolling();
    publish({ connection: "live" });
  };
  source.onerror = () => {
    // This fires on every failed reconnect. The first poll finds out whether only the
    // stream is down or the whole server is.
    if (state.connection === "live") publish({ connection: "polling" });
    startPolling();
    // The browser retries by itself unless the server answered with an error.
    if (source?.readyState === EventSource.CLOSED) window.setTimeout(openStream, 3000);
  };
  on<Job>("job", (job) => mergeJobs([job]));
  on<{ id: number; progress: Progress; failed_items: number }>("progress", (update) => {
    publish({
      jobs: state.jobs.map((job) =>
        job.id === update.id
          ? { ...job, progress: update.progress, failed_items: update.failed_items }
          : job,
      ),
    });
  });
  on<LogLine>("log", (line) => {
    for (const listener of logListeners) listener(line);
  });
  on<{ ids: number[] }>("jobs_hidden", ({ ids }) => removeJobs(ids));
  source.addEventListener("reset", (event) => {
    lastEvent = Number((event as MessageEvent<string>).lastEventId);
    void reload().catch(() => undefined);
  });
}

export async function connect(): Promise<void> {
  try {
    await reload();
    openStream();
  } catch {
    publish({ connection: "offline" });
    window.setTimeout(() => void connect(), 3000);
  }
}

export function onLog(listener: (line: LogLine) => void): () => void {
  logListeners.add(listener);
  return () => logListeners.delete(listener);
}

export function useLive(): LiveState {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => state,
  );
}
