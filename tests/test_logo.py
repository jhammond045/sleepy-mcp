"""The sleepy-mcp cat: where it may appear, and that it always gives the terminal back.

Run: python3 tests/test_logo.py (Python launcher) or with SLEEPY_MCP_BIN=/path/to/sleepy-mcp
(Rust launcher). Commands run on a private pseudo-terminal (tests/term.py) with a temporary HOME
and cache; no real client config is read.

The rules: `--help` (and bare `sleepy-mcp`) print the first pose above the usage text, never
moving and without control sequences. `setup` and `status` (not `--json`) show it at the top
only when stdout is a terminal: moving there (about 1.3 s, a key ends it) when TERM is set and
not dumb, CI and NO_COLOR are unset and the window is larger than the cat; as the first pose
otherwise. Nothing else ever shows it, above all serve and proxy mode, whose stdout is MCP."""
import json
import os
from pathlib import Path
import re
import select
import signal
import statistics
import subprocess
import sys
import tempfile
import termios
import time
import unittest
import warnings

from term import ERASE, EARS, FRAMES, HIDE, SHOW, STATIC, UP, animation, escapes, pose, run_term
from test_protocol import HERE, INIT, LAUNCH

# preexec_fn (to take the terminal as controlling terminal) in a process with no other threads.
warnings.filterwarnings("ignore", "This process .* is multi-threaded", DeprecationWarning)

FAKE = str(HERE / "fake_server.py")
ROOT = HERE.parent
FULL = animation()


@unittest.skipUnless(os.name == "posix", "POSIX terminals")
class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        (self.root / "home").mkdir()
        (self.root / "tmp").mkdir()
        self.env = {"HOME": str(self.root / "home"), "PATH": os.pathsep.join([os.path.dirname(sys.executable), "/usr/bin", "/bin"]),
                    "LANG": "C.UTF-8", "TERM": "xterm", "SLEEPY_MCP_CACHE": str(self.root / "cache"),
                    "XDG_CACHE_HOME": str(self.root / "xdg"), "TMPDIR": str(self.root / "tmp")}

    def term(self, *args, env=None, unset=(), **kw):
        env = dict(self.env, **(env or {}))
        for k in unset:
            env.pop(k, None)
        return run_term(LAUNCH + list(args), env, cwd=str(self.root), **kw)

    def assertClean(self, data, what):
        """No pose of the cat and no control sequence at all."""
        self.assertNotIn(EARS, data, what)
        self.assertNotIn(b"\x1b", data, what)


class Help(Base):
    def test_help_shows_the_first_pose_above_the_usage_without_control_sequences(self):
        for args, rc in [(["--help"], 0), (["-h"], 0), ([], 2)]:
            for tty in (True, False):
                with self.subTest(args=args, tty=tty):
                    if tty:
                        r = self.term(*args)
                        status, err = r.status, r.out
                    else:
                        p = subprocess.run(LAUNCH + args, capture_output=True, env=self.env, stdin=subprocess.DEVNULL)
                        status, err = p.returncode, p.stderr
                        self.assertEqual(p.stdout, b"")
                    self.assertEqual(status, rc)
                    self.assertTrue(err.startswith(STATIC + b"sleepy-mcp [options] -- COMMAND [ARGS...]\n"), err[:400])
                    self.assertTrue(err.endswith(b"--version --help\n"))
                    self.assertNotIn(b"\x1b", err)
                    self.assertEqual(err.count(EARS), 1)

    def test_the_embedded_frames_are_the_artwork(self):
        """Each copy (Rust, Python, install.sh) matches assets/logo/frames.txt exactly."""
        self.assertEqual(len(FRAMES), 8)
        for f in FRAMES:
            lines = f.split("\n")
            self.assertEqual(len(lines), 9)
            self.assertLessEqual(max(map(len, lines)), 28)
            self.assertTrue(all(" " <= c <= "~" for c in f.replace("\n", "")))
        self.assertEqual((ROOT / "assets/logo/logo.txt").read_text(), FRAMES[0] + "\n")
        rust = re.findall(r'r#"(.*?)"#', (ROOT / "src/logo.rs").read_text(), re.S)
        self.assertEqual(tuple(rust), FRAMES)
        py = (ROOT / "python/sleepy_mcp.py").read_text()
        block = py[py.index("\nFRAMES = (\n"):py.index("\n)\n", py.index("\nFRAMES = (\n"))]
        self.assertEqual(tuple(re.findall(r"r'''(.*?)'''", block, re.S)), FRAMES)
        sh = (ROOT / "install.sh").read_text()
        heredoc = sh[sh.index("<<'SLEEPY_FRAMES'\n") + 18:sh.index("\nSLEEPY_FRAMES\n")]
        self.assertEqual(heredoc, "\n---\n".join(FRAMES) + "\n---")


