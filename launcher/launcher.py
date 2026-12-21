#!/usr/bin/env python3
"""BandWagon launcher: a tiny boot menu that starts one app at a time.

Apps live in APPS_DIR (default /opt/apps), one folder each with an app.json manifest (see docs/BANDWAGON-GUIDE.md).
The launcher draws the menu, starts the chosen app, waits for it to exit, then shows the menu again.
While an app runs, only a tiny supervisor (about 12 MB) stays resident: the menu runs as its own short-lived process.

Usage:
  launcher.py                 run the menu (what the boot service does)
  launcher.py --list          print the apps it found and any manifest problems
  launcher.py --validate DIR  check one app folder's app.json
  launcher.py --shot FILE     draw the menu once to a PNG (headless, for testing)
  launcher.py --menu 1|0 NOTE internal: the menu process the supervisor starts (1 = boot, may auto-start the default)
Environment: BANDWAGON_APPS (apps folder), BANDWAGON_DATA (state and logs, default /var/lib/bandwagon).
"""
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import time

# read by bandwagon-launcher-update and the release workflow: keep this line exactly VERSION = "x.y.z"
VERSION = "0.2.0"

# Before the rename the settings were called SDRTERM_*; they still work.
APPS_DIR = os.environ.get("BANDWAGON_APPS") or os.environ.get("SDRTERM_APPS") or "/opt/apps"
DATA_DIR = os.environ.get("BANDWAGON_DATA") or os.environ.get("SDRTERM_DATA") or "/var/lib/bandwagon"
CONF_PATH = os.path.join(DATA_DIR, "launcher.json")
LOG_DIR = os.path.join(DATA_DIR, "logs")
LOG_MAX = 1024 * 1024
DEFAULT_APP = "meshhop"         # auto-starts at boot unless settings say otherwise
# App ids and users from before the rename; manifests, saved settings and installed apps that still use them keep working.
ID_ALIASES = {"meshterm": "meshhop", "adsb": "wingspy"}
USER_ALIASES = {"sdrterm": "bandwagon", "meshterm": "meshhop", "adsb": "wingspy"}
MENU_ORDER = ("meshhop", "sdr", "wingspy")   # the known apps come first in this order, any others after them by name
DEFAULT_COUNTDOWN = 30             # seconds the menu waits before starting the default app
RESTART_CODE = 75                  # an app exits with this to be started again straight away
QUICK_FAIL_SECS = 10               # an app that dies this fast counts as a failed start
W, H = 1280, 720
ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons")   # built-in icons, used when a manifest has none

BG, PANEL, EDGE = (16, 18, 24), (30, 34, 46), (70, 78, 100)
TEXT, DIM, ACC, WARN, GOOD = (225, 230, 240), (130, 138, 156), (90, 160, 255), (255, 190, 70), (90, 220, 150)
BAD = (255, 90, 100)


def clock12(t=None):
    """The time on a 12-hour clock: 4:05 PM (no leading zero)."""
    return time.strftime("%I:%M %p", time.localtime(t)).lstrip("0")


def dlog(msg):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        p = os.path.join(LOG_DIR, "launcher.log")
        if os.path.exists(p) and os.path.getsize(p) > LOG_MAX:
            os.replace(p, p + ".old")
        with open(p, "a") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except OSError:
        pass


# ---------------------------------------------------------------- manifests
class App:
    def __init__(self, folder, m):
        self.folder = folder
        self.id = ID_ALIASES.get(m["id"], m["id"])
        self.name = m["name"]
        self.exec = m["exec"]
        self.icon = m.get("icon")
        self.stop = m.get("stop")
        self.needs = list(m.get("needs") or [])
        self.desc = m.get("description", "")
        self.cwd = m.get("cwd") or folder
        self.env = {str(k): str(v) for k, v in (m.get("env") or {}).items()}
        self.user = m.get("user")
        self.groups = list(m.get("groups") or [])


def check_manifest(m):
    """Return a list of problems (empty = fine)."""
    bad = []
    if not isinstance(m, dict):
        return ["app.json must be a JSON object"]
    for k in ("id", "name", "exec"):
        if not isinstance(m.get(k), str) or not m[k].strip():
            bad.append("missing or empty '%s'" % k)
    if isinstance(m.get("id"), str) and not all(c.isalnum() or c in "-_" for c in m["id"]):
        bad.append("'id' may only contain letters, digits, - and _")
    for k in ("stop", "icon", "description", "cwd", "user"):
        if k in m and m[k] is not None and not isinstance(m[k], str):
            bad.append("'%s' must be text" % k)
    if "needs" in m and not (isinstance(m["needs"], list) and all(isinstance(x, str) for x in m["needs"])):
        bad.append("'needs' must be a list of text values")
    if "groups" in m and not (isinstance(m["groups"], list) and all(isinstance(x, str) for x in m["groups"])):
        bad.append("'groups' must be a list of text values")
    if "env" in m and not isinstance(m["env"], dict):
        bad.append("'env' must be an object")
    return bad


def load_app(folder):
    p = os.path.join(folder, "app.json")
    try:
        with open(p) as f:
            m = json.load(f)
    except (OSError, ValueError) as e:
        return None, ["cannot read %s: %s" % (p, e)]
    bad = check_manifest(m)
    if bad:
        return None, bad
    try:
        argv = shlex.split(m["exec"])
    except ValueError as e:
        return None, ["'exec' is not a valid command line: %s" % e]
    if not argv:
        return None, ["'exec' is empty"]
    exe = argv[0] if os.path.isabs(argv[0]) else os.path.join(folder, argv[0])
    if os.path.isabs(argv[0]) or "/" in argv[0]:
        if not os.path.exists(exe):
            return None, ["'exec' program not found: %s" % exe]
    return App(folder, m), []


def scan_apps():
    apps, problems = [], []
    try:
        names = sorted(os.listdir(APPS_DIR))
    except OSError:
        return apps, ["apps folder %s not found" % APPS_DIR]
    seen = set()
    for n in names:
        folder = os.path.join(APPS_DIR, n)
        if not os.path.isfile(os.path.join(folder, "app.json")):
            continue
        a, bad = load_app(folder)
        if a is None:
            problems.append("%s: %s" % (n, "; ".join(bad)))
        elif a.id in seen:
            problems.append("%s: duplicate id '%s'" % (n, a.id))
        else:
            seen.add(a.id)
            apps.append(a)
    apps.sort(key=lambda a: (MENU_ORDER.index(a.id) if a.id in MENU_ORDER else len(MENU_ORDER), a.name.lower()))
    return apps, problems


