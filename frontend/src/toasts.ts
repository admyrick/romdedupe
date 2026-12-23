import { useSyncExternalStore } from "react";
import type { Job } from "./api";
import { plural } from "./format";

export interface Toast {
  id: number;
  tone: "good" | "bad" | "plain";
  text: string;
  link?: { to: string; label: string };
}

const GOOD_MS = 7000;
let toasts: Toast[] = [];
let nextId = 1;
const listeners = new Set<() => void>();

function publish(next: Toast[]): void {
  toasts = next;
  for (const listener of listeners) listener();
}

export function dismissToast(id: number): void {
  publish(toasts.filter((toast) => toast.id !== id));
}

/** Good news fades by itself. Errors stay until dismissed. */
export function toast(message: Omit<Toast, "id">): void {
  const id = nextId++;
  publish([...toasts, { ...message, id }]);
  if (message.tone !== "bad") window.setTimeout(() => dismissToast(id), GOOD_MS);
}

export function toastError(error: unknown): void {
  toast({ tone: "bad", text: error instanceof Error ? error.message : String(error) });
}

export function summarise(job: Job): string {
  const r = job.result;
  if (job.state === "failed") return job.error ?? "Failed";
  if (job.state === "cancelled") return "Cancelled";
  if (!r) return "";
  if (r.outcome === "unavailable") return `Skipped. ${r.reason}`;
  if (r.outcome === "forgotten") return `${plural(r.files ?? 0, "file")} forgotten`;
  const parts = [`${plural(r.hashed_files ?? 0, "file")} read`];
  if (r.outcome === "scanned") parts.unshift(`${plural(r.found ?? 0, "file")} found`);
  if (r.missing) parts.push(`${plural(r.missing, "file")} gone`);
  if (r.hashed_errors) parts.push(`${r.hashed_errors} failed`);
  return parts.join(", ");
}

export function notifyFinished(job: Job, all: Job[]): void {
  const link = { to: `/jobs/${job.id}`, label: "Open job" };
  if (job.state === "failed") {
    toast({ tone: "bad", text: `${job.title} failed. ${job.error ?? ""}`, link });
    return;
  }
  if (job.state === "cancelled") {
    toast({ tone: "plain", text: `${job.title} cancelled` });
    return;
  }
  const run = job.run_id ? all.filter((other) => other.run_id === job.run_id) : [job];
  if (run.length > 1) {
    // One message for the whole run, once its last job ends.
    if (run.some((other) => !["done", "failed", "cancelled"].includes(other.state))) return;
    const done = run.filter((other) => other.state === "done").length;
    toast({
      tone: "good",
      text: `${done} of ${run.length} scans finished`,
      link: { to: "/queue", label: "Open queue" },
    });
    return;
  }
  toast({ tone: "good", text: `${job.title}: ${summarise(job)}`, link });
}

export function useToasts(): Toast[] {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => toasts,
  );
}
