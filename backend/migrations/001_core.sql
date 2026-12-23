-- Milestone 1: libraries, files, hashes, multi-file sets, and the job queue.
-- Times are unix seconds (REAL). Hashes are lowercase hex.

CREATE TABLE libraries (
  id                INTEGER PRIMARY KEY,
  name              TEXT NOT NULL,
  path              TEXT NOT NULL,             -- resolved absolute path inside a configured root
  system            TEXT,                      -- system tag; NULL means detect per folder
  include_patterns  TEXT NOT NULL DEFAULT '[]',
  exclude_patterns  TEXT NOT NULL DEFAULT '[]',
  availability      TEXT NOT NULL DEFAULT 'unknown'
                    CHECK (availability IN ('unknown','online','partial','unavailable')),
  availability_note TEXT,
  mounts            TEXT NOT NULL DEFAULT '[]', -- mount points seen inside the library
  file_count        INTEGER NOT NULL DEFAULT 0,
  total_bytes       INTEGER NOT NULL DEFAULT 0,
  error_count       INTEGER NOT NULL DEFAULT 0,
  last_scan_at      REAL,
  last_scan_job     INTEGER,
  created_at        REAL NOT NULL,
  removed_at        REAL                       -- set at once; rows are purged by a job
);
CREATE UNIQUE INDEX ux_libraries_path ON libraries(path) WHERE removed_at IS NULL;

CREATE TABLE files (
  id             INTEGER PRIMARY KEY,
  library_id     INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
  rel_path       TEXT NOT NULL,                -- exactly as the filesystem reports it, "/" separated
  path_key       TEXT NOT NULL,                -- NFC + casefold, for lookups only
  name           TEXT NOT NULL,
  ext            TEXT NOT NULL,
  size           INTEGER NOT NULL,
  mtime_ns       INTEGER NOT NULL,
  dev            INTEGER,                      -- with inode: spots one file seen via two paths
  inode          TEXT,                         -- TEXT: some filesystems exceed 63 bits
  system         TEXT,
  container      TEXT NOT NULL CHECK (container IN ('raw','zip','7z','rar','chd','descriptor')),
  presence       TEXT NOT NULL DEFAULT 'present'
                 CHECK (presence IN ('present','missing','offline')),
  hash_state     TEXT NOT NULL DEFAULT 'pending'
                 CHECK (hash_state IN ('pending','done','error')),
  error          TEXT,
  quick_sig      TEXT,                         -- hash of three samples; confirms mtime-only changes
  refs           TEXT,                         -- cue, gdi, m3u: JSON list of the files it names
  set_id         INTEGER REFERENCES file_sets(id) ON DELETE SET NULL,
  last_seen_job  INTEGER,
  first_seen_at  REAL NOT NULL,
  hashed_at      REAL,
  UNIQUE (library_id, rel_path)
);
CREATE INDEX ix_files_pathkey ON files(library_id, path_key);
CREATE INDEX ix_files_state   ON files(library_id, hash_state, rel_path);
CREATE INDEX ix_files_system  ON files(system, presence);
CREATE INDEX ix_files_set     ON files(set_id) WHERE set_id IS NOT NULL;

-- One row per hashed thing: the file itself, or each member of an archive.
CREATE TABLE hashes (
  id           INTEGER PRIMARY KEY,
  file_id      INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  member       TEXT NOT NULL DEFAULT '',       -- '' for the file itself, else path in the archive
  source       TEXT NOT NULL CHECK (source IN ('content','chd_header')),
  size         INTEGER NOT NULL,
  crc32        TEXT,
  md5          TEXT,
  sha1         TEXT,                           -- for CHD: SHA1 of the whole image, not of tracks
  chd_raw_sha1 TEXT,                           -- for CHD: SHA1 of the data without metadata
  header_kind  TEXT,                           -- ines, fds, snes_copier, lynx, a7800
  header_size  INTEGER NOT NULL DEFAULT 0,
  nh_crc32     TEXT,                           -- the same hashes with that header removed
  nh_md5       TEXT,
  nh_sha1      TEXT,
  UNIQUE (file_id, member)
);
CREATE INDEX ix_hashes_sha1    ON hashes(sha1);
CREATE INDEX ix_hashes_nh_sha1 ON hashes(nh_sha1) WHERE nh_sha1 IS NOT NULL;
CREATE INDEX ix_hashes_crc     ON hashes(crc32, size);

