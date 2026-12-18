"""Tests for install.sh against a fake release served on loopback.

Run: python3 tests/test_install.py. Needs curl, sha256sum or shasum, awk and a POSIX sh.
SLEEPY_INSTALL_SH=/path/to/dash (or busybox sh, ...) runs the installer under another shell.

Nothing here touches the network beyond 127.0.0.1, or any file outside a temporary directory:
HOME, the install directory, TMPDIR and the fake release all live under it, and PATH holds only
a fixed set of tools plus fakes (uname, sysctl, wget) that read their answers from the
environment. The signature tests add stand-ins for gh and cosign that check a fake bundle (the
file's SHA-256 and the identity that "signed" it) the way the real tools check a Sigstore bundle;
no real verifier, credential or Sigstore service is involved."""
import functools
import hashlib
import http.server
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings

from term import ERASE, HIDE, SHOW, STATIC, UP, animation, escapes, run_term

# pty.fork beside the fake release's server thread: the child only execs, so it takes no locks.
warnings.filterwarnings("ignore", "This process .* is multi-threaded", DeprecationWarning)

HERE = Path(__file__).resolve().parent
INSTALL = HERE.parent / "install.sh"
SH = os.environ.get("SLEEPY_INSTALL_SH") or shutil.which("sh")

TARGETS = {
    ("Linux", "x86_64"): "x86_64-unknown-linux-musl",
    ("Linux", "amd64"): "x86_64-unknown-linux-musl",
    ("Linux", "aarch64"): "aarch64-unknown-linux-musl",
    ("Linux", "arm64"): "aarch64-unknown-linux-musl",
    ("Darwin", "arm64"): "aarch64-apple-darwin",
    ("Darwin", "x86_64"): "x86_64-apple-darwin",
}
ALL = sorted(set(TARGETS.values())) + ["x86_64-pc-windows-msvc"]
LATEST, OLD = "0.3.1", "0.2.0"
NAME = "sleepy-mcp-x86_64-unknown-linux-musl"  # the binary for the default fake Linux x86-64
SIGNER = "https://github.com/jhammond045/sleepy-mcp/.github/workflows/release.yml"
ANY_TAG = r"^https://github\.com/jhammond045/sleepy-mcp/\.github/workflows/release\.yml@refs/tags/v[0-9]"

# Real tools the installer and the fakes may run; everything else is absent from PATH.
TOOLS = ["sh", "curl", "awk", "mkdir", "mktemp", "chmod", "mv", "rm", "cat", "grep",
         "sha256sum", "shasum", "python3", "sleep", "stty"]

FAKE_BINARY = """#!/bin/sh
# fake sleepy-mcp {version} for {target}
[ -z "${{FAKE_RAN:-}}" ] || echo "$*" >> "$FAKE_RAN"
case "$1" in
--version) [ -z "${{FAKE_BAD_VERSION:-}}" ] || {{ echo "$FAKE_BAD_VERSION"; exit 0; }}
  echo "sleepy-mcp {version}" ;;
status) if [ -f "$FAKE_STATUS" ]; then cat "$FAKE_STATUS"; else echo '{{"configs":[]}}'; fi ;;
setup) if [ -t 0 ]; then t=tty; else t=notty; fi; shift; echo "setup $t $*" >> "$FAKE_LOG" ;;
unwrap) shift; echo "unwrap $*" >> "$FAKE_LOG"; exit "${{FAKE_UNWRAP_RC:-0}}" ;;
*) exit 3 ;;
esac
"""

FAKE_UNAME = """#!/bin/sh
echo "uname $*" >> "$FAKE_CALLS"
case "$1" in
-s) echo "$FAKE_OS" ;;
-m) echo "$FAKE_ARCH" ;;
*) echo "$FAKE_OS" ;;
esac
"""

FAKE_SYSCTL = """#!/bin/sh
[ -n "${FAKE_TRANSLATED:-}" ] || { echo "sysctl: unknown oid" >&2; exit 1; }
echo "$FAKE_TRANSLATED"
"""

# A wget for the fallback path: GNU-style flags, downloads with urllib.
FAKE_WGET = """#!/bin/sh
echo "wget $*" >> "$FAKE_CALLS"
exec python3 -I -c '
import sys, urllib.request
a = sys.argv[1:]
if "--help" in a:
    print("  --https-only   only follow secure HTTPS links"); sys.exit(0)
out = a[a.index("-O") + 1]
try:
    data = urllib.request.urlopen(a[-1], timeout=20).read()
except Exception:
    sys.exit(8)
open(out, "wb").write(data)
' "$@"
"""

# Stand-in for `gh attestation verify` and `cosign verify-blob-attestation`. A bundle here is JSON
# naming a file's SHA-256 ("subject") and the workflow identity that signed it ("san"). It takes
# the options the real tools take, refuses what they refuse (gh: a bundle name not ending in .json,
# a GH_HOST other than github.com; cosign 2.x: a bundle without --new-bundle-format), and matches
# the identity as they do: exactly, or a regular expression searched in the SAN. FAKE_GH_OLD makes
# a gh without `gh attestation`, FAKE_COSIGN_VERSION picks the cosign, and FAKE_SIGSTORE_DOWN fails
# every check as an unreachable Sigstore would.
FAKE_VERIFIER = r'''
import hashlib, json, os, re, sys

tool, a = sys.argv[1], sys.argv[2:]
env = os.environ


def opt(name):
    return a[a.index(name) + 1] if name in a else None


def fail(why):
    print("\nError: " + why, file=sys.stderr)
    sys.exit(1)


if tool == "gh":
    if env.get("FAKE_GH_OLD") or a[:2] != ["attestation", "verify"]:
        fail('unknown command "%s" for "gh"' % (a[0] if a else ""))
    if "--help" in a:
        print("  -i, --cert-identity-regex string   Enforce that the certificate's SAN matches the regex")
        sys.exit(0)
    if env.get("GH_HOST") != "github.com":
        fail("error connecting to api.%s" % env.get("GH_HOST"))
    path, bundle = a[2], opt("--bundle")
    if not (bundle or "").endswith((".json", ".jsonl")):
        fail("bundle file extension not supported, must be json or jsonl")
    if opt("--repo") != "jhammond045/sleepy-mcp":
        fail("wrong --repo")
    exact, regex = opt("--cert-identity"), opt("--cert-identity-regex")
else:
    version = env.get("FAKE_COSIGN_VERSION", "v3.1.7")
    major, minor = (int(x) for x in version[1:].split(".")[:2])
    if a == ["version"]:
        print("GitVersion:    " + version)
        sys.exit(0)
    if a[:1] != ["verify-blob-attestation"]:
        fail("unknown command")
    if "--help" in a:
        print("  --certificate-identity-regexp='':")
        if major == 2 and minor >= 4:
            print("  --new-bundle-format=false:")
        sys.exit(0)
    if (major, minor) < (2, 4) or (major == 2 and "--new-bundle-format" not in a):
        fail("bundle does not contain cert for verification")
    if opt("--type") != "https://slsa.dev/provenance/v1":
        fail("invalid predicate type")
    if opt("--certificate-oidc-issuer") != "https://token.actions.githubusercontent.com":
        fail("wrong issuer")
    path, bundle = a[-1], opt("--bundle")
    exact, regex = opt("--certificate-identity"), opt("--certificate-identity-regexp")
if env.get("FAKE_SIGSTORE_DOWN"):
    fail("error creating Sigstore verifier: no valid Sigstore verifiers could be initialized")
if (exact is None) == (regex is None):
    fail("give exactly one identity")
try:
    with open(bundle) as f:
        b = json.load(f)
except (OSError, ValueError):
    fail("bundle content could not be parsed")
if not isinstance(b, dict):
    fail("bundle content could not be parsed")
with open(path, "rb") as f:
    if b.get("subject") != hashlib.sha256(f.read()).hexdigest():
        fail('verifying with issuer "sigstore.dev"')
san = b.get("san", "")
if (san != exact) if exact is not None else not re.search(regex, san):
    fail("no matching CertificateIdentity found, got %r" % san)
'''

