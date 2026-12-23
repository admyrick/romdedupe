import { GripVertical } from "lucide-react";
import { type KeyboardEvent, type PointerEvent, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { get, type Job, type JobList, send, type Settings } from "../api";
import { JobButtons } from "../components/JobButtons";
import { MiniBar } from "../components/Lcd";
import { StateTag } from "../components/StateTag";
import { ago, duration, plural } from "../format";
import { elapsed, useAction, useNow, usePageTitle } from "../hooks";
import { isFinished, mergeJobs, reload, useLive } from "../live";
import { summarise, toastError } from "../toasts";

type Drop = { id: number; side: "before" | "after" };

export function QueuePage() {
  usePageTitle("Queue");
  const live = useLive();
  const now = useNow();
  const [older, setOlder] = useState<Job[]>([]);
  const [moreOlder, setMoreOlder] = useState<boolean | null>(null);
  const [dragging, setDragging] = useState<number | null>(null);
  const [drop, setDrop] = useState<Drop | null>(null);
  const list = useRef<HTMLUListElement>(null);

  const active = live.jobs.filter((job) => !isFinished(job));
  const running = active.filter((job) => job.running_since !== null);
  const waiting = active.filter((job) => job.running_since === null);
  const recent = live.jobs.filter(isFinished);
  const shown = new Set(recent.map((job) => job.id));
  const finished = [...recent, ...older.filter((job) => !shown.has(job.id))];
  const clearable = finished.some((job) => job.state !== "failed");

  const [move] = useAction(async (id: number, target: Drop) => {
    const body = target.side === "before" ? { before_id: target.id } : { after_id: target.id };
    mergeJobs([await send<Job>("POST", `/jobs/${id}/move`, body)]);
  });
  const [setPriority] = useAction(async (id: number, priority: number) => {
    mergeJobs([await send<Job>("PATCH", `/jobs/${id}`, { priority })]);
  });
  const [clear, clearing] = useAction(async () => {
    await send("POST", "/jobs/clear-finished");
    setOlder([]);
    setMoreOlder(null);
    await reload();
  });
  const [loadOlder, loading] = useAction(async () => {
    const last = finished.at(-1);
    const page = await get<JobList>(`/jobs?before=${last?.id ?? ""}&limit=100`);
    setOlder((prev) => [...prev, ...page.jobs.filter(isFinished)]);
    setMoreOlder(page.more);
  });

  const onHandleDown = (event: PointerEvent<HTMLButtonElement>, job: Job): void => {
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    setDragging(job.id);
  };
  const onHandleMove = (event: PointerEvent, job: Job): void => {
    if (dragging !== job.id) return;
    const rows = [...(list.current?.querySelectorAll<HTMLElement>("[data-job]") ?? [])];
    let next: Drop | null = null;
    for (const row of rows) {
      const id = Number(row.dataset.job);
      const box = row.getBoundingClientRect();
      if (event.clientY >= box.top + box.height / 2) next = { id, side: "after" };
      else {
        next ??= { id, side: "before" };
        break;
      }
    }
    setDrop(next);
  };
  const onHandleUp = (job: Job): void => {
    const from = waiting.findIndex((other) => other.id === job.id);
    const to = drop && waiting.findIndex((other) => other.id === drop.id);
    if (drop && to !== null && drop.id !== job.id) {
      const stays = (drop.side === "after" && to === from - 1) || (drop.side === "before" && to === from + 1);
      if (!stays) void move(job.id, drop);
    }
    setDragging(null);
    setDrop(null);
  };
  const onHandleKey = (event: KeyboardEvent, job: Job): void => {
    const step = event.key === "ArrowUp" ? -1 : event.key === "ArrowDown" ? 1 : 0;
    if (!step) return;
    event.preventDefault();
    const neighbour = waiting[waiting.findIndex((other) => other.id === job.id) + step];
    if (neighbour) void move(job.id, { id: neighbour.id, side: step < 0 ? "before" : "after" });
  };

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Queue</h1>
          <p className="quiet">
            {active.length ? `${running.length} running, ${waiting.length} waiting` : "Nothing is running"}
          </p>
        </div>
        <Concurrency />
      </div>

      {running.length > 0 && (
        <ul className="jobs">
          {running.map((job) => (
            <JobRow key={job.id} job={job} now={now} />
          ))}
        </ul>
      )}

      <h2>Up next</h2>
      {waiting.length === 0 ? (
        <p className="quiet">
          Nothing is waiting. Start a scan from <Link to="/">Libraries</Link>.
        </p>
      ) : (
        <ul className="jobs" ref={list}>
          {waiting.map((job) => (
            <JobRow
              key={job.id}
              job={job}
              now={now}
              dragging={dragging === job.id}
              drop={drop?.id === job.id && dragging !== job.id ? drop.side : undefined}
              onPriority={(value) => void setPriority(job.id, value)}
              handle={
                <button
                  type="button"
                  className="handle"
                  aria-label={`Move ${job.title}. Use the up and down arrow keys.`}
                  onPointerDown={(e) => onHandleDown(e, job)}
                  onPointerMove={(e) => onHandleMove(e, job)}
                  onPointerUp={() => onHandleUp(job)}
                  onPointerCancel={() => {
                    setDragging(null);
                    setDrop(null);
                  }}
                  onKeyDown={(e) => onHandleKey(e, job)}
                >
                  <GripVertical size={18} aria-hidden />
                </button>
              }
            />
          ))}
        </ul>
      )}

      <div className="section-head">
        <h2>Finished</h2>
        <button type="button" className="button" disabled={!clearable || clearing} onClick={() => void clear()}>
          Clear finished
        </button>
      </div>
      {finished.length === 0 ? (
        <p className="quiet">Finished jobs are listed here. Failed ones stay until you dismiss them.</p>
      ) : (
        <ul className="jobs">
          {finished.map((job) => (
            <JobRow key={job.id} job={job} now={now} />
          ))}
        </ul>
      )}
      {(moreOlder ?? live.more) && (
        <button type="button" className="button" disabled={loading} onClick={() => void loadOlder()}>
          Show older jobs
        </button>
      )}
    </>
  );
}

