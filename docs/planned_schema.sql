-- Tables for milestones 2 to 7. A test loads this on top of 001_core.sql, so it stays valid.
-- Each block becomes a numbered migration when its milestone is built, and may change then.

-- Milestone 2: DATs ---------------------------------------------------------------------
CREATE TABLE dats (
  id            INTEGER PRIMARY KEY,
  provider      TEXT NOT NULL,                 -- key in the provider list, or 'upload'
  name          TEXT NOT NULL,
  system        TEXT,
  version       TEXT,
  released_on   TEXT,
  format        TEXT NOT NULL CHECK (format IN ('logiqx','clrmamepro')),
  sha256        TEXT NOT NULL UNIQUE,          -- of the DAT file; skips importing one twice
  enabled       INTEGER NOT NULL DEFAULT 1,
  is_current    INTEGER NOT NULL DEFAULT 1,    -- 0 once a newer version replaced it
  game_count    INTEGER NOT NULL,
  rom_count     INTEGER NOT NULL,
  imported_at   REAL NOT NULL
);
CREATE INDEX ix_dats_system ON dats(system, is_current, enabled);

CREATE TABLE dat_games (
  id          INTEGER PRIMARY KEY,
  dat_id      INTEGER NOT NULL REFERENCES dats(id) ON DELETE CASCADE,
  name        TEXT NOT NULL,
  parent_id   INTEGER REFERENCES dat_games(id) ON DELETE SET NULL,
  title_key   TEXT NOT NULL,                   -- name without tags, for grouping without clone data
  regions     TEXT NOT NULL DEFAULT '[]',
  languages   TEXT NOT NULL DEFAULT '[]',
  revision    TEXT,
  disc        INTEGER,
  category    TEXT NOT NULL DEFAULT 'game',    -- game, beta, proto, demo, sample, bios, unlicensed, ...
  UNIQUE (dat_id, name)
);
CREATE INDEX ix_games_parent ON dat_games(parent_id);
CREATE INDEX ix_games_title  ON dat_games(dat_id, title_key);

CREATE TABLE dat_roms (
  id       INTEGER PRIMARY KEY,
  game_id  INTEGER NOT NULL REFERENCES dat_games(id) ON DELETE CASCADE,
  name     TEXT NOT NULL,
  size     INTEGER,
  crc32    TEXT,
  md5      TEXT,
  sha1     TEXT,
  is_disk  INTEGER NOT NULL DEFAULT 0,         -- MAME <disk>: compare with a CHD header
  status   TEXT NOT NULL DEFAULT 'good' CHECK (status IN ('good','baddump','nodump','verified'))
);
CREATE INDEX ix_roms_game ON dat_roms(game_id);
CREATE INDEX ix_roms_sha1 ON dat_roms(sha1);
CREATE INDEX ix_roms_crc  ON dat_roms(crc32, size);

CREATE TABLE matches (
  hash_id     INTEGER NOT NULL REFERENCES hashes(id) ON DELETE CASCADE,
  rom_id      INTEGER NOT NULL REFERENCES dat_roms(id) ON DELETE CASCADE,
  kind        TEXT NOT NULL CHECK (kind IN ('headerless','full','chd_header','track')),
  name_match  INTEGER NOT NULL,
  PRIMARY KEY (hash_id, rom_id)
) WITHOUT ROWID;
CREATE INDEX ix_matches_rom ON matches(rom_id);

-- Tracks hashed by the optional deep verify of CHD, RVZ, CSO and WBFS files.
CREATE TABLE disc_tracks (
  file_id  INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  track    INTEGER NOT NULL,
  size     INTEGER NOT NULL,
  crc32    TEXT NOT NULL,
  md5      TEXT NOT NULL,
  sha1     TEXT NOT NULL,
  PRIMARY KEY (file_id, track)
) WITHOUT ROWID;
CREATE INDEX ix_tracks_sha1 ON disc_tracks(sha1);

CREATE TABLE provider_log (
  id INTEGER PRIMARY KEY, provider TEXT NOT NULL, ts REAL NOT NULL, ok INTEGER NOT NULL,
  dat_name TEXT, message TEXT NOT NULL
);

-- Milestone 3: duplicate groups -----------------------------------------------------------
-- Libraries sharing a link are compared with each other. Unlinked ones never are.
CREATE TABLE library_links (
  library_id  INTEGER PRIMARY KEY REFERENCES libraries(id) ON DELETE CASCADE,
  link        TEXT NOT NULL
);

CREATE TABLE groups (
  id           INTEGER PRIMARY KEY,
  scope        TEXT NOT NULL,                  -- library id, or link name
  tier         INTEGER NOT NULL CHECK (tier IN (1, 2, 3)),
  match_key    TEXT NOT NULL,                  -- SHA1, game id or fuzzy key
  title        TEXT NOT NULL,
  system       TEXT,
  unit_count   INTEGER NOT NULL,               -- a multi-file set counts as one unit
  reclaimable  INTEGER NOT NULL,
  review       TEXT NOT NULL DEFAULT 'pending' CHECK (review IN ('pending','reviewed','ignored')),
  locked_by    INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  UNIQUE (scope, tier, match_key)
);
CREATE INDEX ix_groups_size   ON groups(reclaimable DESC, id);
CREATE INDEX ix_groups_system ON groups(system, reclaimable DESC, id);
CREATE INDEX ix_groups_tier   ON groups(tier, review, reclaimable DESC, id);

