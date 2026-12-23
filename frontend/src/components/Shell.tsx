import {
  Activity,
  FolderOpen,
  ListOrdered,
  type LucideIcon,
  Moon,
  PanelRightOpen,
  Sun,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router";
import { get, type Job, type Status } from "../api";
import { duration, plural } from "../format";
import { isFinished, useLive } from "../live";
import { dismissToast, summarise, useToasts } from "../toasts";
import { JobButtons } from "./JobButtons";
import { MiniBar, readJob } from "./Lcd";
import { StateTag } from "./StateTag";

const PAGES: { to: string; label: string; icon: LucideIcon }[] = [
  { to: "/", label: "Libraries", icon: FolderOpen },
  { to: "/queue", label: "Queue", icon: ListOrdered },
  { to: "/progress", label: "Progress", icon: Activity },
];

/** Average of the running jobs, or null while any of them is still counting files. */
function overall(jobs: Job[]): number | null {
  const parts = jobs.map((job) => readJob(job).part);
  if (!parts.length || parts.includes(null)) return null;
  return parts.reduce<number>((sum, part) => sum + part!, 0) / parts.length;
}

function JobBadge({ onOpen, open }: { onOpen: () => void; open: boolean }) {
  const { jobs, loaded } = useLive();
  const running = jobs.filter((job) => job.running_since !== null);
  const waiting = jobs.filter((job) => job.state === "queued" || job.state === "resuming").length;
  const failed = jobs.filter((job) => job.state === "failed").length;
  const part = overall(running);
  let text = "No jobs running";
  if (running.length) {
    text = `${plural(running.length, "job")} running`;
    if (part !== null) text += `, ${Math.floor(part * 100)}%`;
  } else if (waiting) text = `${plural(waiting, "job")} waiting`;
  return (
    <button
      type="button"
      className="badge"
      onClick={onOpen}
      aria-expanded={open}
      data-running={running.length > 0}
    >
      {running.length > 0 && (
        <span className="badge-bar" style={{ width: `${(part ?? 0) * 100}%` }} aria-hidden />
      )}
      <span className="badge-text">{loaded ? text : "Loading jobs"}</span>
      {failed > 0 && <span className="badge-failed">{failed} failed</span>}
      <PanelRightOpen size={16} aria-hidden />
    </button>
  );
}

function JobPanel({ onClose }: { onClose: () => void }) {
  const { jobs } = useLive();
  const ref = useRef<HTMLElement>(null);
  useEffect(() => {
    ref.current?.focus();
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  const active = jobs.filter((job) => !isFinished(job));
  const finished = jobs.filter(isFinished).slice(0, 8);
  return (
    <aside className="panel" ref={ref} tabIndex={-1} aria-label="Jobs">
      <header>
        <h2>Jobs</h2>
        <button type="button" className="icon-button" onClick={onClose} aria-label="Close jobs">
          <X size={18} aria-hidden />
        </button>
      </header>
      {jobs.length === 0 && <p className="quiet">Nothing here yet. Scans you start show up here.</p>}
      <ul>
        {[...active, ...finished].map((job) => (
          <li key={job.id}>
            <div className="panel-row">
              <Link to={`/jobs/${job.id}`}>{job.title}</Link>
              <JobButtons job={job} compact />
            </div>
            <div className="panel-row small">
              <StateTag state={job.state} />
              {job.state === "running" && job.progress.eta != null && (
                <span className="quiet">{duration(job.progress.eta)} left</span>
              )}
            </div>
            {isFinished(job) ? (
              <p className="quiet small">{summarise(job)}</p>
            ) : (
              job.started_at !== null && <MiniBar job={job} />
            )}
          </li>
        ))}
      </ul>
      <Link className="button" to="/queue">
        Open queue
      </Link>
    </aside>
  );
}

function Toasts() {
  const toasts = useToasts();
  return (
    <div className="toasts" aria-live="polite">
      {toasts.slice(-5).map((toast) => (
        <div key={toast.id} className="toast" data-tone={toast.tone} role={toast.tone === "bad" ? "alert" : undefined}>
          <p>
            {toast.text}{" "}
            {toast.link && (
              <Link to={toast.link.to} onClick={() => dismissToast(toast.id)}>
                {toast.link.label}
              </Link>
            )}
          </p>
          <button
            type="button"
            className="icon-button"
            onClick={() => dismissToast(toast.id)}
            aria-label="Dismiss message"
          >
            <X size={16} aria-hidden />
          </button>
        </div>
      ))}
    </div>
  );
}

function ThemeButton() {
  const [dark, setDark] = useState(
    () =>
      (document.documentElement.dataset.theme ??
        (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark",
  );
  const toggle = (): void => {
    const next = dark ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    setDark(!dark);
    try {
      localStorage.setItem("theme", next);
    } catch {
      // Storage can be blocked. The choice lasts until the page closes.
    }
  };
  return (
    <button
      type="button"
      className="icon-button"
      onClick={toggle}
      aria-label={dark ? "Use light theme" : "Use dark theme"}
      title={dark ? "Use light theme" : "Use dark theme"}
    >
      {dark ? <Sun size={18} aria-hidden /> : <Moon size={18} aria-hidden />}
    </button>
  );
}

function Notices() {
  const { connection } = useLive();
  const [status, setStatus] = useState<Status | null>(null);
  useEffect(() => {
    const check = (): void => {
      get<Status>("/status").then(setStatus, () => undefined);
    };
    check();
    const timer = window.setInterval(check, 30_000);
    return () => window.clearInterval(timer);
  }, []);
  if (connection === "offline")
    return (
      <p className="notice bad" role="alert">
        Can't reach the server. Jobs keep running there; this page reconnects by itself.
      </p>
    );
  if (connection === "polling")
    return <p className="notice">Live updates dropped. Refreshing every few seconds instead.</p>;
  if (status && !status.worker)
    return (
      <p className="notice bad" role="alert">
        The worker isn't responding, so jobs won't start. It restarts by itself; if this stays, check
        the container log.
      </p>
    );
  return null;
}

export function Shell() {
  const [panel, setPanel] = useState(false);
  const { pathname } = useLocation();
  useEffect(() => setPanel(false), [pathname]);
  return (
    <div className="shell">
      <a className="skip" href="#main">
        Skip to content
      </a>
      <header className="top">
        <Link to="/" className="wordmark">
          <img src="/icon.svg" alt="" width={26} height={26} />
          ROMDedupe
        </Link>
        <nav aria-label="Pages">
          {PAGES.map(({ to, label, icon: Icon }) => (
            <NavLink key={to} to={to} end={to === "/"}>
              <Icon size={18} aria-hidden />
              {label}
            </NavLink>
          ))}
        </nav>
        <div className="top-end">
          <JobBadge open={panel} onOpen={() => setPanel((open) => !open)} />
          <ThemeButton />
        </div>
      </header>
      <Notices />
      <main id="main">
        <Outlet />
      </main>
      {panel && <JobPanel onClose={() => setPanel(false)} />}
      <Toasts />
    </div>
  );
}
