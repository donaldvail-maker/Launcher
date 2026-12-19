import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "launcher"))
os.environ["SDL_VIDEODRIVER"] = "dummy"


def make_app(root, name, script, extra=None):
    d = os.path.join(root, name)
    os.makedirs(d)
    p = os.path.join(d, "run.sh")
    with open(p, "w") as f:
        f.write("#!/bin/sh\n" + script + "\n")
    os.chmod(p, 0o755)
    m = {"id": name, "name": name.title(), "exec": p}
    m.update(extra or {})
    with open(os.path.join(d, "app.json"), "w") as f:
        json.dump(m, f)
    return d


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.apps = os.path.join(self.tmp, "apps")
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.apps)
        os.environ["BANDWAGON_APPS"], os.environ["BANDWAGON_DATA"] = self.apps, self.data
        import importlib
        import launcher
        self.L = importlib.reload(launcher)

    def test_manifest_checks(self):
        L = self.L
        self.assertEqual(L.check_manifest({"id": "a", "name": "A", "exec": "x"}), [])
        self.assertTrue(L.check_manifest({"id": "a b", "name": "A", "exec": "x"}))
        self.assertTrue(L.check_manifest({"name": "A", "exec": "x"}))
        self.assertTrue(L.check_manifest({"id": "a", "name": "A", "exec": "x", "needs": "display"}))
        self.assertTrue(L.check_manifest([]))

    def test_scan_and_problems(self):
        make_app(self.apps, "good", "exit 0")
        make_app(self.apps, "dup", "exit 0", {"id": "good"})
        os.makedirs(os.path.join(self.apps, "broken"))
        open(os.path.join(self.apps, "broken", "app.json"), "w").write("{nope")
        apps, problems = self.L.scan_apps()
        self.assertEqual([a.id for a in apps], ["good"])
        self.assertEqual(len(problems), 2)

    def test_missing_exec_rejected(self):
        d = os.path.join(self.apps, "ghost")
        os.makedirs(d)
        json.dump({"id": "ghost", "name": "G", "exec": "/no/such/prog"}, open(os.path.join(d, "app.json"), "w"))
        app, bad = self.L.load_app(d)
        self.assertIsNone(app)

    def test_run_exit_codes_env_and_log(self):
        d = make_app(self.apps, "envy", 'echo "$BANDWAGON_APP_ID $BANDWAGON_APP_DATA"; exit 3')
        app, _ = self.L.load_app(d)
        rc, secs = self.L.run_app(app, [app])
        self.assertEqual(rc, 3)
        log = open(os.path.join(self.data, "logs", "envy.log")).read()
        self.assertIn("envy " + os.path.join(self.data, "apps", "envy"), log)
        self.assertTrue(os.path.isdir(os.path.join(self.data, "apps", "envy")))

    def test_stops_other_apps_first(self):
        marker = os.path.join(self.tmp, "stopped")
        a = make_app(self.apps, "one", "exit 0", {"stop": "/bin/sh -c 'echo one > %s'" % marker})
        b = make_app(self.apps, "two", "exit 0")
        one, _ = self.L.load_app(a)
        two, _ = self.L.load_app(b)
        self.L.run_app(two, [one, two])
        self.assertTrue(os.path.exists(marker))
        os.remove(marker)
        self.L.run_app(one, [one, two])               # an app's own stop command is not run when it starts itself
        self.assertFalse(os.path.exists(marker))

    def test_restart_code(self):
        d = make_app(self.apps, "again", "exit 75")
        app, _ = self.L.load_app(d)
        self.assertEqual(self.L.run_app(app, [app])[0], self.L.RESTART_CODE)

    def test_menu_screenshot(self):
        make_app(self.apps, "alpha", "exit 0", {"description": "first app"})
        make_app(self.apps, "beta", "exit 0")
        out = os.path.join(self.tmp, "menu.png")
        r = subprocess.run([sys.executable, os.path.join(HERE, "..", "launcher", "launcher.py"), "--shot", out],
                           env=dict(os.environ), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.getsize(out) > 1000)

    def test_power_command_and_menu_with_buttons(self):
        calls = []
        orig = self.L.subprocess.run
        self.L.subprocess.run = lambda cmd, **k: calls.append(cmd)
        try:
            self.L.power("reboot")
            self.L.power("poweroff")
        finally:
            self.L.subprocess.run = orig
        self.assertEqual(calls[0], ["sudo", "-n", "/usr/bin/systemctl", "reboot"])
        self.assertEqual(calls[1], ["sudo", "-n", "/usr/bin/systemctl", "poweroff"])
        out = os.path.join(self.tmp, "armed.png")
        env = dict(os.environ, SHOT_ARMED="1")
        r = subprocess.run([sys.executable, os.path.join(HERE, "..", "launcher", "launcher.py"), "--shot", out],
                           env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_restart_request_file(self):
        import threading
        import time
        d = make_app(self.apps, "slow", "sleep 30")
        app, _ = self.L.load_app(d)
        threading.Timer(1.5, lambda: open(self.L.restart_request_path("slow"), "w").close()).start()
        t0 = time.time()
        rc, _ = self.L.run_app(app, [app])
        self.assertEqual(rc, self.L.RESTART_CODE)
        self.assertLess(time.time() - t0, 15)

    def test_restart_kills_children_too(self):
        import threading
        import time
        marker = os.path.join(self.tmp, "child-alive")
        d = make_app(self.apps, "parent", "(sleep 61.37; touch %s) &\nwait" % marker)
        app, _ = self.L.load_app(d)
        threading.Timer(1.5, lambda: open(self.L.restart_request_path("parent"), "w").close()).start()
        self.L.run_app(app, [app])
        time.sleep(0.5)
        alive = []
        for pid in os.listdir("/proc"):
            if pid.isdigit():
                try:
                    cmd = open("/proc/%s/cmdline" % pid, "rb").read().split(b"\0")[:2]
                except OSError:
                    continue
                if cmd == [b"sleep", b"61.37"]:
                    alive.append(pid)
        self.assertEqual(alive, [], "the child sleep is still running")

    def test_manifest_user_and_groups(self):
        self.assertEqual(self.L.check_manifest({"id": "a", "name": "A", "exec": "x", "user": "u", "groups": ["g"]}), [])
        self.assertTrue(self.L.check_manifest({"id": "a", "name": "A", "exec": "x", "groups": "g"}))

    def test_old_app_ids_and_settings_keep_working(self):
        make_app(self.apps, "meshterm", "exit 0")
        os.makedirs(self.data)
        with open(os.path.join(self.data, "launcher.json"), "w") as f:
            f.write('{"default": "meshterm"}')
        apps, _ = self.L.scan_apps()
        self.assertEqual([a.id for a in apps], ["meshhop"])
        self.assertEqual(self.L.load_conf()["default"], "meshhop")

    def test_old_sdrterm_env_names_still_work(self):
        env = dict(os.environ, BANDWAGON_APPS="", BANDWAGON_DATA="", SDRTERM_APPS="/x/apps", SDRTERM_DATA="/x/data")
        out = subprocess.run([sys.executable, "-c", "import launcher;print(launcher.APPS_DIR, launcher.DATA_DIR)"],
                             cwd=os.path.join(HERE, "..", "launcher"), env=env, capture_output=True, text=True).stdout
        self.assertEqual(out.split(), ["/x/apps", "/x/data"])

    def test_defaults(self):
        self.assertEqual(self.L.DEFAULT_APP, "meshhop")
        self.assertEqual(self.L.DEFAULT_COUNTDOWN, 30)

    def test_cli_validate_and_list(self):
        d = make_app(self.apps, "okapp", "exit 0")
        py = os.path.join(HERE, "..", "launcher", "launcher.py")
        self.assertEqual(subprocess.run([sys.executable, py, "--validate", d], env=dict(os.environ)).returncode, 0)
        self.assertEqual(subprocess.run([sys.executable, py, "--list"], env=dict(os.environ)).returncode, 0)


if __name__ == "__main__":
    unittest.main()
