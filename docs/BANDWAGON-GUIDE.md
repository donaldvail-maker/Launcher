# BandWagon guide for Claude (one file: job, launcher contract, reports, staying in sync)

Give this whole file to Claude Code when starting work on the SDR app. Repo: `BandWagon` (private, branch `main` only).

## 0. Background and setup
**MeshHop** is a MeshCore messaging terminal for Raspberry Pi: boots straight into a pygame app (KMS/DRM, no desktop), talks to a USB companion radio. Source repo is public (`MeshHop`): `meshhop.py` core (holds `VERSION`, `dlog()` logging), `meshdash.py` full dashboard, `meshlite.py` light interface for small Pis, `webui.py` web app. Installed copy `/opt/meshhop`, data `/var/lib/meshhop`, service `meshhop`. Releases are signed and delivered daily at 5 pm Pacific through a shared Drive folder; GitHub is updated weekly. Never share or commit the update signing key. MeshHop's own rules (DM-only radio tests, never flash another person's radio remotely, keep `dlog()` logging) stay in force when touching it.
**This project** (`BandWagon`, private repo, owner and Bryan are collaborators) has two parts: the launcher (finished, tested on a Pi Zero 2 W) and the SDR app (to be built). The launcher is separate from MeshHop; MeshHop 1.8.172 or newer is needed for "Quit to launcher" and for update-restart through the launcher.
**Setup:** clone the repo over SSH (deploy key or your own key; never print or share private keys), `python3 -m unittest discover -s tests`, then on a test Pi `sudo launcher/install.sh`, put apps in `/opt/apps/<id>/`, disable any other service that owns the screen (for example `sudo systemctl disable --now meshhop`), reboot. The launcher then runs as root, drops to each app's `user`, and shows the menu.
**Tested so far:** menu drawing, boot default + 30 s countdown, start/exit/crash/restart, reboot button, `D` default toggle, MeshHop quit and update-restart, all on a Pi Zero 2 W with a real screen. NOT tested: Power off button, a clean-Pi `install.sh` run, anything on a Pi 4/400, the SDR app itself.

## 1. The job
Build `bandwagon-sdr`, a receiver app for Raspberry Pi that boots straight into itself through the BandWagon launcher (already built, in `launcher/`). Keep CPU and RAM use as low as possible, use keyboard and mouse, no desktop environment. Targets: Pi 4 / Pi 400 first; Pi Zero 2 W if it keeps up (462 MB RAM, 4 slow cores).

## 2. Launcher contract
The launcher runs one app at a time, waits for it to exit, then shows the menu. An app is a folder `/opt/apps/<id>/` (override `BANDWAGON_APPS`) with an `app.json`.

