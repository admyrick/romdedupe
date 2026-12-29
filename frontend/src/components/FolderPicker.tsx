import { ChevronRight, CornerLeftUp, Folder as FolderIcon, HardDrive, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { type Folder, type FolderPage, get, type Library, type ScanResult, send, type System } from "../api";
import { plural } from "../format";
import { useAction } from "../hooks";
import { mergeJobs } from "../live";
import { toast } from "../toasts";
import { Dialog } from "./Dialog";
import { driveLabel, SystemSelect, toPatterns } from "./LibraryFields";

interface Pick {
  path: string;
  name: string;
  system: string | null;
}

const inside = (path: string, parent: string): boolean => {
  const base = parent.endsWith("/") || parent.endsWith("\\") ? parent : null;
  return base ? path.startsWith(base) : path.startsWith(`${parent}/`) || path.startsWith(`${parent}\\`);
};

export function FolderPicker({
  systems,
  onClose,
  onAdded,
}: {
  systems: System[];
  onClose: () => void;
  onAdded: () => void;
}) {
  const [path, setPath] = useState<string | null>(null);
  const [page, setPage] = useState<FolderPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [picks, setPicks] = useState<Pick[]>([]);
  const [include, setInclude] = useState("");
  const [exclude, setExclude] = useState("");
  const [scan, setScan] = useState(true);

  useEffect(() => {
    const request = new AbortController();
    setPage(null);
    setError(null);
    get<FolderPage>(`/browse${path ? `?path=${encodeURIComponent(path)}` : ""}`, request.signal).then(
      setPage,
      (e: Error) => {
        if (!request.signal.aborted) setError(e.message);
      },
    );
    return () => request.abort();
  }, [path]);

  const picked = useMemo(() => new Set(picks.map((p) => p.path)), [picks]);

  const blocked = (folder: Folder): string | null => {
    if (folder.library_id !== null) return "Already a library";
    if (folder.overlaps_library_id !== null) return "Overlaps a library";
    if (folder.online === false) return folder.note || "Not connected";
    if (!picked.has(folder.path) && picks.some((p) => inside(folder.path, p.path)))
      return "Inside a folder you picked";
    if (picks.some((p) => inside(p.path, folder.path))) return "Contains a folder you picked";
    return null;
  };

  const toggle = (folder: Folder): void => {
    setPicks((now) =>
      picked.has(folder.path)
        ? now.filter((p) => p.path !== folder.path)
        : [...now, { path: folder.path, name: folder.name.split("/").pop() || folder.name, system: folder.system }],
    );
  };

  const choices = (page?.folders ?? []).filter((f) => !blocked(f));
  const allPicked = choices.length > 0 && choices.every((f) => picked.has(f.path));

  const [add, adding] = useAction(async () => {
    const result = await send<{ libraries: Library[]; scans: ScanResult | null }>("POST", "/libraries", {
      libraries: picks.map((p) => ({
        ...p,
        include_patterns: toPatterns(include),
        exclude_patterns: toPatterns(exclude),
      })),
      scan,
    });
    if (result.scans) mergeJobs(result.scans.jobs);
    toast({ tone: "good", text: `Added ${plural(result.libraries.length, "folder")}` });
    onAdded();
    onClose();
  });

  return (
    <Dialog
      wide
      title="Add folders"
      onClose={onClose}
      footer={
        <>
          <label className="check">
            <input type="checkbox" checked={scan} onChange={(e) => setScan(e.target.checked)} />
            Scan after adding
          </label>
          <button
            type="button"
            className="button primary"
            disabled={!picks.length || adding}
            onClick={() => void add()}
          >
            {picks.length ? `Add ${plural(picks.length, "folder")}` : "Add folders"}
          </button>
        </>
      }
    >
      <div className="picker">
        <section aria-label="Folders on the server">
          <div className="picker-path">
            <button
              type="button"
              className="icon-button"
              disabled={path === null}
              onClick={() => setPath(page?.parent ?? null)}
              aria-label="Up one folder"
            >
              <CornerLeftUp size={18} aria-hidden />
            </button>
            <span>{path ?? "All ROM folders"}</span>
          </div>
          {error && <p className="notice bad">{error}</p>}
          {!page && !error && <Skeleton rows={6} />}
          {page && page.folders.length === 0 && (
            <p className="quiet">There are no folders in here. Go up one level and tick this one.</p>
          )}
          {page && choices.length > 1 && (
            <label className="check folder-all">
              <input
                type="checkbox"
                checked={allPicked}
                onChange={() =>
                  setPicks((now) =>
                    allPicked
                      ? now.filter((p) => !choices.some((f) => f.path === p.path))
                      : [
                          ...now,
                          ...choices
                            .filter((f) => !picked.has(f.path))
                            .map((f) => ({ path: f.path, name: f.name, system: f.system })),
                        ],
                  )
                }
              />
              Tick all {choices.length} folders here
            </label>
          )}
          <ul className="folders">
            {page?.folders.map((folder) => {
              const reason = blocked(folder);
              return (
                <li key={folder.path}>
                  <label title={reason ?? undefined}>
                    <input
                      type="checkbox"
                      checked={picked.has(folder.path)}
                      disabled={reason !== null}
                      onChange={() => toggle(folder)}
                      aria-label={`Pick ${folder.name}`}
                    />
                    {folder.drive ? <HardDrive size={18} aria-hidden /> : <FolderIcon size={18} aria-hidden />}
                  </label>
                  <button
                    type="button"
                    className="folder-open"
                    disabled={folder.online === false}
                    onClick={() => setPath(folder.path)}
                  >
                    <span className="folder-name">{folder.name}</span>
                    {folder.drive && folder.online !== false && (
                      <span className="quiet small">{driveLabel(folder.drive)}</span>
                    )}
                    {reason && <span className="quiet small">{reason}</span>}
                    <ChevronRight size={16} aria-hidden />
                  </button>
                </li>
              );
            })}
          </ul>
          <details className="missing-folder">
            <summary>Can't find a folder?</summary>
            <p className="quiet small">
              The app only sees folders that were passed to it when it was installed. Folders on another
              computer have to be shared on your network, then added to this server's file manager. On
              ZimaOS, that's Files, Add, LAN Storage. They then show up here under "media".
            </p>
          </details>
          {page?.truncated && <p className="quiet">Only the first 2,000 folders are shown.</p>}
        </section>

        <section aria-label="Folders to add" className="picks">
          <h3>To add</h3>
          {picks.length === 0 && (
            <p className="quiet">
              Tick a folder on the left. Each one becomes a library, and duplicates are only looked for
              inside the same library. To compare all your systems together, tick their parent folder.
            </p>
          )}
          <ul>
            {picks.map((pick) => (
              <li key={pick.path}>
                <div>
                  <strong>{pick.name}</strong>
                  <span className="quiet small path">{pick.path}</span>
                </div>
                <SystemSelect
                  systems={systems}
                  value={pick.system}
                  label={`System for ${pick.name}`}
                  onChange={(system) =>
                    setPicks((now) => now.map((p) => (p.path === pick.path ? { ...p, system } : p)))
                  }
                />
                <button
                  type="button"
                  className="icon-button"
                  onClick={() => setPicks((now) => now.filter((p) => p.path !== pick.path))}
                  aria-label={`Don't add ${pick.name}`}
                >
                  <X size={16} aria-hidden />
                </button>
              </li>
            ))}
          </ul>
          {picks.length > 0 && (
            <details>
              <summary>Limit which files are scanned</summary>
              <PatternFields include={include} exclude={exclude} onInclude={setInclude} onExclude={setExclude} />
            </details>
          )}
        </section>
      </div>
    </Dialog>
  );
}

export function PatternFields(props: {
  include: string;
  exclude: string;
  onInclude: (value: string) => void;
  onExclude: (value: string) => void;
}) {
  return (
    <div className="fields">
      <label>
        Only include
        <textarea
          rows={2}
          value={props.include}
          placeholder="*(USA)*"
          onChange={(e) => props.onInclude(e.target.value)}
        />
      </label>
      <label>
        Leave out
        <textarea
          rows={2}
          value={props.exclude}
          placeholder={"hacks\npsx/demos"}
          onChange={(e) => props.onExclude(e.target.value)}
        />
      </label>
      <p className="quiet small">
        One per line. A name matches any file or folder; * stands for anything. Use a slash to match a
        path from the library folder.
      </p>
    </div>
  );
}

export function Skeleton({ rows }: { rows: number }) {
  return (
    <div className="skeleton" aria-label="Loading" role="status">
      {Array.from({ length: rows }, (_, i) => (
        <i key={i} />
      ))}
    </div>
  );
}
