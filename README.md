# ROMDedupe

Scans ROM collections you own, finds duplicates, checks files against DATs, and shows what is missing.
Self-hosted, with no telemetry.

**Status: milestone 1 of 8.** It scans, hashes and catalogues your collection. Finding duplicates, DATs,
coverage and moving files come next. Nothing in this version can change a ROM file.

## Start it

```sh
cp .env.example .env      # set ROMS, PUID and PGID
mkdir -p config data
docker compose up -d --build
```

Open `http://your-server:8787`, choose **Add folders**, and scan. Steps for Synology, ZimaOS, Windows and
macOS are in [docs/PLATFORMS.md](docs/PLATFORMS.md).

There is no login yet. Keep it on your home network.

## What works now

- Add folders from any mounted drive, with system tags and include or exclude patterns
- Hash loose files, zip, 7z, rar and CHD, with and without dumper headers
- Rescan quickly, reading only what changed
- Group bin/cue, GDI and m3u games
- Queue many scans, reorder them, set priorities, pause, resume and cancel
- Continue after a restart, a crash, or a dropped drive
- See failed files with the reason, and retry them
- Follow it all live from any page, on a phone too

## What has been tested

| | |
| --- | --- |
| Automated tests | Core, queue, API, live updates and browser, including a worker killed mid-scan |
| Docker | Run with compose on x86-64 Linux: read-only mount, PUID/PGID, killed and resumed |
| Scale | 500,000 tiny files: first scan 167 s, rescan 15 s, worker memory up to 129 MB, pages under 20 ms |

The scale test ran on a fast cloud machine. On a NAS, the first scan is limited by how fast the disks
read. Expect roughly 2 hours per terabyte at 140 MB/s.

GitHub Actions runs the tests and builds the image for amd64 and arm64 on every push to `main`.

**Not tested yet:** a real Synology or ZimaOS device, running on arm64 (it builds, but hasn't been run),
Docker Desktop, and native Windows and macOS. The container run above used stand-in base images; the
published image uses the official ones and hasn't been run yet.

## Known limitations

- CDs stored as CHD can't be matched to Redump from the header alone. See
  [Corrections to the spec](docs/ARCHITECTURE.md#corrections-to-the-spec).
- RVZ, CSO, WBFS and PBP files are hashed as they are, not as the disc inside.
- Solid RAR archives with many files are slow, because each file means unpacking from the start.
- Files whose names aren't valid UTF-8 are reported and skipped.
- Changing the priority variables needs a restart.

## Develop

```sh
pip install -e ".[dev]"
(cd frontend && npm ci && npm run build)
playwright install chromium
pytest                       # add -m "not e2e" to skip the browser
ruff check backend tests && mypy backend
```

For live frontend work, run `romdedupe` and `npm run dev` side by side.

After changing dependencies, update the lock file:
`uv pip compile pyproject.toml --python-version 3.12 --universal -o docker/requirements.txt`

Design, schema, API and page sketches: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Legal

ROMDedupe reads, hashes and organises files you already own. It never searches for, links to or downloads
ROMs or BIOS files. It will only ever download DAT files, which are lists of names and hashes.

The small RAR files in `tests/fixtures` come from the `rarfile` project; see the licence beside them.
