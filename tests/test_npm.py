"""Tests for the npm packages (npm/): build.js, the bin launcher and publish.js.

Run: python3 tests/test_npm.py. Needs node and npm (SLEEPY_NPM_CLI=/path/to/npm-cli.js if npm is
not beside node). The tests that run the real launcher on the real executable need one for this
computer: SLEEPY_MCP_BIN, else target/release/sleepy-mcp; without one they are skipped.

Packages are built from fake GitHub releases: this computer's executable, or a shell script
standing in for it, beside header-only fakes for the other four platforms. They are packed with
npm pack and served by a fake npm registry on 127.0.0.1, then installed the way `npm install -g`
and `npx` install them, into a temporary prefix with a temporary HOME and npm cache. Nothing
touches the network beyond 127.0.0.1, or any file outside a temporary directory."""
import base64
import gzip
import hashlib
import http.server
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from urllib.parse import unquote, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
NPM_DIR = ROOT / "npm"
BUILD = NPM_DIR / "build.js"
PUBLISH = NPM_DIR / "publish.js"
FAKE_SERVER = HERE / "fake_server.py"
WAIT = 120
SCOPE = "@jhammond045"


def unscoped(key):
    """The platform package name without its scope, e.g. sleepy-mcp-linux-x64."""
    return "sleepy-mcp-" + key
OLD, NEW, BAD = "90.0.0", "90.1.0", "90.2.0"  # the stand-in releases (BAD: altered platform package)

TARGETS = {
    "linux-x64": "x86_64-unknown-linux-musl",
    "linux-arm64": "aarch64-unknown-linux-musl",
    "darwin-arm64": "aarch64-apple-darwin",
    "darwin-x64": "x86_64-apple-darwin",
    "win32-x64": "x86_64-pc-windows-msvc",
}
PLATFORM_OS_CPU = {k: tuple(k.split("-")) for k in TARGETS}


def elf(machine):
    return b"\x7fELF\x02\x01\x01" + bytes(11) + struct.pack("<H", machine) + b" not really an executable"


def macho(cpu):
    return struct.pack("<II", 0xFEEDFACF, cpu) + b" not really an executable"


def pe(machine):
    head = bytearray(b"MZ" + bytes(62))
    head[0x3C:0x40] = struct.pack("<I", 64)
    return bytes(head) + b"PE\0\0" + struct.pack("<H", machine) + b" not really an executable"


HEADERS = {"linux-x64": elf(0x3E), "linux-arm64": elf(0xB7), "darwin-arm64": macho(0x0100000C),
           "darwin-x64": macho(0x01000007), "win32-x64": pe(0x8664)}

# Stands in for sleepy-mcp: each first argument shows one thing the launcher must pass through.
STAND_IN = """#!/bin/sh
# sleepy-mcp stand-in {version}
case "$1" in
--version) echo "sleepy-mcp {version}" ;;
args) shift; exec python3 -I -c 'import json, sys; print(json.dumps(sys.argv[1:]))' "$@" ;;
exit) exit "$2" ;;
pid) echo "$$" ;;
cat) exec cat ;;
cwd) pwd ;;
env) printenv "$2" ;;
stdio) exec python3 -I -c 'import fcntl, os; print(" ".join(str(bool(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_NONBLOCK)) for fd in (0, 1, 2)))' ;;
signals) grep -E '^Sig(Blk|Ign)' /proc/self/status ;;
sleep) echo "ready $$"; exec sleep 60 ;;
trap) trap 'exit 42' TERM; echo "ready $$"; while :; do sleep 0.05; done ;;
*) echo "stand-in: unknown $1" >&2; exit 3 ;;
esac
"""


def script(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)
    return path


def sha(data):
    return hashlib.sha256(data).hexdigest()


def integrity(data):
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()


def asset_name(key):
    return "sleepy-mcp-" + TARGETS[key] + (".exe" if key.startswith("win32") else "")


def manifest_of(tarball):
    with tarfile.open(str(tarball)) as t:
        return json.load(t.extractfile("package/package.json"))


def tree(root):
    found = {}
    for dirpath, dirs, files in os.walk(str(root)):
        for name in dirs + files:
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            found[os.path.relpath(p, str(root))] = (
                (st.st_mode,) if name in dirs else (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino))
    return found


def kill_group(p):
    """Kill whatever is left of a test process started in its own session, orphans included."""
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    p.wait()


def find_node():
    """(node, npm-cli.js), real paths: a version manager's shims would need the real HOME."""
    node = shutil.which("node")
    if not node:
        return None, None
    try:
        node = subprocess.run([node, "-p", "process.execPath"], capture_output=True, text=True,
                              timeout=60).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None, None
    if not node or not os.path.exists(node):
        return None, None
    bindir = os.path.dirname(node)
    for c in [os.environ.get("SLEEPY_NPM_CLI"), os.path.join(bindir, "npm"),
              os.path.join(os.path.dirname(bindir), "lib", "node_modules", "npm", "bin", "npm-cli.js"),
              shutil.which("npm")]:
        if c and os.path.exists(c) and os.path.realpath(c).endswith("npm-cli.js"):
            return node, os.path.realpath(c)
    return node, None


NODE, NPM_CLI = find_node() if os.name == "posix" else (None, None)


def real_binary():
    for c in [os.environ.get("SLEEPY_MCP_BIN"), str(ROOT / "target" / "release" / "sleepy-mcp")]:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return os.path.realpath(c)
    return None


BIN = real_binary()


def make_tools(where):
    """node, npm and npx, and nothing else from node's directory."""
    where.mkdir(parents=True)
    (where / "node").symlink_to(NODE)
    script(where / "npm", '#!/bin/sh\nexec "%s" "%s" "$@"\n' % (NODE, NPM_CLI))
    script(where / "npx", '#!/bin/sh\nexec "%s" "%s" "$@"\n' % (
        NODE, os.path.join(os.path.dirname(NPM_CLI), "npx-cli.js")))
    return where