CREATE TABLE group_files (
  group_id     INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
  file_id      INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  status       TEXT NOT NULL CHECK (status IN ('verified','misnamed','unknown','bad')),
  is_keeper    INTEGER NOT NULL DEFAULT 0,
  chosen_by    TEXT NOT NULL DEFAULT 'rule' CHECK (chosen_by IN ('rule','user')),
  keep_reason  TEXT,
  PRIMARY KEY (group_id, file_id)
) WITHOUT ROWID;
CREATE INDEX ix_groupfiles_file   ON group_files(file_id);
CREATE INDEX ix_groupfiles_status ON group_files(status, group_id);

CREATE VIRTUAL TABLE file_search USING fts5(name, content='files', content_rowid='id', tokenize='trigram');

-- Milestone 4: coverage --------------------------------------------------------------------
CREATE TABLE coverage (
  game_id     INTEGER PRIMARY KEY REFERENCES dat_games(id) ON DELETE CASCADE,
  dat_id      INTEGER NOT NULL REFERENCES dats(id) ON DELETE CASCADE,
  status      TEXT NOT NULL CHECK (status IN ('have','partial','missing')),
  roms_have   INTEGER NOT NULL,
  roms_want   INTEGER NOT NULL,                -- leaves out empty and bad-dump entries
  only_away   INTEGER NOT NULL DEFAULT 0,      -- have, but only in quarantine or on an offline drive
  file_id     INTEGER REFERENCES files(id) ON DELETE SET NULL
);
CREATE INDEX ix_coverage_status ON coverage(dat_id, status, game_id);

CREATE TABLE coverage_summary (
  dat_id       INTEGER PRIMARY KEY REFERENCES dats(id) ON DELETE CASCADE,
  have         INTEGER NOT NULL, partial INTEGER NOT NULL, missing INTEGER NOT NULL,
  computed_at  REAL NOT NULL
);

-- Milestone 5: batches ---------------------------------------------------------------------
CREATE TABLE rule_presets (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, definition TEXT NOT NULL, updated_at REAL NOT NULL
);

-- "All matching this filter, except these" is stored as exactly that, not as a list of ids.
CREATE TABLE selections (
  id INTEGER PRIMARY KEY, filter TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE selection_exceptions (
  selection_id  INTEGER NOT NULL REFERENCES selections(id) ON DELETE CASCADE,
  group_id      INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
  PRIMARY KEY (selection_id, group_id)
) WITHOUT ROWID;

CREATE TABLE protected_paths (
  id INTEGER PRIMARY KEY, library_id INTEGER REFERENCES libraries(id) ON DELETE CASCADE,
  pattern TEXT NOT NULL
);

CREATE TABLE batches (
  id            INTEGER PRIMARY KEY,
  job_id        INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  undo_of       INTEGER REFERENCES batches(id),
  seq           INTEGER NOT NULL,
  action        TEXT NOT NULL CHECK (action IN ('quarantine','recycle','delete','restore')),
  state         TEXT NOT NULL CHECK (state IN ('planned','validating','running','done','failed','undone')),
  succeeded     INTEGER NOT NULL DEFAULT 0,
  skipped       INTEGER NOT NULL DEFAULT 0,
  failed        INTEGER NOT NULL DEFAULT 0,
  bytes_freed   INTEGER NOT NULL DEFAULT 0,
  undo_log      TEXT,                          -- path of the JSON log in /data/undo
  reviewed_at   REAL,                          -- Apply is refused while this is empty
  created_at    REAL NOT NULL,
  finished_at   REAL
);
CREATE INDEX ix_batches_job ON batches(job_id, seq);

CREATE TABLE batch_items (
  id           INTEGER PRIMARY KEY,
  batch_id     INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
  unit         INTEGER NOT NULL,               -- files with one unit number move together or not at all
  file_id      INTEGER REFERENCES files(id) ON DELETE SET NULL,
  group_id     INTEGER REFERENCES groups(id) ON DELETE SET NULL,
  src_path     TEXT NOT NULL,
  dst_path     TEXT,
  sha1         TEXT,                           -- checked again right before acting
  size         INTEGER NOT NULL,
  keeper_id    INTEGER REFERENCES files(id) ON DELETE SET NULL, -- the copy that must still exist
  state        TEXT NOT NULL DEFAULT 'planned'
               CHECK (state IN ('planned','moving','done','skipped','failed','undone')),
  error        TEXT,
  acted_at     REAL
);
CREATE INDEX ix_items_batch ON batch_items(batch_id, state, unit);

-- Milestone 6: schedules and notifications ---------------------------------------------------
CREATE TABLE schedules (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, job_type TEXT NOT NULL, params TEXT NOT NULL,
  cron TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, next_run_at REAL, last_job_id INTEGER
);
CREATE INDEX ix_schedules_next ON schedules(enabled, next_run_at);
CREATE TABLE notifiers (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('webhook','smtp','ntfy','gotify','discord')),
  config TEXT NOT NULL, on_events TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1
);

-- Milestone 7: auth ----------------------------------------------------------------------------
CREATE TABLE api_tokens (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, token_sha256 TEXT NOT NULL UNIQUE,
  created_at REAL NOT NULL, last_used_at REAL
);
