import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router";
import { ApiError, type FailedItem, get, type Job, type LogLine, send } from "../api";
import { Skeleton } from "../components/FolderPicker";
import { JobButtons } from "../components/JobButtons";
import { Lcd, readJob } from "../components/Lcd";
import { StateTag } from "../components/StateTag";
import { bytes, clock, count, duration, plural } from "../format";
import { elapsed, useAction, useNow, usePageTitle } from "../hooks";
import { isFinished, mergeJobs, onLog, useLive } from "../live";
import { toast, toastError } from "../toasts";

export function JobPage() {
  const id = Number(useParams().id);
  const { jobs } = useLive();
  const [fetched, setFetched] = useState<Job | null>(null);
  const [gone, setGone] = useState(false);
  const live = jobs.find((job) => job.id === id);
  const job = live ?? (fetched?.id === id ? fetched : null);
  const now = useNow(!!job && !isFinished(job));
  usePageTitle(job?.title ?? "Job");

  useEffect(() => {
    setGone(false);
    // Older or dismissed jobs are not in the live list.
    get<Job>(`/jobs/${id}`).then(setFetched, (e: Error) => {
      if (e instanceof ApiError && [404, 422].includes(e.status)) setGone(true);
      else toastError(e);
    });
  }, [id]);

  if (gone)
    return (
      <div className="empty">
        <h2>That job doesn't exist</h2>
        <Link className="button" to="/queue">
          Open queue
        </Link>
      </div>
    );
  if (!job) return <Skeleton rows={6} />;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{job.title}</h1>
          <p className="job-meta">
            <StateTag state={job.state} />
            <span className="quiet">
              {job.started_at ? `Working time ${duration(elapsed(job, now))}` : "Not started"}
            </span>
          </p>
        </div>
        <JobButtons job={job} />
      </div>
      {job.error && <p className="notice bad">{job.error}</p>}
      {job.result?.outcome === "unavailable" ? (
        <p className="notice">
          Skipped, and nothing was changed. {job.result.reason} Connect the drive and scan again.
        </p>
      ) : (
        <Lcd reading={readJob(job)} name={`${job.title} progress`} />
      )}
      <Summary job={job} />
      {job.failed_items > 0 && <FailedItems job={job} />}
      <Log jobId={id} following={!isFinished(job)} />
    </>
  );
}

function Summary({ job }: { job: Job }) {
  const r = job.result;
  if (!r || (r.outcome !== "scanned" && r.outcome !== "retried")) return null;
  const rows: [string, number | undefined][] = [
    ["Found", r.found],
    ["New", r.new],
    ["Changed", r.changed],
    ["No longer there", r.missing],
    ["On a disconnected drive", r.offline],
    ["Read", (r.hashed_files ?? 0) - (r.hashed_quick ?? 0)],
    ["Only the date changed", r.hashed_quick],
    ["Failed", r.hashed_errors],
    ["Multi-file games", r.sets],
    ["Other files ignored", r.ignored],
  ];
  return (
    <dl className="summary">
      {rows
        .filter(([, value], i) => value || i === 0)
        .map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{count(value)}</dd>
          </div>
        ))}
      {!!r.hashed_bytes && (
        <div>
          <dt>Size read</dt>
          <dd>{bytes(r.hashed_bytes)}</dd>
        </div>
      )}
    </dl>
  );
}

