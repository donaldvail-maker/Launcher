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
        pg = self.pg
        scr = self.scr
        scr.fill(BG)
        self.text("Launcher", self.f_big, TEXT, (48, 36))
        self.text("%s   %s" % (socket.gethostname(), local_ip()), self.f_small, DIM, (W - 48, 52), "topright")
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
        Menu(pygame, scr).draw(apps, 0, load_conf(), "", None, problems, "reboot" if os.environ.get("SHOT_ARMED") else None)
        pygame.image.save(scr, a[1])
        return 0
    main_loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
