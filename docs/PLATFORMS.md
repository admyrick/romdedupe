# Setup by platform

ROM folders are mounted read-only by default. In that mode the app can't change a single file.
Everything mounted under `/roms` in the container appears in **Add folders**.

What has been tested is listed in the [README](../README.md#what-has-been-tested). Only generic Linux
Docker has been run so far, so please report anything here that doesn't match your device.

## Synology (DSM 7.2 or later, Container Manager)

1. In File Station, make a folder such as `/volume1/docker/romdedupe` and copy the project into it.
2. Create `config` and `data` folders inside it.
3. Find your user's numbers. Over SSH, run `id yourname`. The first user is usually `1026`, group `100`.
4. Copy `.env.example` to `.env`, then set `PUID`, `PGID` and `ROMS`.
5. In Container Manager, choose **Project > Create**, pick the folder, and use its `docker-compose.yml`.
   The first build takes a few minutes.
6. Open `http://your-nas:8787`.

**More shared folders.** Add a line per folder under `volumes:`, such as
`- "/volume2/more-roms:/roms/volume2:ro"`, then rebuild the project.

**USB drives.** DSM mounts them at `/volumeUSB1/usbshare`, `/volumeUSB2/usbshare` and so on.

- Reports differ on whether Container Manager accepts paths outside `/volume1`. If it refuses, start the
  project over SSH with `sudo docker compose up -d` in the project folder.
- Stop the project before ejecting a USB drive. DSM can't eject it while the container has it mounted.
- After plugging a drive back in, restart the project so the container sees it.
- If a drive is missing, its library shows as "Not available" and nothing is forgotten.

**DSM 7.0 and 7.1** have the older Docker package without projects. Use `docker-compose` over SSH.
**32-bit ARM models** aren't supported.

## ZimaOS

ZimaOS installs from an image and can't build one, so the image must be published first. The included
GitHub workflow does that: push the project to GitHub, wait for the CI run, and make the package public.
Then change `ghcr.io/admyrick/romdedupe` if your repository has another name.

1. Open **App Store > Install a customized app > Import** and paste
   `docker/docker-compose.zimaos.yml`. Don't use the main `docker-compose.yml` here: the form reports
   "Invalid ports", because it can't read its `${WEB_PORT:-8787}` style of settings.
2. Change `/DATA/ROMs` to your ROM folder.
3. For another drive or pool, copy its path from the Files app into the commented-out block.
   Drives are usually under `/media/`.

To try it without publishing, copy the project to the device and run `docker compose up -d --build` over SSH.

## Windows and macOS (Docker Desktop)

```sh
# Windows PowerShell:  $env:ROMS = "D:/ROMs"
# macOS:               export ROMS=/Volumes/ROMS
docker compose -f docker/docker-compose.desktop.yml up -d --build
```

- The database is kept in a Docker volume on purpose. SQLite isn't safe on a shared Windows or Mac folder.
- On macOS, allow the drive under **Docker Desktop > Settings > Resources > File sharing**.
- Reading through Docker Desktop is slower than reading directly. For big external drives, use the native run.

## Native run

Needs Python 3.12 or later, and Node.js once to build the pages. RAR support needs `unar` or `unrar`.

```sh
cd frontend && npm ci && npm run build && cd ..
pip install -e .
```

| | Command |
| --- | --- |
| Linux, macOS | `ROMDEDUPE_HOST=127.0.0.1 ROMDEDUPE_ROOTS=/Volumes/ROMS romdedupe` |
| Windows PowerShell | `$env:ROMDEDUPE_HOST="127.0.0.1"; $env:ROMDEDUPE_ROOTS="D:\ROMs;E:\"; romdedupe` |

Separate several folders with `:` on Linux and macOS, and `;` on Windows. The database goes in `./data`.

## Reverse proxy

If changes are refused with "This request came from another website", set
`ROMDEDUPE_ALLOWED_ORIGINS=https://roms.example.com`. Turn off response buffering for `/api/events`; the
app falls back to polling if live updates can't get through.
There is no login until milestone 7, so don't expose the app to the internet.

## Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `PUID`, `PGID` | `1000` (Synology file: `1026`, `100`) | User and group the app runs as |
| `ROMDEDUPE_ROOTS` | `/roms` | Folders the app may use |
| `ROMDEDUPE_PORT` | `8787` | Port inside the container; use `WEB_PORT` to change the outside one |
| `ROMDEDUPE_NICE` | `10` | CPU priority, 0 to 19; higher gives way more |
| `ROMDEDUPE_IONICE` | `best-effort:7` | Disk priority: `idle`, `best-effort:0-7` or `none` |
| `ROMDEDUPE_ALLOWED_ORIGINS` | | Addresses used through a reverse proxy, separated by commas |
| `ROMDEDUPE_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
