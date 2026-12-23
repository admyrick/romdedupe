import type { Job } from "../api";
import { bytes, count, duration } from "../format";

const CELLS = 120;

const PHASES = {
  discover: "Finding files",
  hash: "Reading files",
  finish: "Grouping discs",
  purge: "Forgetting files",
};

export interface Reading {
  done: number;
  total: number | null;
  /** Share of the work done, by size: one disc image takes as long as thousands of cartridges. */
  part: number | null;
  failed: number;
  label: string;
  file?: string | null;
  filesPerSec?: number | null;
  bytesPerSec?: number | null;
  eta?: number | null;
  moving: boolean;
}

export function readJob(job: Job): Reading {
  const p = job.progress;
  const known = p.phase !== "discover" && p.total !== undefined;
  const moving = job.state === "running";
  let label = p.phase ? PHASES[p.phase] : "Waiting to start";
  if (job.state === "paused") label = "Paused";
  else if (job.state === "pausing") label = "Pausing at a safe point";
  else if (job.state === "cancelling") label = "Stopping at a safe point";
  else if (job.state === "resuming") label = "Resuming shortly";
  else if (job.state === "done") label = "Finished";
  else if (job.state === "failed") label = "Failed";
  else if (job.state === "cancelled") label = "Cancelled";
  const nothingToRead = job.state === "done" && !p.total;
  const done = nothingToRead ? 1 : known ? (p.done ?? 0) : (p.found ?? 0);
  const total = nothingToRead ? 1 : known ? p.total! : null;
  let part = total === null ? null : total === 0 ? 1 : done / total;
  if (part !== null && p.bytes_total && p.bytes_done !== undefined) part = p.bytes_done / p.bytes_total;
  return {
    part: part === null ? null : Math.min(1, part),
    done,
    total,
    failed: job.failed_items,
    label,
    file: moving ? p.current : null,
    filesPerSec: moving ? p.files_per_sec : null,
    bytesPerSec: moving ? p.bytes_per_sec : null,
    eta: moving ? p.eta : null,
    moving,
  };
}

/**
 * The handheld screen. Each block stands for the same share of the data to read, so it fills
 * at a steady pace whether the job is 50 files or 500,000.
 */
export function Lcd({ reading, name }: { reading: Reading; name: string }) {
  const { part } = reading;
  const filled = part === null ? 0 : Math.floor(part * CELLS);
  const bad =
    reading.failed && reading.total
      ? Math.min(filled, Math.max(1, Math.round((reading.failed / reading.total) * CELLS)))
      : 0;
  const single = reading.total === 1 && !reading.moving;
  return (
    <div className="lcd" data-moving={reading.moving} data-unknown={part === null}>
      <div className="lcd-top">
        <span className="lcd-label">{reading.label}</span>
        <span className="lcd-figure">
          {part === null ? `${count(reading.done)} found` : `${Math.floor(part * 100)}%`}
        </span>
      </div>
      <div
        className="lcd-map"
        role="progressbar"
        aria-label={name}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={part === null ? undefined : Math.floor(part * 100)}
      >
        {Array.from({ length: CELLS }, (_, i) => (
          <i
            key={i}
            data-cell={
              i < bad ? "bad" : i < filled ? "done" : i === filled && reading.moving ? "now" : undefined
            }
          />
        ))}
      </div>
      <p className="lcd-file">{reading.file ?? "\u00a0"}</p>
      <div className="lcd-stats">
        {part !== null && !single && (
          <span>
            {count(reading.done)} of {count(reading.total)} files
          </span>
        )}
        {reading.failed > 0 && <span>{count(reading.failed)} failed</span>}
        {(reading.filesPerSec ?? 0) >= 1 ? <span>{count(Math.round(reading.filesPerSec!))} files/s</span> : null}
        {reading.bytesPerSec ? <span>{bytes(reading.bytesPerSec)}/s</span> : null}
        {reading.eta != null && <span>{duration(reading.eta)} left</span>}
      </div>
    </div>
  );
}

export function MiniBar({ job }: { job: Job }) {
  const reading = readJob(job);
  const { part } = reading;
  return (
    <div
      className="mini"
      role="progressbar"
      aria-label={`${job.title} progress`}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={part === null ? undefined : Math.floor(part * 100)}
      data-state={job.state}
      data-unknown={part === null && job.state === "running"}
    >
      <i style={{ width: `${(part ?? 0) * 100}%` }} />
    </div>
  );
}