# ---------------------------------------------------------------- settings
def load_conf():
    try:
        with open(CONF_PATH) as f:
            c = json.load(f)
        if isinstance(c, dict) and c.get("default") in ID_ALIASES:
            c["default"] = ID_ALIASES[c["default"]]
        return c if isinstance(c, dict) else {}
    except (OSError, ValueError):
        return {}


def save_conf(c):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = CONF_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(c, f, indent=1)
        os.replace(tmp, CONF_PATH)
    except OSError as e:
        dlog("could not save settings: %r" % (e,))


# ---------------------------------------------------------------- running an app
def run_stop(app):
    if not app.stop:
        return
    try:
        subprocess.run(shlex.split(app.stop), timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        dlog("stop command for %s failed: %r" % (app.id, e))


def run_as(app):
    """Popen arguments that start the app as its own user (only possible when the launcher runs as root)."""
    if os.geteuid() != 0:
        return {}
    import grp
    import pwd
    names = {p.pw_name for p in pwd.getpwall()}
    name = app.user or ("bandwagon" if "bandwagon" in names else "sdrterm" if "sdrterm" in names else None)
    if name not in names and USER_ALIASES.get(name) in names:
        name = USER_ALIASES[name]            # the user was renamed after this manifest was written
    if not name:
        return {}
    pw = pwd.getpwnam(name)
    gids = set(os.getgrouplist(name, pw.pw_gid))
    for g in app.groups:
        try:
            gids.add(grp.getgrnam(g).gr_gid)
        except KeyError:
            dlog("%s: group %s does not exist" % (app.id, g))
    return {"user": pw.pw_uid, "group": pw.pw_gid, "extra_groups": sorted(gids)}


def kill_group(pgid, sig):
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def stop_group(p):
    """Stop the app and everything it started (a start script's children too): SIGTERM, then SIGKILL after 10 s."""
    kill_group(p.pid, signal.SIGTERM)
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        kill_group(p.pid, signal.SIGKILL)
        p.wait()
    time.sleep(0.3)
    kill_group(p.pid, signal.SIGKILL)                       # stragglers of the group


def restart_request_path(app_id):
    return os.path.join(DATA_DIR, "apps", app_id, "restart")


def run_app(app, others):
    """Start app and wait for it. Returns (exit code, seconds it ran).
    Creating <data>/apps/<id>/restart asks the launcher to stop the app and start it again (used after an update)."""
    for o in others:
        if o.id != app.id:
            run_stop(o)                                    # only one app at a time
    os.makedirs(LOG_DIR, exist_ok=True)
    lp = os.path.join(LOG_DIR, app.id + ".log")
    if os.path.exists(lp) and os.path.getsize(lp) > LOG_MAX:
        os.replace(lp, lp + ".old")
    env = dict(os.environ)
    data = os.path.join(DATA_DIR, "apps", app.id)
    os.makedirs(data, exist_ok=True)
    if os.geteuid() == 0:
        for d in (DATA_DIR, os.path.join(DATA_DIR, "apps")):        # apps run as other users and must be able to reach their data folder
            try:
                os.chmod(d, os.stat(d).st_mode | 0o755)
            except OSError:
                pass
    try:
        os.remove(restart_request_path(app.id))
    except OSError:
        pass
    try:
        extra = run_as(app)
    except KeyError:
        dlog("could not start %s: user %s does not exist" % (app.id, app.user))
        return -1, 0.0
    if extra:
        os.chown(data, extra["user"], extra["group"])
        try:
            os.chmod(data, 0o777)                          # the app (and the launcher, to drop the restart request) may write here
        except OSError:
            pass
    if extra:
        import pwd
        pw = pwd.getpwuid(extra["user"])
        env.update(HOME=pw.pw_dir, USER=pw.pw_name, LOGNAME=pw.pw_name)   # not root's: avoids a root-only cache dir
        env.pop("XDG_RUNTIME_DIR", None)                                   # points at a root-owned folder
    env.update(app.env)
    env.update(BANDWAGON_LAUNCHER="1", BANDWAGON_APP_ID=app.id, BANDWAGON_APP_DIR=app.folder, BANDWAGON_APP_DATA=data)
    env.update(SDRTERM_LAUNCHER="1", SDRTERM_APP_ID=app.id, SDRTERM_APP_DIR=app.folder, SDRTERM_APP_DATA=data)   # for apps not updated yet
    argv = shlex.split(app.exec)
    if not os.path.isabs(argv[0]) and "/" in argv[0]:
        argv[0] = os.path.join(app.folder, argv[0])
    t0 = time.time()
    dlog("starting %s: %s%s" % (app.id, " ".join(argv), (" as uid %s" % extra["user"]) if extra else ""))
    with open(lp, "ab") as log:
        log.write(("\n--- %s start ---\n" % time.strftime("%Y-%m-%d %H:%M:%S")).encode())
        try:
            p = subprocess.Popen(argv, cwd=app.cwd, env=env, stdout=log, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, start_new_session=True, **extra)
        except OSError as e:
            dlog("could not start %s: %r" % (app.id, e))
            return -1, 0.0
        rc = None
        while rc is None:
            try:
                rc = p.wait(timeout=1)
            except subprocess.TimeoutExpired:
                if os.path.exists(restart_request_path(app.id)):
                    dlog("restart requested for %s" % app.id)
                    try:
                        os.remove(restart_request_path(app.id))
                    except OSError:
                        pass
                    stop_group(p)
                    rc = RESTART_CODE
            except KeyboardInterrupt:
                stop_group(p)
                rc = p.wait()
    kill_group(p.pid, signal.SIGTERM)                       # anything the app left behind must not keep the screen or the dongle
    dlog("%s exited with %s after %.0fs" % (app.id, rc, time.time() - t0))
    return rc, time.time() - t0


# ---------------------------------------------------------------- the menu
def local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "no network"


# ---------------------------------------------------------------- the status bar
STATUS_EVERY = 2.0                 # seconds between readings (the menu draws 20 times a second)
THROTTLED_SYSFS = "/sys/devices/platform/soc/soc:firmware/get_throttled"


def alert_path():
    """A weather alert the SDR app heard (it writes this file; the menu shows it until it expires)."""
    return os.path.join(DATA_DIR, "apps", "sdr", "alert.json")


def read_text(p, default=""):
    try:
        with open(p) as f:
            return f.read()
    except OSError:
        return default


def cpu_times(stat_text):
    """(idle, total) jiffies from /proc/stat's first line, or None."""
    for ln in stat_text.splitlines():
        if ln.startswith("cpu "):
            v = [int(x) for x in ln.split()[1:]]
            return v[3] + (v[4] if len(v) > 4 else 0), sum(v)
    return None


def cpu_percent(a, b):
    """CPU use between two cpu_times readings, 0-100."""
    if not a or not b or b[1] <= a[1]:
        return 0
    return round(100.0 * (1.0 - (b[0] - a[0]) / float(b[1] - a[1])))


def mem_used(meminfo_text):
    """(used, total) bytes from /proc/meminfo (used = total - available)."""
    kv = {}
    for ln in meminfo_text.splitlines():
        p = ln.split()
        if len(p) >= 2 and p[1].isdigit():
            kv[p[0].rstrip(":")] = int(p[1]) * 1024
    total = kv.get("MemTotal", 0)
    return total - kv.get("MemAvailable", total), total


def throttle_text(v):
    """The Pi's power and heat state (vcgencmd get_throttled bits) as (text, colour)."""
    if v is None:
        return None
    if v & 0x1:
        return "LOW VOLTAGE", BAD
    if v & 0x4 or v & 0x8:
        return "HOT: slowed down", WARN
    if v & 0x10000:
        return "Power dipped earlier", WARN
    return "Power OK", GOOD


def read_throttled():
    t = read_text(THROTTLED_SYSFS).strip()
    if t:
        try:
            return int(t, 16)
        except ValueError:
            pass
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=2).stdout
        return int(out.strip().split("=")[1], 16)
    except Exception:
        return None