function JobRow({
  job,
  now,
  handle,
  dragging = false,
  drop,
  onPriority,
}: {
  job: Job;
  now: number;
  handle?: React.ReactNode;
  dragging?: boolean;
  drop?: "before" | "after";
  onPriority?: (value: number) => void;
}) {
  const time = elapsed(job, now);
  return (
    <li className="job" data-job={job.id} data-dragging={dragging} data-drop={drop}>
      {handle ?? <span className="handle-gap" />}
      <div className="job-title">
        <Link to={`/jobs/${job.id}`}>{job.title}</Link>
        {isFinished(job) ? (
          <span className={job.state === "failed" ? "warn small" : "quiet small"}>{summarise(job)}</span>
        ) : (
          job.progress.phase && <MiniBar job={job} />
        )}
      </div>
      <StateTag state={job.state} />
      {onPriority ? (
        <select
          aria-label={`Priority of ${job.title}`}
          value={job.priority}
          onChange={(e) => onPriority(Number(e.target.value))}
        >
          <option value={1}>High</option>
          <option value={0}>Normal</option>
          <option value={-1}>Low</option>
        </select>
      ) : (
        <span className="quiet small">
          {isFinished(job) && job.finished_at
            ? ago(job.finished_at, now)
            : job.progress.eta != null
              ? `${duration(job.progress.eta)} left`
              : ""}
        </span>
      )}
      <span className="quiet small time" title="Time spent working">
        {job.started_at ? duration(time) : ""}
      </span>
      <JobButtons job={job} compact />
    </li>
  );
}

function Concurrency() {
  const [settings, setSettings] = useState<Settings | null>(null);
  useEffect(() => {
    get<Settings>("/settings").then(setSettings, toastError);
  }, []);
  const [change] = useAction(async (changes: Partial<Settings>) => {
    setSettings(await send<Settings>("PATCH", "/settings", changes));
  });
  if (!settings) return null;
  return (
    <div className="inline-fields">
      <label>
        Jobs at once
        <select
          value={settings.max_concurrent_jobs}
          onChange={(e) => void change({ max_concurrent_jobs: Number(e.target.value) })}
        >
          {[1, 2, 3, 4, 6, 8].map((n) => (
            <option key={n}>{n}</option>
          ))}
        </select>
      </label>
      <label title="Applies to jobs that start from now on">
        Files at once per job
        <select
          value={settings.hash_threads}
          onChange={(e) => void change({ hash_threads: Number(e.target.value) })}
        >
          <option value={0}>Suit the drive</option>
          {[1, 2, 3, 4, 6, 8].map((n) => (
            <option key={n} value={n}>
              {plural(n, "file")}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}
