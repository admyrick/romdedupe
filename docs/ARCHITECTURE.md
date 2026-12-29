# Architecture

This covers all eight milestones. Parts marked **M1** exist today; the rest is the plan.

## Overview

```
 Browser ── REST + SSE ──►  API process (FastAPI)          Worker process (nice/ionice)
 React, static files          reads, small writes            one thread per job
                                    │                        small hash thread pool
                                    │                               │
                                    ▼                               ▼
                              SQLite, WAL mode, in /data  ◄── commits about once a second
                              libraries, files, hashes, jobs, events, ...
                                                                    │
                                                              ROM folders under /roms
                                                              (read-only by default)
```

- **One container, two processes.** `backend.main` serves the web app and restarts the worker if it
  dies. The worker holds a lock on `/data`, so two can never share a queue.
- **SQLite is the only link between them.** The worker writes jobs, progress and log lines to an
  `events` table. The API reads that table once for all browsers and streams it. An event's id is
  also its position in the stream, so a reconnecting browser gets exactly what it missed.
- **Checkpoints commit together with the work they describe.** After a crash, the last commit is the
  truth, and the job continues from there.
- **`backend/core` knows nothing about the web or the queue.** It gets a small `JobContext` for
  progress, logging and stop requests.
- **An idle app leaves sleeping disks alone.** The worker's heartbeat lives in RAM, and both processes
  look for work with a check that doesn't touch the disk.

| Folder | Holds |
| --- | --- |
| `backend/core` | Walking, hashing, archives, CHD, system detection, sets. M2+: DATs, matching, rules, batches |
| `backend/queue` | State machine, job store, worker, one handler per job type |
| `backend/api` | REST routes, live stream, idempotency and dry runs |
| `backend/providers` | M2/M8: DAT sources, read from a YAML list |
| `frontend/` | React, Vite, TypeScript |

## Decisions

### Yours

| Question | Decision |
| --- | --- |
| Last copy vs. Tier 2 | Tier 1 can never lose its last copy. In Tier 2 and 3, a file can be permanently deleted even though its hash is unique, but only after review, only while another version of the game is present and re-verified, and only with a typed `DELETE`. Never automatic. |
| Scope | Duplicates are looked for inside one library. Libraries are compared only if you link them. |
| Disc verification | Fast scan by default. An optional "deep verify" job decodes CHD, RVZ, CSO and WBFS and hashes the tracks. |
| Pace | Stop after each milestone. |

### Mine, easy to change

- **React**, not Svelte.
- **Archives are never rewritten.** A zip is a duplicate only if everything in it exists in the keeper.
  A pack that shares some games is reported, not touched.
- **Copies in quarantine or on an offline drive don't count** as the surviving copy.
- **Libraries can't overlap**, even when one folder is mounted under two paths. If two shared a file, it would look like a duplicate of itself.
- **Symbolic links are skipped** during scans, for the same reason.
- **Missing files keep their database rows**, so nothing is hashed again if they come back.
- **One job at a time** by default, and one file at a time on hard drives, where more is slower.

### Corrections to the spec

- **CHD header SHA1 can't match Redump for CDs.** It covers the whole image, including subchannel data
  and padding, while Redump lists each track. It does match MAME CHD entries, and usually DVD-type CHDs.
  Until a CD image is deep-verified, it will show as "Not verified" in Results and Coverage.
- **DAT downloads.** Whether each provider allows automated downloads is checked in milestone 8. Where
  one doesn't, the app shows instructions and an upload box.

## Safety rules

1. Every path is resolved, symlinks included, and must be inside a configured root. **M1**
2. An unreachable drive is "unavailable". An empty folder that used to have files counts as
   unreachable, because that is how Docker shows an unplugged drive. **M1**
3. A folder that can't be listed leaves its files as they were. **M1**
4. Moving and deleting stay off until `ROMDEDUPE_ALLOW_CHANGES=1` is set. Read-only mounts aren't enough by
   themselves: Docker doesn't apply them to drives connected while the app is running. M5
5. Apply is refused until the preview has been reviewed. M5
6. Right before each action, the file and its keeper are checked again: path, size, hash, and that they
   aren't the same file under two names. M5
7. A multi-file set moves completely or not at all. M5
8. Each move is recorded before it happens and confirmed after, so a crash in between can be sorted out. M5

## Job states