def default_iface(route_text):
    for ln in route_text.splitlines()[1:]:
        p = ln.split()
        if len(p) > 2 and p[1] == "00000000":
            return p[0]
    return None


def wifi_quality(wireless_text, iface):
    """Signal quality 0-100 for iface from /proc/net/wireless (its link value is out of 70), or None."""
    for ln in wireless_text.splitlines():
        if ln.strip().startswith(iface + ":"):
            try:
                return min(100, round(float(ln.split()[2].rstrip(".")) * 100 / 70))
            except (IndexError, ValueError):
                return None
    return None


def gb(n):
    return "%.0f GB" % (n / 1e9) if n >= 10e9 else "%.1f GB" % (n / 1e9)


class Status:
    """What the status bar shows, read again every STATUS_EVERY seconds: a list of (text, colour) for the left side,
    the network for the right, and an alert (text, warning) or None."""

    def __init__(self):
        self.at = 0.0
        self.cpu = None
        self.left, self.right, self.alert = [], ("", DIM), None
        self.nums = {}                                      # the same readings as numbers, for gauges

    def get(self, now=None):
        now = time.time() if now is None else now
        if now - self.at >= STATUS_EVERY:
            self.at = now
            self.read(now)
        return self.left, self.right, self.alert

    def read(self, now):
        left = [(clock12(now) + time.strftime("  %a %d %b", time.localtime(now)), TEXT)]
        t = read_text("/sys/class/thermal/thermal_zone0/temp").strip()
        c = cpu_times(read_text("/proc/stat"))
        pct = cpu_percent(self.cpu, c)
        self.cpu = c
        if t.isdigit():
            deg = int(t) / 1000.0
            left.append(("CPU %.0f C  %d%%" % (deg, pct), BAD if deg >= 80 else WARN if deg >= 70 else TEXT))
        used, total = mem_used(read_text("/proc/meminfo"))
        if total:
            left.append(("RAM %.1f/%s" % (used / 1e9, gb(total)), WARN if used > 0.9 * total else TEXT))
        try:
            s = os.statvfs("/")
            free = s.f_bavail * s.f_frsize
            left.append(("Disk %s free" % gb(free), WARN if free < 1e9 else TEXT))
        except OSError:
            pass
        th = throttle_text(read_throttled())
        if th:
            left.append(th)
        self.left = left
        nums = {"cpu": pct, "temp": int(t) / 1000.0 if t.isdigit() else None, "mem": used, "memtotal": total,
                "power": th}
        try:
            s = os.statvfs("/")
            nums["disk"], nums["disktotal"] = s.f_bavail * s.f_frsize, s.f_blocks * s.f_frsize
        except OSError:
            pass
        iface = default_iface(read_text("/proc/net/route"))
        nums["iface"] = iface
        nums["wifi"] = None
        nums["ip"] = local_ip() if iface else ""
        self.nums = nums
        if iface is None:
            self.right = ("No network", WARN)
        else:
            q = wifi_quality(read_text("/proc/net/wireless"), iface) if iface.startswith("wl") else None
            nums["wifi"] = q
            kind = "Wi-Fi %d%%" % q if q is not None else "Wi-Fi" if iface.startswith("wl") else "Wired"
            self.right = ("%s  %s  %s" % (socket.gethostname(), kind, local_ip()), TEXT)
        self.alert = None
        try:
            a = json.loads(read_text(alert_path()) or "null")
            if isinstance(a, dict) and float(a.get("expires", 0)) > now and a.get("text"):
                self.alert = (str(a["text"]), bool(a.get("warning")))
        except (ValueError, TypeError):
            pass


BAR_H = 34


