import hashlib
import importlib.machinery
import importlib.util
import io
import os
import shutil
import sys
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "..", "launcher", "bandwagon-launcher-update")


def load():
    loader = importlib.machinery.SourceFileLoader("launcher_update", PATH)
    spec = importlib.util.spec_from_loader("launcher_update", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    return m


def tarball(files, extra=None):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, text in files.items():
            data = text.encode()
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        if extra:
            extra(tf)
    return buf.getvalue()


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.m = load()
        self.d = tempfile.mkdtemp()
        self.m.STATE_DIR = os.path.join(self.d, "state")
        self.m.APP = os.path.join(self.d, "app")
        os.makedirs(self.m.APP)
        self.set_installed("0.3.3")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def set_installed(self, v):
        with open(os.path.join(self.m.APP, "launcher.py"), "w") as f:
            f.write('VERSION = "%s"\n' % v)

    def fake_release(self, ver, good=True, sha_ok=True):
        data = tarball({"launcher/install.sh": "echo hi\n", "launcher/launcher.py": 'VERSION = "%s"\n' % ver})
        sha = hashlib.sha256(data).hexdigest() if sha_ok else "0" * 64
        self.m.latest_release = lambda repo: (ver, "TGZ", "SHA")
        self.m.get = lambda url, **kw: data if url == "TGZ" else (sha + "  x\n").encode()
        installs = []

        def run_install(d):
            v = os.path.basename(d)
            installs.append(v)
            self.set_installed(v)
            return True
        self.m.run_install = run_install
        self.m.healthy = lambda v, wait=45: good
        self.m.restart_app = lambda: None
        self.m.previous_copy = lambda cur, repo: os.path.join(self.m.STATE_DIR, "releases", cur)
        return installs

    def test_versions(self):
        self.assertEqual(self.m.parse_version("v1.2.3"), (1, 2, 3))
        self.assertIsNone(self.m.parse_version("1.2"))
        self.assertEqual(self.m.installed_version(self.m.APP), "0.3.3")

    def test_newer_release_is_installed(self):
        installs = self.fake_release("0.3.4")
        self.assertEqual(self.m.update({"repo": "x/y"}), 0)
        self.assertEqual(installs, ["0.3.4"])
        st = self.m.load_state()
        self.assertEqual((st["installed"], st["previous"]), ("0.3.4", "0.3.3"))

    def test_same_or_older_is_left_alone(self):
        installs = self.fake_release("0.3.3")
        self.assertEqual(self.m.update({"repo": "x/y"}), 0)
        self.assertEqual(installs, [])

    def test_bad_checksum_installs_nothing(self):
        installs = self.fake_release("0.3.4", sha_ok=False)
        with self.assertRaises(OSError):
            self.m.update({"repo": "x/y"})
        self.assertEqual(installs, [])

    def test_unhealthy_goes_back_and_is_skipped_next_time(self):
        os.makedirs(os.path.join(self.m.STATE_DIR, "releases", "0.3.3", "launcher"))
        installs = self.fake_release("0.3.4", good=False)
        self.assertEqual(self.m.update({"repo": "x/y"}), 1)
        self.assertEqual(installs, ["0.3.4", "0.3.3"])
        self.assertIn("0.3.4", self.m.load_state()["bad"])
        installs.clear()
        self.assertEqual(self.m.update({"repo": "x/y"}), 0)
        self.assertEqual(installs, [])

    def test_missing_rollback_copy_is_fetched_from_github(self):
        self.m.release_assets = lambda repo, which="latest": ("0.3.3", "TGZ", "SHA")
        got = []
        self.m.fetch = lambda ver, t, s: got.append(ver) or "/x/" + ver
        self.assertEqual(self.m.previous_copy("0.3.3", "x/y"), "/x/0.3.3")
        self.assertEqual(got, ["0.3.3"])

    def test_unsafe_tarball_refused(self):
        def evil(tf):
            ti = tarfile.TarInfo("../../etc/evil")
            ti.size = 1
            tf.addfile(ti, io.BytesIO(b"x"))
        data = tarball({"launcher/install.sh": "x"}, extra=evil)
        with self.assertRaises(OSError):
            self.m.safe_extract(data, os.path.join(self.d, "out"))


if __name__ == "__main__":
    unittest.main()