class Registry:
    """A fake npm registry: a packument and tarballs for each package added, 404 for anything
    else. Every request is recorded; a PUT (a real publish) is refused."""

    def __init__(self, cleanup):
        self.tarballs = {}  # name -> {version: bytes}
        self.requests = []
        registry = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                registry.get(self)

            def do_PUT(self):
                registry.requests.append(("PUT", self.path))
                self.send_error(405)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        cleanup(thread.join)
        cleanup(self.server.server_close)
        cleanup(self.server.shutdown)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def add(self, data):
        m = json.load(tarfile.open(fileobj=io.BytesIO(data)).extractfile("package/package.json"))
        self.tarballs.setdefault(m["name"], {})[m["version"]] = data

    @staticmethod
    def filename(name, version):
        return "%s-%s.tgz" % (name.split("/")[-1], version)

    def get(self, h):
        path = unquote(urlparse(h.path).path).lstrip("/")
        self.requests.append(("GET", path))
        if "/-/" in path:
            name, file = path.split("/-/", 1)
            for version, data in self.tarballs.get(name, {}).items():
                if file == self.filename(name, version):
                    return self.send(h, 200, data, "application/octet-stream")
        elif path in self.tarballs:
            versions = {}
            for version, data in self.tarballs[path].items():
                m = json.load(tarfile.open(fileobj=io.BytesIO(data)).extractfile("package/package.json"))
                m["_id"] = "%s@%s" % (path, version)
                m["dist"] = {"tarball": "%s/%s/-/%s" % (self.url, path, self.filename(path, version)),
                             "integrity": integrity(data), "shasum": hashlib.sha1(data).hexdigest()}
                versions[version] = m
            body = {"_id": path, "name": path, "dist-tags": {"latest": list(versions)[-1]},
                    "versions": versions}
            return self.send(h, 200, json.dumps(body).encode(), "application/json")
        return self.send(h, 404, b'{"error":"Not found"}', "application/json")

    @staticmethod
    def send(h, status, body, kind):
        h.send_response(status)
        h.send_header("Content-Type", kind)
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    def fetched_tarballs(self):
        return sorted(p for m, p in self.requests if m == "GET" and "/-/" in p)


class Base(unittest.TestCase):
    """Shared tools, and a build environment whose npm reads no real configuration."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.shared = Path(os.path.realpath(tmp.name))
        cls.tools = make_tools(cls.shared / "tools")
        (cls.shared / "home").mkdir()
        (cls.shared / "npmrc").write_text("")
        (cls.shared / "npmrc-global").write_text("")
        cls.key = subprocess.run([NODE, "-p", "process.platform + '-' + process.arch"],
                                 capture_output=True, text=True, timeout=60).stdout.strip()
        cls.has_execve = subprocess.run(
            [NODE, "-p", "typeof process.execve === 'function'"],
            capture_output=True, text=True, timeout=60).stdout.strip() == "true"

    @classmethod
    def build_env(cls, **extra):
        env = {"HOME": str(cls.shared / "home"), "PATH": "%s:/usr/bin:/bin" % cls.tools, "LC_ALL": "C",
               "npm_config_cache": str(cls.shared / "npm-cache"),
               "npm_config_userconfig": str(cls.shared / "npmrc"),
               "npm_config_globalconfig": str(cls.shared / "npmrc-global"),
               "npm_config_update_notifier": "false", "npm_config_audit": "false",
               "npm_config_fund": "false"}
        env.update(extra)
        return env

    @classmethod
    def release(cls, where, host=None, version="?"):
        """A fake release directory: every platform's executable and SHA256SUMS. `host` replaces
        this computer's executable."""
        where.mkdir(parents=True)
        lines = []
        for key in TARGETS:
            data = host if (host is not None and key == cls.key) else HEADERS[key] + version.encode()
            (where / asset_name(key)).write_bytes(data)
            lines.append("%s  %s\n" % (sha(data), asset_name(key)))
        (where / "SHA256SUMS").write_text("".join(lines))
        for f in os.listdir(str(where)):  # a real release has a Sigstore bundle per file; build.js ignores them
            (where / (f + ".sigstore.json")).write_text("{}")
        return where

    @classmethod
    def build(cls, assets, version, out, *flags):
        return subprocess.run([NODE, str(BUILD), "--assets", str(assets), "--version", version,
                               "--out", str(out)] + list(flags),
                              capture_output=True, text=True, env=cls.build_env(), timeout=WAIT)

    @classmethod
    def pack(cls, pkgdir, dest):
        dest.mkdir(parents=True, exist_ok=True)
        p = subprocess.run([str(cls.tools / "npm"), "pack", str(pkgdir), "--pack-destination", str(dest),
                            "--json", "--ignore-scripts"],
                           capture_output=True, text=True, env=cls.build_env(), timeout=WAIT)
        if p.returncode:
            raise RuntimeError(p.stderr)
        info = json.loads(p.stdout)
        info = info[0] if isinstance(info, list) else list(info.values())[0]
        return dest / info["filename"]


# Stands in for gh: `release download` copies a fake release, `attestation verify` accepts a
# "bundle" that names the file's SHA-256, the signer identity and the source ref it was asked for.
FAKE_GH = """#!/bin/sh
echo "gh $*" >> "$GH_LOG"
case "$1 $2" in
"release download")
  tag=$3; shift 3
  while [ $# -gt 0 ]; do case "$1" in --dir) dir=$2; shift ;; esac; shift; done
  [ -d "$FAKE_RELEASES/$tag" ] || { echo "release not found" >&2; exit 1; }
  cp "$FAKE_RELEASES/$tag"/* "$dir"/ ;;
"attestation verify")
  file=$3; shift 3
  while [ $# -gt 0 ]; do
    case "$1" in --bundle) bundle=$2; shift ;; --cert-identity) id=$2; shift ;; --source-ref) ref=$2; shift ;; esac
    shift
  done
  [ "$(cat "$bundle" 2>/dev/null)" = "bundle $(sha256sum < "$file" | cut -d' ' -f1) $id $ref" ] ||
    { echo "verification failed: $file" >&2; exit 1; } ;;
*) exit 2 ;;
esac
"""


@unittest.skipUnless(os.name == "posix" and shutil.which("bash") and shutil.which("sha256sum"),
                     "needs bash and sha256sum")
