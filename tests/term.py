"""A pseudo-terminal for the logo tests: run a command with its output on a terminal, record what
it wrote and when, optionally press a key or send a signal mid-way, and report the terminal's
mode afterwards. Shared by test_logo.py, test_install.py and differential.py."""
import fcntl
import os
from pathlib import Path
import re
import select
import struct
import subprocess
import termios
import time

HERE = Path(__file__).resolve().parent
# The artwork's source; each launcher and install.sh embed their own copy, held to this one.
FRAMES = tuple((HERE.parent / "assets/logo/frames.txt").read_text().rstrip("\n").split("\n---\n"))
HIDE, SHOW, ERASE, UP = b"\x1b[?25l", b"\x1b[?25h", b"\x1b[K", b"\x1b[9A\r"
EARS = rb"/\_____/\ "[:-1]  # the top of the cat's head, present in every pose
ESCAPE = re.compile(rb"\x1b\[[0-9;?]*[A-Za-z]")


def pose(frame):
    """One pose as the animation writes it: every line erased to its end."""
    return b"".join(line.encode() + ERASE + b"\n" for line in frame.split("\n"))


def animation(frames=FRAMES * 2 + FRAMES[:1]):
    """The exact bytes of an animation that played to the end: hidden cursor, the poses separated by
    a move back up, the cursor shown again."""
    return HIDE + UP.join(pose(f) for f in frames) + SHOW


STATIC = (FRAMES[0] + "\n\n").encode()


def escapes(data):
    """Every control sequence in data, and whether any ESC byte is not part of one."""
    found = ESCAPE.findall(data)
    return found, data.count(b"\x1b") != len(found)


class Run:
    def __init__(self, status, chunks, mode_before, mode_after, pending):
        self.status, self.chunks = status, chunks
        self.out = b"".join(c for _, c in chunks)
        self.mode_before, self.mode_after, self.pending = mode_before, mode_after, pending

    def at(self, needle, start=0):
        """When the chunk holding the end of needle arrived (seconds since the start)."""
        seen = b""
        for t, c in self.chunks:
            seen += c
            if seen.find(needle, start) >= 0:
                return t
        return None


def run_term(argv, env, cwd=None, stdin="tty", size=None, ctty=True, act=None, timeout=60, drain=0.2):
    """argv with stdout and stderr on a new pseudo-terminal (stdin too, unless stdin is "null" or a
    file to read, as `curl ... | sh` gives the script on stdin), in a
    session of its own, with the terminal as its controlling terminal unless ctty=False. Output
    processing is off, so the recorded bytes are exactly what the program wrote. act(out, master,
    proc) runs after every read and may type (os.write(master, ...)) or signal; it returns True
    once it is done. Returns a Run: exit status (negative: killed by that signal), timed chunks,
    the terminal's local mode flags before and after, and the bytes typed but never read. After the
    program exits, output is read until the terminal has been quiet for `drain` seconds (a subshell
    can still be restoring the cursor)."""
    master, slave = os.openpty()
    try:
        attrs = termios.tcgetattr(slave)
        attrs[1] &= ~termios.OPOST
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        if size:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", size[0], size[1], 0, 0))
        before = termios.tcgetattr(slave)[3]

        def child():
            if ctty:
                fcntl.ioctl(1, termios.TIOCSCTTY, 0)
        start = time.monotonic()
        if stdin == "tty":
            source = slave
        elif stdin == "null":
            source = subprocess.DEVNULL
        else:
            source = open(stdin, "rb")
        try:
            proc = subprocess.Popen(argv, stdin=source, stdout=slave, stderr=slave, env=env, cwd=cwd,
                                    start_new_session=True, preexec_fn=child)
        finally:
            if stdin not in ("tty", "null"):
                source.close()
        chunks, out, done = [], b"", act is None
        deadline = start + timeout
        quiet_since = None
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 0.02)
            if ready:
                try:
                    data = os.read(master, 65536)
                except OSError:
                    data = b""
                if data:
                    chunks.append((time.monotonic() - start, data))
                    out += data
                    quiet_since = None
                    if not done:
                        done = act(out, master, proc)
                    continue
                # End of file: macOS reports the master readable for good once the program's session
                # is gone, so there is nothing more to read.
                if proc.poll() is not None:
                    break
                time.sleep(0.01)
                continue
            if proc.poll() is not None:
                quiet_since = quiet_since or time.monotonic()
                if time.monotonic() - quiet_since > drain:
                    break
        else:
            proc.kill()
        status = proc.wait()
        # macOS revokes the slave once its session leader has gone (ENOTTY); the master still reports
        # the same terminal settings, and nothing typed can be pending any more.
        try:
            after = termios.tcgetattr(slave)[3]
        except termios.error:
            after = termios.tcgetattr(master)[3]
        try:
            pending = struct.unpack("i", fcntl.ioctl(slave, termios.FIONREAD, b"\0\0\0\0"))[0]
        except OSError:
            pending = 0
        return Run(status, chunks, before, after, pending)
    finally:
        os.close(master)
        os.close(slave)