```
            pause                    resume
  queued ─────────► paused ◄──────┐ ────────► resuming ──┐
    │                             │                      │
    │ worker                      │ worker confirms      │ worker
    ▼                             │                      ▼
  running ◄───────────────────────┼──────────────────────┘
    │  │  └── pause ──► pausing ──┘
    │  └── cancel ──► cancelling ──► cancelled ── retry ──► queued (starts over)
    ├──► done
    └──► failed ── retry ──► resuming (continues)
```

| After a crash | becomes |
| --- | --- |
| running | resuming |
| pausing | paused |
| cancelling | cancelled |

All of this is one table in `backend/queue/states.py`. The API sends each job's allowed buttons, so
the browser never has to guess.

## Scanning

1. **Discover** lists files in batches of 500 and marks new and changed ones. A modified time that
   moved by up to 2 seconds, or by exactly one hour, is ignored; FAT drives and some NAS shares do
   that. Any other change of time alone gets a quick check of three samples before a full read.
2. **Hash** computes CRC32, MD5 and SHA1 in one pass, plus a second set without iNES, FDS, SNES copier,
   Lynx or Atari 7800 headers. Archives are read as a stream; nothing is unpacked to disk.
3. **Finish** groups bin/cue, GDI and m3u files into sets and updates totals.

The quick check only decides whether to hash again. It is never used as proof that files are equal.

## Database

- Live schema: [`backend/migrations/001_core.sql`](../backend/migrations/001_core.sql)
- Planned for M2 to M7: [`docs/planned_schema.sql`](planned_schema.sql), which a test loads on top of
  the live one. The same test checks that the Results and Coverage queries use their indexes.

```
libraries ─< files ─< hashes ─< matches >─ dat_roms >─ dat_games >─ dats
               │  └─ file_sets                            └─ coverage
               └─< group_files >─ groups
jobs ─< job_items, job_logs, events        batches ─< batch_items      rule_presets, schedules
```

## API

Interactive docs are at `/api/docs`. Every change accepts `?dry_run=true` and an `Idempotency-Key`
header. A dry run does the real work in a transaction and rolls it back, so it also reports real errors.

### Available now (M1)

| Endpoint | Purpose |
| --- | --- |
| `GET /api/health`, `/api/status` | Health check; version and configured folders |
| `GET`, `PATCH /api/settings` | Settings |
| `GET /api/browse?path=` | Folder browser |
| `GET /api/systems` | System tags |
| `GET`, `POST /api/libraries` | List; add several at once |
| `PATCH`, `DELETE /api/libraries/{id}` | Edit; forget (files stay on disk) |
| `GET`, `POST /api/jobs` | List; queue scans |
| `GET`, `PATCH /api/jobs/{id}` | One job; change priority |
| `POST /api/jobs/{id}/pause`, `resume`, `cancel`, `retry` | Control |
| `POST /api/jobs/{id}/move`, `dismiss` | Reorder; hide |
| `POST /api/jobs/{id}/retry-items` | Try failed files again |
| `POST /api/jobs/clear-finished` | Hide finished jobs |
| `GET /api/jobs/{id}/logs`, `items` | Log; failed files |
| `GET /api/events` | Live updates (SSE, resumes with `Last-Event-ID`) |

### Planned

| Milestone | Endpoints |
| --- | --- |
| M2 | `GET /dats`, `POST /dats/upload`, `POST /dats/import-folder`, `POST /dats/update`, `PATCH /dats/{id}`, `GET /providers`, `GET /providers/log` |
| M3 | `GET /groups` (filters, keyset paging), `GET /groups/summary`, `GET /groups/{id}/files`, `PUT /groups/{id}/keeper`, `GET /files/{id}`, `POST /dedupe/rebuild`, `POST /selections`, `PUT /libraries/links`, `GET /reports/duplicates` |
| M4 | `POST /coverage/rebuild`, `GET /coverage/summary`, `GET /coverage/{dat_id}/games`, `GET /coverage/{dat_id}/export` |
| M5 | `/presets` (with import, export, preview), `POST /batches/plan`, `GET /batches/{id}/preflight`, `GET /batches/{id}/items`, `POST /batches/{id}/review`, `apply`, `undo`, `GET /history` |
| M6 | `/schedules`, `POST /schedules/{id}/run`, `/notifiers`, `POST /notifiers/{id}/test` |
| M7 | `POST /auth/login`, `/auth/tokens`, `GET /profiles` |

## Pages

