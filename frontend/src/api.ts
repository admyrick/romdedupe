/** Typed access to the REST API. */

export type JobState =
  | "queued"
  | "running"
  | "pausing"
  | "paused"
  | "cancelling"
  | "cancelled"
  | "resuming"
  | "failed"
  | "done";

export type JobAction = "pause" | "resume" | "cancel" | "retry";

export interface Progress {
  phase?: "discover" | "hash" | "finish" | "purge";
  found?: number;
  done?: number;
  total?: number;
  bytes_done?: number;
  bytes_total?: number;
  current?: string | null;
  files_per_sec?: number | null;
  bytes_per_sec?: number | null;
  eta?: number | null;
}

export interface JobResult {
  outcome: "scanned" | "retried" | "unavailable" | "forgotten";
  reason?: string;
  found?: number;
  new?: number;
  changed?: number;
  missing?: number;
  offline?: number;
  ignored?: number;
  sets?: number;
  files?: number;
  hashed_files?: number;
  hashed_quick?: number;
  hashed_errors?: number;
  hashed_bytes?: number;
}

export interface Job {
  id: number;
  /** Goes up with each change. */
  rev: number;
  type: "scan" | "retry" | "purge";
  title: string;
  state: JobState;
  priority: number;
  position: number;
  run_id: string | null;
  library_id: number | null;
  progress: Progress;
  result: JobResult | null;
  error: string | null;
  attempts: number;
  failed_items: number;
  created_at: number;
  started_at: number | null;
  running_since: number | null;
  active_secs: number;
  finished_at: number | null;
  allowed_actions: JobAction[];
}

export interface JobList {
  last_event_id: number;
  server_time: number;
  jobs: Job[];
  more: boolean;
}

export interface Drive {
  kind: "hdd" | "ssd" | "network" | "unknown";
  fs: string;
  read_only: boolean;
}

export interface Library {
  id: number;
  name: string;
  path: string;
  system: string | null;
  availability: "unknown" | "online" | "partial" | "unavailable";
  availability_note: string | null;
  file_count: number;
  total_bytes: number;
  error_count: number;
  last_scan_at: number | null;
  last_scan_job: number | null;
  include_patterns: string[];
  exclude_patterns: string[];
  drive: Drive;
}

export interface Folder {
  name: string;
  path: string;
  system: string | null;
  library_id: number | null;
  overlaps_library_id: number | null;
  online?: boolean;
  note?: string;
  drive?: Drive;
}

export interface FolderPage {
  path: string | null;
  parent: string | null;
  folders: Folder[];
  truncated: boolean;
}

export interface System {
  key: string;
  name: string;
}

export interface LogLine {
  id: number;
  job_id: number;
  ts: number;
  level: "info" | "warning" | "error";
  message: string;
}

export interface FailedItem {
  id: number;
  ref: string;
  error: string;
  retryable: boolean;
  created_at: number;
}

export interface Settings {
  max_concurrent_jobs: number;
  hash_threads: number;
  trust_quick_check: boolean;
  extensions: string[];
}

export interface Status {
  version: string;
  worker: boolean;
  roots: string[];
  auth: boolean;
}

export interface ScanResult {
  run_id: string | null;
  jobs: Job[];
  already_active: Job[];
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

/** crypto.randomUUID only exists on HTTPS, and most home servers use plain HTTP. */
function newKey(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

async function read<T>(response: Response): Promise<T> {
  if (response.ok) return (await response.json()) as T;
  let message = `The server answered with an error (${response.status})`;
  try {
    const { detail } = (await response.json()) as { detail?: unknown };
    if (typeof detail === "string") message = detail;
    else if (Array.isArray(detail) && detail[0]?.msg) message = String(detail[0].msg);
  } catch {
    // Not JSON, such as a proxy's error page. The status is all there is to say.
  }
  throw new ApiError(message, response.status);
}

const OFFLINE = "Can't reach the server. Check that the container is running.";

export async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, { signal });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError(OFFLINE, 0);
  }
  return read<T>(response);
}

/** Send a change. If the connection drops, it is sent once more with the same key. */
export async function send<T>(
  method: "POST" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
): Promise<T> {
  const init: RequestInit = {
    method,
    headers: { "Content-Type": "application/json", "Idempotency-Key": newKey() },
    body: body === undefined ? undefined : JSON.stringify(body),
  };
  for (let attempt = 0; ; attempt++) {
    try {
      return await read<T>(await fetch(`/api${path}`, init));
    } catch (error) {
      if (error instanceof ApiError) throw error;
      if (attempt > 0) throw new ApiError(OFFLINE, 0);
      await new Promise((resolve) => setTimeout(resolve, 800));
    }
  }
}