```json
{"id":"sdr","name":"BandWagon","description":"RTL-SDR spectrum, waterfall and demodulation",
 "exec":"/opt/apps/sdr/sdr-start","needs":["display","usb-sdr"],"user":"bandwagon",
 "groups":["plugdev","video","input","render","audio"],"cwd":"/opt/apps/sdr","env":{"SDL_VIDEODRIVER":"kmsdrm"}}
```
Fields: `id` (letters/digits/-/_), `name`, `exec` (shell-style words, NOT run through a shell; relative first word resolves in the app folder) are required. Optional: `description`, `needs` (tags), `stop` (command run before starting a DIFFERENT app, to stop this app's service), `cwd`, `user` (the launcher runs as root and drops to this user; default `bandwagon`), `groups` (extra groups), `env`, `icon` (PNG, relative to the app folder; without one the launcher uses its built-in icons/<id>.png for meshhop, sdr and wingspy).
Validate: `python3 launcher/launcher.py --validate <app folder>`; list: `BANDWAGON_APPS=<dir> BANDWAGON_DATA=<dir> SDL_VIDEODRIVER=dummy python3 launcher/launcher.py --list`. Example: `examples/hello-app`. Launcher tests: `python3 -m unittest discover -s tests`.

Environment given to the app: `BANDWAGON_LAUNCHER=1`, `BANDWAGON_APP_ID`, `BANDWAGON_APP_DIR`, `BANDWAGON_APP_DATA` (writable, survives updates: `/var/lib/bandwagon/apps/<id>`). stdout/stderr go to `/var/lib/bandwagon/logs/<id>.log` (rotated at 1 MB): just print.

Rules for the app:
1. Own the screen and input while running: open the display yourself (pygame, `SDL_VIDEODRIVER=kmsdrm`); the launcher has released it.
2. Exit when the user is done (bind Esc or a Quit item). Exit codes: `0` = back to the menu, `75` = restart me, anything else = crash (menu shows the code and log path).
3. Release the dongle, audio and display on exit; exit the whole process including threads. Handle SIGTERM cleanly.
4. Stay one process group: helpers must die with the app (the launcher stops the whole group: SIGTERM, SIGKILL after 10 s).
5. Don't assume network or battery. Don't write in `BANDWAGON_APP_DIR`; use `BANDWAGON_APP_DATA`.
6. To restart the app (e.g. after an update) create `$BANDWAGON_APP_DATA/restart`; never use `systemctl` on yourself.

Boot: menu with a **30 s countdown**, then the default app (built-in default id `meshhop`; none if not installed, unless exactly one app is installed). Any key or click cancels the countdown. Menu key `D` toggles the default. Settings: `/var/lib/bandwagon/launcher.json` `{"default":"meshhop","countdown":30,"autostart_single":true}` (`"default": null` = none, `countdown 0` = start at once). Menu buttons Reboot (F10) and Power off (F11) need a second press within 5 s (install.sh allows exactly those two sudo commands).

MeshHop integration (done in MeshHop 1.8.172): when started by the launcher it shows a "Quit to launcher" button (exit 0; `/ui` switches exit 75 so the launcher restarts it), and its updater restarts it by writing the restart file. An app that is a systemd service should be started by the launcher instead (service disabled at boot) or provide a `stop` command. Example manifest: `examples/meshhop-app.json.example`.

## 3. SDR design guidance
- An RTL-SDR does not demodulate: it sends raw 8-bit I/Q (stable up to ~2.4 Msps). The Pi does filtering, decimation, demodulation and FFT.
- Limits in order: DSP CPU (tight on a Zero), the dongle (8-bit ADC, overload, drift), USB power (~300 mA; under-voltage drops samples), USB bandwidth, heat, waterfall drawing cost. RAM is not a concern.
- Pipeline of stages joined by bounded queues, one thread/process each: reader (USB only, never stalls) -> DSP (filter, decimate, demodulate) -> spectrum (FFT 10-30/s, may skip blocks) -> audio and UI. Drop the oldest block when a queue is full. Optionally pin stages with `os.sched_setaffinity`.
- Decimate to the channel width in the first DSP stage.
- Start in Python with NumPy/SciPy; measure per-stage time and queue depth; move only the slowest stage to compiled code (C/Rust with librtlsdr, liquid-dsp, VOLK/NEON, pocketfft/FFTW) if needed.
- Waterfall = one scrolling texture; add only the newest line per frame.
- CPU governor `performance` while running if allowed; keep the Pi cool.
- Look like MeshHop (dark, large text) but serve SDR work: frequency entry, spectrum and waterfall, gain, mode (AM/FM/SSB...), bookmarks, squelch, volume.

## 4. Working rules
- Short replies, result first. Estimates in Claude time, never human timeframes.
- No personal names, usernames, home paths, IPs or secrets in code, comments or commits. Generic commit identity, no attribution lines. Push `main` only, never force-push. Scan changed files before pushing.
- Add logging to anything that may need troubleshooting. Test on real hardware; say plainly what was and was not tested.
- Open questions to ask the owner first: which modes first, Zero 2 W required, always-plugged dongle or hot-plug, audio output (HDMI, 3.5 mm, USB).

## 5. Reports: send them, check them, fix them
Reports go to the SAME place as MeshHop's, so the owner and Bryan see the same reports:
- App -> private report topic (the URL file `/opt/meshhop/report-url` is already on every MeshHop Pi; `tools/report.py` reads it, or `$BANDWAGON_REPORT_URL`, or `/etc/bandwagon/report-url`; never commit or print it).
- A collector on the owner's test Pi copies each report to Drive for the owner, and ALSO a trimmed, scrubbed copy (summary, log tails, kernel errors, settings; IP/MAC addresses, coordinates, Wi-Fi names, device serials, keys, passwords and URLs removed; no screenshots) into this repo: `reports/<name>.txt` for problem reports and `requests/<name>.txt` for feature requests, one tiny commit each pushed to `main` (tool: `tools/report-to-git.py`). BandWagon reports are named `bandwagon-report-...`; the others are MeshHop's.
- Reading them needs only the GitHub access you already have: `tools/check-reports.sh` pulls the repo (through the sync clone) and lists the ones you have not handled. No Drive account or rclone is needed. The scrubbed copy can miss details the full report has; if you need more, ask the owner.

### 5a. Making the "Send report" button work (for the SDR app)
Copy `tools/report.py` next to the app (or put `tools` on `sys.path`) and `import report`. Required behaviour:
1. Put a **Send report** item on the app's settings/system screen (and a key, e.g. F9). Tapping it opens a one-line note box (Enter sends, Esc cancels). Never block the UI or the DSP: build and send in a worker thread, then show the result.
2. Build: `text = report.build("sdr", note)`. Then ADD app facts above it, because only the app knows them: app version, current frequency, mode, gain, sample rate, dongle model/serial, queue depths and per-stage times, dropped-block counts, last 20 log lines, whether the dongle was found. No secrets or anything personal.
3. Send: `ok, what = report.send(text, "sdr")`. `ok` true -> show "Report sent". False -> show `what` (it says where the copy was saved; `report.send` saves the file when there is no URL or the network is down). Never crash if there is no network; a Zero is often offline.
4. Offer to attach a screenshot: save one with pygame (`pygame.image.save(screen, path)`) and send it as `<same name>.jpg` with an extra PUT (see `send()` for the headers; the file name must match the report's, ending in `.jpg`). Optional but very helpful.
5. Also send a report automatically (with the note "auto: crash") from a top-level exception handler before exiting with a non-zero code; rate-limit to one per 10 minutes.
6. Log (`print`) every step: "report: building", "report: sent <name>" or "report: failed <error>".
7. Test it: run it with no URL set (file saved to `$BANDWAGON_APP_DATA/reports`, open it and check it reads well), then with the URL (confirm the file appears in `gdrive:MeshHop/reports` within a minute or two via `tools/check-reports.sh`). Say plainly which of those you actually tested.

### 5b. Checking and fixing reports
When the owner says **"reports"** / **"check reports"**:
1. Run `tools/check-reports.sh` (re-run right before saying "nothing new"; a report may have just arrived). It lists unhandled BandWagon reports with their key fields and saves them under `~/bandwagon-reports/inbox`.
2. Read each whole file: Note first, then Power (non-zero = under-voltage or throttling), kernel messages (USB resets), the app log tail, the launcher log (crash exit codes), memory and the busiest processes, plus the app facts you added.
3. Diagnose from the evidence and reproduce if possible. Say plainly when the cause is hardware (power supply, USB cable, heat) rather than code.
4. Fix it in the repo, run the tests, install on the test Pi if there is one, then `tools/check-reports.sh done <file name>`.
5. Tell the owner briefly: what was wrong, what changed, what is installed, what is not released. Ask first only for big changes (new feature, redesign, anything that changes how the dongle is configured). Commit to `main` only; do not release until the owner says so.

## 6. Staying in sync with the other Claude (check in before you work)
Two Claudes (the owner's and a partner's) work on related code. Before changing anything, check in; when finished, check out. Everything is stored as small files in the `sync/` folder of this repo (`claims/`, `notes/`, `LOG.md`), so the only access needed is the GitHub access you already have (no Drive, no rclone). Files are only ever added, never edited or deleted, so nothing clashes. Tool: `tools/sync.py`. It keeps its own separate clone in `~/.cache/bandwagon-sync/repo` and pushes each entry as a tiny commit to `main`, so your working copy and unfinished work are never touched or pushed. The first run clones the repo (the SSH key you use for git must work). History before 2026-12-16 is in the old Drive log.

One-time: set who you are, e.g. `mkdir -p ~/.bandwagon && echo "partner-claude" > ~/.bandwagon/who` (a generic name such as `owner-claude` or `partner-claude`: this repo must not contain personal names). Also set your own git handle in each clone (`git config user.name partner`, plus your GitHub noreply email) and check it with `python3 tools/sync.py whoami`: see `docs/GIT-IDENTITY.md`. There is no shared "BandWagon Dev" identity any more.

Every task:
1. **Check:** `python3 tools/sync.py check --area <files or areas you expect to touch>`. Read the OPEN list (someone is working there right now), STALE (expired and never finished: ask the owner, do not assume abandoned), recently finished work and notes. Exit code 2 means one of your areas overlaps another open claim: pick other work or ask the owner.
2. **Claim:** `python3 tools/sync.py claim "one-line goal" --project bandwagon|meshhop --area file1,file2 --hours 4` (prints the task id; keep it). It refuses on overlap.
3. **Long task:** `python3 tools/sync.py renew <id>` every few hours; a claim expires after its hours and then shows as STALE.
4. **Finish:** commit and push first, then `python3 tools/sync.py done <id> "what changed, what is installed, what is not released" --commit <hash>`. Give up with `abandon <id> "reason"`. Never leave a claim open when you stop.
5. **Notes:** a lasting decision or gotcha the other side must know (an exit code, a rule the owner set, a file layout change, a thing that broke) goes in with `python3 tools/sync.py note "text" --project X`. Keep notes short and factual; no secrets, no personal details.
6. `python3 tools/sync.py log` rebuilds and prints `LOG.md` (one page, newest first) if you just want the overview.
Use areas consistently (file names, or words like `launcher`, `sdr-dsp`, `web`, `reports`) so overlaps are detected. Reading/checking costs a few seconds; always do it, also for small fixes. If the tool fails (for example it cannot push), tell the owner and continue carefully, mentioning that you could not check in.