class Animation(Base):
    def test_status_plays_the_animation_and_gives_the_cursor_back(self):
        r = self.term("status")
        self.assertEqual(r.status, 0, r.out)
        self.assertTrue(r.out.startswith(FULL + b"\n" + b"sleepy-mcp "), r.out[:2000])
        found, stray = escapes(r.out)
        self.assertFalse(stray)
        self.assertEqual(set(found), {HIDE, SHOW, ERASE, UP[:-1]})
        self.assertEqual((r.out.count(HIDE), r.out.count(SHOW), r.out.count(UP)), (1, 1, 16))
        self.assertEqual(r.mode_before, r.mode_after, "terminal mode restored")
        # About 1.3 s in all (two passes of eight poses at 80 ms), at most 1.7 s.
        took = r.at(SHOW) - r.at(HIDE)
        self.assertGreater(took, 1.2)
        self.assertLessEqual(took, 1.7)
        ups, seen = [], 0
        for t, c in r.chunks:
            n = c.count(UP)
            ups += [t] * n
            seen += n
        gaps = [b - a for a, b in zip(ups, ups[1:])]
        self.assertLessEqual(statistics.median(gaps), 0.12, gaps)

    def test_setup_starts_with_the_same_animation(self):
        r = self.term("setup", "--dry-run")
        self.assertEqual(r.status, 0, r.out)
        self.assertTrue(r.out.startswith(FULL + b"\nsleepy-mcp setup: "), r.out[:2000])

    def test_a_key_ends_it_early_and_is_not_left_for_later(self):
        def press(out, master, proc):
            if out.count(b"\n") >= 9 and HIDE in out:
                os.write(master, b"q")
                return True
            return False
        r = self.term("status", act=press)
        self.assertEqual(r.status, 0, r.out)
        played = r.out[:r.out.index(SHOW) + len(SHOW)]
        self.assertTrue(played.endswith(UP + pose(FRAMES[0]) + SHOW), played[-400:])
        self.assertLess(played.count(UP), 16)
        self.assertLess(r.at(SHOW) - r.at(HIDE), 1.0)
        self.assertNotIn(b"q", played.replace(b"sleepy-mcp", b""), "the key is not echoed")
        self.assertEqual(r.pending, 0, "the key was read, not left for a later question")
        self.assertEqual(r.mode_before, r.mode_after)

    def test_signals_mid_animation_restore_the_terminal_and_end_the_command(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(sig=sig):
                def interrupt(out, master, proc):
                    if out.count(UP) >= 3:
                        proc.send_signal(sig)
                        return True
                    return False
                r = self.term("status", act=interrupt)
                self.assertEqual(r.status, -sig, r.out)
                self.assertTrue(r.out.endswith(SHOW), r.out[-200:])
                self.assertEqual(r.out.count(HIDE), 1)
                self.assertNotIn(b"sleepy-mcp 0", r.out, "status stopped")
                self.assertEqual(r.mode_before, r.mode_after, "keyboard mode restored")

    def test_stdin_not_a_terminal_or_not_in_the_foreground_plays_without_reading_keys(self):
        for kw in ({"stdin": "null"}, {"ctty": False}):
            with self.subTest(**kw):
                def press(out, master, proc):
                    if out.count(UP) >= 2:
                        os.write(master, b"q")
                        return True
                    return False
                r = self.term("status", act=press, **kw)
                self.assertEqual(r.status, 0, r.out)
                self.assertEqual(r.out.count(UP), 16, "played to the end")
                self.assertEqual(r.mode_before, r.mode_after)

    def test_fallbacks_show_the_first_pose_without_control_sequences(self):
        cases = [({"TERM": "dumb"}, (), None), ({"TERM": ""}, (), None), ({}, ("TERM",), None),
                 ({"NO_COLOR": ""}, (), None), ({"NO_COLOR": "1"}, (), None), ({"CI": ""}, (), None),
                 ({"CI": "true"}, (), None), ({}, (), (9, 80)), ({}, (), (40, 28)), ({}, (), (5, 20))]
        for env, unset, size in cases:
            with self.subTest(env=env, unset=unset, size=size):
                r = self.term("status", env=env, unset=unset, size=size)
                self.assertEqual(r.status, 0, r.out)
                self.assertTrue(r.out.startswith(STATIC + b"sleepy-mcp "), r.out[:600])
                self.assertNotIn(b"\x1b", r.out)
        r = self.term("status", size=(10, 29))
        self.assertTrue(r.out.startswith(FULL), "just large enough")


class Nowhere(Base):
    """Output that is not a terminal, and every other command, never show the cat."""

    def run_(self, *args, **kw):
        p = subprocess.run(LAUNCH + list(args), capture_output=True, env=self.env, cwd=str(self.root),
                           stdin=subprocess.DEVNULL, timeout=60, **kw)
        return p.returncode, p.stdout, p.stderr

    def test_not_a_terminal(self):
        for args in (["status"], ["status", "--json"], ["setup", "--dry-run"], ["setup", "--yes", "--no-warm"],
                     ["unwrap", "--all", "--dry-run"]):
            with self.subTest(args=args):
                rc, out, err = self.run_(*args)
                self.assertEqual(rc, 0, err)
                self.assertClean(out + err, args)

    def test_status_json_on_a_terminal_is_only_json(self):
        r = self.term("status", "--json")
        self.assertEqual(r.status, 0)
        self.assertEqual(json.loads(r.out)["version"], re.search(
            r'^version = "([^"]+)"', (ROOT / "Cargo.toml").read_text(), re.M).group(1))

    def test_other_commands_on_a_terminal(self):
        config = self.root / "c.json"
        config.write_text(json.dumps({"mcpServers": {"s": {"command": sys.executable, "args": ["-S", FAKE]}}}))
        manifest = self.root / "m.json"
        manifest.write_text(json.dumps({"servers": {"s": {"command": sys.executable, "args": ["-S", FAKE]}}}))
        for args in (["list"], ["--config", str(manifest), "list"], ["forget", "x"], ["wrap", str(config)],
                     ["unwrap", str(config)], ["unwrap", "--all"], ["doctor", "--", sys.executable, "-S", FAKE],
                     ["warm", "--", sys.executable, "-S", FAKE], ["--config", str(manifest), "warm", "s"],
                     ["--version"], ["bogus-subcommand", "--yes"]):
            with self.subTest(args=args):
                r = self.term(*args)
                self.assertNotEqual(r.out if args[0] != "forget" else b".", b"", args)
                self.assertClean(r.out, args)

    def test_serve_mode_stdout_is_only_mcp(self):
        """Proxy and serve mode with stdout on a terminal (the worst case for a stray banner) and on
        a pipe: stdout carries exactly the JSON-RPC answers, no pose and no control sequence."""
        import fcntl
        manifest = self.root / "m.json"
        manifest.write_text(json.dumps({"servers": {"s": {"command": sys.executable, "args": ["-S", FAKE]}}}))
        asks = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": INIT},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "echo", "arguments": {"text": "hi"}}}]
        for args in (["--", sys.executable, "-S", FAKE], ["--config", str(manifest), "serve", "s"],
                     ["--config", str(manifest), "s"]):
            for tty in (True, False):
                with self.subTest(args=args, tty=tty):
                    if tty:
                        master, slave = os.openpty()
                        attrs = termios.tcgetattr(slave)
                        attrs[1] &= ~termios.OPOST
                        termios.tcsetattr(slave, termios.TCSANOW, attrs)
                        p = subprocess.Popen(LAUNCH + args, stdin=subprocess.PIPE, stdout=slave, stderr=subprocess.PIPE,
                                             env=self.env, cwd=str(self.root), start_new_session=True,
                                             preexec_fn=lambda: fcntl.ioctl(1, termios.TIOCSCTTY, 0))
                        os.close(slave)
                        source = master
                    else:
                        p = subprocess.Popen(LAUNCH + args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.PIPE, env=self.env, cwd=str(self.root))
                        source = p.stdout.fileno()
                    out = b""
                    try:
                        for i, m in enumerate(asks, 1):
                            p.stdin.write(json.dumps(m).encode() + b"\n")
                            p.stdin.flush()
                            if i == 1:
                                p.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
                                p.stdin.flush()
                            deadline = time.monotonic() + 30
                            while out.count(b"\n") < i and time.monotonic() < deadline:
                                if select.select([source], [], [], 0.5)[0]:
                                    out += os.read(source, 65536)
                    finally:
                        p.stdin.close()
                        try:
                            p.wait(timeout=20)
                        except subprocess.TimeoutExpired:
                            p.kill()
                            p.wait()
                        err = p.stderr.read()
                        p.stderr.close()
                        if tty:
                            os.close(master)
                        else:
                            p.stdout.close()
                    self.assertClean(out + err, args)
                    replies = [json.loads(line) for line in out.decode().splitlines()]
                    self.assertEqual([m.get("id") for m in replies], [1, 2, 3], replies)
                    self.assertEqual(replies[-1]["result"]["content"][0]["text"], "echo:hi")

    def test_only_help_setup_and_status_reach_the_logo(self):
        """Source check: the banner is called from setup and status alone (after status --json has
        returned), and the frames from help; no serve or proxy code mentions either."""
        rust = {p.name: p.read_text() for p in (ROOT / "src").glob("*.rs")}
        users = {n: len(re.findall(r"\blogo::", t)) for n, t in rust.items() if re.search(r"\blogo::", t)}
        self.assertEqual(users, {"main.rs": 1, "setup.rs": 2})
        self.assertIn('eprint!("{}\\n\\n{HELP}", logo::FRAMES[0]);', rust["main.rs"])
        setup = rust["setup.rs"]
        for at in [m.start() for m in re.finditer(r"crate::logo::banner\(\)", setup)]:
            owner = re.findall(r"\npub fn (\w+)\(", setup[:at])[-1]
            self.assertIn(owner, ("setup", "status"))
        status = setup[setup.index("pub fn status("):]
        self.assertLess(status.index("if o.json {"), status.index("crate::logo::banner()"))
        py = (ROOT / "python/sleepy_mcp.py").read_text()
        calls = [m.start() for m in re.finditer(r"(?<!def )(?<![\w.])banner\(\)", py)]
        owners = [re.findall(r"\ndef (\w+)\(", py[:at])[-1] for at in calls]
        self.assertEqual(sorted(owners), ["setup", "status"])
        pstatus = py[py.index("\ndef status("):]
        self.assertLess(pstatus.index('if o.get("json"):'), pstatus.index("banner()"))
        uses = [re.findall(r"\ndef (\w+)\(", py[:m.start()])[-1] for m in re.finditer(r"\bFRAMES(\[| \*)", py)]
        self.assertEqual(set(uses) - {"logo_animate", "banner"}, {"main"})
        self.assertNotIn("logo", py[py.index("\nclass Sleepy"):py.index("\ndef parse(args)")])


if __name__ == "__main__":
    unittest.main()