class FetchRelease(unittest.TestCase):
    """npm/fetch-release.sh, with a stand-in gh."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        script(self.root / "bin" / "gh", FAKE_GH)
        self.log = self.root / "gh.log"
        self.releases = self.root / "releases"

    def release(self, tag, signed_for=None):
        where = self.releases / tag
        where.mkdir(parents=True)
        lines = []
        for key in TARGETS:
            data = HEADERS[key] + tag.encode()
            (where / asset_name(key)).write_bytes(data)
            lines.append("%s  %s\n" % (sha(data), asset_name(key)))
        (where / "SHA256SUMS").write_text("".join(lines))
        signer = signed_for or tag
        for f in [asset_name(k) for k in TARGETS] + ["SHA256SUMS"]:
            (where / (f + ".sigstore.json")).write_text("bundle %s https://github.com/o/r/.github/workflows/release.yml@refs/tags/%s refs/tags/%s" % (
                sha((where / f).read_bytes()), signer, signer))
        return where

    def fetch(self, tag):
        out = self.root / ("out-" + tag)
        p = subprocess.run(["bash", str(NPM_DIR / "fetch-release.sh"), tag, str(out)], capture_output=True, text=True,
                           timeout=WAIT, env={"PATH": "%s:/usr/bin:/bin" % (self.root / "bin"), "LC_ALL": "C",
                                              "GITHUB_REPOSITORY": "o/r", "GH_LOG": str(self.log),
                                              "FAKE_RELEASES": str(self.releases)})
        calls = []
        if self.log.exists():
            calls = self.log.read_text().splitlines()
            self.log.unlink()
        return p, calls

    def test_checks_every_file_before_anything_uses_it(self):
        self.release("v1.2.3")
        p, calls = self.fetch("v1.2.3")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(os.listdir(str(self.root / "out-v1.2.3"))), 12)
        verified = [c for c in calls if c.startswith("gh attestation verify")]
        self.assertEqual([c.split()[3] for c in verified], ["SHA256SUMS"] + [asset_name(k) for k in TARGETS])
        for c in verified:
            self.assertIn("--repo o/r --cert-identity https://github.com/o/r/.github/workflows/release.yml@refs/tags/v1.2.3 "
                          "--source-ref refs/tags/v1.2.3 --deny-self-hosted-runners", c)
        self.assertEqual(p.stdout.count("verified "), 6)

    def test_refuses_what_it_cannot_verify(self):
        where = self.release("v2.0.0")
        mac = asset_name("darwin-x64")
        (where / (mac + ".sigstore.json")).write_text("bundle signed for another tag")
        p, calls = self.fetch("v2.0.0")
        self.assertEqual(p.returncode, 1)
        self.assertIn("verification failed: " + mac, p.stderr)
        self.release("v2.0.1", signed_for="v2.0.0")  # a whole release signed for another tag
        p, _ = self.fetch("v2.0.1")
        self.assertEqual(p.returncode, 1)
        where = self.release("v2.0.2")
        (where / mac).write_bytes(b"changed")
        p, calls = self.fetch("v2.0.2")
        self.assertEqual(p.returncode, 1)
        self.assertIn("FAILED", p.stdout + p.stderr)
        self.assertEqual([c for c in calls if "attestation" in c], [], "no signature check without matching checksums")
        where = self.release("v2.0.3")
        (where / (mac + ".sigstore.json")).unlink()
        p, _ = self.fetch("v2.0.3")
        self.assertEqual(p.returncode, 1)
        self.assertIn("expected 12 files", p.stderr)
        for tag in ["1.2.3", "v1.2", "latest", "v1.2.3;id"]:
            p, calls = self.fetch(tag)
            self.assertEqual((p.returncode, calls), (1, []), tag)
            self.assertIn("not a release tag", p.stderr)


@unittest.skipUnless(NODE and NPM_CLI, "needs node and npm (POSIX)")
class Build(Base):
    def test_packages_hold_the_release_and_nothing_else(self):
        rel = self.release(self.shared / "rel-contents", version="1.2.3")
        out = self.shared / "contents"
        p = self.build(rel, "1.2.3", out, "--pack")
        self.assertEqual(p.returncode, 0, p.stderr)
        packages = json.loads((out / "packages.json").read_text())
        self.assertEqual([x["name"] for x in packages],
                         ["%s/%s" % (SCOPE, unscoped(k)) for k in TARGETS] + ["sleepy-mcp"], "publish order")
        release = json.loads((out / "sleepy-mcp" / "lib" / "release.json").read_text())
        self.assertEqual(release["version"], "1.2.3")
        sums = dict(reversed(line.split("  ")) for line in (rel / "SHA256SUMS").read_text().splitlines())
        for x in packages:
            data = Path(x["tarball"]).read_bytes()
            self.assertEqual(x["integrity"], integrity(data))
            with tarfile.open(x["tarball"]) as t:
                members = {m.name: m for m in t.getmembers()}
                m = json.load(t.extractfile("package/package.json"))
                text = t.extractfile("package/package.json").read().decode()
                self.assertEqual(t.extractfile("package/LICENSE").read(), (ROOT / "LICENSE").read_bytes())
                files = {n: t.extractfile(n).read() for n in members}
            self.assertEqual(m["version"], "1.2.3")
            self.assertEqual(m["license"], "MIT")
            self.assertEqual(m["author"], "Jacob Hammond")
            self.assertEqual(m["repository"]["url"], "git+https://github.com/jhammond045/sleepy-mcp.git")
            self.assertNotIn("scripts", m, "no install scripts, no lifecycle scripts")
            self.assertNotIn("private", m)
            self.assertIsNone(re.search(r"[\w.+-]+@[\w-]+\.[A-Za-z]", text), "no email address")
            if x["name"] == "sleepy-mcp":
                self.assertEqual(sorted(members), ["package/LICENSE", "package/README.md",
                                                   "package/bin/sleepy-mcp.js", "package/lib/release.json",
                                                   "package/package.json"])
                self.assertEqual(m["bin"], {"sleepy-mcp": "bin/sleepy-mcp.js"})
                self.assertEqual(m["optionalDependencies"],
                                 {"%s/%s" % (SCOPE, unscoped(k)): "1.2.3" for k in TARGETS})
                self.assertNotIn("dependencies", m)
                self.assertEqual(files["package/README.md"], (NPM_DIR / "README.md").read_bytes())
                self.assertEqual(files["package/bin/sleepy-mcp.js"], (NPM_DIR / "bin" / "sleepy-mcp.js").read_bytes())
                self.assertEqual(members["package/bin/sleepy-mcp.js"].mode & 0o777, 0o755)
                continue
            key = x["name"].split("/")[1][len("sleepy-mcp-"):]
            exe = "bin/sleepy-mcp" + (".exe" if key.startswith("win32") else "")
            self.assertEqual(sorted(members), sorted("package/" + f for f in ["LICENSE", "README.md", exe, "package.json"]))
            self.assertEqual((m["os"], m["cpu"]), ([PLATFORM_OS_CPU[key][0]], [PLATFORM_OS_CPU[key][1]]))
            self.assertNotIn("bin", m, "only sleepy-mcp has a bin")
            self.assertNotIn("libc", m, "the Linux builds are static")
            binary = files["package/" + exe]
            self.assertEqual(binary, (rel / asset_name(key)).read_bytes())
            self.assertEqual(members["package/" + exe].mode & 0o777, 0o755)
            self.assertEqual(release["platforms"][key], {"package": x["name"], "file": exe,
                                                         "asset": asset_name(key), "sha256": sha(binary)})
            self.assertEqual(sums[asset_name(key)], sha(binary))
        self.assertEqual(sorted(release["platforms"]), sorted(TARGETS))
        # The template cannot be published by mistake, and its LICENSE is the repository's.
        self.assertTrue(json.loads((NPM_DIR / "package.json").read_text())["private"])
        self.assertEqual((NPM_DIR / "LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes())
        # The same release builds the same tarballs: the workflow publishes only what it tested.
        again = self.shared / "contents-again"
        p = self.build(rel, "1.2.3", again, "--pack")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([x["integrity"] for x in json.loads((again / "packages.json").read_text())],
                         [x["integrity"] for x in packages])

    def test_refuses_a_release_it_cannot_vouch_for(self):
        good = self.release(self.shared / "rel-good", version="1.0.0")
        name = asset_name("linux-arm64")
        sums = (good / "SHA256SUMS").read_text()
        line = next(x for x in sums.splitlines() if x.endswith("  " + name))
        x64 = HEADERS["linux-x64"] + b"1.0.0"

        def without(f):
            def change(d):
                (d / f).unlink()
            return change

        def sums_text(text):
            def change(d):
                (d / "SHA256SUMS").write_text(text)
            return change

        def swap(d):  # a Linux x64 executable named as the ARM64 one, with a matching checksum
            (d / name).write_bytes(x64)
            (d / "SHA256SUMS").write_text(sums.replace(line, "%s  %s" % (sha(x64), name)))

        def script_for_mac(d):  # not an executable at all, with a matching checksum
            mac = asset_name("darwin-x64")
            (d / mac).write_bytes(b"#!/bin/sh\n")
            (d / "SHA256SUMS").write_text(sums.replace(sha(HEADERS["darwin-x64"] + b"1.0.0"), sha(b"#!/bin/sh\n")))

        cases = [
            (without("SHA256SUMS"), "cannot read"),
            (without(name), "cannot read " + name),
            (lambda d: (d / name).write_bytes(b"tampered"), "checksum mismatch for " + name),
            (sums_text(sums.replace(line + "\n", "")), "SHA256SUMS has no entry for " + name),
            (sums_text(sums + line + "\n"), "no single valid entry for " + name),
            (sums_text(sums.replace(line, line.upper().replace(name.upper(), name))), "no single valid entry"),
            (sums_text(sums.replace(line, line[:63] + "  " + name)), "no single valid entry"),
            (sums_text("<html>404</html>\n"), "has no entry"),
            (swap, name + " is not an executable for aarch64-unknown-linux-musl"),
            (script_for_mac, "is not an executable for x86_64-apple-darwin (expected macho machine 0x1000007, found neither)"),
        ]
        for n, (change, why) in enumerate(cases):
            with self.subTest(why=why):
                rel = self.shared / ("rel-bad-%d" % n)
                shutil.copytree(str(good), str(rel))
                change(rel)
                out = self.shared / ("bad-%d" % n)
                p = self.build(rel, "1.0.0", out, "--pack")
                self.assertEqual(p.returncode, 1, p.stdout)
                self.assertIn(why, p.stderr)
                self.assertEqual(p.stdout, "")
                self.assertFalse(out.exists(), "nothing written")
        # sha256sum's binary-mode marker (`HASH *NAME`) is accepted.
        rel = self.shared / "rel-star"
        shutil.copytree(str(good), str(rel))
        (rel / "SHA256SUMS").write_text(sums.replace("  ", " *"))
        p = self.build(rel, "1.0.0", self.shared / "star")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_the_launcher_orders_versions_like_semver(self):
        # Which copy is older decides what gets replaced: a release replaces its release candidates.
        cases = [["1.0.0", "1.0.0", 0], ["1.0.1", "1.0.0", 1], ["0.10.0", "0.9.9", 1], ["2.0.0", "10.0.0", -1],
                 ["1.0.0-rc.1", "1.0.0", -1], ["1.0.0", "1.0.0-rc.1", 1], ["1.0.0-rc.2", "1.0.0-rc.10", -1],
                 ["1.0.0-alpha", "1.0.0-alpha.1", -1], ["1.0.0-alpha.1", "1.0.0-alpha.beta", -1],
                 ["1.0.0-beta", "1.0.0-alpha", 1], ["1.0.0+build", "1.0.0", 0]]
        code = """
