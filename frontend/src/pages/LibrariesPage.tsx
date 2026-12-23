import { FolderPlus, Pencil, RefreshCw, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { get, type Job, type Library, type ScanResult, send, type System } from "../api";
import { Dialog } from "../components/Dialog";
import { FolderPicker, PatternFields, Skeleton } from "../components/FolderPicker";
import { readJob } from "../components/Lcd";
import { driveLabel, SystemSelect, toPatterns } from "../components/LibraryFields";
import { StateTag } from "../components/StateTag";
import { ago, bytes, count, plural } from "../format";
import { useAction, useNow, usePageTitle } from "../hooks";
import { isFinished, mergeJobs, reload, useLive } from "../live";
import { toast, toastError } from "../toasts";

export function LibrariesPage() {
  usePageTitle("Libraries");
  const { jobs } = useLive();
  const now = useNow();
  const [libraries, setLibraries] = useState<Library[] | null>(null);
  const [systems, setSystems] = useState<System[]>([]);
  const [selected, setSelected] = useState<ReadonlySet<number>>(new Set());
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<Library | null>(null);
  const [removing, setRemoving] = useState<Library | null>(null);

  const refresh = useCallback(() => {
    get<Library[]>("/libraries").then(setLibraries, toastError);
  }, []);
  // Totals change when a job on a library ends.
  const settled = jobs.filter(isFinished).length;
  useEffect(refresh, [refresh, settled]);
  useEffect(() => {
    get<System[]>("/systems").then(setSystems, toastError);
  }, []);

  const activeByLibrary = useMemo(() => {
    const map = new Map<number, Job>();
    for (const job of jobs) if (job.library_id !== null && !isFinished(job)) map.set(job.library_id, job);
    return map;
  }, [jobs]);

  const [scan, scanning] = useAction(async (ids: number[], options: { full?: boolean; accept_empty?: boolean } = {}) => {
    const result = await send<ScanResult>("POST", "/jobs", { type: "scan", library_ids: ids, ...options });
    mergeJobs(result.jobs);
    if (result.jobs.length) {
      toast({
        tone: "good",
        text: `${plural(result.jobs.length, "scan")} queued.`,
        link: { to: "/progress", label: "Watch progress" },
      });
    } else toast({ tone: "plain", text: "Already being scanned" });
    setSelected(new Set());
  });

  if (!libraries) return <Skeleton rows={5} />;

  const chosen = libraries.filter((lib) => selected.has(lib.id)).map((lib) => lib.id);
  const allChosen = libraries.length > 0 && chosen.length === libraries.length;
  const total = libraries.reduce((sum, lib) => sum + lib.file_count, 0);
  const size = libraries.reduce((sum, lib) => sum + lib.total_bytes, 0);

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Libraries</h1>
          {libraries.length > 0 && (
            <p className="quiet">
              {plural(total, "file")}, {bytes(size)}
            </p>
          )}
        </div>
        <div className="buttons">
          {libraries.length > 0 && (
            <>
              {chosen.length > 0 && (
                <button
                  type="button"
                  className="button"
                  disabled={scanning}
                  onClick={() => void scan(chosen, { full: true })}
                  title="Read every file again, even unchanged ones"
                >
                  Read everything again
                </button>
              )}
              <button
                type="button"
                className="button"
                disabled={scanning}
                onClick={() => void scan(chosen)}
              >
                <RefreshCw size={16} aria-hidden />
                {chosen.length ? `Scan ${chosen.length} selected` : "Scan all"}
              </button>
            </>
          )}
          <button type="button" className="button primary" onClick={() => setAdding(true)}>
            <FolderPlus size={16} aria-hidden />
            Add folders
          </button>
        </div>
      </div>

      {libraries.length === 0 ? (
        <div className="empty">
          <h2>Add your first ROM folder</h2>
          <p>
            Pick folders from the drives you mounted. Scanning only reads files; nothing is moved,
            renamed or deleted.
          </p>
          <button type="button" className="button primary" onClick={() => setAdding(true)}>
            <FolderPlus size={16} aria-hidden />
            Add folders
          </button>
        </div>
      ) : (
        <div className="table-wrap">
          <table className="libraries">
            <thead>
              <tr>
                <th className="tick">
                  <input
                    type="checkbox"
                    aria-label="Select all libraries"
                    checked={allChosen}
                    onChange={() => setSelected(allChosen ? new Set() : new Set(libraries.map((l) => l.id)))}
                  />
                </th>
                <th>Library</th>
                <th>System</th>
                <th className="num">Files</th>
                <th className="num">Size</th>
                <th>Last scan</th>
                <th>
                  <span className="sr">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {libraries.map((lib) => {
                const job = activeByLibrary.get(lib.id);
                return (
                  <tr key={lib.id} data-selected={selected.has(lib.id)}>
                    <td className="tick">
                      <input
                        type="checkbox"
                        aria-label={`Select ${lib.name}`}
                        checked={selected.has(lib.id)}
                        onChange={() =>
                          setSelected((prev) => {
                            const next = new Set(prev);
                            if (!next.delete(lib.id)) next.add(lib.id);
                            return next;
                          })
                        }
                      />
                    </td>
                    <td className="main-cell">
                      <strong>{lib.name}</strong>
                      <span className="quiet small path">{lib.path}</span>
                      <span className="quiet small">{driveLabel(lib.drive)}</span>
                      {(lib.availability === "unavailable" || lib.availability === "partial") && (
                        <span className="warn small">
                          {lib.availability === "unavailable" ? "Not available. " : ""}
                          {lib.availability_note}{" "}
                          {lib.availability_note?.startsWith("The folder is empty") && !job && (
                            <button
                              type="button"
                              className="link"
                              onClick={() => void scan([lib.id], { accept_empty: true })}
                            >
                              I emptied it, scan anyway
                            </button>
                          )}
                        </span>
                      )}
                    </td>
                    <td data-label="System">
                      {systems.find((s) => s.key === lib.system)?.name ?? "Per folder"}
                    </td>
                    <td className="num" data-label="Files">
                      {count(lib.file_count)}
                      {lib.error_count > 0 && lib.last_scan_job && (
                        <Link className="warn small block" to={`/jobs/${lib.last_scan_job}`}>
                          {count(lib.error_count)} unreadable
                        </Link>
                      )}
                    </td>
                    <td className="num" data-label="Size">
                      {bytes(lib.total_bytes)}
                    </td>
                    <td data-label="Last scan">
                      {job ? <JobLink job={job} /> : lib.last_scan_at ? ago(lib.last_scan_at, now) : "Never"}
                    </td>
                    <td className="row-actions">
                      <button
                        type="button"
                        className="icon-button"
                        disabled={!!job || scanning}
                        onClick={() => void scan([lib.id])}
                        aria-label={`Scan ${lib.name}`}
                        title="Scan"
                      >
                        <RefreshCw size={16} aria-hidden />
                      </button>
                      <button
                        type="button"
                        className="icon-button"
                        onClick={() => setEditing(lib)}
                        aria-label={`Edit ${lib.name}`}
                        title="Edit"
                      >
                        <Pencil size={16} aria-hidden />
                      </button>
                      <button
                        type="button"
                        className="icon-button"
                        disabled={!!job}
                        onClick={() => setRemoving(lib)}
                        aria-label={`Remove ${lib.name}`}
                        title={job ? "Cancel its scan first" : "Remove"}
                      >
                        <Trash2 size={16} aria-hidden />
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {adding && <FolderPicker systems={systems} onClose={() => setAdding(false)} onAdded={refresh} />}
      {editing && (
        <EditLibrary library={editing} systems={systems} onClose={() => setEditing(null)} onSaved={refresh} />
      )}
      {removing && (
        <RemoveLibrary library={removing} onClose={() => setRemoving(null)} onRemoved={refresh} />
      )}
    </>
  );
}

function JobLink({ job }: { job: Job }) {
  const { part } = readJob(job);
  return (
    <Link to={`/jobs/${job.id}`} className="job-link">
      <StateTag state={job.state} />
      {job.state === "running" && part !== null && <span>{Math.floor(part * 100)}%</span>}
    </Link>
  );
}

function EditLibrary({
  library,
  systems,
  onClose,
  onSaved,
}: {
  library: Library;
  systems: System[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const [name, setName] = useState(library.name);
  const [system, setSystem] = useState(library.system);
  const [include, setInclude] = useState(library.include_patterns.join("\n"));
  const [exclude, setExclude] = useState(library.exclude_patterns.join("\n"));
  const [save, saving] = useAction(async () => {
    await send("PATCH", `/libraries/${library.id}`, {
      name: name.trim(),
      system,
      include_patterns: toPatterns(include),
      exclude_patterns: toPatterns(exclude),
    });
    toast({ tone: "good", text: "Library saved. Changes apply from the next scan." });
    onSaved();
    onClose();
  });
  return (
    <Dialog
      title={`Edit ${library.name}`}
      onClose={onClose}
      footer={
        <button
          type="button"
          className="button primary"
          disabled={!name.trim() || saving}
          onClick={() => void save()}
        >
          Save library
        </button>
      }
    >
      <div className="fields">
        <label>
          Name
          <input type="text" value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
        </label>
        <label>
          System
          <SystemSelect systems={systems} value={system} label="System" onChange={setSystem} />
        </label>
      </div>
      <PatternFields include={include} exclude={exclude} onInclude={setInclude} onExclude={setExclude} />
    </Dialog>
  );
}

function RemoveLibrary({
  library,
  onClose,
  onRemoved,
}: {
  library: Library;
  onClose: () => void;
  onRemoved: () => void;
}) {
  const [remove, busy] = useAction(async () => {
    await send("DELETE", `/libraries/${library.id}`);
    onRemoved();
    onClose();
    await reload();
  });
  return (
    <Dialog
      title={`Remove ${library.name}?`}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="button" onClick={onClose}>
            Keep it
          </button>
          <button type="button" className="button danger" disabled={busy} onClick={() => void remove()}>
            Remove library
          </button>
        </>
      }
    >
      <p>
        ROMDedupe forgets the {plural(library.file_count, "file")} it found here. The files on disk stay
        where they are. Adding the folder again means reading them all again.
      </p>
    </Dialog>
  );
}