### Libraries (M1)
```
┌ ROMDedupe   Libraries  Queue  Progress                    [2 jobs running, 41%] ☾ ┐
│ Libraries                                        [Scan all] [Add folders]         │
│ ☐ Library          System      Files    Size     Last scan                        │
│ ☐ nes              NES         3,412    1.1 GB   2 hours ago        ⟳ ✎ 🗑        │
│ ☐ usb1             Per folder  12,004   410 GB   Not available      ⟳ ✎ 🗑        │
```

### Queue (M1)
```
│ Queue                             Jobs at once [1]   Files at once [Suit the drive]│
│   Scan of psx   ▓▓▓▓▓░░░░░   ⟳ Running   12 min left   4 min   ❚❚ ✕               │
│ Up next                                                                            │
│ ⠿ Scan of snes               ◷ Queued    [Normal ▾]            ❚❚ ✕               │
│ Finished                                                      [Clear finished]     │
│   Scan of nes   3,412 files found, 2 failed   ✓ Done   just now   51 s   ✕         │
```

### Progress and job (M1)
```
│ Scan of psx                                                  [Pause] [Cancel]      │
│ ╔ Reading files                                                          41% ╗     │
│ ║ ■■■■■■■■■■■■■■■■□□□□□□□□□□□□□□□□□□□□□□□                                    ║     │
│ ║ Some Game (USA).chd      512 of 1,240 files   88 MB/s   12 min left        ║     │
│ ╚════════════════════════════════════════════════════════════════════════════╝     │
│ 2 failed files                                            [Retry all]              │
│ Log                                                                                │
```

### DATs (M2)
```
│ DATs                         [Import folder] [Upload DAT] [Update all]             │
│ On  System      Source    Version      Released    Entries                         │
│ ☑   NES         No-Intro  20261201     1 Dec 2026  4,021                           │
│ Missing: SNES, Saturn                                    [Download missing]        │
│ ┌ This provider needs a manual download ─ steps ─ [Upload DAT] ┐                   │
```

### Results (M3)
```
│ 48,212 groups, 1.2 TB reclaimable        [Search] [System▾][Tier▾][Status▾]        │
│ ☐ ▾ Some Game          NES   Tier 1   3 copies   512 KB                            │
│      ★ Some Game (USA).nes          /roms/main/nes     Verified                    │
│      ○ some_game.nes                /roms/main/nes     Name mismatch               │
│ All 48,212 matching selected, 3 left out       [Clear]  [Preview actions]          │
```
Selecting a row opens a drawer with the path, hashes, DAT entry and archive contents.

### Coverage (M4)
```
│ NES, No-Intro 20261201    ▓▓▓▓▓▓▓▒░░░   3,100 have  40 partial  881 missing   77%  │
├ one DAT ───────────────────────────────────────────────────────────────────────────┤
│ [Have][Partial][Missing]  [Region▾] ☑ One per game  ☑ Hide betas, demos...  [Export]│
│ Some Game (Europe) (Rev 1)   Europe   Missing   1 ROM                              │
│ ▾ Some Disc Game (USA)       USA      Partial   2 of 3   missing: Track 03         │
```

### Action preview (M5)
```
│ Before you apply     Free space ✓   Permissions ✓   Read-only: usb1 ✕             │
│ Batch 1 of 24, 500 files, 3.1 GB                                                   │
│   Move  nes/some_game.nes → .romdedupe-quarantine/...    keeps Some Game (USA).nes │
│ ☐ I have reviewed these 11,804 changes                              [Apply]        │
```

### History (M5)
```
│ 12 Dec, "USA verified"   11,790 moved, 14 skipped, 61 GB         [Report] [Undo]   │
│   ▸ Batch 1  500 moved                                                    [Undo]   │
```

### Schedules (M6)
```
│ ☑ Nightly scan     Every day at 02:00      Next: tonight      [Run now] ✎ 🗑       │
```

### Settings (M7)
```
│ Keep rules   ⠿ Verified  ⠿ Region  ⠿ Revision  ⠿ Format  ⠿ Clean name  ⠿ Newest   │
│ Regions      ⠿ USA  ⠿ World  ⠿ Europe  ⠿ Japan                                     │
│ Frontend, DAT providers, Notifications, Limits, Login, Safe mode                   │
```

## Roadmap after M8

- ScreenScraper lookups for files no DAT knows
- RetroAchievements hash matching
- Native desktop wrapper
- Byte-swapped N64 dumps (`.v64`, `.n64`), hashed in the order No-Intro uses. Worth doing with M2.