FAKE_TOOL = """#!/bin/sh
echo "{tool} $*" >> "$FAKE_CALLS"
exec python3 -I '{verifier}' {tool} "$@"
"""


def bundle(data, ref):
    """A fake Sigstore bundle for data, signed by the release workflow running for git ref ref."""
    return json.dumps({"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
                       "subject": hashlib.sha256(data).hexdigest(), "san": SIGNER + "@" + ref}) + "\n"


def script(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)
    return path


def sha(data):
    return hashlib.sha256(data).hexdigest()


def tree(root, skip=()):
    """{relative path: (mode, size, mtime_ns, inode)} for everything under root (just the mode
    for directories, whose times change when a temporary file comes and goes)."""
    found = {}
    for dirpath, dirs, files in os.walk(str(root)):
        dirs[:] = [d for d in dirs if os.path.join(dirpath, d) not in skip]
        for name in dirs + files:
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            found[os.path.relpath(p, str(root))] = (
                (st.st_mode,) if name in dirs else (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino))
    return found


def in_use(state, launcher="current"):
    """`status --json` (as both launchers print it) for one entry in `state` whose launcher is in
    the given state: "current" means the entry's command resolves to the binary that answered."""
    return json.dumps({"version": LATEST, "configs": [{"client": "Claude Code", "servers": [
        {"name": "a", "state": state, "note": "", "launcher": {"path": "/x/sleepy-mcp", "state": launcher,
                                                           "version": LATEST}, "cache": None}]}]},
        separators=(",", ":"))


def exit_code(status):
    return -os.WTERMSIG(status) if os.WIFSIGNALED(status) else os.WEXITSTATUS(status)


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.server.requests.append(self.path)
        super().do_GET()