-- bin/cue, GDI and m3u sets. files.set_id points here, so a set always moves as one unit.
CREATE TABLE file_sets (
  id           INTEGER PRIMARY KEY,
  library_id   INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
  kind         TEXT NOT NULL CHECK (kind IN ('cue','gdi','m3u')),
  primary_path TEXT NOT NULL,
  file_count   INTEGER NOT NULL,
  missing_refs TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX ix_sets_library ON file_sets(library_id);

CREATE TABLE jobs (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  type          TEXT NOT NULL,
  title         TEXT NOT NULL,
  state         TEXT NOT NULL CHECK (state IN ('queued','running','pausing','paused','cancelling',
                                               'cancelled','resuming','failed','done')),
  priority      INTEGER NOT NULL DEFAULT 0,    -- 1 high, 0 normal, -1 low
  position      REAL NOT NULL,                 -- order within a priority; drag-to-reorder edits it
  run_id        TEXT,                          -- groups jobs started together
  library_id    INTEGER REFERENCES libraries(id) ON DELETE SET NULL,
  params        TEXT NOT NULL DEFAULT '{}',
  checkpoint    TEXT NOT NULL DEFAULT '{}',    -- committed with the work it describes
  progress      TEXT NOT NULL DEFAULT '{}',
  result        TEXT,
  error         TEXT,
  attempts      INTEGER NOT NULL DEFAULT 0,
  failed_items  INTEGER NOT NULL DEFAULT 0,
  created_at    REAL NOT NULL,
  started_at    REAL,
  running_since REAL,                          -- NULL unless running
  active_secs   REAL NOT NULL DEFAULT 0,       -- excludes time spent paused
  finished_at   REAL,
  hidden        INTEGER NOT NULL DEFAULT 0,    -- set by "Clear finished"
  rev           INTEGER NOT NULL DEFAULT 0     -- goes up with each change, so browsers drop stale copies
);
CREATE INDEX ix_jobs_pick    ON jobs(state, priority DESC, position);
CREATE INDEX ix_jobs_visible ON jobs(hidden, id);
CREATE INDEX ix_jobs_run     ON jobs(run_id);

CREATE TABLE job_items (
  id         INTEGER PRIMARY KEY,
  job_id     INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  file_id    INTEGER REFERENCES files(id) ON DELETE CASCADE,
  ref        TEXT NOT NULL,                    -- path shown to the user
  error      TEXT NOT NULL,
  retryable  INTEGER NOT NULL DEFAULT 1,
  resolved   INTEGER NOT NULL DEFAULT 0,       -- a later retry succeeded
  created_at REAL NOT NULL,
  UNIQUE (job_id, ref)
);
CREATE INDEX ix_items_file ON job_items(file_id);

-- Files a "Retry" job should work on.
CREATE TABLE job_targets (
  job_id  INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  PRIMARY KEY (job_id, file_id)
) WITHOUT ROWID;
CREATE INDEX ix_targets_file ON job_targets(file_id);

CREATE TABLE job_logs (
  id      INTEGER PRIMARY KEY,
  job_id  INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  ts      REAL NOT NULL,
  level   TEXT NOT NULL,
  message TEXT NOT NULL
);
CREATE INDEX ix_logs_job ON job_logs(job_id, id);

-- Outbox for live updates. AUTOINCREMENT keeps ids increasing after pruning, which is what
-- makes Last-Event-ID safe to resume from.
CREATE TABLE events (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  ts      REAL NOT NULL,
  type    TEXT NOT NULL,
  job_id  INTEGER,
  payload TEXT NOT NULL
);

CREATE TABLE idempotency_keys (
  key          TEXT PRIMARY KEY,
  fingerprint  TEXT NOT NULL,
  status       INTEGER NOT NULL,
  response     TEXT NOT NULL,
  created_at   REAL NOT NULL
);

CREATE TABLE settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