const src = require('fs').readFileSync(process.argv[1], 'utf8');
const body = src.slice(src.indexOf('function parseVersion'), src.indexOf('function loadRelease'));
const v = new Function(body + '; return { parseVersion, compareVersions };')();
const cases = JSON.parse(process.argv[2]);
console.log(JSON.stringify({
  order: cases.map(([a, b]) => Math.sign(v.compareVersions(v.parseVersion(a), v.parseVersion(b)))),
  rejected: ['1.0', 'v1.0.0', '1.0.0-', 'x', ''].map((t) => v.parseVersion(t) === null),
}));
"""
        p = subprocess.run([NODE, "-e", code, str(NPM_DIR / "bin" / "sleepy-mcp.js"), json.dumps(cases)],
                           capture_output=True, text=True, timeout=WAIT)
        self.assertEqual(p.returncode, 0, p.stderr)
        got = json.loads(p.stdout)
        self.assertEqual(got["order"], [c[2] for c in cases])
        self.assertEqual(got["rejected"], [True] * 5)

    def test_refuses_bad_arguments(self):
        rel = self.release(self.shared / "rel-args", version="1.0.0")
        for version in ["v1.0.0", "1.0", "1.0.0+build", "01.0.0", "1.0.0-", "latest", ""]:
            with self.subTest(version=version):
                p = self.build(rel, version, self.shared / "args-out")
                self.assertEqual(p.returncode, 1)
                self.assertIn("not a release version" if version else "--version is required", p.stderr)
                self.assertFalse((self.shared / "args-out").exists())
        full = self.shared / "full"
        full.mkdir()
        (full / "keep").write_text("x")
        p = self.build(rel, "1.0.0", full)
        self.assertEqual(p.returncode, 1)
        self.assertIn("is not empty", p.stderr)
        self.assertEqual(os.listdir(str(full)), ["keep"])
        p = subprocess.run([NODE, str(BUILD), "--assets", str(rel), "--bogus"], capture_output=True,
                           text=True, env=self.build_env(), timeout=WAIT)
        self.assertEqual(p.returncode, 1)
        self.assertIn("unknown argument: --bogus", p.stderr)
        p = self.build(rel, "1.0.0-rc.1", self.shared / "prerelease")
        self.assertEqual(p.returncode, 0, p.stderr)


@unittest.skipUnless(NODE and NPM_CLI, "needs node and npm (POSIX)")
class Publish(Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.out = cls.shared / "out"
        p = cls.build(cls.release(cls.shared / "rel", version="1.2.3"), "1.2.3", cls.out, "--pack")
        if p.returncode:
            raise RuntimeError(p.stderr)
        cls.packages = json.loads((cls.out / "packages.json").read_text())

    def publish(self, registry, *args, out=None):
        env = self.build_env(npm_config_registry=registry.url + "/")
        return subprocess.run([NODE, str(PUBLISH), str(out or self.out)] + list(args), capture_output=True,
                              text=True, env=env, timeout=WAIT)

    def published_lines(self, err):
        return re.findall(r"npm/publish\.js: npm publish (\S+)-1\.2\.3\.tgz --access public --tag latest --dry-run", err)

    def test_dry_run_runs_npm_publish_for_each_in_order_and_uploads_nothing(self):
        registry = Registry(self.addCleanup)
        p = self.publish(registry, "--dry-run")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([os.path.basename(x) for x in self.published_lines(p.stderr)],
                         ["jhammond045-sleepy-mcp-" + k for k in TARGETS] + ["sleepy-mcp"])
        self.assertIn("dry run complete: nothing was published", p.stderr)
        self.assertNotIn("PUT", [m for m, _ in registry.requests])

    def test_a_second_run_skips_what_is_already_published(self):
        registry = Registry(self.addCleanup)
        for x in self.packages[:3]:
            registry.add(Path(x["tarball"]).read_bytes())
        # The same files compressed differently (another npm or zlib): a different integrity.
        data = Path(self.packages[3]["tarball"]).read_bytes()
        again = gzip.compress(gzip.decompress(data), compresslevel=1, mtime=0)
        self.assertNotEqual(integrity(again), integrity(data))
        registry.add(again)
        p = self.publish(registry, "--dry-run")
        self.assertEqual(p.returncode, 0, p.stderr)
        for x in self.packages[:3]:
            self.assertIn("%s@1.2.3 is already published, same tarball: skipped" % x["name"], p.stderr)
        self.assertIn("%s@1.2.3 is already published with the same files: skipped" % self.packages[3]["name"], p.stderr)
        self.assertEqual([os.path.basename(x) for x in self.published_lines(p.stderr)],
                         ["jhammond045-sleepy-mcp-win32-x64", "sleepy-mcp"])

    def test_stops_at_a_published_version_with_different_files(self):
        registry = Registry(self.addCleanup)
        registry.add(Path(self.packages[0]["tarball"]).read_bytes())
        # The second package, published earlier with another executable.
        src = io.BytesIO(gzip.decompress(Path(self.packages[1]["tarball"]).read_bytes()))
        dst = io.BytesIO()
        with tarfile.open(fileobj=src) as t, tarfile.open(fileobj=dst, mode="w") as w:
            for m in t.getmembers():
                data = t.extractfile(m).read()
                if m.name == "package/bin/sleepy-mcp":
                    data = HEADERS["linux-arm64"] + b"something else"
                    m.size = len(data)
                w.addfile(m, io.BytesIO(data))
        registry.add(gzip.compress(dst.getvalue()))
        p = self.publish(registry, "--dry-run")
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("%s@1.2.3 is already published with different files" % self.packages[1]["name"], p.stderr)
        self.assertEqual(self.published_lines(p.stderr), [], "nothing after it, nothing before it to publish")
        self.assertNotIn("PUT", [m for m, _ in registry.requests])

    def test_needs_packed_packages(self):
        out = self.shared / "unpacked"
        p = self.build(self.release(self.shared / "rel-unpacked", version="1.2.3"), "1.2.3", out)
        self.assertEqual(p.returncode, 0, p.stderr)
        p = self.publish(Registry(self.addCleanup), "--dry-run", out=out)
        self.assertEqual(p.returncode, 1)
        self.assertIn("must list packed packages", p.stderr)


@unittest.skipUnless(NODE and NPM_CLI, "needs node and npm (POSIX)")
class Launcher(Base):
    """The packages installed from the fake registry, and the launcher they install."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if cls.key not in TARGETS:
            raise unittest.SkipTest("no package for " + cls.key)
        cls.registry = Registry(cls.addClassCleanup)
        cls.stand_ins = {}
        for version in (OLD, NEW, BAD):
            cls.stand_in(version, altered=version == BAD)
        cls.real_version = None
        if BIN:
            got = subprocess.run([BIN, "--version"], capture_output=True, text=True, timeout=60).stdout
            cls.real_version = got.split()[-1]
            out = cls.shared / "real"
            p = cls.build(cls.release(cls.shared / "rel-real", host=Path(BIN).read_bytes()),
                          cls.real_version, out, "--pack")
            if p.returncode:
                raise RuntimeError(p.stderr)
            for x in json.loads((out / "packages.json").read_text()):
                cls.registry.add(Path(x["tarball"]).read_bytes())

    @classmethod
    def stand_in(cls, version, altered=False):
        """Publish `version` with the stand-in script as this computer's executable. Altered: the
        platform package's executable is not the one release.json names."""
        out = cls.shared / ("stand-in-" + version)
        p = cls.build(cls.release(cls.shared / ("rel-" + version), version=version), version, out)
        if p.returncode:
            raise RuntimeError(p.stderr)
        data = STAND_IN.format(version=version).encode()
        (out / ("sleepy-mcp-" + cls.key) / "bin" / "sleepy-mcp").write_bytes(data)
        if not altered:
            release = out / "sleepy-mcp" / "lib" / "release.json"
            r = json.loads(release.read_text())
            r["platforms"][cls.key]["sha256"] = sha(data)
            release.write_text(json.dumps(r, indent=2) + "\n")
        for x in json.loads((out / "packages.json").read_text()):
            cls.registry.add(cls.pack(x["dir"], out / "tarballs").read_bytes())
        cls.stand_ins[version] = data

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        for d in ["home", "tmp", "project"]:
            (self.root / d).mkdir()
        self.home = self.root / "home"
        self.project = self.root / "project"
        self.prefix = self.root / "prefix"
        (self.root / "npmrc").write_text("")
        (self.root / "npmrc-global").write_text("")
        self.dest = self.home / ".local" / "bin" / "sleepy-mcp"
        self.bin = self.prefix / "bin" / "sleepy-mcp"
        self.registry.requests.clear()

    def env(self, extra=None):
        env = {"HOME": str(self.home), "PATH": "%s:%s:/usr/bin:/bin" % (self.prefix / "bin", self.tools),
               "TMPDIR": str(self.root / "tmp"), "LC_ALL": "C",
               "npm_config_registry": self.registry.url + "/",
               "npm_config_cache": str(self.root / "npm-cache"),
               "npm_config_prefix": str(self.prefix),
               "npm_config_userconfig": str(self.root / "npmrc"),
               "npm_config_globalconfig": str(self.root / "npmrc-global"),
               "npm_config_update_notifier": "false", "npm_config_audit": "false",
               "npm_config_fund": "false", "npm_config_loglevel": "warn"}
        env.update(extra or {})
        return {k: v for k, v in env.items() if v is not None}

    def npm(self, *args, env=None):
        p = subprocess.run([str(self.tools / "npm")] + list(args), capture_output=True, text=True,
                           env=self.env(env), cwd=str(self.project), timeout=WAIT)
        return p

    def install(self, version, *flags):
        p = self.npm("install", "--global", "--ignore-scripts", "sleepy-mcp@" + version, *flags)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return self.prefix / "lib" / "node_modules" / "sleepy-mcp"

    def run_bin(self, *args, env=None, stdin=None, cwd=None, argv0=None):
        p = subprocess.run([str(argv0 or self.bin)] + list(args), input=stdin, capture_output=True,
                           env=self.env(env), cwd=str(cwd or self.project), timeout=WAIT)
        return p.returncode, p.stdout.decode(errors="replace"), p.stderr.decode(errors="replace")

    def notice(self, version):
        return "sleepy-mcp npm: installed sleepy-mcp %s to %s\n" % (version, self.dest)

    # --- the real executable ---

    @unittest.skipUnless(BIN, "needs SLEEPY_MCP_BIN or target/release/sleepy-mcp")
    def test_global_install_copies_the_executable_and_runs_it(self):
        pkg = self.install(self.real_version)
        self.assertEqual(os.listdir(str(pkg / "node_modules" / SCOPE)), [unscoped(self.key)],
                         "npm installs only this computer's package")
        self.assertEqual(self.registry.fetched_tarballs(), sorted([
            "sleepy-mcp/-/sleepy-mcp-%s.tgz" % self.real_version,
            "%s/%s/-/%s-%s.tgz" % (SCOPE, unscoped(self.key), unscoped(self.key), self.real_version)]))
        self.assertFalse(self.dest.exists(), "nothing runs at install time")
        rc, out, err = self.run_bin("--version")
        self.assertEqual((rc, out, err), (0, "sleepy-mcp %s\n" % self.real_version, self.notice(self.real_version)))
        self.assertEqual(self.dest.read_bytes(), Path(BIN).read_bytes())
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o755)
        self.assertEqual(os.listdir(str(self.dest.parent)), ["sleepy-mcp"])
        rc, out, err = self.run_bin("--version")
        self.assertEqual((rc, out, err), (0, "sleepy-mcp %s\n" % self.real_version, ""), "quiet once installed")
        config = {"mcpServers": {"everything": {"command": "npx", "args": ["-y", "server-everything"]}}}
        (self.project / ".mcp.json").write_text(json.dumps(config))
        rc, out, err = self.run_bin("setup", "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("Dry run: nothing changed", out)
        self.assertEqual(json.loads((self.project / ".mcp.json").read_text()), config)

    @unittest.skipUnless(BIN, "needs SLEEPY_MCP_BIN or target/release/sleepy-mcp")
    def test_npx_setup_writes_the_stable_copy_into_configs(self):
        (self.project / ".mcp.json").write_text(json.dumps(
            {"mcpServers": {"everything": {"command": "npx", "args": ["-y", "server-everything"]}}}))
        spec = "sleepy-mcp@" + self.real_version
        p = self.npm("exec", "--yes", "--", spec, "wrap", ".mcp.json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["mcpServers"]["everything"]["command"], str(self.dest))
        p = self.npm("exec", "--yes", "--", spec, "setup", "--yes", "--no-warm")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        text = (self.project / ".mcp.json").read_text()
        entry = json.loads(text)["mcpServers"]["everything"]
        self.assertEqual(entry["command"], str(self.dest))
        self.assertEqual(entry["args"], ["--name", "everything", "--", "npx", "-y", "server-everything"])
        self.assertNotIn("_npx", text)
        self.assertNotIn(str(self.root / "npm-cache"), text)
        self.assertEqual(self.dest.read_bytes(), Path(BIN).read_bytes())
        self.assertFalse(self.prefix.exists(), "npx installs nothing globally")

    @unittest.skipUnless(BIN, "needs SLEEPY_MCP_BIN or target/release/sleepy-mcp")
    def test_an_mcp_session_through_the_launcher(self):
        self.install(self.real_version)
        init = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"}}}) + "\n"
        for mode in [{}, {"SLEEPY_MCP_NPM_NO_EXEC": "1"}]:
            with self.subTest(mode=mode):
                p = subprocess.Popen([str(self.bin), "--name", "t", "--", sys.executable, str(FAKE_SERVER)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     env=self.env(mode), cwd=str(self.project), start_new_session=True)
                try:
                    p.stdin.write(init.encode())
                    p.stdin.flush()
                    reply = json.loads(p.stdout.readline())
                    self.assertEqual(reply["id"], 1)
                    self.assertIn("protocolVersion", reply["result"])
                    if not mode and self.has_execve and os.path.exists("/proc/self/exe"):
                        self.assertEqual(os.readlink("/proc/%d/exe" % p.pid), str(self.dest),
                                         "sleepy-mcp replaced the Node process")
                    p.send_signal(signal.SIGTERM)
                    self.assertEqual(p.wait(WAIT), 0, p.stderr.read())
                finally:
                    kill_group(p)
                    p.stdin.close()
                    p.stdout.close()
                    p.stderr.close()

    # --- checks ---

    def test_a_checksum_mismatch_runs_and_installs_nothing(self):
        self.install(BAD)
        before = tree(self.home)
        rc, out, err = self.run_bin("--version")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("checksum mismatch for %s/%s@%s bin/sleepy-mcp" % (SCOPE, unscoped(self.key), BAD), err)
        self.assertIn("Nothing was installed or run", err)
        self.assertEqual(tree(self.home), before)
        # An older copy stays as it was.
        old = self.stand_ins[OLD]
        self.dest.parent.mkdir(parents=True)
        self.dest.write_bytes(old)
        self.dest.chmod(0o755)
        before = tree(self.home)
        rc, _, err = self.run_bin("--version")
        self.assertEqual(rc, 1)
        self.assertIn("checksum mismatch", err)
        self.assertEqual(tree(self.home), before)
        # A good package whose installed file was changed afterwards.
        shutil.rmtree(str(self.dest.parent))
        pkg = self.install(NEW)
        exe = pkg / "node_modules" / SCOPE / unscoped(self.key) / "bin" / "sleepy-mcp"
        exe.write_bytes(exe.read_bytes() + b"\n# changed\n")
        rc, out, err = self.run_bin("--version")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("checksum mismatch for %s/%s@%s" % (SCOPE, unscoped(self.key), NEW), err)
        self.assertFalse(self.dest.exists())

    def test_a_missing_platform_package_is_explained(self):
        # A project install: npm 12 still installs optional dependencies with --global --omit=optional.
        p = self.npm("install", "--ignore-scripts", "--omit=optional", "sleepy-mcp@" + NEW)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse((self.project / "node_modules" / SCOPE).exists())
        self.bin = self.project / "node_modules" / ".bin" / "sleepy-mcp"
        rc, out, err = self.run_bin("--version")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("%s/%s@%s was not installed" % (SCOPE, unscoped(self.key), NEW), err)
        self.assertIn("--omit=optional", err)
        self.assertIn("install.sh", err)
        self.assertFalse((self.home / ".local").exists())
        # A copy already in place is all it needs.
        self.dest.parent.mkdir(parents=True)
        self.dest.write_bytes(self.stand_ins[NEW])
        self.dest.chmod(0o755)
        self.assertEqual(self.run_bin("--version"), (0, "sleepy-mcp %s\n" % NEW, ""))

    def test_honors_the_install_directory(self):
        self.install(NEW)
        opt = self.root / "opt" / "bin"
        rc, out, err = self.run_bin("--version", env={"SLEEPY_MCP_INSTALL_DIR": str(opt)})
        self.assertEqual((rc, out), (0, "sleepy-mcp %s\n" % NEW), err)
        self.assertEqual((opt / "sleepy-mcp").read_bytes(), self.stand_ins[NEW])
        self.assertIn("installed sleepy-mcp %s to %s" % (NEW, opt / "sleepy-mcp"), err)
        self.assertFalse((self.home / ".local").exists())
        rc, out, err = self.run_bin("--version", env={"SLEEPY_MCP_INSTALL_DIR": "opt/bin"})
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("SLEEPY_MCP_INSTALL_DIR must be an absolute path: opt/bin", err)
        self.assertFalse((self.project / "opt").exists())
        unwritable = self.root / "ro"
        unwritable.mkdir(mode=0o500)
        self.addCleanup(unwritable.chmod, 0o700)
        if os.access(str(unwritable), os.W_OK):
            return  # root ignores the mode
        rc, out, err = self.run_bin("--version", env={"SLEEPY_MCP_INSTALL_DIR": str(unwritable / "bin")})
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("cannot install %s" % (unwritable / "bin" / "sleepy-mcp"), err)

    def test_updates_an_older_copy_and_keeps_a_newer_one(self):
        def npx(version):
            p = self.npm("exec", "--yes", "--", "sleepy-mcp@" + version, "--version")
            return p.returncode, p.stdout, p.stderr

        self.assertEqual(npx(OLD), (0, "sleepy-mcp %s\n" % OLD, self.notice(OLD)))
        inode = self.dest.stat().st_ino
        rc, out, err = npx(NEW)
        self.assertEqual((rc, out), (0, "sleepy-mcp %s\n" % NEW))
        self.assertEqual(err, "sleepy-mcp npm: updated %s from %s to %s\n" % (self.dest, OLD, NEW))
        self.assertEqual(self.dest.read_bytes(), self.stand_ins[NEW])
        self.assertNotEqual(self.dest.stat().st_ino, inode, "replaced by a rename, not rewritten")
        before = tree(self.home)
        rc, out, err = npx(OLD)
        self.assertEqual((rc, out), (0, "sleepy-mcp %s\n" % NEW), "the newer copy runs")
        self.assertIn("%s is sleepy-mcp %s, newer than this package (%s); running it instead" % (self.dest, NEW, OLD), err)
        self.assertEqual(tree(self.home), before)
        self.assertEqual(os.listdir(str(self.dest.parent)), ["sleepy-mcp"])

    def test_leaves_alone_what_it_should_not_replace(self):
        self.install(NEW)
        target = self.root / "elsewhere"
        cases = [
            # (what is at dest, exit code, stdout, stderr)
            ("same version, built elsewhere", self.stand_ins[NEW] + b"# a local build\n", 0, "sleepy-mcp %s\n" % NEW, ""),
            ("not sleepy-mcp", b"#!/bin/sh\necho hello\n", 1, "", "does not run as sleepy-mcp, so it was not replaced"),
            ("not executable", b"\x00\x01junk", 1, "", "does not run as sleepy-mcp"),
            ("a link to an older one", ("link", self.stand_ins[OLD]), 1, "", "links to sleepy-mcp %s, older than this package" % OLD),
            ("a link to the same version", ("link", self.stand_ins[NEW]), 0, "sleepy-mcp %s\n" % NEW, ""),
            ("a directory", "dir", 1, "", "is a directory; not touching it"),
        ]
        for what, content, code, want_out, want_err in cases:
            with self.subTest(what):
                if self.dest.parent.exists():
                    shutil.rmtree(str(self.dest.parent))
                self.dest.parent.mkdir(parents=True)
                if content == "dir":
                    self.dest.mkdir()
                elif isinstance(content, tuple):
                    target.write_bytes(content[1])
                    target.chmod(0o755)
                    self.dest.symlink_to(target)
                else:
                    self.dest.write_bytes(content)
                    self.dest.chmod(0o755)
                before = tree(self.home)
                rc, out, err = self.run_bin("--version")
                self.assertEqual((rc, out), (code, want_out), err)
                if want_err:
                    self.assertIn(want_err, err)
                else:
                    self.assertEqual(err, "")
                self.assertEqual(tree(self.home), before)

    def test_an_unsupported_platform_is_refused(self):
        self.install(NEW)
        preload = script(self.root / "arch.js", "Object.defineProperty(process, 'arch', { value: 'riscv64' });\n")
        rc, out, err = self.run_bin("--version", env={"NODE_OPTIONS": "--require " + str(preload)})
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("no prebuilt binary for %s riscv64" % self.key.split("-")[0], err)
        self.assertIn("cargo install --locked sleepy-mcp", err)
        self.assertFalse((self.home / ".local").exists())

    # --- passing things through ---

    def modes(self):
        return [("replaces Node", {}), ("child process", {"SLEEPY_MCP_NPM_NO_EXEC": "1"})]

    def test_passes_arguments_stdio_environment_and_exit_codes_through(self):
        self.install(NEW)
        self.assertEqual(self.run_bin("--version")[0], 0)  # installs the copy
        args = ["a b", "", "ü", "$HOME", "*", "--", "-x", "'\""]
        for name, mode in self.modes():
            with self.subTest(name):
                rc, out, err = self.run_bin("args", *args, env=mode)
                self.assertEqual((rc, json.loads(out), err), (0, args, ""))
                for code in [0, 1, 7, 255]:
                    self.assertEqual(self.run_bin("exit", str(code), env=mode)[0], code)
                data = b"line one\n\x00binary\xff\nno newline"
                p = subprocess.run([str(self.bin), "cat"], input=data, capture_output=True,
                                   env=self.env(mode), cwd=str(self.project), timeout=WAIT)
                self.assertEqual((p.returncode, p.stdout, p.stderr), (0, data, b""))
                self.assertEqual(self.run_bin("cwd", env=mode, cwd=self.root / "tmp")[1], str(self.root / "tmp") + "\n")
                self.assertEqual(self.run_bin("env", "SOME_VAR", env=dict(mode, SOME_VAR="x y"))[1], "x y\n")
                # Node never made the descriptors it shares with sleepy-mcp non-blocking.
                self.assertEqual(self.run_bin("stdio", env=mode, stdin=b"")[1], "False False False\n")
                p = subprocess.Popen([str(self.bin), "pid"], stdout=subprocess.PIPE, env=self.env(mode),
                                     cwd=str(self.project))
                pid = int(p.communicate(timeout=WAIT)[0])
                if not mode and self.has_execve:
                    self.assertEqual(pid, p.pid, "the same process: no Node process left behind")
                else:
                    self.assertNotEqual(pid, p.pid)
                if os.path.exists("/proc/self/status"):
                    direct = subprocess.run([str(self.dest), "signals"], capture_output=True, text=True,
                                            env=self.env(), timeout=WAIT).stdout
                    self.assertEqual(self.run_bin("signals", env=mode)[1], direct,
                                     "the same signal dispositions as when a shell starts it")

    def test_signals_reach_sleepy_mcp_and_its_exit_reaches_the_caller(self):
        self.install(NEW)
        self.assertEqual(self.run_bin("--version")[0], 0)
        for name, mode in self.modes():
            for how, sig, what, code in [
                    ("kill", signal.SIGTERM, "sleep", -signal.SIGTERM),
                    ("kill", signal.SIGINT, "sleep", -signal.SIGINT),
                    ("kill", signal.SIGHUP, "sleep", -signal.SIGHUP),
                    ("Ctrl-C (the process group)", signal.SIGINT, "sleep", -signal.SIGINT),
                    ("kill, handled", signal.SIGTERM, "trap", 42)]:
                with self.subTest(name, how=how, sig=sig.name, what=what):
                    p = subprocess.Popen([str(self.bin), what], stdout=subprocess.PIPE, env=self.env(mode),
                                         cwd=str(self.project), start_new_session=True)
                    try:
                        line = p.stdout.readline().decode()
                        self.assertTrue(line.startswith("ready "), line)
                        child = int(line.split()[1])
                        if how.startswith("Ctrl-C"):
                            os.killpg(p.pid, sig)
                        else:
                            p.send_signal(sig)
                        self.assertEqual(p.wait(WAIT), code)
                        deadline = time.monotonic() + 10
                        while time.monotonic() < deadline:
                            try:
                                os.kill(child, 0)
                            except ProcessLookupError:
                                break
                            time.sleep(0.05)
                        else:
                            self.fail("sleepy-mcp (pid %d) outlived the launcher" % child)
                    finally:
                        kill_group(p)
                        p.stdout.close()


if __name__ == "__main__":
    print("node %s, npm %s, sleepy-mcp %s" % (NODE, NPM_CLI, BIN), file=sys.stderr)
    unittest.main()