@unittest.skipUnless(os.name == "posix" and SH and shutil.which("curl"), "needs a POSIX sh and curl")
class Install(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.shared = Path(os.path.realpath(tmp.name))
        cls.tools = cls.shared / "tools"
        cls.tools.mkdir()
        for tool in TOOLS:
            real = SH if tool == "sh" else shutil.which(tool)
            if real:
                (cls.tools / tool).symlink_to(real)
        cls.fakes = cls.shared / "fakes"
        script(cls.fakes / "uname", FAKE_UNAME)
        script(cls.fakes / "sysctl", FAKE_SYSCTL)
        script(cls.shared / "wget-only" / "wget", FAKE_WGET)
        verifier = cls.shared / "fake_verifier.py"
        verifier.write_text(FAKE_VERIFIER)
        for tool in ("gh", "cosign"):
            script(cls.shared / tool / tool, FAKE_TOOL.format(tool=tool, verifier=verifier))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        self.home = self.root / "home"
        self.home.mkdir()
        (self.root / "tmp").mkdir()
        self.www = self.root / "www"
        self.bindir = self.home / ".local" / "bin"
        self.dest = self.bindir / "sleepy-mcp"
        self.spy = self.root / "spy"  # what the fakes saw; left out of the snapshots
        self.spy.mkdir()
        self.log = self.spy / "log"
        self.calls = self.spy / "calls"
        self.status = self.spy / "status.json"
        self.outside = {str(self.www), str(self.spy)}
        self.assets = {}
        self.release(LATEST, latest=True)
        self.release(OLD)
        self.server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(Quiet, directory=str(self.www)))
        self.server.requests = []
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.env = {
            "HOME": str(self.home), "PATH": "%s:%s" % (self.fakes, self.tools),
            "TMPDIR": str(self.root / "tmp"), "LC_ALL": "C", "SHELL": "/bin/bash",
            "SLEEPY_MCP_BASE_URL": self.base, "FAKE_OS": "Linux", "FAKE_ARCH": "x86_64",
            "FAKE_LOG": str(self.log), "FAKE_CALLS": str(self.calls),
            "FAKE_STATUS": str(self.status),
        }

    def release(self, version, latest=False, sums=True):
        where = self.www / ("latest/download" if latest else "download/v" + version)
        where.mkdir(parents=True, exist_ok=True)
        lines = []
        for target in ALL:
            data = FAKE_BINARY.format(version=version, target=target).encode()
            name = "sleepy-mcp-" + target + (".exe" if "windows" in target else "")
            (where / name).write_bytes(data)
            (where / (name + ".sigstore.json")).write_text(bundle(data, "refs/tags/v" + version))
            self.assets[(version, target)] = data
            lines.append("%s  %s\n" % (sha(data), name))
        if sums:
            (where / "SHA256SUMS").write_text("".join(lines))
            (where / "SHA256SUMS.sigstore.json").write_text(bundle("".join(lines).encode(), "refs/tags/v" + version))
        return where

    def run_install(self, *args, env=None, stdin_script=False, timeout=60):
        """The installer with no terminal at all (a new session has no /dev/tty)."""
        env = dict(self.env, **(env or {}))
        env = {k: v for k, v in env.items() if v is not None}
        if stdin_script:
            argv, data = [SH, "-s", "--"] + list(args), INSTALL.read_bytes()
        else:
            argv, data = [SH, str(INSTALL)] + list(args), b""
        p = subprocess.run(argv, input=data, capture_output=True, env=env, cwd=str(self.root),
                           timeout=timeout, start_new_session=True)
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def run_pty(self, *args, answers=(), env=None, stdin_script=True, timeout=60):
        """The installer with a controlling terminal, as `curl ... | sh` in a terminal: the
        script on stdin, prompts and answers on /dev/tty. `answers` pairs a prompt with the
        line to type."""
        env = dict(self.env, **(env or {}))
        argv = [SH, "-s", "--"] + list(args) if stdin_script else [SH, str(INSTALL)] + list(args)
        pid, fd = pty.fork()
        if pid == 0:
            try:
                if stdin_script:
                    os.dup2(os.open(str(INSTALL), os.O_RDONLY), 0)
                os.chdir(str(self.root))
                os.execve(SH, argv, env)
            finally:
                os._exit(127)
        out, seen, pending = b"", 0, list(answers)
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline:
                ready, _, _ = select.select([fd], [], [], 0.2)
                if not ready:
                    continue
                try:
                    data = os.read(fd, 4096)
                except OSError:
                    break
                if not data:
                    break
                out += data
                while pending and pending[0][0].encode() in out[seen:]:
                    seen = out.index(pending[0][0].encode(), seen) + len(pending[0][0])
                    os.write(fd, pending.pop(0)[1].encode() + b"\n")
            else:
                os.kill(pid, signal.SIGKILL)
        finally:
            _, status = os.waitpid(pid, 0)
            os.close(fd)
        self.assertEqual(pending, [], out.decode(errors="replace"))
        return exit_code(status), out.decode(errors="replace").replace("\r\n", "\n")

    def leftovers(self, where=None):
        where = where or self.bindir
        return sorted(p.name for p in where.iterdir()) if where.exists() else []

    def with_verifiers(self, *tools):
        """The test PATH plus the stand-ins for the named verifiers (gh, cosign)."""
        return ":".join([str(self.fakes)] + [str(self.shared / t) for t in tools] + [str(self.tools)])

    def verifier_calls(self, tool, checks_only=False):
        """The arguments of each run of the stand-in for tool; with checks_only, only the runs that
        checked a signature (not --help or version)."""
        lines = self.calls.read_text().splitlines() if self.calls.exists() else []
        calls = [line.split(" ", 1)[1] for line in lines if line.startswith(tool + " ")]
        return [c for c in calls if "--help" not in c and c != "version"] if checks_only else calls

    def assertInstalled(self, version=LATEST, target="x86_64-unknown-linux-musl", dest=None):
        dest = dest or self.dest
        self.assertEqual(dest.read_bytes(), self.assets[(version, target)])
        self.assertEqual(dest.stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.leftovers(dest.parent), ["sleepy-mcp"])

    # --- installs ---

    def test_installs_latest_and_says_what_the_checksum_proves(self):
        rc, out, err = self.run_install()
        self.assertEqual(rc, 0, err)
        self.assertInstalled()
        self.assertEqual(out, "")
        self.assertIn("Installed sleepy-mcp %s to %s" % (LATEST, self.dest), err)
        self.assertIn("does not prove who published the release", err)
        self.assertIn("Next: run `%s setup` in a terminal" % self.dest, err)
        self.assertEqual(self.server.requests, ["/latest/download/SHA256SUMS",
                                                "/latest/download/sleepy-mcp-x86_64-unknown-linux-musl"])
        self.assertFalse(self.log.exists(), "no terminal: setup must not run")

    def test_piped_into_sh(self):
        rc, _, err = self.run_install("--no-setup", stdin_script=True)
        self.assertEqual(rc, 0, err)
        self.assertInstalled()
        self.assertIn("Next: run `%s setup` to put" % self.dest, err)

    def test_picks_the_binary_for_each_os_and_cpu(self):
        cases = [(os_, arch, None, t) for (os_, arch), t in TARGETS.items()]
        cases.append(("Darwin", "x86_64", "1", "aarch64-apple-darwin"))  # shell under Rosetta
        cases.append(("Darwin", "x86_64", "0", "x86_64-apple-darwin"))
        for n, (os_, arch, translated, target) in enumerate(cases):
            with self.subTest(os=os_, arch=arch, translated=translated):
                dest = self.root / ("opt%d" % n) / "sleepy-mcp"
                rc, _, err = self.run_install("--no-setup", env={
                    "FAKE_OS": os_, "FAKE_ARCH": arch, "FAKE_TRANSLATED": translated,
                    "SLEEPY_MCP_INSTALL_DIR": str(dest.parent)})
                self.assertEqual(rc, 0, err)
                self.assertInstalled(target=target, dest=dest)

    def test_refuses_an_unknown_os_or_cpu(self):
        for os_, arch in [("FreeBSD", "amd64"), ("Linux", "riscv64"), ("Linux", "i686"),
                          ("Linux", "armv7l"), ("Darwin", "ppc"), ("MINGW64_NT-10.0", "x86_64"),
                          ("", "")]:
            with self.subTest(os=os_, arch=arch):
                rc, _, err = self.run_install(env={"FAKE_OS": os_, "FAKE_ARCH": arch})
                self.assertEqual(rc, 1, err)
                self.assertIn("no prebuilt binary for %s %s" % (os_, arch), err)
                self.assertIn("cargo install --locked sleepy-mcp", err)
                self.assertEqual(self.server.requests, [])
                self.assertFalse(self.bindir.exists())

    def test_upgrade_replaces_the_old_binary_in_one_step(self):
        rc, _, err = self.run_install("--version", OLD, "--no-setup")
        self.assertEqual(rc, 0, err)
        self.assertInstalled(version=OLD)
        self.assertIn("/download/v%s/SHA256SUMS" % OLD, self.server.requests)
        before = self.dest.stat().st_ino
        rc, _, err = self.run_install("--no-setup")
        self.assertEqual(rc, 0, err)
        self.assertInstalled()
        self.assertNotEqual(self.dest.stat().st_ino, before, "replaced by rename, not rewritten")
        self.assertIn("Installed sleepy-mcp %s" % LATEST, err)

    def test_pins_a_version_from_the_environment(self):
        for pinned in ["v" + OLD, OLD]:
            with self.subTest(pinned=pinned):
                rc, _, err = self.run_install("--no-setup", env={"SLEEPY_MCP_VERSION": pinned})
                self.assertEqual(rc, 0, err)
                self.assertInstalled(version=OLD)
        rc, _, err = self.run_install("--version=v" + LATEST, "--no-setup",
                                      env={"SLEEPY_MCP_VERSION": OLD})
        self.assertEqual(rc, 1, "the flag wins, and v0.3.0 is only published as latest")
        self.assertIn("/download/v%s/SHA256SUMS" % LATEST, err)

    def test_refuses_a_malformed_version_before_any_download(self):
        for bad in ["latest", "v1", "1.2", "v1.2.3/../../x", "v1.2.3 x", "v1.2.3;id"]:
            with self.subTest(version=bad):
                rc, _, err = self.run_install("--version", bad)
                self.assertEqual(rc, 1, err)
                self.assertIn("not a release version", err)
        self.assertEqual(self.server.requests, [])

    def test_uses_shasum_when_there_is_no_sha256sum(self):
        if not (self.tools / "shasum").exists():
            self.skipTest("no shasum here")
        tools = self.root / "tools"
        tools.mkdir()
        for tool in self.tools.iterdir():
            if tool.name != "sha256sum":
                (tools / tool.name).symlink_to(os.readlink(str(tool)))
        rc, _, err = self.run_install("--no-setup", env={"PATH": "%s:%s" % (self.fakes, tools)})
        self.assertEqual(rc, 0, err)
        self.assertInstalled()

    def test_falls_back_to_wget(self):
        tools = self.root / "tools"
        tools.mkdir()
        for tool in self.tools.iterdir():
            if tool.name != "curl":
                (tools / tool.name).symlink_to(os.readlink(str(tool)))
        rc, _, err = self.run_install("--no-setup", env={
            "PATH": "%s:%s:%s" % (self.fakes, self.shared / "wget-only", tools)})
        self.assertEqual(rc, 0, err)
        self.assertInstalled()
        self.assertIn("wget -q -T 20 -O", self.calls.read_text())

    # --- refusals ---

    def test_refuses_a_checksum_mismatch_and_keeps_the_old_binary(self):
        self.bindir.mkdir(parents=True)
        self.dest.write_bytes(b"#!/bin/sh\necho sleepy-mcp 0.1.0\n")
        self.dest.chmod(0o755)
        before = tree(self.root, skip=self.outside)
        where = self.www / "latest/download"
        (where / "sleepy-mcp-x86_64-unknown-linux-musl").write_bytes(b"#!/bin/sh\necho tampered\n")
        rc, _, err = self.run_install()
        self.assertEqual(rc, 1, err)
        self.assertIn("checksum mismatch for sleepy-mcp-x86_64-unknown-linux-musl", err)
        self.assertIn("Nothing was installed", err)
        self.assertEqual(self.dest.read_bytes(), b"#!/bin/sh\necho sleepy-mcp 0.1.0\n")
        self.assertEqual(tree(self.root, skip=self.outside), before)

    def test_refuses_without_sha256sums(self):
        (self.www / "latest/download/SHA256SUMS").unlink()
        rc, _, err = self.run_install()
        self.assertEqual(rc, 1, err)
        self.assertIn("could not download %s/latest/download/SHA256SUMS" % self.base, err)
        self.assertNotIn("/latest/download/sleepy-mcp-x86_64-unknown-linux-musl",
                         self.server.requests)
        self.assertEqual(self.leftovers(), [])

    def test_refuses_sha256sums_without_one_valid_entry(self):
        sums = self.www / "latest/download/SHA256SUMS"
        good = sums.read_text()
        name = "sleepy-mcp-x86_64-unknown-linux-musl"
        line = next(x for x in good.splitlines() if x.endswith("  " + name))
        for text, why in [
                ("".join(x + "\n" for x in good.splitlines() if not x.endswith(name)), "has no entry"),
                (good + line + "\n", "no single valid entry"),
                (good.replace(line, line[:63] + "  " + name), "no single valid entry"),
                (good.replace(line, line.upper().replace(name.upper(), name)), "no single valid entry"),
                ("<html>404</html>\n", "has no entry")]:
            with self.subTest(why=why, text=text[:40]):
                sums.write_text(text)
                rc, _, err = self.run_install()
                self.assertEqual(rc, 1, err)
                self.assertIn(why, err)
                self.assertFalse(self.dest.exists())
                self.assertEqual(self.leftovers(), [])
        # sha256sum's binary-mode marker (`HASH *NAME`) is accepted.
        sums.write_text(good.replace("  " + name, " *" + name))
        rc, _, err = self.run_install("--no-setup")
        self.assertEqual(rc, 0, err)
        self.assertInstalled()

    def test_refuses_a_binary_that_does_not_run_or_is_not_sleepy_mcp(self):
        rc, _, err = self.run_install(env={"FAKE_BAD_VERSION": "something-else 1.0"})
        self.assertEqual(rc, 1, err)
        self.assertIn("did not identify itself as sleepy-mcp", err)
        self.assertEqual(self.leftovers(), [])
        where = self.www / "latest/download"
        name = "sleepy-mcp-x86_64-unknown-linux-musl"
        (where / name).write_bytes(b"\x7fELF not really")
        (where / "SHA256SUMS").write_text("%s  %s\n" % (sha(b"\x7fELF not really"), name))
        rc, _, err = self.run_install()
        self.assertEqual(rc, 1, err)
        self.assertIn("does not run here", err)
        self.assertEqual(self.leftovers(), [])

    def test_no_network(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        rc, _, err = self.run_install(env={"SLEEPY_MCP_BASE_URL": "http://127.0.0.1:%d" % port})
        self.assertEqual(rc, 1, err)
        self.assertIn("could not download http://127.0.0.1:%d/latest/download/SHA256SUMS: "
                      "no network, or no such release. Nothing was installed." % port, err)
        self.assertEqual(self.leftovers(), [])
        rc, _, err = self.run_install("--version", "9.9.9")
        self.assertEqual(rc, 1, err)
        self.assertIn("no such release", err)

    def test_needs_a_downloader_and_a_checksum_tool(self):
        bare = self.root / "bare"
        bare.mkdir()
        for tool in ["sh", "awk", "mkdir", "mktemp", "chmod", "mv", "rm", "cat", "grep"]:
            (bare / tool).symlink_to(os.readlink(str(self.tools / tool)))
        path = "%s:%s" % (self.fakes, bare)
        rc, _, err = self.run_install(env={"PATH": path})
        self.assertEqual(rc, 1, err)
        self.assertIn("need sha256sum or shasum to verify the download; nothing was installed", err)
        sha_tool = next(t for t in ("sha256sum", "shasum") if (self.tools / t).exists())  # macOS: shasum
        (bare / sha_tool).symlink_to(os.readlink(str(self.tools / sha_tool)))
        rc, _, err = self.run_install(env={"PATH": path})
        self.assertEqual(rc, 1, err)
        self.assertIn("need curl or wget to download", err)
        self.assertEqual(self.server.requests, [])
        self.assertEqual(self.leftovers(), [])

    def test_base_url_must_be_https_or_loopback(self):
        for url in ["http://example.com/releases", "ftp://127.0.0.1/x", "file:///etc",
                    "http://127.0.0.1.example.com/x", "releases"]:
            with self.subTest(url=url):
                rc, _, err = self.run_install(env={"SLEEPY_MCP_BASE_URL": url})
                self.assertEqual(rc, 1, err)
                self.assertIn("SLEEPY_MCP_BASE_URL must use https", err)
        self.assertEqual(self.server.requests, [])

    def test_install_dir_must_be_absolute(self):
        rc, _, err = self.run_install(env={"SLEEPY_MCP_INSTALL_DIR": "bin"})
        self.assertEqual(rc, 1, err)
        self.assertIn("the install directory must be an absolute path: bin", err)
        self.assertFalse((self.root / "bin").exists())
        self.dest.mkdir(parents=True)
        rc, _, err = self.run_install()
        self.assertEqual(rc, 1, err)
        self.assertIn("is a directory; not touching it", err)

    def test_options(self):
        rc, out, err = self.run_install("--help")
        self.assertEqual((rc, out), (0, ""))
        self.assertIn("usage: sh install.sh", err)
        rc, _, err = self.run_install("--frobnicate")
        self.assertEqual(rc, 2)
        self.assertIn("unknown option: --frobnicate", err)
        rc, _, err = self.run_install("--version")
        self.assertEqual(rc, 1)
        self.assertIn("--version needs a value", err)
        self.assertEqual(self.server.requests, [])

    # --- signatures ---

    def test_signature_not_checked_without_gh_or_cosign(self):
        """Nothing to check with: the checksum alone, one line that says so, no bundle download. A
        gh without `gh attestation` and a cosign too old for Sigstore bundles count as nothing."""
        for env in [{}, {"PATH": self.with_verifiers("gh", "cosign"), "FAKE_GH_OLD": "1",
                         "FAKE_COSIGN_VERSION": "v2.2.4"}]:
            with self.subTest(env=env):
                del self.server.requests[:]
                rc, _, err = self.run_install("--no-setup", env=env)
                self.assertEqual(rc, 0, err)
                self.assertInstalled()
                self.assertEqual(err.count("Signature not checked"), 1, err)
                self.assertIn("Signature not checked (no gh or cosign here): the SHA-256 match detects a corrupted "
                              "download, but does not prove who published the release. Install the GitHub CLI (gh) "
                              "or cosign and run this again to check it.\n", err)
                self.assertEqual(self.server.requests, ["/latest/download/SHA256SUMS", "/latest/download/" + NAME])
        self.assertEqual(self.verifier_calls("gh", checks_only=True) + self.verifier_calls("cosign", checks_only=True),
                         [])

    def test_gh_checks_the_signature(self):
        rc, _, err = self.run_install("--no-setup", env={"PATH": self.with_verifiers("gh", "cosign")})
        self.assertEqual(rc, 0, err)
        self.assertInstalled()
        self.assertEqual(self.server.requests, ["/latest/download/SHA256SUMS", "/latest/download/" + NAME,
                                                "/latest/download/%s.sigstore.json" % NAME])
        self.assertIn("Its SHA-256 matches the release's SHA256SUMS, and gh verified its signature: the release "
                      "workflow of jhammond045/sleepy-mcp built it for a release tag.\n", err)
        self.assertNotIn("not checked", err)
        self.assertEqual(self.verifier_calls("cosign"), [], "gh comes first")
        bindir = re.escape(str(self.bindir))
        [check] = self.verifier_calls("gh", checks_only=True)
        self.assertRegex(check, r"^attestation verify %s/\.sleepy-mcp-new\.\w+ --bundle %s/\.sleepy-mcp-sig\.\w+/%s\.sigstore"
                                r"\.json --repo jhammond045/sleepy-mcp --cert-identity-regex %s$"
                         % (bindir, bindir, re.escape(NAME), re.escape(ANY_TAG)))
        # A pinned version is checked against its own tag, exactly.
        rc, _, err = self.run_install("--no-setup", "--version", OLD, env={"PATH": self.with_verifiers("gh")})
        self.assertEqual(rc, 0, err)
        self.assertInstalled(version=OLD)
        self.assertIn("gh verified its signature: the release workflow of jhammond045/sleepy-mcp built it for v%s."
                      % OLD, err)
        check = self.verifier_calls("gh", checks_only=True)[-1]
        self.assertTrue(check.endswith(" --repo jhammond045/sleepy-mcp --cert-identity %s@refs/tags/v%s"
                                       % (SIGNER, OLD)), check)

    def test_cosign_checks_the_signature_when_gh_cannot(self):
        """cosign 3 reads Sigstore bundles by default; 2.4 to 2.x need --new-bundle-format."""
        for version, flag, env in [("v3.1.7", "", {}), ("v2.6.6", " --new-bundle-format", {}),
                                   ("v2.4.0", " --new-bundle-format", {"FAKE_GH_OLD": "1"})]:
            with self.subTest(cosign=version, env=env):
                for args, identity in [((), "--certificate-identity-regexp " + re.escape(ANY_TAG)),
                                       (("--version", OLD), "--certificate-identity %s@refs/tags/v%s"
                                        % (re.escape(SIGNER), OLD))]:
                    path = self.with_verifiers(*(["gh", "cosign"] if env else ["cosign"]))
                    rc, _, err = self.run_install("--no-setup", *args,
                                                  env=dict(env, PATH=path, FAKE_COSIGN_VERSION=version))
                    self.assertEqual(rc, 0, err)
                    self.assertInstalled(version=OLD if args else LATEST)
                    self.assertIn("cosign verified its signature: the release workflow of jhammond045/sleepy-mcp "
                                  "built it for %s." % ("v" + OLD if args else "a release tag"), err)
                    check = self.verifier_calls("cosign", checks_only=True)[-1]
                    self.assertRegex(check, r"^verify-blob-attestation --bundle \S+/%s\.sigstore\.json%s --type "
                                            r"https://slsa\.dev/provenance/v1 --certificate-oidc-issuer "
                                            r"https://token\.actions\.githubusercontent\.com %s \S+/\.sleepy-mcp-new\.\w+$"
                                     % (re.escape(NAME), flag, identity))
        self.assertEqual(self.verifier_calls("gh", checks_only=True), [])

    def test_a_signature_that_does_not_verify_installs_nothing(self):
        """A bundle for another file, for a branch build or for another tag, a bundle that is not
        one, or a verifier that cannot reach Sigstore: refused before the download ever runs, under
        auto and require, with either verifier. The old binary stays and nothing is left behind."""
        self.bindir.mkdir(parents=True)
        self.dest.write_bytes(b"#!/bin/sh\necho sleepy-mcp 0.1.0\n")
        self.dest.chmod(0o755)
        before = tree(self.root, skip=self.outside)
        ran = self.spy / "ran"
        latest, old = self.www / "latest/download", self.www / ("download/v" + OLD)
        target = "x86_64-unknown-linux-musl"
        cases = [("another file", latest, bundle(b"something else", "refs/tags/v" + LATEST), ()),
                 ("a branch build", latest, bundle(self.assets[(LATEST, target)], "refs/heads/main"), ()),
                 ("a tag that is no release", latest, bundle(self.assets[(LATEST, target)], "refs/tags/nightly"), ()),
                 ("another tag", old, bundle(self.assets[(OLD, target)], "refs/tags/v" + LATEST), ("--version", OLD)),
                 ("not a bundle", latest, "<html>404</html>\n", ()),
                 ("Sigstore unreachable", latest, None, ())]
        for tool in ("gh", "cosign"):
            for why, where, text, args in cases:
                for mode in ("auto", "require"):
                    with self.subTest(tool=tool, why=why, mode=mode):
                        sig = where / (NAME + ".sigstore.json")
                        good = sig.read_text()
                        env = {"PATH": self.with_verifiers(tool), "FAKE_RAN": str(ran), "SLEEPY_MCP_VERIFY": mode}
                        if text is None:
                            env["FAKE_SIGSTORE_DOWN"] = "1"
                        else:
                            sig.write_text(text)
                        try:
                            rc, _, err = self.run_install(*args, env=env)
                        finally:
                            sig.write_text(good)
                        self.assertEqual(rc, 1, err)
                        self.assertIn("%s could not verify the signature of %s (above): either it was not built by "
                                      "the release workflow of jhammond045/sleepy-mcp for %s, or %s could not reach "
                                      "Sigstore. Nothing was installed."
                                      % (tool, NAME, "v" + OLD if args else "a release tag", tool), err)
                        self.assertIn("Error: ", err, "the verifier's reason is shown")
                        self.assertFalse(ran.exists(), "the download never ran")
                        self.assertEqual(tree(self.root, skip=self.outside), before)

    def test_a_missing_signature_installs_nothing_unless_skipped(self):
        (self.www / "latest/download" / (NAME + ".sigstore.json")).unlink()
        ran = self.spy / "ran"
        for mode in ("auto", "require"):
            with self.subTest(mode=mode):
                rc, _, err = self.run_install(env={"PATH": self.with_verifiers("gh"), "FAKE_RAN": str(ran),
                                                   "SLEEPY_MCP_VERIFY": mode})
                self.assertEqual(rc, 1, err)
                self.assertIn("could not download %s/latest/download/%s.sigstore.json, the signature of %s, so it "
                              "cannot be checked. Nothing was installed." % (self.base, NAME, NAME), err)
                self.assertFalse(ran.exists())
                self.assertEqual(self.leftovers(), [])
        rc, _, err = self.run_install("--no-setup", env={"PATH": self.with_verifiers("gh"), "SLEEPY_MCP_VERIFY": "skip"})
        self.assertEqual(rc, 0, err)
        self.assertInstalled()

    def test_require_refuses_to_install_without_a_check(self):
        for env in [{}, {"PATH": self.with_verifiers("gh", "cosign"), "FAKE_GH_OLD": "1",
                         "FAKE_COSIGN_VERSION": "v2.2.4"}]:
            with self.subTest(env=env):
                rc, _, err = self.run_install(env=dict(env, SLEEPY_MCP_VERIFY="require"))
                self.assertEqual(rc, 1, err)
                self.assertIn("SLEEPY_MCP_VERIFY=require, but there is nothing here to check the signature with: "
                              "install the GitHub CLI (gh) or cosign (2.4 or later). Nothing was installed.", err)
                self.assertEqual(self.server.requests, [])
                self.assertFalse(self.bindir.exists())
        rc, _, err = self.run_install("--no-setup", env={"PATH": self.with_verifiers("gh"),
                                                         "SLEEPY_MCP_VERIFY": "require"})
        self.assertEqual(rc, 0, err)
        self.assertInstalled()
        self.assertIn("gh verified its signature", err)

    def test_skip_leaves_the_signature_out(self):
        rc, _, err = self.run_install("--no-setup", env={"PATH": self.with_verifiers("gh", "cosign"),
                                                         "SLEEPY_MCP_VERIFY": "skip"})
        self.assertEqual(rc, 0, err)
        self.assertInstalled()
        self.assertIn("Signature not checked (SLEEPY_MCP_VERIFY=skip): the SHA-256 match detects a corrupted "
                      "download, but does not prove who published the release.\n", err)
        self.assertEqual(self.verifier_calls("gh") + self.verifier_calls("cosign"), [], "neither was run")
        self.assertEqual(self.server.requests, ["/latest/download/SHA256SUMS", "/latest/download/" + NAME])
        for value in ["yes", "off", "REQUIRE", "0"]:
            with self.subTest(value=value):
                rc, _, err = self.run_install(env={"SLEEPY_MCP_VERIFY": value})
                self.assertEqual(rc, 1, err)
                self.assertIn("SLEEPY_MCP_VERIFY must be auto, require or skip, not: %s" % value, err)
        self.assertEqual(len(self.server.requests), 2, "refused before any download")
        rc, _, err = self.run_install("--no-setup", env={"SLEEPY_MCP_VERIFY": "auto"})
        self.assertEqual(rc, 0, err)

    # --- PATH ---

    def test_path_hint(self):
        for shell, line in [("/bin/zsh", ">> ~/.zshrc"), ("/usr/bin/bash", ">> ~/.bashrc"),
                            ("/usr/local/bin/fish", "fish_add_path %s" % self.bindir),
                            ("/bin/dash", ">> ~/.profile")]:
            with self.subTest(shell=shell):
                rc, _, err = self.run_install("--no-setup", env={"SHELL": shell})
                self.assertEqual(rc, 0, err)
                self.assertIn("%s is not on your PATH" % self.bindir, err)
                self.assertIn(line, err)
                if "fish" not in line:
                    self.assertIn("export PATH=\"%s:$PATH\"" % self.bindir, err)
        rc, _, err = self.run_install("--no-setup", env={
            "PATH": "%s:%s:%s" % (self.fakes, self.bindir, self.tools)})
        self.assertEqual(rc, 0, err)
        self.assertNotIn("not on your PATH", err)

    # --- the setup offer (needs a terminal) ---

    def test_offers_setup_on_the_terminal(self):
        rc, out = self.run_pty(answers=[("Run `sleepy-mcp setup` now?", "")])
        self.assertEqual(rc, 0, out)
        self.assertInstalled()
        self.assertEqual(self.log.read_text(), "setup tty \n", "exec'd with the terminal as stdin")

    def test_setup_offer_declined(self):
        rc, out = self.run_pty(answers=[("Run `sleepy-mcp setup` now?", "n")])
        self.assertEqual(rc, 0, out)
        self.assertInstalled()
        self.assertIn("Run it later: %s setup" % self.dest, out)
        self.assertFalse(self.log.exists())

    def test_no_setup_does_not_ask(self):
        rc, out = self.run_pty("--no-setup", stdin_script=False)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("now?", out)
        self.assertFalse(self.log.exists())

    # --- uninstall ---

    def test_uninstall(self):
        rc, _, err = self.run_install("--uninstall")
        self.assertEqual(rc, 0, err)
        self.assertIn("Nothing to remove: %s does not exist." % self.dest, err)
        self.assertEqual(self.run_install("--no-setup")[0], 0)
        self.status.write_text('{"configs":[{"servers":[{"name":"a","state":"unwrapped"}]}]}')
        rc, _, err = self.run_install("--uninstall")
        self.assertEqual(rc, 0, err)
        self.assertFalse(self.dest.exists())
        self.assertIn("Removed %s." % self.dest, err)
        self.assertNotIn("another path", err)
        self.assertIn("Kept: the cache", err)
        self.assertEqual(self.server.requests[-1], "/latest/download/sleepy-mcp-x86_64-unknown-linux-musl",
                         "uninstall downloads nothing")
        self.assertFalse(self.log.exists())

    def test_uninstall_without_a_terminal_keeps_a_binary_configs_still_use(self):
        self.assertEqual(self.run_install("--no-setup")[0], 0)
        for state in ["wrapped", "stale", "custom"]:
            with self.subTest(state=state):
                self.status.write_text(in_use(state))
                rc, _, err = self.run_install("--uninstall")
                self.assertEqual(rc, 1, err)
                self.assertTrue(self.dest.exists())
                self.assertIn("Run `%s unwrap --all` first" % self.dest, err)
        self.assertFalse(self.log.exists())

    def test_uninstall_only_counts_entries_that_run_this_file(self):
        """Entries that run sleepy-mcp from another path (another install, the Python launcher, a
        launcher that is gone) do not keep this one: a warning, then the removal."""
        for launcher in ("other", "same", "unknown", "missing"):
            with self.subTest(launcher=launcher):
                self.assertEqual(self.run_install("--no-setup")[0], 0)
                self.status.write_text(in_use("wrapped", launcher) + "\n")
                rc, _, err = self.run_install("--uninstall")
                self.assertEqual(rc, 0, err)
                self.assertFalse(self.dest.exists())
                self.assertIn("Some MCP client configs start sleepy-mcp from another path, not %s; removing it "
                              "does not affect them." % self.dest, err)
                self.assertIn("Removed %s." % self.dest, err)
        self.assertFalse(self.log.exists(), "nothing was unwrapped")

    def test_uninstall_on_the_terminal_unwraps_first(self):
        self.assertEqual(self.run_install("--no-setup")[0], 0)
        self.status.write_text(in_use("wrapped"))
        rc, out = self.run_pty("--uninstall", answers=[("to restore them? [Y/n]", "")])
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.log.read_text(), "unwrap --all\n")
        self.assertFalse(self.dest.exists())

    def test_uninstall_on_the_terminal_stops_when_unwrap_fails(self):
        self.assertEqual(self.run_install("--no-setup")[0], 0)
        self.status.write_text(in_use("wrapped"))
        rc, out = self.run_pty("--uninstall", answers=[("to restore them? [Y/n]", "y")],
                               env={"FAKE_UNWRAP_RC": "1"})
        self.assertEqual(rc, 1, out)
        self.assertIn("did not finish cleanly", out)
        self.assertTrue(self.dest.exists())

    def test_uninstall_on_the_terminal_can_keep_or_force(self):
        self.assertEqual(self.run_install("--no-setup")[0], 0)
        self.status.write_text(in_use("wrapped"))
        rc, out = self.run_pty("--uninstall", answers=[("to restore them? [Y/n]", "n"),
                                                       ("anyway?", "")])
        self.assertEqual(rc, 0, out)
        self.assertIn("Kept %s." % self.dest, out)
        self.assertTrue(self.dest.exists())
        rc, out = self.run_pty("--uninstall", answers=[("to restore them? [Y/n]", "n"),
                                                       ("anyway?", "y")])
        self.assertEqual(rc, 0, out)
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.log.exists(), "unwrap was declined")

    # --- the cat ---

    def term(self, *args, env=None, unset=(), act=None, size=None, drain=0.2):
        """The installer as `curl ... | sh` in a terminal: the script on stdin, stdout and stderr on
        a pseudo-terminal that is also /dev/tty, TERM=xterm unless env says otherwise."""
        env = dict(self.env, **dict({"TERM": "xterm"}, **(env or {})))
        for k in unset:
            env.pop(k, None)
        return run_term([SH, "-s", "--"] + list(args), env, cwd=str(self.root), stdin=str(INSTALL), act=act, drain=drain,
                        size=size)

    def test_the_cat_moves_on_a_terminal_and_the_rest_is_unchanged(self):
        r = self.term("--no-setup")
        self.assertEqual(r.status, 0, r.out)
        self.assertInstalled()
        self.assertTrue(r.out.startswith(animation() + b"\n"), r.out[:600])
        found, stray = escapes(r.out)
        self.assertFalse(stray)
        self.assertEqual(set(found), {HIDE, SHOW, ERASE, UP[:-1]})
        self.assertEqual((r.out.count(HIDE), r.out.count(SHOW), r.out.count(UP)), (1, 1, 16))
        # 17 poses at 80 ms; macOS starts `sleep` slowly on some machines (0.2 s each was seen).
        self.assertLessEqual(r.at(SHOW) - r.at(HIDE), 6.0 if sys.platform == "darwin" else 1.7)
        self.assertEqual(r.mode_before, r.mode_after)
        # After the cat, exactly what the installer says without a terminal.
        rest = r.out[len(animation()) + 1:].decode()
        rc, out, err = self.run_install("--no-setup")
        self.assertEqual((rc, out), (0, ""))
        self.assertEqual(rest, err)
        self.assertNotIn("_____", err)

    def test_the_cat_stays_away_without_a_terminal_or_where_motion_is_unwanted(self):
        rc, out, err = self.run_install("--no-setup", env={"TERM": "xterm"})
        self.assertEqual((rc, out), (0, ""), err)
        self.assertNotIn("_____", err)
        self.assertNotIn("\x1b", err)
        for env, unset, size in [({}, ("TERM",), None), ({"TERM": "dumb"}, (), None), ({"NO_COLOR": ""}, (), None),
                                 ({"CI": "true"}, (), None), ({}, (), (9, 80)), ({}, (), (40, 28))]:
            with self.subTest(env=env, unset=unset, size=size):
                r = self.term("--no-setup", env=env, unset=unset, size=size)
                self.assertEqual(r.status, 0, r.out)
                self.assertTrue(r.out.startswith(b"Downloading "), r.out[:300])
                self.assertNotIn(b"\x1b", r.out)

    def test_help_shows_the_still_cat(self):
        rc, out, err = self.run_install("--help")
        self.assertEqual((rc, out), (0, ""))
        self.assertTrue(err.encode().startswith(STATIC + b"Install sleepy-mcp from its GitHub release.\n"), err)
        r = self.term("--help")
        self.assertEqual(r.status, 0)
        self.assertEqual(r.out.decode(), err)
        rc, _, err = self.run_install("--frobnicate")
        self.assertEqual(rc, 2)
        self.assertNotIn("_____", err)
        self.assertEqual(self.server.requests, [])

    def test_ctrl_c_during_the_cat_stops_the_installer(self):
        def ctrl_c(out, master, proc):
            if out.count(UP) >= 3:
                os.write(master, b"\x03")
                return True
            return False
        r = self.term("--no-setup", act=ctrl_c, drain=2.0)
        self.assertIn(r.status, (130, -signal.SIGINT), r.out)
        self.assertGreater(r.out.rfind(SHOW), r.out.rfind(HIDE), "cursor shown again")
        self.assertNotIn(b"Downloading", r.out)
        self.assertEqual(self.server.requests, [])
        self.assertFalse(self.dest.exists())

    # --- truncation and side effects ---

    def test_a_truncated_script_runs_nothing(self):
        text = INSTALL.read_bytes()
        last = text.rindex(b"\n", 0, len(text) - 1) + 1
        cuts = {i + 1 for i, b in enumerate(text) if b == ord("\n")} | set(range(0, len(text), 97))
        cuts |= set(range(last - 200, len(text)))
        cuts -= {len(text), len(text) - 1}  # the whole script, with or without its last newline
        before = tree(self.root, skip=self.outside)
        for cut in sorted(cuts):
            p = subprocess.run([SH, "-s"], input=text[:cut], capture_output=True, env=self.env,
                               cwd=str(self.root), timeout=20, start_new_session=True)
            ran = p.stderr.decode()
            self.assertNotIn("Downloading", ran, cut)
            self.assertNotIn("sleepy-mcp install:", ran, cut)
            self.assertEqual(p.stdout, b"", cut)
            self.assertFalse(self.calls.exists(), "cut at byte %d ran uname: %r" % (cut, ran))
        self.assertEqual(self.server.requests, [])
        self.assertEqual(tree(self.root, skip=self.outside), before)
        # ... and the whole script does run.
        p = subprocess.run([SH, "-s", "--", "--no-setup"], input=text, capture_output=True,
                           env=self.env, cwd=str(self.root), timeout=60, start_new_session=True)
        self.assertEqual(p.returncode, 0, p.stderr.decode())

    def test_touches_nothing_outside_the_install_dir(self):
        opt = self.root / "opt" / "bin"
        env = {"SLEEPY_MCP_INSTALL_DIR": str(opt)}
        before = tree(self.root, skip=self.outside | {str(self.root / "opt")})
        self.assertEqual(self.run_install("--no-setup", env=env)[0], 0)
        self.assertEqual(self.run_install("--no-setup", "--version", OLD, env=env)[0], 0)
        (self.www / "latest/download/SHA256SUMS").write_text("0" * 64 + "  sleepy-mcp-x86_64-unknown-linux-musl\n")
        self.assertEqual(self.run_install(env=env)[0], 1)
        self.assertEqual(self.run_install("--uninstall", env=env)[0], 0)
        self.assertEqual(tree(self.root, skip=self.outside | {str(self.root / "opt")}), before)
        self.assertEqual(self.leftovers(opt), [])
        self.assertEqual(list((self.root / "tmp").iterdir()), [])


if __name__ == "__main__":
    print("install.sh under %s" % SH, file=sys.stderr)
    unittest.main()
