import { Link } from "react-router";
import { JobButtons } from "../components/JobButtons";
import { Lcd, MiniBar, readJob } from "../components/Lcd";
import { StateTag } from "../components/StateTag";
import { duration } from "../format";
import { elapsed, useNow, usePageTitle } from "../hooks";
import { isFinished, useLive } from "../live";
import { summarise } from "../toasts";

export function ProgressPage() {
  usePageTitle("Progress");
  const { jobs, loaded } = useLive();
  const now = useNow();
  const active = jobs.filter((job) => !isFinished(job));
  const running = active.filter((job) => job.running_since !== null || job.started_at !== null);
  const waiting = active.length - running.length;
  const last = jobs.find(isFinished);

  if (!loaded) return null;
  if (!running.length)
    return (
      <>
        <h1>Progress</h1>
        <div className="empty">
          <h2>{waiting ? "Scans are about to start" : "Nothing is being scanned"}</h2>
          {last && !waiting ? (
            <p>
              Last job: <Link to={`/jobs/${last.id}`}>{last.title}</Link>. {summarise(last)}
            </p>
          ) : (
            <p>Start a scan and follow it here. You can close this page; scans keep running.</p>
          )}
          <Link className="button primary" to="/">
            Go to libraries
          </Link>
        </div>
      </>
    );

  // The run is whatever was started together with the jobs on screen.
  const runs = new Set(running.map((job) => job.run_id).filter(Boolean));
  const batch = jobs.filter((job) => job.run_id && runs.has(job.run_id));
  const finished = batch.filter(isFinished).length;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Progress</h1>
          <p className="quiet">You can close this page. Scans keep running on the server.</p>
        </div>
      </div>
      {batch.length > 1 && (
        <section className="overall" aria-label="All libraries in this run">
          <div className="section-head">
            <h2>
              {finished} of {batch.length} libraries finished
            </h2>
          </div>
          <ul className="run">
            {batch
              .toSorted((a, b) => a.id - b.id)
              .map((job) => (
                <li key={job.id}>
                  <Link to={`/jobs/${job.id}`}>{job.title.replace(/^(Full scan|Scan) of /, "")}</Link>
                  <MiniBar job={job} />
                  <StateTag state={job.state} />
                </li>
              ))}
          </ul>
        </section>
      )}
      {running.map((job) => (
        <section key={job.id} className="watch">
          <div className="section-head">
            <h2>
              <Link to={`/jobs/${job.id}`}>{job.title}</Link>
            </h2>
            <span className="quiet">{duration(elapsed(job, now))}</span>
            <JobButtons job={job} />
          </div>
          <Lcd reading={readJob(job)} name={`${job.title} progress`} />
        </section>
      ))}
    </>
  );
}
