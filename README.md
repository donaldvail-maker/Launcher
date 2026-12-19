# Launcher

The boot menu for the Raspberry Pi apps: a row of large icon tiles (MeshHop, BandWagon, WingSpy) with the names underneath.
It starts one app at a time, waits for it to exit, then shows the menu again.

## Layout
- `launcher/` - the menu (`launcher.py`), built-in icons (`icons/`), the systemd unit and `install.sh`.
- `examples/` - a minimal example app and a MeshHop manifest.
- `docs/BANDWAGON-GUIDE.md` - the app contract (`app.json`), design guidance, reports workflow. `docs/GIT-IDENTITY.md` - who commits as what.
- `tests/` - `python3 -m unittest discover -s tests`.

## Try it without a Pi screen
```
BANDWAGON_APPS=examples BANDWAGON_DATA=/tmp/bandwagon python3 launcher/launcher.py --shot menu.png
```

## Install on a Pi
`sudo launcher/install.sh`, put apps in `/opt/apps/<name>/` (BandWagon: `sdr/install.sh`, WingSpy: `wingspy/install.sh`, in their own repos),
reboot. Another service that owns the screen (such as `meshhop`) must be disabled; the launcher starts it as an app instead.

## Updates
The Pi checks GitHub once a night (about 3:15 AM) and installs a newer release, then restarts the launcher; if the new one does not stay up it goes back to the previous release. `sudo bandwagon-launcher-update --check` shows what is installed and what is available, `--rollback` goes back by hand. Settings: `/etc/bandwagon/launcher-update.conf` (`enabled = no` turns it off). Releases are made by `.github/workflows/release.yml`: bump `VERSION` in `launcher/launcher.py`, merge, and it publishes at about 5 PM Pacific (or run the workflow by hand).

## Updates
The Pi checks GitHub once a night (about 3:15 AM) and installs a newer release, then restarts the launcher; if the new one does not stay up it goes back to the previous release. `sudo bandwagon-launcher-update --check` shows what is installed and what is available, `--rollback` goes back by hand. Settings: `/etc/bandwagon/launcher-update.conf` (`enabled = no` turns it off). Releases are made by `.github/workflows/release.yml`: bump `VERSION` in `launcher/launcher.py`, merge, and it publishes at about 5 PM Pacific (or run the workflow by hand).