function FailedItems({ job }: { job: Job }) {
  const [items, setItems] = useState<FailedItem[]>([]);
  const [more, setMore] = useState(false);
  const [selected, setSelected] = useState<ReadonlySet<number>>(new Set());

  const load = useCallback(
    async (after: number) => {
      const page = await get<{ items: FailedItem[]; more: boolean }>(`/jobs/${job.id}/items?after=${after}`);
      setItems((prev) => (after ? [...prev, ...page.items] : page.items));
      setMore(page.more);
    },
    [job.id],
  );
  useEffect(() => {
    load(0).catch(toastError);
  }, [load, job.failed_items]);

  const retryable = items.filter((item) => item.retryable);
  const chosen = retryable.filter((item) => selected.has(item.id));
  const allChosen = retryable.length > 0 && chosen.length === retryable.length;
  const ready = isFinished(job);
  const [retry, busy] = useAction(async () => {
    const result = await send<{ job: Job; files: number }>("POST", `/jobs/${job.id}/retry-items`, {
      item_ids: chosen.map((item) => item.id),
    });
    mergeJobs([result.job]);
    setSelected(new Set());
    toast({
      tone: "good",
      text: `Trying ${plural(result.files, "file")} again.`,
      link: { to: `/jobs/${result.job.id}`, label: "Watch progress" },
    });
  });

  return (
    <section aria-label="Failed files">
      <div className="section-head">
        <h2>{plural(job.failed_items, "failed file")}</h2>
        {retryable.length > 0 && (
          <button
            type="button"
            className="button"
            disabled={busy || !ready}
            title={ready ? undefined : "Available once this job has ended"}
            onClick={() => void retry()}
          >
            {chosen.length ? `Retry ${chosen.length} selected` : "Retry all"}
          </button>
        )}
      </div>
      <div className="table-wrap">
        <table className="failed">
          <thead>
            <tr>
              <th className="tick">
                <input
                  type="checkbox"
                  aria-label="Select all listed files"
                  checked={allChosen}
                  disabled={!retryable.length}
                  onChange={() => setSelected(allChosen ? new Set() : new Set(retryable.map((i) => i.id)))}
                />
              </th>
              <th>File</th>
              <th>Reason</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.id}>
                <td className="tick">
                  <input
                    type="checkbox"
                    aria-label={`Select ${item.ref}`}
                    disabled={!item.retryable}
                    checked={selected.has(item.id)}
                    onChange={() =>
                      setSelected((prev) => {
                        const next = new Set(prev);
                        if (!next.delete(item.id)) next.add(item.id);
                        return next;
                      })
                    }
                  />
                </td>
                <td className="path">{item.ref}</td>
                <td data-label="Reason">{item.error}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {more && (
        <button
          type="button"
          className="button"
          onClick={() => load(items.at(-1)?.id ?? 0).catch(toastError)}
        >
          Show more
        </button>
      )}
    </section>
  );
}

const KEEP_LINES = 1000;

function Log({ jobId, following }: { jobId: number; following: boolean }) {
  const [lines, setLines] = useState<LogLine[]>([]);
  const [more, setMore] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const atEnd = useRef(true);
  const { connection } = useLive();

  const merge = useCallback((incoming: LogLine[]) => {
    setLines((prev) => {
      const byId = new Map(prev.map((line) => [line.id, line]));
      for (const line of incoming) byId.set(line.id, line);
      return [...byId.values()].sort((a, b) => a.id - b.id).slice(-KEEP_LINES);
    });
  }, []);

  useEffect(() => {
    setLines([]);
    const unsubscribe = onLog((line) => {
      if (line.job_id === jobId) merge([line]);
    });
    return unsubscribe;
  }, [jobId, merge]);

  // Also reloads after the stream drops, to fill any gap.
  useEffect(() => {
    get<{ lines: LogLine[]; more: boolean }>(`/jobs/${jobId}/logs`).then((page) => {
      merge(page.lines);
      setMore(page.more);
    }, toastError);
  }, [jobId, merge, connection, following]);

  useLayoutEffect(() => {
    if (atEnd.current && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [lines]);

  const older = async (): Promise<void> => {
    atEnd.current = false;
    const page = await get<{ lines: LogLine[]; more: boolean }>(
      `/jobs/${jobId}/logs?before=${lines[0]?.id ?? ""}`,
    );
    setLines((prev) => [...page.lines, ...prev]);
    setMore(page.more);
  };

  return (
    <section aria-label="Log">
      <h2>Log</h2>
      <div
        className="log"
        ref={box}
        tabIndex={0}
        onScroll={(e) => {
          const el = e.currentTarget;
          atEnd.current = el.scrollHeight - el.scrollTop - el.clientHeight < 30;
        }}
      >
        {more && (
          <button type="button" className="link" onClick={() => older().catch(toastError)}>
            Show earlier lines
          </button>
        )}
        {lines.map((line) => (
          <p key={line.id} data-level={line.level}>
            <time>{clock(line.ts)}</time>
            <span>{line.message}</span>
          </p>
        ))}
        {lines.length === 0 && <p>Nothing logged yet.</p>}
      </div>
    </section>
  );
}
