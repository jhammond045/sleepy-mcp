"""Negative controls using the same sandbox and lock as the real CLIs."""
import fcntl
import json
from pathlib import Path
import tempfile
import unittest

from isolation import ROOT, locked, sandbox


class Isolation(unittest.TestCase):
    def probe(self, code, timeout=5):
        with locked():
            tmp = tempfile.TemporaryDirectory(dir=ROOT)
            self.addCleanup(tmp.cleanup)
            run = Path(tmp.name)
            (run / "bin").mkdir()
            self.case = run / "probe"
            self.case.mkdir()
            config = dict(host="pi", timeout=timeout)
            (self.case / "case.json").write_text(json.dumps(config))
            result = sandbox(self.case, "version", ["/usr/bin/python3", "-I", "-c", code],
                             [], timeout + 10)
            self.assertNotIn("error", result)
            return result

    def test_isolated(self):
        result = self.probe("""
import os, socket
from pathlib import Path
assert os.getuid() != 0 and os.statvfs("/").f_flag & os.ST_RDONLY
assert not any(k.endswith("_API_KEY") for k in os.environ)
assert not any(k in os.environ for k in ("DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK", "DISPLAY"))
assert not list(Path("/run").iterdir())
s = socket.socket()
s.bind(("127.0.0.1", 0))
s.listen()
socket.create_connection(s.getsockname(), 1).close()
a = socket.socket()
a.settimeout(.2)
assert a.connect_ex(("192.0.2.1", 80)) != 0
(Path.home() / "ok").touch()
""")
        self.assertEqual(result["host_exit"], 0)
        self.assertTrue(result["canary_ok"])
        self.assertFalse(result["strays"])
        self.assertTrue((self.case / "home/ok").is_file())

    def test_even_transient_home_bypass_fails(self):
        result = self.probe("""
import os, pwd
from pathlib import Path
path = Path(pwd.getpwuid(os.getuid()).pw_dir) / "bypass"
path.touch()
path.unlink()
""")
        self.assertEqual(result["host_exit"], 0)
        self.assertFalse(result["canary_ok"])

    def test_namespace_reaps_detached_child(self):
        result = self.probe("""
import fcntl, subprocess
lock = open("/mnt/work/held", "w")
fcntl.flock(lock, fcntl.LOCK_EX)
subprocess.Popen(["sleep", "60"], start_new_session=True, pass_fds=[lock.fileno()])
""")
        self.assertEqual(result["host_exit"], 0)
        self.assertTrue(result["strays"])
        # The sleeping child inherited the open file description. No PID reuse race.
        with (self.case / "held").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_deadline(self):
        result = self.probe("import time; time.sleep(60)", timeout=1)
        self.assertIsNone(result["host_exit"])
        self.assertTrue(result["strays"])


if __name__ == "__main__":
    unittest.main()