class Menu:
    def __init__(self, pygame, screen):
        self.pg = pygame
        self.scr = screen
        pygame.font.init()
        name = pygame.font.match_font("dejavusans,liberationsans,arial") or None
        self.f_big = pygame.font.Font(name, 44)
        self.f_mid = pygame.font.Font(name, 28)
        self.f_small = pygame.font.Font(name, 20)
        self.icons = {}
        self.status = Status()
        self.skin = None                                    # set by set_skin: None = the plain look

    def set_skin(self, name):
        """One of FIELD_SKINS (field-color, field-white, field-amber, field-green). Anything else: the plain look."""
        self.skin = FieldSkin(self.pg, self.scr, FIELD_SKINS[name]) if name in FIELD_SKINS else None

    def status_bar(self):
        """The strip along the top: time, CPU, memory, disk, power on the left, the network on the right; a weather
        alert from the SDR app as a band under it. Returns how far down it reaches."""
        pg, scr = self.pg, self.scr
        left, right, alert = self.status.get()
        pg.draw.rect(scr, (10, 12, 17), (0, 0, W, BAR_H))
        pg.draw.line(scr, EDGE, (0, BAR_H - 1), (W, BAR_H - 1))
        r = self.text(right[0], self.f_small, right[1], (W - 24, BAR_H // 2), "midright")
        x = 24
        for txt, col in left:
            if x + self.f_small.size(txt)[0] > r.left - 24:
                break                                       # no room left: the network stays readable
            x = self.text(txt, self.f_small, col, (x, BAR_H // 2), "midleft").right + 26
        if not alert:
            return BAR_H
        band = pg.Rect(0, BAR_H, W, 36)
        pg.draw.rect(scr, (150, 40, 40) if alert[1] else (150, 110, 30), band)
        self.text("WEATHER ALERT:  " + alert[0], self.f_small, (255, 255, 255), (24, band.centery), "midleft",
                  maxw=W - 48)
        return band.bottom

    def text(self, s, font, col, pos, anchor="topleft", maxw=None):
        if maxw:
            while len(s) > 3 and font.size(s)[0] > maxw:
                s = s[:-2]
        img = font.render(s, True, col)
        r = img.get_rect(**{anchor: pos})
        self.scr.blit(img, r)
        return r

    def icon(self, app, size):
        """The app's icon scaled to size with rounded corners, or None. 'icon' in app.json is relative to the app folder;
        without one, icons/<id>.png next to the launcher is used. Cached per app and size."""
        key = (app.id, size)
        if key in self.icons:
            return self.icons[key]
        pg = self.pg
        img = None
        cands = []
        if app.icon:
            cands.append(app.icon if os.path.isabs(app.icon) else os.path.join(app.folder, app.icon))
        cands.append(os.path.join(ICON_DIR, app.id + ".png"))
        for c in cands:
            try:
                img = pg.transform.smoothscale(pg.image.load(c).convert_alpha(), (size, size))
                break
            except (pg.error, OSError):
                continue
        if img is not None:
            mask = pg.Surface((size, size), pg.SRCALPHA)
            pg.draw.rect(mask, (255, 255, 255, 255), mask.get_rect(), border_radius=size * 22 // 100)
            img.blit(mask, (0, 0), special_flags=pg.BLEND_RGBA_MIN)       # iOS-style rounded corners
        self.icons[key] = img
        return img

    def draw(self, apps, sel, conf, note, countdown, problems, pending=None):
        if self.skin is not None:
            return self.skin.draw(self, apps, sel, conf, note, countdown, problems, pending)
        pg = self.pg
        scr = self.scr
        scr.fill(BG)
        below = self.status_bar()
        self.text("Launcher", self.f_big, TEXT, (48, below + 20))
        rects = []
        if not apps:
            self.text("No apps installed.", self.f_mid, WARN, (48, 130))
            self.text("Put an app folder with an app.json in %s" % APPS_DIR, self.f_small, DIM, (48, 174))
        # big icon tiles in one row (a second row when more than 4 apps), the name underneath
        per_row = min(max(len(apps), 1), 4) if len(apps) <= 4 else 4
        rows = (len(apps) + per_row - 1) // per_row if apps else 0
        size = 270 if per_row <= 3 else 200
        gap = 70 if per_row <= 3 else 50
        top = 170 if rows == 1 else 100
        row_h = size + 80
        for i, a in enumerate(apps):
            row, col = divmod(i, per_row)
            n_in_row = min(per_row, len(apps) - row * per_row)
            x0 = (W - (n_in_row * size + (n_in_row - 1) * gap)) // 2
            r = pg.Rect(x0 + col * (size + gap), top + row * row_h, size, size)
            cell = r.inflate(24, 100)
            cell.height = size + 100
            cell.top = r.top - 12
            if i == sel:
                pg.draw.rect(scr, PANEL, cell, border_radius=26)
                pg.draw.rect(scr, ACC, cell, 3, border_radius=26)
            img = self.icon(a, size)
            if img is not None:
                scr.blit(img, r)
            else:                                           # no icon: a letter on a panel
                pg.draw.rect(scr, PANEL, r, border_radius=size * 22 // 100)
                pg.draw.rect(scr, EDGE, r, 2, border_radius=size * 22 // 100)
                self.text(a.name[:1].upper(), self.f_big, DIM, r.center, "center")
            tag = "  (default)" if conf.get("default") == a.id else ""
            self.text(a.name, self.f_mid, TEXT if i == sel else DIM, (r.centerx, r.bottom + 18), "midtop", maxw=cell.w - 16)
            if tag:
                self.text("default", self.f_small, ACC, (r.centerx, r.bottom + 54), "midtop")
            rects.append((cell, i))
        if countdown is not None and apps:
            self.text("Starting %s in %d s   -   any key or click for the menu" % (
                next((a.name for a in apps if a.id == conf.get("default")), "?"), countdown), self.f_mid, WARN,
                (W // 2, H - 150), "midtop")
        if note:
            self.text(note, self.f_small, BAD if "exited" in note or "could not" in note else GOOD, (48, H - 106),
                      maxw=W - 96)
        for k, pr in enumerate(problems[:2]):
            self.text("manifest problem: " + pr, self.f_small, WARN, (48, H - 82 + k * 22), maxw=W - 96)
        self.text("Arrows + Enter or tap: start      D: make default / clear default      R: rescan",
                  self.f_small, DIM, (48, H - 74), "bottomleft")
        acts = []
        x = W - 48
        for key, lab, act in (("F11", "Power off", "poweroff"), ("F10", "Reboot", "reboot")):
            armed = pending == act
            txt = "Press again to confirm" if armed else "%s  %s" % (key, lab)
            wd = max(150, self.f_small.size(txt)[0] + 30)
            r = pg.Rect(x - wd, H - 62, wd, 40)
            pg.draw.rect(scr, (90, 30, 40) if armed else PANEL, r, border_radius=8)
            pg.draw.rect(scr, BAD if armed else EDGE, r, 2 if armed else 1, border_radius=8)
            self.text(txt, self.f_small, TEXT, r.center, "center")
            acts.append((r, act))
            x -= wd + 14
        return rects, acts


# ---------------------------------------------------------------- the field-computer skins
# bright, normal, dim, background; the title
FIELD_SKINS = {
    "field-amber": {"pal": ((255, 196, 92), (226, 156, 58), (122, 78, 26), (20, 11, 3)),
                    "title": "OUTPOST FIELD TERMINAL"},
    "field-green": {"pal": ((120, 255, 150), (70, 205, 105), (28, 104, 52), (4, 15, 7)),
                    "title": "OUTPOST FIELD TERMINAL"},
    "field-white": {"pal": ((232, 238, 224), (176, 186, 168), (84, 92, 80), (9, 11, 9)),
                    "title": "OUTPOST FIELD TERMINAL"},
    # white, with colour: an accent for the selection and frames, gauges green / amber / red, icons in colour
    "field-color": {"pal": ((236, 240, 232), (182, 190, 176), (78, 86, 80), (9, 11, 12)),
                    "title": "OUTPOST FIELD TERMINAL", "accent": (90, 200, 255), "ok": (110, 226, 120),
                    "warn": (255, 188, 64), "bad": (255, 84, 64), "color_icons": True,
                    # a flat, clearer screen: no bulge, light scan lines and glow, sharp icons and names
                    "curve": 0.0, "scan": 28, "glow": 45, "sharp": True},
}


class FieldSkin:
    """A rugged field computer on a tube: big lettering, live gauges, the programs as a menu on the left and the
    chosen one's data on the right, bloom, scan lines, glass glare; the screen can bulge (curve) or be flat.
    Same keys; a tap on a program (or on its data panel) starts it, as before."""

    def __init__(self, pg, scr, look):
        self.pg, self.scr = pg, scr
        self.pal = look["pal"]
        self.title = look["title"]
        b = self.pal[0]                                     # the plain ones: every colour is the phosphor's
        self.A, self.OK, self.WARN, self.BAD = (look.get("accent", b), look.get("ok", b), look.get("warn", b),
                                                look.get("bad", b))
        self.color_icons = look.get("color_icons", False)
        self.curve = look.get("curve", 0.055)               # how much the screen bulges; 0: flat
        self.scan = look.get("scan", 95)                    # scan line darkness, 0-255
        self.glow = look.get("glow", 120)                   # bloom strength, 0-255
        self.sharp = look.get("sharp", False)               # smooth big lettering and icons instead of chunky
        mono = pg.font.match_font("dejavusansmono,liberationmono,freemono,monospace") or None
        bold = pg.font.match_font("dejavusansmono,liberationmono,freemono,monospace", bold=True) or mono
        self.p_big = pg.font.Font(bold, 25)                 # drawn twice the size, pixel by pixel
        self.p_mid = pg.font.Font(bold, 17)
        self.p_sm = pg.font.Font(bold, 12)
        self.big_of = {self.p_big: pg.font.Font(bold, 46), self.p_mid: pg.font.Font(bold, 32),
                       self.p_sm: pg.font.Font(bold, 22)} if self.sharp else {}
        self.f = pg.font.Font(mono, 19)
        self.f_sm = pg.font.Font(mono, 16)
        self.canvas = pg.Surface((W, H)).convert()
        self.lines = self._lines().convert_alpha()
        self.tube = self._tube().convert_alpha()
        self.map = self._curve_map()
        self.icons = {}
        self.last = None
        self.final = None                                   # the last finished picture, without the cursor
        self.cursor = self.cursor_t = None                  # the blinking cursor, flat and on the tube
        self.shown_blink = None

    # ---- made once
    def _lines(self):
        """Scan lines and a slight darkening towards the edges, laid on the flat picture."""
        pg = self.pg
        o = pg.Surface((W, H), pg.SRCALPHA)
        for y in range(0, H, 3):
            pg.draw.line(o, (0, 0, 0, self.scan), (0, y), (W, y))
        # the edge darkening goes on its own layer: drawn straight onto this one it would replace the scan lines
        v = pg.Surface((W, H), pg.SRCALPHA)
        dark = 120 if self.curve else 55
        for i in range(30):
            pg.draw.rect(v, (0, 0, 0, int(dark * (1 - i / 30) ** 2)), (i * 5, i * 3, W - i * 10, H - i * 6), 5,
                         border_radius=90)
        o.blit(v, (0, 0))
        return o

    def _tube(self):
        """The glass and the black plastic round it: everything outside the rounded screen is case; a soft glare
        top left and a thin reflection along the top."""
        pg = self.pg
        o = pg.Surface((W, H), pg.SRCALPHA)
        o.fill((10, 10, 11, 255))
        screen = pg.Rect(14, 12, W - 28, H - 24)
        pg.draw.rect(o, (0, 0, 0, 0), screen, border_radius=46)
        for i in range(10):                                 # the glass sits a little inside the case: a shadow rim
            pg.draw.rect(o, (0, 0, 0, 160 - i * 16), screen.inflate(-i * 2, -i * 2), 2, border_radius=46 - i)
        glare = pg.Surface((W, H), pg.SRCALPHA)
        for i in range(24):
            r = pg.Rect(0, 0, 760 - i * 22, 300 - i * 9)
            r.center = (330, 130)
            pg.draw.ellipse(glare, (255, 255, 255, 2), r)
        if self.curve:                                      # a curved reflection only on a curved screen
            pg.draw.arc(glare, (255, 255, 255, 26), pg.Rect(60, 26, W - 120, 260), 0.35, 2.8, 2)
        o.blit(glare, (0, 0))
        return o

    def _curve_map(self):
        """For every pixel on the tube, which pixel of the flat picture shows there (a bulging screen); None if
        numpy is missing, then the picture is shown flat."""
        if not self.curve:
            return None
        try:
            import numpy as np
        except ImportError:
            return None
        k = self.curve
        u = (np.arange(W) + 0.5) / W * 2 - 1
        v = (np.arange(H) + 0.5) / H * 2 - 1
        U, V = np.meshgrid(u, v, indexing="ij")             # shape (W, H), as surfarray has it
        su = U * (1 + k * V * V)
        sv = V * (1 + k * U * U)
        sx = np.clip(((su + 1) / 2 * W).astype(np.int32), 0, W - 1)
        sy = np.clip(((sv + 1) / 2 * H).astype(np.int32), 0, H - 1)
        outside = (np.abs(su) > 1) | (np.abs(sv) > 1)
        return np, (sx * H + sy).ravel(), outside

    def to_tube(self, r):
        """Where a rectangle of the flat picture shows on the tube (for clicks)."""
        k = self.curve
        if not k:
            return self.pg.Rect(r)

        def pt(x, y):
            sx, sy = x / W * 2 - 1, y / H * 2 - 1
            u, v = sx, sy
            for _ in range(6):
                u, v = sx / (1 + k * v * v), sy / (1 + k * u * u)
            return (u + 1) / 2 * W, (v + 1) / 2 * H
        x0, y0 = pt(r.left, r.top)
        x1, y1 = pt(r.right, r.bottom)
        return self.pg.Rect(round(x0), round(y0), round(x1 - x0), round(y1 - y0))

    # ---- drawing helpers
    def t(self, s, font, col, pos, anchor="topleft"):
        img = font.render(s, True, col)
        r = img.get_rect(**{anchor: pos})
        self.scr.blit(img, r)
        return r

    def px(self, s, font, col, pos, anchor="topleft", bg=None):
        """Big lettering: chunky (drawn small without smoothing, then doubled), or on a sharp skin drawn smooth at
        the doubled size."""
        if self.sharp:
            img = self.big_of[font].render(s, True, col)
        else:
            img = font.render(s, False, col, bg) if bg else font.render(s, False, col)
            img = self.pg.transform.scale(img, (img.get_width() * 2, img.get_height() * 2))
        r = img.get_rect(**{anchor: pos})
        self.scr.blit(img, r)
        return r

    def brackets(self, r, col, n=16, w=2):
        pg = self.pg
        for cx, cy, dx, dy in ((r.left, r.top, 1, 1), (r.right - 1, r.top, -1, 1), (r.left, r.bottom - 1, 1, -1),
                               (r.right - 1, r.bottom - 1, -1, -1)):
            pg.draw.line(self.scr, col, (cx, cy), (cx + dx * n, cy), w)
            pg.draw.line(self.scr, col, (cx, cy), (cx, cy + dy * n), w)

    def gauge(self, x, y, label, frac, value, bad=False):
        B, M, D, BG = self.pal
        pg = self.pg
        self.t(label, self.f_sm, M, (x, y))
        level = self.BAD if bad or (frac or 0) >= 0.9 else self.WARN if (frac or 0) >= 0.7 else self.OK
        if bad:
            r = self.t(" " + value + " ", self.f_sm, BG, (x + 238, y), "topright")
            pg.draw.rect(self.scr, self.BAD, r)
            self.t(" " + value + " ", self.f_sm, BG, (x + 238, y), "topright")
        else:
            self.t(value, self.f_sm, B, (x + 238, y), "topright")
        segs = 15
        on = 0 if frac is None else max(1 if frac > 0 else 0, min(segs, round(frac * segs)))
        for i in range(segs):
            rr = pg.Rect(x + i * 16, y + 24, 13, 15)
            if i < on:
                pg.draw.rect(self.scr, level, rr)
            else:
                pg.draw.rect(self.scr, D, rr, 1)

    def icon(self, menu, app):
        if app.id not in self.icons:
            pg = self.pg
            src = menu.icon(app, 192)
            img = None
            if src is not None and self.color_icons:            # its own colours; sharp, or a little pixelated
                img = src if self.sharp else pg.transform.scale(pg.transform.smoothscale(src, (96, 96)), (192, 192))
            elif src is not None:
                img = pg.transform.grayscale(src) if hasattr(pg.transform, "grayscale") else src.copy()
                img = pg.transform.smoothscale(img, (64, 64))           # coarse pixels...
                tint = pg.Surface(img.get_size(), pg.SRCALPHA)
                tint.fill(self.pal[0] + (255,))
                img.blit(tint, (0, 0), special_flags=pg.BLEND_RGBA_MULT)
                img = pg.transform.scale(img, (192, 192))                # ...shown big
            self.icons[app.id] = img
        return self.icons[app.id]

    # ---- the frame
    def draw(self, menu, apps, sel, conf, note, countdown, problems, pending):
        now = time.time()
        blink = int(now * 2) % 2 == 0
        left, right, alert = menu.status.get()
        nums = dict(menu.status.nums)
        key = (tuple(a.id for a in apps), sel, conf.get("default"), note, countdown, tuple(problems), pending,
               tuple(left), right, alert, time.strftime("%H:%M"))
        pg, out = self.pg, self.scr
        if self.last is not None and self.last[0] == key:
            if blink == self.shown_blink:
                return self.last[1]                         # the screen already shows this
            out.blit(self.final, (0, 0))                    # only the cursor blinks: no need to draw it all again
        else:
            self.scr = self.canvas
            try:
                rects, acts = self.frame_(menu, apps, sel, conf, note, countdown, problems, pending, nums, alert,
                                          now)
            finally:
                self.scr = out
            c = self.canvas
            small = pg.transform.smoothscale(c, (W // 4, H // 4))       # bloom
            bloom = pg.transform.smoothscale(small, (W, H))
            bloom.fill((self.glow,) * 3, special_flags=pg.BLEND_MULT)
            c.blit(bloom, (0, 0), special_flags=pg.BLEND_ADD)
            if self.map is None:
                out.blit(c, (0, 0))
            else:
                np, idx, outside = self.map
                flat = pg.surfarray.array3d(c).reshape(-1, 3)
                pic = flat[idx].reshape(W, H, 3)
                pic[outside] = 0
                pg.surfarray.blit_array(out, pic)
            out.blit(self.lines, (0, 0))                    # scan lines on the tube itself, so they stay straight
            out.blit(self.tube, (0, 0))
            self.final = out.copy()
            res = ([(self.to_tube(r), i) for r, i in rects], [(self.to_tube(r), a) for r, a in acts])
            self.cursor_t = self.to_tube(self.cursor) if self.cursor else None
            self.last = (key, res)
        if blink and self.cursor_t:
            pg.draw.rect(out, self.A, self.cursor_t)
        self.shown_blink = blink
        return self.last[1]

    def frame_(self, menu, apps, sel, conf, note, countdown, problems, pending, nums, alert, now):
        pg, scr = self.pg, self.scr
        B, M, D, BG = self.pal
        blink = True                                        # warnings stand in inverse video; only the cursor blinks
        self.cursor = None
        scr.fill(BG)
        L, R = 74, W - 74
        # header
        self.px(self.title, self.p_big, B, (L, 40))
        self.px(clock12(now), self.p_big, self.A, (R, 40), "topright")
        self.t(time.strftime("%a %d %b %Y", time.localtime(now)).upper(), self.f_sm, M, (R, 102), "topright")
        net = "NO NETWORK" if not nums.get("iface") else "%s %s" % (
            "WIFI %d%%" % nums["wifi"] if nums.get("wifi") is not None else "WIRED", nums.get("ip", ""))
        self.t("UNIT %s  ::  %s" % (socket.gethostname().upper(), net), self.f_sm, M, (L + 2, 102))
        pg.draw.line(scr, self.A if self.A != B else M, (L, 132), (R, 132), 2)
        pg.draw.line(scr, D, (L, 137), (R, 137), 1)
        # gauges
        y = 152
        gx = [L, L + 280, L + 560, L + 840]
        cpu = nums.get("cpu")
        self.gauge(gx[0], y, "CPU LOAD", None if cpu is None else cpu / 100, "--" if cpu is None else "%d%%" % cpu)
        tc = nums.get("temp")
        self.gauge(gx[1], y, "CORE TEMP", None if tc is None else (tc - 30) / 55,
                   "--" if tc is None else "%.0f C" % tc, bad=bool(tc and tc >= 70))
        mu, mt = nums.get("mem"), nums.get("memtotal")
        self.gauge(gx[2], y, "MEMORY", mu / mt if mt else None, "%.1f/%.0fG" % (mu / 1e9, mt / 1e9) if mt else "--")
        df, dt = nums.get("disk"), nums.get("disktotal")
        self.gauge(gx[3], y, "STORAGE", 1 - df / dt if dt else None, "%.0fG FREE" % (df / 1e9) if dt else "--",
                   bad=bool(dt and df < 1e9))
        pw = nums.get("power")
        pg.draw.line(scr, D, (L, 208), (R, 208), 1)
        y = 220
        if pw and pw[1] != GOOD:
            msg = "!! POWER: %s !!" % pw[0].upper()
            r = self.t(msg, self.f, BG, (W // 2, y), "midtop")
            if blink:
                pg.draw.rect(scr, self.BAD, r.inflate(16, 4))
            self.t(msg, self.f, BG if blink else B, (W // 2, y), "midtop")
            y += 32
        if alert:
            msg = "!! WEATHER ALERT: %s !!" % alert[0].upper()
            r = self.t(msg, self.f, BG, (W // 2, y), "midtop")
            if blink or not alert[1]:
                pg.draw.rect(scr, self.BAD if alert[1] else self.WARN, r.inflate(16, 4))
            self.t(msg, self.f, BG if (blink or not alert[1]) else B, (W // 2, y), "midtop")
            y += 32
        top = y + 12
        # programs, left
        self.t("// PROGRAMS", self.f_sm, D, (L, top))
        rects = []
        if not apps:
            self.t("NO PROGRAMS INSTALLED", self.f, B, (L, top + 40))
        ih = 62
        for i, a in enumerate(apps[:6]):
            r = pg.Rect(L, top + 30 + i * ih, 470, ih - 10)
            name = a.name.upper()
            if i == sel:
                pg.draw.rect(scr, self.A, r)
                self.px("> " + name, self.p_mid, BG, (r.left + 12, r.centery), "midleft")
                if conf.get("default") == a.id:
                    self.t("AUTO", self.f_sm, BG, (r.right - 12, r.centery), "midright")
            else:
                self.px("  " + name, self.p_mid, M, (r.left + 12, r.centery), "midleft")
                if conf.get("default") == a.id:
                    self.t("AUTO", self.f_sm, D, (r.right - 12, r.centery), "midright")
            rects.append((r, i))
        # the chosen program, right
        panel = pg.Rect(L + 510, top + 8, R - L - 510, 372)
        pg.draw.rect(scr, D, panel, 1)
        self.brackets(panel.inflate(8, 8), self.A)
        lab = self.t(" PROGRAM DATA ", self.f_sm, self.A, (panel.left + 18, panel.top), "midleft")
        pg.draw.rect(scr, BG, lab)
        self.t(" PROGRAM DATA ", self.f_sm, self.A, (panel.left + 18, panel.top), "midleft")
        if apps:
            a = apps[min(sel, len(apps) - 1)]
            img = self.icon(menu, a)
            ir = pg.Rect(panel.left + 24, panel.top + 30, 192, 192)
            if img is not None:
                scr.blit(img, ir)
            else:
                pg.draw.rect(scr, D, ir, 2)
            x = ir.right + 26
            self.px(a.name.upper(), self.p_mid, B, (x, ir.top))
            words, lines, cur = (a.desc or "").upper().split(), [], ""
            for w_ in words:
                if self.f_sm.size((cur + " " + w_).strip())[0] > panel.right - x - 20:
                    lines.append(cur)
                    cur = w_
                else:
                    cur = (cur + " " + w_).strip()
            if cur:
                lines.append(cur)
            for k, ln in enumerate(lines[:3]):
                self.t(ln, self.f_sm, M, (x, ir.top + 50 + k * 22))
            yy = ir.top + 128
            auto = conf.get("default") == a.id
            for k_, v_, col in (("STATUS", "READY", self.OK), ("AUTO-START", "YES" if auto else "NO",
                                                                self.OK if auto else B),
                                ("SLOT", "%02d OF %02d" % (sel + 1, len(apps)), B)):
                self.t(k_ + " " + "." * (14 - len(k_)), self.f_sm, D, (x, yy))
                self.t(v_, self.f_sm, col, (panel.right - 22, yy), "topright")
                yy += 24
            if countdown is not None:
                nm = next((p.name.upper() for p in apps if p.id == conf.get("default")), "?")
                msg = " AUTO-START %s IN %02d  -  ANY KEY TO ABORT " % (nm, countdown)
                r = self.t(msg, self.f, BG, (panel.centerx, panel.bottom - 40), "midtop")
                pg.draw.rect(scr, self.WARN, r)
                self.t(msg, self.f, BG, (panel.centerx, panel.bottom - 40), "midtop")
            else:
                r = self.px("> PRESS ENTER TO EXECUTE", self.p_sm, self.A, (panel.left + 24, panel.bottom - 44))
                self.cursor = pg.Rect(r.right + 6, r.top + 2, 14, r.height - 4)
            rects.append((panel, min(sel, len(apps) - 1)))
        # notes and keys
        foot = H - 82
        if note:
            self.t("> " + note.upper(), self.f_sm, M, (L, foot - 26))
        elif problems:
            self.t("> MANIFEST PROBLEM: " + problems[0].upper(), self.f_sm, M, (L, foot - 26))
        pg.draw.line(scr, D, (L, foot), (R, foot), 1)
        self.t("[ENTER] EXECUTE   [D] AUTO-START   [R] RESCAN", self.f_sm, M, (L, foot + 14))
        acts = []
        x = R
        for fkey, lab_, act in (("F11", "POWER OFF", "poweroff"), ("F10", "REBOOT", "reboot")):
            armed = pending == act
            s = "[%s AGAIN TO CONFIRM]" % fkey if armed else "[%s %s]" % (fkey, lab_)
            r = self.t(s, self.f_sm, BG if armed else M, (x, foot + 14), "topright")
            if armed:
                pg.draw.rect(scr, self.BAD, r.inflate(8, 4))
                self.t(s, self.f_sm, BG, (x, foot + 14), "topright")
            acts.append((r.inflate(10, 16), act))
            x = r.left - 22
        return rects, acts


def menu_loop(conf, first_boot, note):
    """Show the menu. Returns the chosen App, or the text 'reboot' / 'poweroff'."""
    os.environ.setdefault("SDL_VIDEO_ALLOW_SCREENSAVER", "0")
    import pygame
    pygame.display.init()
    pygame.font.init()
    screen = pygame.display.set_mode((W, H), pygame.FULLSCREEN | pygame.SCALED) if os.environ.get("SDL_VIDEODRIVER") != "dummy" \
        else pygame.display.set_mode((W, H))
    pygame.mouse.set_visible(True)
    menu = Menu(pygame, screen)
    menu.set_skin(os.environ.get("BANDWAGON_SKIN") or conf.get("skin"))
    apps, problems = scan_apps()
    if problems:
        dlog("manifest problems: %s" % problems)
    sel = 0
    default = conf["default"] if "default" in conf else DEFAULT_APP     # an explicit null in the settings means "no default"
    if default and not any(a.id == default for a in apps):
        default = None
    conf["default"] = default
    auto = bool(first_boot and default)
    if not default and first_boot and len(apps) == 1 and conf.get("autostart_single", True):
        conf["default"], default, auto = apps[0].id, apps[0].id, True      # one app only: just start it
        conf["_implicit"] = True
    until = time.time() + float(conf.get("countdown", DEFAULT_COUNTDOWN)) if auto else None
    if default:
        sel = next((i for i, a in enumerate(apps) if a.id == default), 0)
    chosen = None
    pending = None                                          # (power action, time) waiting for a second press
    clock = pygame.time.Clock()
    while chosen is None:
        cd = None if until is None else max(0, int(until - time.time() + 0.999))
        if pending and time.time() - pending[1] > 5:
            pending = None
        rects, acts = menu.draw(apps, sel, conf, note, cd, problems, pending[0] if pending else None)
        pygame.display.flip()
        if until is not None and time.time() >= until:
            chosen = next((a for a in apps if a.id == default), None)
            break
        for ev in pygame.event.get():
            if ev.type == pygame.QUIT:
                continue
            if until is not None and ev.type in (pygame.KEYDOWN, pygame.MOUSEBUTTONDOWN) and getattr(ev, "key", None) != pygame.K_F12:
                until = None                                # any key or click cancels the countdown (and does nothing else)
                continue
            if ev.type == pygame.KEYDOWN and ev.key == pygame.K_F12:        # screenshot, for testing
                try:
                    d = os.path.join(DATA_DIR, "screenshots")
                    os.makedirs(d, exist_ok=True)
                    pygame.image.save(screen, os.path.join(d, time.strftime("launcher-%Y%m%d-%H%M%S.png")))
                except Exception as ex:
                    dlog("screenshot failed: %r" % (ex,))
            elif ev.type == pygame.KEYDOWN and ev.key in (pygame.K_F10, pygame.K_F11):
                act = "reboot" if ev.key == pygame.K_F10 else "poweroff"
                if pending and pending[0] == act:
                    chosen = act
                else:
                    pending = (act, time.time())
            elif ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE:
                pending = None
            elif ev.type == pygame.KEYDOWN:
                if ev.key in (pygame.K_RIGHT, pygame.K_DOWN, pygame.K_TAB) and apps:
                    sel = (sel + 1) % len(apps)
                elif ev.key in (pygame.K_LEFT, pygame.K_UP) and apps:
                    sel = (sel - 1) % len(apps)
                elif ev.key in (pygame.K_RETURN, pygame.K_KP_ENTER) and apps:
                    chosen = apps[sel]
                elif ev.key == pygame.K_d and apps:
                    conf.pop("_implicit", None)
                    conf["default"] = None if conf.get("default") == apps[sel].id else apps[sel].id
                    save_conf({k: v for k, v in conf.items() if not k.startswith("_")})
                elif ev.key == pygame.K_r:
                    apps, problems = scan_apps()
                    sel = min(sel, max(0, len(apps) - 1))
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1 and any(r.collidepoint(ev.pos) for r, _ in acts):
                act = next(a for r, a in acts if r.collidepoint(ev.pos))
                if pending and pending[0] == act:
                    chosen = act
                else:
                    pending = (act, time.time())
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                pending = None
                for r, i in rects:
                    if r.collidepoint(ev.pos):
                        sel = i
                        chosen = apps[i]
            elif ev.type == pygame.MOUSEMOTION:
                for r, i in rects:
                    if r.collidepoint(ev.pos):
                        sel = i
        clock.tick(20)                                      # a menu needs few frames: stay cheap
    pygame.display.quit()                                   # let go of the screen and input for the app
    pygame.quit()
    return chosen


def choose(first, note):
    """Run the menu in its own process, so this supervisor never imports pygame and stays tiny while an app runs.
    Returns the chosen App id or None."""
    try:
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "--menu", "1" if first else "0", note],
                           stdout=subprocess.PIPE, text=True)
    except OSError as e:
        dlog("could not start the menu: %r" % (e,))
        return None
    for ln in reversed(r.stdout.splitlines()):
        if ln.startswith("CHOSEN "):
            return ln[7:].strip()
        if ln.startswith("POWER "):
            return "power:" + ln[6:].strip()
    return None


def power(action):
    """Reboot or power off the Pi (the service runs as root; a non-root launcher uses the sudoers rule from install.sh)."""
    cmd = ["/usr/bin/systemctl", "reboot" if action == "reboot" else "poweroff"]
    if os.geteuid() != 0:
        cmd = ["sudo", "-n"] + cmd
    dlog("power action: %s" % action)
    try:
        subprocess.run(cmd, timeout=30)
    except Exception as e:
        dlog("power action failed: %r" % (e,))


def main_loop():
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    first, note = True, ""
    while True:
        cid = choose(first, note)               # the default app only auto-starts at boot, never after an app exits
        first, note = False, ""
        if cid and cid.startswith("power:"):
            power(cid[6:])
            time.sleep(30)                      # the system is going down; do not redraw the menu meanwhile
            continue
        apps, _ = scan_apps()
        app = next((a for a in apps if a.id == cid), None)
        if app is None:
            time.sleep(1)
            continue
        while True:
            rc, secs = run_app(app, apps)
            if rc == RESTART_CODE:
                continue
            break
        if rc != 0:
            why = "could not start" if rc == -1 else "exited with code %s after %d s" % (rc, secs)
            note = "%s %s - log: %s" % (app.name, why, os.path.join(LOG_DIR, app.id + ".log"))
            time.sleep(1)


def main():
    a = sys.argv[1:]
    if a[:1] == ["--list"]:
        apps, problems = scan_apps()
        for x in apps:
            print("%-14s %-20s %s" % (x.id, x.name, x.exec))
        for p in problems:
            print("PROBLEM:", p)
        print("%d app(s) in %s" % (len(apps), APPS_DIR))
        return 1 if problems else 0
    if a[:1] == ["--validate"] and len(a) == 2:
        app, bad = load_app(a[1])
        if app:
            print("OK: %s (%s)" % (app.name, app.id))
            return 0
        print("INVALID: " + "; ".join(bad))
        return 1
    if a[:1] == ["--menu"] and len(a) >= 2:
        chosen = menu_loop(load_conf(), a[1] == "1", a[2] if len(a) > 2 else "")
        if isinstance(chosen, str):
            print("POWER " + chosen)
        elif chosen:
            print("CHOSEN " + chosen.id)
        return 0
    if a[:1] == ["--shot"] and len(a) == 2:
        os.environ["SDL_VIDEODRIVER"] = "dummy"
        import pygame
        pygame.display.init()
        scr = pygame.display.set_mode((W, H))
        apps, problems = scan_apps()
        conf = load_conf()
        m = Menu(pygame, scr)
        m.set_skin(os.environ.get("BANDWAGON_SKIN") or conf.get("skin"))
        m.draw(apps, 0, conf, "", None, problems, "reboot" if os.environ.get("SHOT_ARMED") else None)
        pygame.image.save(scr, a[1])
        return 0
    main_loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
