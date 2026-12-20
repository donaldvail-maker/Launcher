"""The status bar: readings parsed from the system's own files, the power and heat warnings, the network, and the
weather alert the SDR app leaves for the menu (shown until it expires); and a picture of the menu with all of it."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "launcher"))
import launcher  # noqa: E402

STAT1 = "cpu  100 0 100 800 0 0 0 0 0 0\ncpu0 1 2 3 4\n"
STAT2 = "cpu  200 0 200 900 0 0 0 0 0 0\n"
MEMINFO = "MemTotal:        3884000 kB\nMemFree:          100000 kB\nMemAvailable:    2884000 kB\n"
ROUTE = ("Iface\tDestination\tGateway \tFlags\n"
         "wlan0\t0004A8C0\t00000000\t0001\n"
         "wlan0\t00000000\t0104A8C0\t0003\n")
WIRELESS = ("Inter-| sta-|   Quality        |   Discarded packets\n"
            " face | tus | link level noise |  nwid  crypt\n"
            " wlan0: 0000   49.  -61.  -256        0      0\n")


class ParseTests(unittest.TestCase):
    def test_cpu_memory_network(self):
        a, b = launcher.cpu_times(STAT1), launcher.cpu_times(STAT2)
        self.assertEqual(a, (800, 1000))
        self.assertEqual(launcher.cpu_percent(a, b), 67)           # 200 of 300 busy
        self.assertEqual(launcher.cpu_percent(None, b), 0)
        used, total = launcher.mem_used(MEMINFO)
        self.assertEqual((used, total), (1_000_000 * 1024, 3_884_000 * 1024))
        self.assertEqual(launcher.default_iface(ROUTE), "wlan0")
        self.assertIsNone(launcher.default_iface(ROUTE.splitlines()[0] + "\n"))
        self.assertEqual(launcher.wifi_quality(WIRELESS, "wlan0"), 70)
        self.assertIsNone(launcher.wifi_quality(WIRELESS, "eth0"))
        self.assertEqual((launcher.gb(3.97e9), launcher.gb(883e9)), ("4.0 GB", "883 GB"))

    def test_power_and_heat(self):
        self.assertEqual(launcher.throttle_text(0), ("Power OK", launcher.GOOD))
        self.assertEqual(launcher.throttle_text(0x50005)[0], "LOW VOLTAGE")
        self.assertEqual(launcher.throttle_text(0x80008)[0], "HOT: slowed down")
        self.assertEqual(launcher.throttle_text(0x50000)[0], "Power dipped earlier")
        self.assertIsNone(launcher.throttle_text(None))


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.old = launcher.DATA_DIR
        launcher.DATA_DIR = self.d
        os.makedirs(os.path.join(self.d, "apps", "sdr"))

    def tearDown(self):
        launcher.DATA_DIR = self.old

    def write(self, **a):
        with open(launcher.alert_path(), "w") as f:
            json.dump(a, f)

    def test_shown_until_it_expires(self):
        now = time.time()
        self.write(text="TORNADO WARNING until 16:44", expires=now + 600, warning=True)
        s = launcher.Status()
        self.assertEqual(s.get(now)[2], ("TORNADO WARNING until 16:44", True))
        self.assertEqual(s.get(now + 601)[2], None)                # read again after STATUS_EVERY: expired
        left = s.get(now + 601)[0]
        self.assertTrue(any(t.startswith("CPU ") for t, _ in left) or not os.path.exists("/sys/class/thermal"))

    def test_broken_or_missing_file_is_no_alert(self):
        s = launcher.Status()
        self.assertIsNone(s.get()[2])
        with open(launcher.alert_path(), "w") as f:
            f.write("{not json")
        self.assertIsNone(launcher.Status().get()[2])


class PictureTests(unittest.TestCase):
    def test_menu_picture_with_status_bar_and_alert(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "apps", "sdr"))
        with open(os.path.join(d, "apps", "sdr", "alert.json"), "w") as f:
            json.dump({"text": "SEVERE THUNDERSTORM WARNING until 17:30  -  3 areas  (NWS)",
                       "expires": time.time() + 3600, "warning": True}, f)
        shot = os.path.join(d, "menu.png")
        env = dict(os.environ, BANDWAGON_DATA=d)
        r = subprocess.run([sys.executable, os.path.join(HERE, "..", "launcher", "launcher.py"), "--shot", shot],
                           env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertTrue(os.path.getsize(shot) > 10000)


if __name__ == "__main__":
    unittest.main()
