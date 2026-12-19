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
