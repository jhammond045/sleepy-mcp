#!/usr/bin/env python3
# sleepy-mcp: the single-file Python launcher. Standard library only, Python 3.8 or newer. It behaves
# like the Rust binary and shares its cache. https://github.com/jhammond045/sleepy-mcp
# SPDX-License-Identifier: MIT. Copyright (c) 2026 Jacob Hammond.
import collections
import errno
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import os
import queue
import re
import signal
import stat
import subprocess
import sys
import threading
import time

VERSION = "0.3.0"
# Printed by --help below the cat (a constant, not the module docstring, which python -OO drops).
HELP = """sleepy-mcp [options] -- COMMAND [ARGS...]
sleepy-mcp [--config FILE] [serve] NAME
sleepy-mcp [options] warm|doctor [NAME ...] | -- COMMAND ...
sleepy-mcp [--config FILE] list [--json]
sleepy-mcp forget [NAME ...]
sleepy-mcp wrap|unwrap [FILE|-] [--in-place] [--only a,b] [--skip a,b] [--launcher PATH]
sleepy-mcp setup [--yes] [--dry-run] [--no-warm]
sleepy-mcp status [--json]
sleepy-mcp unwrap --all [--dry-run]

--name NAME           cache label
--start-timeout SEC   handshake deadline (120)
--call-timeout SEC    forwarded request deadline (0 = unlimited)
--idle-stop SEC       stop after inactivity (0 = never)
--stateless           suppress the restart notice
--cwd DIR --env K=V   child working directory and environment (repeat --env)
--cache-key-env VAR   vary cache by inherited variable (repeatable)
--cache-ttl SEC       default 604800, 0 disables caching
--refresh --no-cache  bypass reads, or disable persistent caching
--client-init FILE    initialize params for warm, doctor and list
--stderr-tail         include a bounded upstream diagnostic in failures (may be sensitive)
--verbose             lifecycle logs (or SLEEPY_MCP_LOG=1)
--version --help
"""
POSIX = os.name == "posix"
HOME = os.environ.get("HOME") or os.environ.get("USERPROFILE") or ""
# Everything found on its own (the user manifest, the cache, tool directories) hangs off an absolute
# home: a relative one would be the current directory, which a checkout controls.
USER_HOME = HOME if os.path.isabs(HOME) else ""
LIB = os.environ.get("SLEEPY_MCP_LIB") or os.path.join(HOME, ".local/share/sleepy-mcp")
# A relative XDG_CACHE_HOME is ignored, as the XDG rules say.
BASE = next((b for b in (os.environ.get("XDG_CACHE_HOME"),) if b and os.path.isabs(b)),
            os.path.join(USER_HOME, ".cache") if USER_HOME else "")
CACHE = os.environ.get("SLEEPY_MCP_CACHE") or (os.path.join(BASE, "sleepy-mcp") if BASE else "")
NO_HOME = "no absolute home directory for the user manifest; pass --config or set SLEEPY_MCP_CONFIG"
WARM = {"protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "sleepy-mcp-warm", "version": "1"}}
LISTS = {"tools/list": ("tools", "tools"), "prompts/list": ("prompts", "prompts"),
         "resources/list": ("resources", "resources"), "resources/templates/list": ("resourceTemplates", "resources")}
VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
SUB_ID = "io.modelcontextprotocol/subscriptionId"
ACK = "notifications/subscriptions/acknowledged"
LISTEN = "subscriptions/listen"
RELIST = .25  # quiet period after a live list-change notification before re-listing for the cache
# Freshness given to a host for a 2026-era result served while the server is stopped. A stale host
# asks again and is answered locally, so a short value costs nothing. It bounds how long a host
# keeps a list after sleepy-mcp learned of a change (a new cache key or a refreshed listing).
SERVED_TTL_MS = 300000
LIMIT = 64 * 1024 * 1024
MAX_PENDING = 4096
MAX_ELEMENTS = 1000000
# Cache generation, also part of every file name (files of another generation are recognised
# without reading them). 6: per-client negotiation markers without server text, full 2026 _meta keys,
# no private resource listings.
FORMAT = 6
REJECTION_TTL = 3600  # a modern-only rejection is derived from a server error: an hour at most
# A legacy marker records an affirmative outcome (the legacy handshake worked after this client's
# probe was refused or ignored). A day keeps daily use lazy; staleness costs features, never data.
LEGACY_TTL = 86400
EOF_GRACE, TERM_GRACE = 2.0, 2.0
# Bytes all open batches of a session may hold together: their encoded answers, and the short error
# reserved for each member still unanswered.
SESSION_BATCH_BUDGET = LIMIT
SOFT_ITEMS, SOFT_BYTES = 1024, 8 << 20  # a writer above these is under pressure
PIECE = 64 << 10  # writes are issued in pieces of this size
# A host that makes no read progress this long while our output to it is backed up has stopped. The
# clock starts when the backlog does, never while the writer is idle.
STALL = 60.0


def stall():
    """The stall limit. Tests shorten it with the hidden SLEEPY_MCP_TEST_STALL_MS (1 to 60000 ms); it
    can never be made longer than STALL."""
    v = os.environ.get("SLEEPY_MCP_TEST_STALL_MS", "")
    if v and len(v) <= 9 and v.isascii() and v.isdigit():
        return min(max(int(v), 1), int(STALL * 1000)) / 1000
    return STALL

MAX_CONTEXTS = 256  # 2026-era request contexts a session remembers; least recently used out first
CONTEXT_BYTES = 4 << 20
MAX_SUBSCRIPTIONS = 1024  # resource subscriptions (and bytes) kept to replay after a restart
REPLAY_BYTES = 4 << 20
HELD_BYTES = LIMIT  # bytes of requests kept while their answers are outstanding (pending, listens)
IDENT_FRESH = 1.0  # seconds a resolved executable identity is reused for reads while stopped
INFLIGHT_MAX = 2 * LIMIT  # input bytes read but not yet handled, across all readers
terminated = False
FAULT_LEFT = 3  # test-only lock-enoent faults left in this process
client_eof = False  # set by the host's reader before its EOF event is queued


def terminate(*_):
    global terminated
    terminated = True


def signals():
    for sig in [signal.SIGTERM, signal.SIGINT] + ([signal.SIGHUP] if POSIX else []):
        signal.signal(sig, terminate)


def fix_path():
    if POSIX:
        parts = os.environ.get("PATH", "").split(os.pathsep) if os.environ.get("PATH") else []
        extra = [os.path.join(USER_HOME, p) for p in (".local/bin", ".local/share/mise/shims")] if USER_HOME else []
        for path in extra + ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]:
            if path not in parts:
                parts.append(path)
        os.environ["PATH"] = os.pathsep.join(parts)


RESERVED = "$serde_json::private::Number"
MAX_NUMBER = 1024  # characters in one number: both launchers refuse longer numbers
MAX_ID = 1024  # bytes of an `id` recovered from a frame that could not be decoded
# A string token, or an unterminated one running to the end: never fails, so scans stay linear.
STRINGS = re.compile(rb'"(?:[^"\\]|\\.)*(?:(")|\\?\Z)', re.S)
LONG_NUMBER = re.compile(rb"[-+.0-9eE]{%d}" % (MAX_NUMBER + 1))
MAX_EXPONENT = 5  # significant digits in a number's exponent: a magnitude above 99999 is refused
BIG_EXPONENT = re.compile(rb"[eE][-+]?0*[1-9][0-9]{%d}" % MAX_EXPONENT)
SURROGATE = re.compile(rb"\\u[dD][89a-fA-F]")


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs) or RESERVED in obj:
        raise ValueError("duplicate or reserved key")
    return obj


def lenient(pairs):
    obj = dict(pairs)  # last duplicate wins, like JavaScript's JSON.parse
    if RESERVED in obj:
        raise ValueError("duplicate or reserved key")
    return obj


def invalid(_):
    raise ValueError("invalid JSON")


class Number(Decimal):
    """A JSON number with a fraction or exponent, kept as it was spelled, the way serde_json keeps
    it (`e` in lower case, an exponent's sign always written). Writing the normalized value
    instead could move the exponent past the bound both parsers enforce (`10e99999` would become
    `1.0e+100000`)."""
    __slots__ = ("text",)

    def __new__(cls, token):
        self = Decimal.__new__(cls, token)
        self.text = re.sub(r"[eE](?=[0-9])", "e+", token).replace("E", "e")
        return self


def number(token):
    try:
        return Number(token)
    except InvalidOperation:
        invalid(token)


def structure(raw):
    """(colons, commas) outside strings, as a cheap bound before parsing; refuses a number longer
    than MAX_NUMBER and an exponent above 99999 in magnitude. Fast paths count the raw bytes;
    strings are blanked only when they matter."""
    counts = raw.count(b","), raw.count(b":")
    if max(counts) <= MAX_ELEMENTS and not LONG_NUMBER.search(raw) and not BIG_EXPONENT.search(raw):
        return 0, 0
    bare = STRINGS.sub(b" ", raw)
    long, big = LONG_NUMBER.search(bare), BIG_EXPONENT.search(bare)
    if long and (not big or long.end() <= big.end()):
        raise ValueError("number too long")
    if big:
        raise ValueError("number out of range")
    return bare.count(b":"), bare.count(b",")


def encodable(v):
    """Whether every string in v is valid Unicode (no lone surrogate from a \\u escape)."""
    if isinstance(v, str):
        try:
            v.encode("utf-8")
        except UnicodeEncodeError:
            return False
        return True
    if isinstance(v, dict):
        return all(encodable(k) and encodable(x) for k, x in v.items())
    if isinstance(v, list):
        return all(encodable(x) for x in v)
    return True


def parse_json(raw, strict):
    # Size first: a reader takes LIMIT + 1 bytes, and a stripped mark must not hide the excess.
    if len(raw) > LIMIT:
        raise ValueError("frame too large")
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    if max(structure(raw)) > MAX_ELEMENTS:
        raise ValueError("frame too large")
    try:
        text = raw.decode("utf-8")
        value = json.loads(text, object_pairs_hook=unique if strict else lenient,
                           parse_constant=invalid, parse_float=number)
    except RecursionError:
        raise ValueError("JSON too deep")
    except ValueError as e:
        raise ValueError(str(e) if str(e) == "duplicate or reserved key" else "invalid JSON")
    def check(v, depth):
        if isinstance(v, (list, dict)):
            if depth >= 120:
                raise ValueError("JSON too deep")
            for item in (v.values() if isinstance(v, dict) else v):
                check(item, depth + 1)
    check(value, 0)
    # A lone surrogate escape cannot be encoded again: refuse it like serde_json does.
    if SURROGATE.search(raw) and not encodable(value):
        raise ValueError("invalid JSON")
    return value


def decode(raw):
    """Strict: config files, manifests, client-init profiles and cache snapshots."""
    return parse_json(raw, True)


def decode_wire(raw):
    """Lenient JSON-RPC frames: dropping a reply over a duplicate key would hang its caller."""
    return parse_json(raw, False)


TOKENS = re.compile(rb'"(?:[^"\\]|\\.)*(?:(")|\\?\Z)|[{}\[\]:,]', re.S)
SPACE = re.compile(rb"[ \t\r\n]*")
BARE = re.compile(rb"[^,}\]\s]*")


def scan_id(raw):
    """Best-effort top-level `id` (and whether `method` exists) of an undecodable object frame:
    one linear scan, positions instead of copies, and a bounded ID."""
    depth, ident, method, prev = 0, None, False, None
    for t in TOKENS.finditer(raw):
        tok = t.group()
        if tok.startswith(b'"'):
            if t.group(1) is None:
                break  # unterminated string: nothing after it is structure
        elif tok in (b"{", b"["):
            depth += 1
        elif tok in (b"}", b"]"):
            depth = max(depth - 1, 0)
        elif tok == b":" and depth == 1 and prev is not None and prev.group().startswith(b'"'):
            key = prev.group()[1:-1]
            if key == b"method":
                method = True
            elif key == b"id":
                start = SPACE.match(raw, t.end()).end()
                m = STRINGS.match(raw, start) if raw[start:start + 1] == b'"' else BARE.match(raw, start)
                text = m.group() if m and (not m.group().startswith(b'"') or m.group(1)) else b""
                ident = None
                if 0 < len(text) <= MAX_ID:
                    try:
                        v = json.loads(text.decode("utf-8"), parse_float=number)
                        if (type(v) in (int, str) or isinstance(v, Decimal)) and encodable(v):
                            ident = v
                    except ValueError:
                        pass
        prev = t
    return ident, method


def encode(obj, sort=False):
    try:
        return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=sort).encode()
    except TypeError:
        # JSONEncoder converts floats through binary64. Preserve decimal IDs
        # and schema constants, including inside nested batches.
        if isinstance(obj, Decimal):
            return (obj.text if isinstance(obj, Number) else str(obj).lower()).encode()
        if isinstance(obj, dict):
            keys = sorted(obj) if sort else obj
            return b"{" + b",".join(encode(k) + b":" + encode(obj[k], sort) for k in keys) + b"}"
        if isinstance(obj, list):
            return b"[" + b",".join(encode(v, sort) for v in obj) + b"]"
        raise


def digest(obj):
    return hashlib.sha256(encode(obj, True)).hexdigest()


def search_path(spec):
    """A manifest entry runs unattended: relative or empty entries (the host's directory) are skipped."""
    dirs = spec.get("env", {}).get("PATH", os.environ.get("PATH", "")).split(os.pathsep)
    return [d for d in dirs if os.path.isabs(d)] if spec.get("strict") else dirs


def child_path(spec):
    """PATH for the child when relative entries had to be removed from it."""
    path = spec.get("env", {}).get("PATH", os.environ.get("PATH"))
    if path is None or not spec.get("strict"):
        return None
    kept = search_path(spec)
    if len(kept) == len(path.split(os.pathsep)):
        return None
    # An empty PATH can mean the current directory: give the child the system default instead.
    return os.pathsep.join(kept) if kept else default_path()


def default_path():
    """The search path a child gets when every entry of its own was relative."""
    if POSIX:
        return "/usr/bin:/bin"
    root = os.environ.get("SystemRoot") or ""
    return (root if os.path.isabs(root) else "C:\\Windows") + "\\System32"


def resolve(spec):
    cwd = os.path.realpath(spec.get("cwd") or os.getcwd())
    root = spec.get("root") or cwd
    def find(cmd):
        dirs = [""] if os.path.dirname(cmd) else search_path(spec)
        # Windows runs only these. npm ships an extensionless POSIX `npx` script beside npx.cmd.
        exts = [""] if POSIX else ([""] if os.path.splitext(cmd)[1] else []) + [".com", ".exe", ".bat", ".cmd"]
        for directory in dirs:
            path = os.path.join(root, directory, cmd)
            for ext in exts:
                if os.path.isfile(path + ext) and os.access(path + ext, os.X_OK):
                    return path + ext
    argv, mode = spec["run"], "direct"
    path = find(argv[0])
    if not path and spec.get("fallback"):
        argv, mode = spec["fallback"], "fallback"
        path = find(argv[0])
    return ([path or argv[0]] + argv[1:], mode if path else "missing", cwd)


def cache_prefix(name):
    return re.sub("[^a-zA-Z0-9_.-]", "_", name)[:48] + "-" + digest(name)[:16] + "-"


def now_ms():
    return time.time_ns() // 1000000


MAX_FILES = 2048  # ceilings of the whole cache directory; the sweep evicts the oldest files
MAX_TOTAL = 256 << 20
ABANDONED_SECS = 30 * 86400  # other servers' files untouched this long are removed
DIGEST_MAX = 1 << 20  # executables and scripts up to this size are identified by content too
DIR_LOCK = ".sleepy-mcp.lock"  # serializes record merges across sessions
INTERPRETERS = ("python", "pypy", "node", "nodejs", "bun", "ruby", "perl", "php", "sh", "bash", "zsh")


def file_stamp(path):
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    total = None
    if st.st_size <= DIGEST_MAX:
        try:
            with open(path, "rb") as f:
                total = hashlib.sha256(f.read(DIGEST_MAX + 1)).hexdigest()
        except OSError:
            pass
    return [st.st_size, st.st_mtime_ns, total]


MAX_CANDIDATES = 4  # more candidate files (unknown options, each followed by a file): no reuse
AMBIGUOUS = "cannot tell which script the interpreter runs from its options; results are not reused"
NODE_CODE = ("-e", "-p", "--eval", "--print")
NODE_FLAGS = ("-c", "-i", "-v", "-h", "--check", "--interactive", "--version", "--help")
NODE_OPERAND = (
    "-r", "--require", "--import", "--loader", "--experimental-loader", "-C", "--conditions",
    "--input-type", "--title", "--env-file", "--env-file-if-exists", "--inspect-port", "--debug-port",
    "--watch-path", "--disable-warning", "--redirect-warnings", "--trace-event-categories",
    "--trace-event-file-pattern", "--unhandled-rejections", "--dns-result-order", "--disable-proto",
    "--icu-data-dir", "--openssl-config", "--report-dir", "--report-directory", "--report-filename",
    "--report-signal", "--diagnostic-dir", "--cpu-prof-dir", "--cpu-prof-name", "--heap-prof-dir",
    "--heap-prof-name", "--secure-heap", "--secure-heap-min", "--tls-cipher-list", "--tls-keylog",
    "--localstorage-file", "--experimental-config-file", "--max-http-header-size")
# How an option word is read: (kind, attached), kind one of flag, operand, code, script, unknown.
FLAG, OPERAND, CODE, SCRIPT, UNKNOWN = "flag", "operand", "code", "script", "unknown"


def option(family, a):
    """One option word of interpreter family (CPython's getopt for python and pypy)."""
    attached = "=" in a
    if family in ("python", "pypy"):
        if a.startswith("--"):
            word = a[2:].split("=")[0]
            if word == "check-hash-based-pycs":
                return OPERAND, attached
            return (FLAG if word in ("help", "help-env", "help-xoptions", "help-all", "version") else UNKNOWN), False
        for i, c in enumerate(a[1:], 1):
            if c in "cm":
                return CODE, False
            if c in "WX":
                return OPERAND, i + 1 < len(a.encode())
            if c not in "bBdEhiIOPqRsStuvVx?":
                return UNKNOWN, False
        return FLAG, False
    if family in ("node", "nodejs", "bun"):
        word = a.split("=")[0]
        if word in NODE_CODE:
            return CODE, False
        if word in NODE_OPERAND:
            return OPERAND, attached
        return (FLAG if a in NODE_FLAGS else UNKNOWN), False
    if family in ("ruby", "perl", "php"):
        code, operand = {"ruby": (("-e",), ("-I", "-r", "-C", "-E", "-F")), "perl": (("-e", "-E"), ("-I",)),
                         "php": (("-r",), ("-c", "-d", "-z"))}[family]
        if a in code:
            return CODE, False
        if a in operand:
            return OPERAND, False
        if family == "php" and a == "-f":
            return SCRIPT, False
        if len(a) > 2 and not a.startswith("--") and a[:2] in operand:
            return OPERAND, True  # the value is attached: -Ilib
        return UNKNOWN, False
    # sh, bash, zsh: letter clusters (-eu, +x); c runs inline code, o/O take an option name.
    if a.startswith("--"):
        return UNKNOWN, False
    for i, c in enumerate(a[1:], 1):
        if c == "c":
            return CODE, False
        if c in "oO":
            return OPERAND, i + 1 < len(a.encode())
        if not ("a" <= c <= "z" or "A" <= c <= "Z"):
            return UNKNOWN, False
    return FLAG, False


def script(argv):
    """The script an interpreter command line runs: None (not an interpreter, or inline code), or the
    list of operands that may be it. Options that take an operand are skipped; after an unknown
    option the next operand may be its value or the script, so both are candidates."""
    if not argv:
        return None
    name = os.path.basename(argv[0])
    if name.endswith(".exe"):
        name = name[:-4]
    family = re.sub(r"[0-9.]+$", "", name)
    if family not in INTERPRETERS:
        return None
    shell = family in ("sh", "bash", "zsh")
    out, unknown, i = [], 0, 1
    while i < len(argv):
        a = argv[i]
        i += 1
        if a == "--":
            out.extend(argv[i:i + 1])
            break
        if a == "-":
            break  # the program comes from standard input
        if len(a) > 1 and (a.startswith("-") or (shell and a.startswith("+"))):
            kind, attached = option(family, a)
            if kind == OPERAND:
                i += 0 if attached else 1
            elif kind == CODE:
                return None
            elif kind == SCRIPT:
                out.extend(argv[i:i + 1])
                break
            elif kind == UNKNOWN:  # --name=value carries its value; others may take the next word
                unknown += 0 if a.startswith("--") and "=" in a else 1
            continue
        if family == "bun" and not out and not unknown and a == "run":
            continue  # bun run FILE
        out.append(a)
        if not unknown:
            break
        unknown -= 1
    return out


def identity(spec):
    """What a server process is: its resolved command line and the identity of its executable and,
    for an interpreter, of every file its options leave as the possible script. Captured at spawn,
    checked again before anything is saved. When the script cannot be told, nothing is reused."""
    argv, mode, cwd = resolve(spec)
    stamp = [file_stamp(argv[0]) or []]
    files, reusable = 0, True
    for f in script(argv) or ():  # only a file can be the script: every candidate file is bound
        path = os.path.join(cwd, f)
        if not os.path.isfile(path):
            continue
        files += 1
        if files > MAX_CANDIDATES:
            reusable = False
            break
        st = file_stamp(path)
        if st:
            stamp.append(st)
    return {"argv": argv, "mode": mode, "stamp": stamp, "cwd": cwd, "reusable": reusable}


def tagged(path):
    """A path for a cache key: its text, or the hex of its bytes when it is not valid UTF-8."""
    try:
        path.encode("utf-8")
        return path
    except UnicodeEncodeError:
        return ["bytes", os.fsencode(path).hex()]


def legacy_profile(init):
    """initialize params minus clientInfo.version: auto-updating hosts change it daily."""
    key = dict(init)
    if isinstance(key.get("clientInfo"), dict):
        key["clientInfo"] = {k: v for k, v in key["clientInfo"].items() if k != "version"}
    return key


def legacy_slot(init):
    return digest(legacy_profile(init))


def rejection_slot(init):
    """Where a modern-only rejection of this client's legacy handshake is remembered."""
    return digest(["rejected", legacy_profile(init)])


def cache_path(name, spec, ident, slot):
    env = dict(spec.get("env", {}))
    for key in spec.get("cache_key_env", []):
        env.setdefault(key, os.getenv(key))
    key = digest([FORMAT, name, ident["argv"], ident["stamp"], tagged(ident["cwd"]), env, slot])
    return os.path.join(CACHE, "%s%s.%d.json" % (cache_prefix(name), key, FORMAT))


def location():
    """The cache directory, normalized without following links."""
    if not CACHE:
        return None
    return os.path.normpath(CACHE if os.path.isabs(CACHE) else os.path.join(os.getcwd(), CACHE))


def diagnose():
    where = location()
    if not where:
        return "no absolute HOME or cache directory set"
    return "%s must be a directory (not a link) owned by this user without group or other access" % where


class Lock:
    """An advisory lock, released by close(). `created` when this lock made its file (an exclusive
    create), so only its maker ever removes it."""
    def __init__(self, fd, created):
        self.fd, self.created = fd, created

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


STALE_SECS = 3600  # an unused temporary file, or a lock file without a record, is reclaimed after this
TEMPORARY = re.compile(r"\.sleepy-[1-9][0-9]{0,9}-[0-9a-f]{1,32}")  # Dir.write's names, exactly


class Dir:
    """A pinned handle on the private cache directory: files are opened without following links,
    checked by descriptor, and written, renamed and removed relative to it."""

    def __init__(self, fd, path, private=False):
        self.fd, self.path, self.private = fd, path, private  # private: the cache directory

    @staticmethod
    def open(create=False):
        where = location()
        if not where:
            return None
        if create:
            try:
                os.makedirs(where, mode=0o700, exist_ok=True)
            except OSError:
                pass
        if not POSIX:  # experimental: no descriptor-relative operations or ACL checks
            try:
                st = os.lstat(where)
            except OSError:
                return None
            return Dir(None, where) if stat.S_ISDIR(st.st_mode) else None
        try:
            fd = os.open(where, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return None
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
            os.close(fd)
            return None
        return Dir(fd, where, True)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def openat(self, name, flags):
        if self.fd is None:
            return os.open(os.path.join(self.path, name), flags | getattr(os, "O_BINARY", 0), 0o600)
        return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600, dir_fd=self.fd)

    def read(self, name):
        """A private regular file of this user, at most a frame long."""
        try:
            if self.fd is None and not os.path.isfile(os.path.join(self.path, name)):
                return None
            fd = self.openat(name, os.O_RDONLY)
        except (OSError, ValueError):
            return None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > LIMIT or (
                    POSIX and (st.st_uid != os.geteuid() or st.st_mode & 0o077)):
                return None
            chunks, size = [], 0
            while size <= LIMIT:
                chunk = os.read(fd, min(1 << 20, LIMIT + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
            return b"".join(chunks) if size <= LIMIT else None
        except OSError:
            return None
        finally:
            os.close(fd)

    def identity(self, name):
        """The device and inode at `name`, without following a link; None when nothing is there."""
        try:
            st = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        except OSError:
            return None
        return st.st_dev, st.st_ino

    def write(self, name, raw, expect=False):
        """Replace a file atomically: a private temporary file, synced, then renamed over it. With
        `expect` (an identity, or None for nothing), only the file that was there before is
        replaced: a record removed meanwhile is not brought back from an older read."""
        tmp = ".sleepy-%d-%x" % (os.getpid(), time.time_ns())
        try:
            fd = self.openat(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        except OSError:
            return False
        try:
            view = memoryview(raw)
            while view:
                view = view[os.write(fd, view):]
            if POSIX:
                os.fchmod(fd, 0o600)
            os.fsync(fd)
            os.close(fd)
            fd = None
            if self.fd is None:  # experimental: no identity check
                os.replace(os.path.join(self.path, tmp), os.path.join(self.path, name))
            else:
                if expect is not False and self.identity(name) != expect:
                    raise OSError("changed during the write")
                os.rename(tmp, name, src_dir_fd=self.fd, dst_dir_fd=self.fd)
            return True
        except OSError:
            if fd is not None:
                os.close(fd)
            self.remove(tmp)
            return False

    def remove(self, name):
        """Whether `name` was removed."""
        try:
            if self.fd is None:
                os.unlink(os.path.join(self.path, name))
            else:
                os.unlink(name, dir_fd=self.fd)
            return True
        except OSError:
            return False

    def entry(self, name):
        """A regular file as `entries` lists it: name, modification time (seconds) and size."""
        try:
            if self.fd is None:
                st = os.lstat(os.path.join(self.path, name))
            else:
                st = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        except OSError:
            return None
        return (name, max(0, int(st.st_mtime)), st.st_size) if stat.S_ISREG(st.st_mode) else None

    def entries(self):
        """Regular files: name, modification time (seconds) and size."""
        if self.fd is not None:
            # Rewind first, as rewinddir does: a listing through a handle opened before a rename
            # may otherwise miss it (Btrfs fixes a handle's last entry when it is opened).
            try:
                os.lseek(self.fd, 0, os.SEEK_SET)
            except OSError:
                pass
        try:
            names = os.listdir(self.path if self.fd is None else self.fd)
        except OSError:
            return []
        return [e for e in map(self.entry, names[:1 << 16]) if e]

    def lock(self, name, wait):
        """An exclusive advisory lock on `name`, waiting up to `wait` seconds, creating the file if
        missing. The lock file must be this user's regular file (private, in the cache directory)
        and still be the file at that name once locked: a sweep may have reclaimed it. An open that
        races an unlink of the name (ENOENT, seen on macOS, or EEXIST after a lost exclusive create)
        is tried again until the deadline."""
        return self.acquire(name, wait, True)

    def probe(self, name):
        """The lock on an existing `name` when nobody holds it: never creates, never waits."""
        return self.acquire(name, 0, False)

    def open_lock(self, name, create):
        global FAULT_LEFT
        if create:
            if os.environ.get("SLEEPY_MCP_TEST_FAULT") == "lock-enoent" and FAULT_LEFT > 0:
                FAULT_LEFT -= 1  # test-only: as macOS fails an open that races an unlink
                raise FileNotFoundError(errno.ENOENT, "test fault")
            try:
                return self.openat(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL), True
            except FileExistsError:
                pass
        return self.openat(name, os.O_WRONLY), False

    def acquire(self, name, wait, create):
        if not POSIX:
            return None
        import fcntl
        end, spare = time.monotonic() + wait, [3]

        def again():  # a race with an unlink is retried until the deadline, and a few times without one
            if time.monotonic() < end and not terminated:
                time.sleep(.001)
                return True
            spare[0] -= 1
            return spare[0] >= 0
        while True:
            try:
                fd, created = self.open_lock(name, create)
            except OSError as e:
                if create and e.errno in (errno.ENOENT, errno.EEXIST) and again():
                    continue
                return None
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
                os.close(fd)
                return None
            if self.private and st.st_mode & 0o077:  # as strict as the directory
                try:
                    if st.st_nlink > 1:  # its mode is shared with every other name of the file
                        raise OSError(errno.EMLINK, "lock file has other links")
                    os.fchmod(fd, 0o600)
                except OSError:
                    os.close(fd)
                    return None
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if terminated or time.monotonic() >= end:
                        os.close(fd)
                        return None
                    time.sleep(.02)
                except OSError:
                    os.close(fd)
                    return None
            try:
                here = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            except OSError:
                here = None
            if here and (here.st_ino, here.st_dev) == (st.st_ino, st.st_dev):
                return Lock(fd, created)
            os.close(fd)
            if not create or not again():
                return None
def record(path):
    """A record of this cache generation: `format`, `saved` (seconds) and either a marker (`era`)
    or `results` with the time each was requested (`fetched`, ms) and invalidations (`invalid`)."""
    d = Dir.open()
    if not d:
        return None
    with d:
        raw = d.read(os.path.basename(path))
    try:
        data = decode(raw) if raw is not None else None
    except (ValueError, RecursionError, OverflowError, TypeError):
        return None
    if isinstance(data, dict) and data.get("format") == FORMAT and type(data.get("saved")) is int and data["saved"] >= 0:
        return data
    return None


def load_entry(path, ttl):
    """Cached results still valid under ttl, and the least validity left among them (ms)."""
    if not ttl:
        return None
    data = record(path)
    results = data.get("results") if data else None
    if not isinstance(results, dict):
        return None
    saved = data["saved"] * 1000
    fetched = data.get("fetched") if isinstance(data.get("fetched"), dict) else {}
    now = now_ms()
    if saved > now:
        return None  # written by a clock ahead of this one
    out, left, limit = {}, None, ttl * 1000
    for k, v in results.items():
        t = fetched.get(k)
        t = t if type(t) is int and t >= 0 else saved
        valid = limit
        if sensitive(k):
            # A resource listing is kept only because its server marked it public with a positive
            # lifetime: it is valid no longer than that lifetime either.
            server = v.get("ttlMs") if isinstance(v, dict) else None
            valid = min(limit, server if type(server) is int and 0 <= server < 2 ** 64 else 0)
        if t <= now and now - t < valid and valid_result(k, v):
            left = valid - (now - t) if left is None else min(left, valid - (now - t))
            out[k] = v
    return (out, left) if out else None


def load(path, ttl):
    entry = load_entry(path, ttl)
    return entry[0] if entry else {}


def marker(path, ttl, era):
    data = record(path)
    if data and data.get("era") == era and 0 <= now_ms() // 1000 - data["saved"] < ttl:
        return data
    return None


def legacy_marker(path, ttl):
    """This client's probe is answered as a legacy server would answer it."""
    return marker(path, min(ttl, LEGACY_TTL), "legacy") is not None


def rejection(path, ttl):
    """The protocol revision a modern-only server rejected for this client."""
    found = marker(path, min(ttl, REJECTION_TTL), "modern")
    requested = found.get("requested") if found else None
    if isinstance(requested, str) and requested not in ("", "2026-07-28"):
        return requested
    return None


def cold_lock(path):
    """A bounded advisory lock suppresses duplicate starts for simultaneous cold handshakes. Never
    wait for a package download or require writable storage."""
    d = Dir.open(True)
    if not d:
        return None
    with d:
        return d.lock(os.path.basename(path) + ".lock", .8)


def legacy_probe_error(e):
    """A probe error a legacy-only server gives: evidence of the legacy era only once the legacy
    handshake then works. Any other error (authorization, a transient or parse failure) is not."""
    return isinstance(e, dict) and type(e.get("code")) is int and e["code"] in (-32601, -32602)


def modern_only(error, requested):
    """A version mismatch alone does not establish that no legacy revision is supported."""
    data = error.get("data") if isinstance(error, dict) else None
    return (isinstance(requested, str) and requested not in ("", "2026-07-28")
            and isinstance(data, dict) and data.get("supported") == ["2026-07-28"]
            and data.get("requested", requested) == requested and type(error.get("code")) is int
            and error["code"] == -32022 and isinstance(error.get("message"), str))


def write_marker(path, fields):
    d = Dir.open(True)
    if not d:
        return
    with d:
        raw = encode(dict({"format": FORMAT, "saved": now_ms() // 1000}, **fields))
        if len(raw) <= LIMIT and d.write(os.path.basename(path), raw):
            admit(d, os.path.basename(path))


def save_legacy_marker(path):
    """Remember that this client's probe should get a legacy server's answer. No server text is kept."""
    write_marker(path, {"era": "legacy"})


def save_rejection(path, requested):
    """Remember the revision a modern-only server rejected. The answer is rebuilt locally."""
    write_marker(path, {"era": "modern", "requested": requested})


def invalidate(path):
    d = Dir.open()
    if d:
        with d:
            d.remove(os.path.basename(path))


def merge(old, changes):
    """A record with `changes` (method, result or None for an invalidation, time in ms) applied:
    the newest information about each result wins."""
    if not (isinstance(old, dict) and old.get("format") == FORMAT and "era" not in old):
        old = {}
    def field(k):
        return dict(old[k]) if isinstance(old.get(k), dict) else {}
    results, fetched, invalid = field("results"), field("fetched"), field("invalid")
    for m, r, t in changes:
        times = [x for x in (fetched.get(m), invalid.get(m)) if type(x) is int and x >= 0]
        if t < max(times, default=0):
            continue
        if r is not None:
            results[m], fetched[m] = r, t
            invalid.pop(m, None)
        else:
            results.pop(m, None)
            fetched.pop(m, None)
            invalid[m] = t
    return {"format": FORMAT, "saved": now_ms() // 1000, "results": results, "fetched": fetched, "invalid": invalid}


def commit(path, changes):
    """Merge changes into a record under the directory lock: an older fetch never replaces a newer
    result or invalidation, from this session or another."""
    d = Dir.open(True)
    if not d:
        return False
    with d:
        lock = d.lock(DIR_LOCK, .8) if POSIX else None
        if POSIX and not lock:
            return False
        try:
            name = os.path.basename(path)
            # A record can still be removed without the lock (`discard`): replace only what was read.
            for _ in range(3):
                seen = d.identity(name) if POSIX else False
                raw = d.read(name)
                try:
                    old = decode(raw) if raw is not None else None
                except (ValueError, RecursionError, OverflowError, TypeError):
                    old = None
                out = encode(merge(old, changes))
                if len(out) > LIMIT:
                    return False
                if d.write(name, out, seen):
                    admit(d, name)
                    return True
            return False
        finally:
            if lock:
                lock.close()


def discard(path):
    """Make a record unusable without the directory lock, when an invalidation could not be written:
    it is removed, and the invalidation stays pending until a commit records its ordering."""
    d = Dir.open()
    if d:
        with d:
            d.remove(os.path.basename(path))


CACHE_NAME = re.compile(r"((.*)-([0-9a-f]{16})-([0-9a-f]{64}))(?:\.([0-9]+))?\.json(\.lock)?", re.S)


def ours(f):
    """A cache file name of any generation: (stem, format or None, lock)."""
    m = CACHE_NAME.fullmatch(f)  # the whole name: `$` would also accept a final newline
    return (m.group(1), m.group(5), bool(m.group(6))) if m else None


def sweep(name, ttl, stale=STALE_SECS):
    """Bounded housekeeping: remove files of other cache generations, this server's expired files,
    other servers' files untouched for 30 days, temporary files and lock files without a record
    older than an hour (`stale`; never a lock that is held), then evict the oldest files past
    the directory's ceilings."""
    d = Dir.open()
    if not d:
        return
    with d:
        now = now_ms() // 1000
        mine = cache_prefix(name)
        entries = d.entries()
        records = {n for n, _, _ in entries}
        kept = []
        for n, mtime, size in entries:
            age = max(0, now - mtime)
            found = ours(n)  # records and locks first: a server's label may start with ".sleepy-"
            if not found:
                if TEMPORARY.fullmatch(n) and age > STALE_SECS:
                    d.remove(n)
                continue
            stem, fmt, lock = found
            current = fmt == str(FORMAT)
            if lock:
                # A lock without a record may be a cold start in progress elsewhere: only an old one
                # that nobody holds is reclaimed, unlinked while held so a waiter re-checks the name.
                if (not current or "%s.%s.json" % (stem, fmt) not in records) and age >= stale:
                    held = d.probe(n)
                    if held:
                        d.remove(n)
                        held.close()
                continue
            expired = (ttl > 0 and age >= ttl) if n.startswith(mine) else age >= ABANDONED_SECS
            if not current or expired:
                d.remove(n)
            else:
                kept.append((mtime, size, n))
        trim(d, kept)


def trim(d, kept, keep=None):
    """Remove the oldest records ((mtime, size, name)) until the directory is within its ceilings,
    never `keep`. Lock files are empty and not counted."""
    kept.sort()
    total, count = sum(k[1] for k in kept), len(kept)
    for _, size, n in kept:
        if count <= MAX_FILES and total <= MAX_TOTAL:
            break
        if n != keep and d.remove(n):
            count -= 1
            total -= size


def admit(d, written):
    """The ceilings hold when a record is written, not only at the next session's sweep: the oldest
    other records make room for the one just written, which counts even if the listing missed it."""
    kept = []
    for n, mtime, size in d.entries():
        found = ours(n)
        if found and not found[2] and n != written:
            kept.append((mtime, size, n))
    mine = d.entry(written)
    if mine:
        kept.append((mine[1], mine[2], written))
    trim(d, kept, written)


def forget(names):
    d = Dir.open()
    if not d:
        return
    with d:
        for f, _, _ in d.entries():
            if ours(f) and (not names or any(f.startswith(cache_prefix(n)) for n in names)):
                if f.endswith(".lock"):
                    held = d.probe(f)  # a held lock stays: its owner is still deciding
                    if held:
                        d.remove(f)
                        held.close()
                else:
                    d.remove(f)
    sweep("", 2 ** 64 - 1, 0)  # an explicit forget reclaims every unheld lock without a record


def valid_result(method, result):
    if not isinstance(result, dict) or result.get("resultType", "complete") != "complete":
        return False
    if method in LISTS:
        return isinstance(result.get(LISTS[method][0]), list) and "nextCursor" not in result
    if method == "server/discover":
        return isinstance(result.get("supportedVersions"), list) and isinstance(result.get("capabilities"), dict)
    if method == ACK:
        return isinstance(result.get("notifications"), dict)
    return method == "initialize" and all(
        isinstance(result.get(k), dict) for k in ("serverInfo", "capabilities")
    ) and isinstance(result.get("protocolVersion"), str)


# The supervisor is started only on demand. It owns and reaps the process group even
# if the launcher is killed between starting a wrapper and its first response. It runs from
# this source text (python -c), so deleting or replacing this file mid-session is harmless.
GUARD = r"""
import os, signal, subprocess, sys, time
EOF_GRACE, TERM_GRACE = @EOF@, @TERM@
# Linux keeps the leader unreaped (waitid WNOWAIT) until its group is signalled for the last time:
# a reaped leader's PID, and so its process group ID, may be reused by an unrelated process.
PEEK = sys.platform.startswith("linux") and hasattr(os, "waitid")
stop = []
for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(s, lambda *_: stop.append(1))
at = sys.argv.index("--internal-guard")
parent, argv = int(sys.argv[at + 1]), sys.argv[at + 2:]
if os.getppid() != parent:
    sys.exit(1)
if sys.platform.startswith("linux"):
    try:
        import ctypes
        ctypes.CDLL(None).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
    except Exception:
        pass
try:
    proc = subprocess.Popen(argv, start_new_session=True)
except (OSError, ValueError) as e:
    sys.stderr.write("sleepy-mcp: cannot execute %s: %s\n" % (os.path.basename(argv[0])[:64], e))
    sys.exit(127)
for fd in (0, 1, 2):
    os.close(fd)
def peek(kind, pid):
    try:
        r = os.waitid(kind, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return -1
    return r.si_pid if r else 0
def exited():
    if PEEK:
        return peek(os.P_PID, proc.pid) != 0
    return proc.poll() is not None
def adopted():  # reap exited descendants adopted as a subreaper, never the leader
    for _ in range(64 if PEEK else 0):
        pid = peek(os.P_ALL, 0)
        if pid <= 0 or pid == proc.pid:
            return
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return
def settle(t):
    end = time.monotonic() + t
    while True:
        adopted()
        if exited():
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(.01)
def group(sig):
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass
orphaned = ended = False
while not stop:
    if os.getppid() != parent:
        orphaned = True
        break
    adopted()
    if exited():
        ended = True
        break
    time.sleep(.05)
# A dead launcher closed the server's stdin: let it finish like a normal EOF first.
if not ended and not (orphaned and settle(EOF_GRACE)):
    group(signal.SIGTERM)
    settle(TERM_GRACE)
group(signal.SIGKILL)
try:
    proc.wait()
except ChildProcessError:
    pass
end = time.monotonic() + 1
while time.monotonic() < end:  # the group's members, bounded: escaped sessions go to the next reaper
    try:
        if os.waitpid(-1, os.WNOHANG)[0]:
            continue
        os.killpg(proc.pid, 0)
    except OSError:
        break
    time.sleep(.005)
""".replace("@EOF@", repr(EOF_GRACE)).replace("@TERM@", repr(TERM_GRACE))
# The supervisor runs from memory, so replacing this file mid-session cannot break restarts. Its
# source travels in the environment (removed before the server starts), keeping `ps` readable.
GUARD_BOOT = "import os; exec(os.environ.pop('SLEEPY_MCP_GUARD'))"


class ErrLog:
    """Lossy, never-blocking copy of diagnostics to our stderr (1 MiB backlog)."""
    def __init__(self):
        self.buf, self.busy, self.thread = bytearray(), False, None
        self.cv = threading.Condition()

    def put(self, data):
        with self.cv:
            if self.thread is None:
                self.thread = worker(self.run)
            self.buf += data
            if len(self.buf) > 1 << 20:
                del self.buf[:len(self.buf) - (1 << 20)]
            self.cv.notify_all()

    def run(self):
        out = getattr(sys.stderr, "buffer", None)
        while True:
            with self.cv:
                while not self.buf:
                    self.busy = False
                    self.cv.notify_all()
                    self.cv.wait()
                self.busy = True
                chunk = bytes(self.buf[:65536])
                del self.buf[:65536]
            try:
                out.write(chunk)
                out.flush()
            except (AttributeError, OSError, ValueError):
                pass

    def flush(self, timeout):
        end = time.monotonic() + timeout
        with self.cv:
            while (self.buf or self.busy) and time.monotonic() < end:
                self.cv.wait(.01)


ERRLOG = ErrLog()


def windows_job(proc):
    import ctypes as c
    k = c.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = c.c_void_p
    handle = c.c_void_p(k.CreateJobObjectW(None, None))
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, LimitFlags at offset 16.
    data = c.create_string_buffer(144 if c.sizeof(c.c_void_p) == 8 else 112)
    c.c_uint32.from_buffer(data, 16).value = 0x2000  # KILL_ON_JOB_CLOSE
    if handle and k.SetInformationJobObject(handle, 9, data, len(data)) and k.AssignProcessToJobObject(
            handle, c.c_void_p(int(proc._handle))):
        return lambda: k.CloseHandle(handle)
    if handle:
        k.CloseHandle(handle)
    return lambda: subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                  capture_output=True, timeout=3) if proc.poll() is None else None


class Budget:
    """Bytes of input frames read but not yet handled, shared by all readers. Readers wait for room,
    so a fast peer cannot queue frames faster than the event loop retires them."""
    def __init__(self, limit):
        self.limit, self.used, self.cv = limit, 0, threading.Condition()

    def take(self, n):
        with self.cv:
            while self.used and self.used + n > self.limit and not terminated:
                self.cv.wait(.05)
            self.used += n

    def give(self, n):
        with self.cv:
            self.used -= n
            self.cv.notify_all()


INFLIGHT = Budget(INFLIGHT_MAX)


def encode_frame(obj):
    """One message, or None when it would not fit a frame. Each message derives from one input frame
    of at most LIMIT bytes; batch replies are assembled from members encoded one at a time."""
    data = encode(obj)
    return data if len(data) <= LIMIT else None


def worker(target, *args):
    t = threading.Thread(target=target, args=args, daemon=True)
    t.start()
    return t


HOST_AHEAD = 4096  # host frames read ahead of the event loop, so its EOF is seen while output is backed up


class Ahead:
    """The host's frames go through this read-ahead queue and a forwarder; a server's go straight to
    the event loop, so a server that floods it waits for the loop. Bytes stay bounded by INFLIGHT."""
    def __init__(self, events):
        self.events, self.items, self.done = events, collections.deque(), False
        self.cv = threading.Condition()
        worker(self.forward)

    def put(self, item):
        with self.cv:
            while len(self.items) >= HOST_AHEAD and not self.done:
                self.cv.wait()
            if self.done:
                return False
            self.items.append(item)
            self.cv.notify_all()
            return True

    def end(self):
        with self.cv:
            self.done = True
            self.cv.notify_all()

    def forward(self):
        while True:
            with self.cv:
                while not self.items and not self.done:
                    self.cv.wait()
                if not self.items:
                    return
                item = self.items.popleft()
                self.cv.notify_all()
            self.events.put(item)


def read_frames(stream, events, generation):
    global client_eof
    end = "eof"
    sink = events if generation else Ahead(events)
    try:
        while True:
            raw = stream.readline(LIMIT + 1)
            if not raw:
                return
            if len(raw) > LIMIT:
                end = "oversize"
                return
            raw = raw.strip()
            if raw:
                INFLIGHT.take(len(raw))
                sink.put((generation, "message", raw))
    except OSError:
        pass
    finally:
        if not generation:
            client_eof = True
        sink.put((generation, end, None))
        if generation:
            stream.close()
        else:
            sink.end()


class Writer:
    """FIFO writer thread over a raw descriptor, with a complete-write loop. It never blocks the event
    loop: a reader that falls behind puts the queue under pressure, and the loop stops admitting work
    (but keeps deadlines, input EOF, its parent and signals running) until it drains. Past the hard
    ceilings the writer fails. `owner` is closed once the queue is written (a server's stdin)."""
    def __init__(self, fd, owner=None):
        self.fd, self.owner = fd, owner
        self.items, self.size, self.closed, self.failed = collections.deque(), 0, False, False
        self.progress = time.monotonic()
        self.cv = threading.Condition()
        self.thread = worker(self.write)

    def send(self, data):
        """Queue one encoded message (a newline is added). Never waits; past a ceiling it fails."""
        data += b"\n"
        with self.cv:
            if self.failed or self.closed:
                return
            # `size` includes the item being written, so an empty deque is not an empty writer.
            if len(self.items) >= MAX_PENDING or (self.size and self.size + len(data) > LIMIT * 2):
                self.failed = True
                return
            if not self.size:  # idle until now: a backlog, if one develops, starts here
                self.progress = time.monotonic()
            self.size += len(data)
            self.items.append(data)
            self.cv.notify_all()

    def pressured(self):
        with self.cv:
            return len(self.items) >= SOFT_ITEMS or self.size >= SOFT_BYTES

    def stalled(self, limit):
        """Under pressure with no write progress for `limit` since the backlog began. A reader that
        drained everything and then sat idle is never stalled."""
        return self.pressured() and time.monotonic() - self.progress >= limit

    def write(self):
        try:
            while True:
                with self.cv:
                    while not self.items and not self.closed:
                        self.cv.wait()
                    if not self.items:
                        return
                    data = self.items.popleft()
                view = memoryview(data)
                while view:
                    try:  # in pieces, so a reader that is slow but reading shows progress
                        view = view[os.write(self.fd, view[:PIECE]):]
                        self.progress = time.monotonic()
                    except BlockingIOError:  # a descriptor the host made non-blocking
                        time.sleep(.01)
                self.progress = time.monotonic()
                with self.cv:
                    self.size -= len(data)
                    self.cv.notify_all()
        except (OSError, ValueError):
            with self.cv:
                self.failed = self.closed = True
                self.items.clear()
                self.size = 0
                self.cv.notify_all()
        finally:
            if self.owner is not None:
                try:
                    self.owner.close()
                except OSError:
                    pass

    def close(self):
        with self.cv:
            self.closed = True
            self.cv.notify_all()


CONTROL = re.compile(rb"[\x00-\x08\x0a-\x1f\x7f]|\xc2[\x80-\x9f]")
CONTROL_KEEP_NL = re.compile(rb"[\x00-\x08\x0b-\x1f\x7f]|\xc2[\x80-\x9f]")


def visible(m):
    c = m.group()
    return b"\\u%04x" % c[1] if len(c) == 2 else b"\\x%02x" % c[0]


def escape(data, newline=False):
    """Control characters as visible escapes (\\x1b, \\u0085), so diagnostics cannot drive a
    terminal or a log viewer. Tabs are kept, and newlines when `newline`."""
    return (CONTROL_KEEP_NL if newline else CONTROL).sub(visible, data)


def printable(text):
    """Text for one line of human-facing output."""
    return escape(str(text).encode("utf-8", "surrogateescape")).decode("utf-8", "replace")


def bounded(text, limit):
    return text[:limit] + "…" if len(text) > limit else text


def label(name):
    """A configured name in human-facing output: escaped and at most 64 characters."""
    return bounded(printable(name), 64)


def incomplete(data):
    """How many bytes at the end of data begin a UTF-8 sequence that is not complete yet. A pipe read
    can end inside one; escaping it there would miss a control character split across reads."""
    for k in range(1, min(len(data), 3) + 1):
        c = data[-k]
        if c & 0xc0 != 0x80:
            need = 2 if 0xc2 <= c <= 0xdf else 3 if 0xe0 <= c <= 0xef else 4 if 0xf0 <= c <= 0xf4 else 1
            return k if need > k else 0
    return 0


def drain(stream, tail):
    held = b""
    try:
        while True:
            chunk = stream.read1(8192)
            if not chunk:
                return
            # An unfinished UTF-8 sequence waits for the rest of it, so that it is escaped whole.
            held += chunk
            ready = len(held) - incomplete(held)
            if ready:
                ERRLOG.put(escape(held[:ready], True))
            held = held[ready:]
            tail[:] = (tail + chunk)[-2048:]
    except OSError:
        pass
    finally:
        if held:
            ERRLOG.put(escape(held, True))
        stream.close()


PEEK = sys.platform.startswith("linux") and hasattr(os, "waitid")


def exited(proc):
    """Has our child exited? On Linux it stays unreaped (waitid WNOWAIT): its PID, and so its process
    group's ID, cannot be reused before the group is signalled for the last time."""
    if proc.returncode is not None:
        return True
    if PEEK:
        try:
            return os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
        except ChildProcessError:
            return True
    return proc.poll() is not None


# Degraded supervision: a shell that stops the server's group once the launcher dies (its stdin,
# whose only writer the launcher holds, reaches EOF). A normal stop tells it "done" instead.
WATCHDOG = ('read -r done; [ -n "$done" ] && exit 0; sleep "$2"; '
            'kill -s TERM -- "-$1" 2>/dev/null || exit 0; sleep "$3"; '
            'kill -s KILL -- "-$1" 2>/dev/null; exit 0')
WARNED = []


class Upstream:
    def __init__(self, argv, spec, cwd, events, generation):
        env = dict(os.environ, **spec.get("env", {}))
        if child_path(spec) is not None:
            env["PATH"] = child_path(spec)
        def spawn(cmd, extra=None):
            return subprocess.Popen(cmd, cwd=cwd, env=dict(env, **(extra or {})), stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=POSIX)
        self.watchdog, self.ended, self.checked = None, False, time.monotonic()
        if POSIX:
            try:
                if os.environ.get("SLEEPY_MCP_TEST_FAULT") == "guard-spawn":
                    raise OSError("test fault: supervisor spawn")
                self.proc = spawn([sys.executable, "-I", "-S", "-c", GUARD_BOOT, os.path.realpath(__file__),
                                   "--internal-guard", str(os.getpid())] + argv, {"SLEEPY_MCP_GUARD": GUARD})
            except OSError:
                # Never silently unsupervised: the server runs in its own process group, the launcher
                # finishes that group when the leader exits, and a watchdog stops it if the launcher dies.
                self.proc = spawn(argv)
                try:
                    self.watchdog = subprocess.Popen(
                        ["/bin/sh", "-c", WATCHDOG, "sleepy-mcp-watchdog", str(self.proc.pid),
                         str(math.ceil(EOF_GRACE)), str(math.ceil(TERM_GRACE))],
                        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        start_new_session=True)
                except OSError:
                    try:
                        os.killpg(self.proc.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    self.proc.wait()
                    raise
                if not WARNED:
                    WARNED.append(1)
                    ERRLOG.put(b"sleepy-mcp: the process supervisor could not start; "
                               b"a watchdog stops the server if this launcher dies\n")
        else:
            if argv[0].lower().endswith((".cmd", ".bat")) and any(re.search(r'[&|<>^%!"()\r\n]', x) for x in argv[1:]):
                raise ValueError("unsafe batch arguments")
            self.proc = spawn(argv)
        self.cleanup = None if POSIX else windows_job(self.proc)
        self.tail = bytearray()
        self.writer = Writer(self.proc.stdin.fileno(), self.proc.stdin)
        self.reader = worker(read_frames, self.proc.stdout, events, generation)
        self.stderr = worker(drain, self.proc.stderr, self.tail)

    def poll(self):
        """From the event loop: a leader that exited while a descendant still holds its pipes would
        otherwise go unnoticed. Finish its group now, as the supervisor does."""
        now = time.monotonic()
        if self.ended or not POSIX or now - self.checked < .1:
            return
        self.checked = now
        if exited(self.proc):
            self.ended = True
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                pass

    def stop(self, failed=False):
        """Begin the stop sequence: return the stderr tail now, finish in a reaper thread."""
        self.writer.close()  # stdin EOF once queued messages are written
        if failed or (exited(self.proc) if POSIX else self.proc.poll() is not None):
            self.stderr.join(.2)  # a failure's diagnostics may still be in the pipe
        tail = escape(bytes(self.tail), True).decode("utf-8", "replace").strip()[-600:]
        return tail, worker(self.reap)

    def settle(self, limit):
        end = time.monotonic() + limit
        while not exited(self.proc):
            if time.monotonic() >= end:
                return False
            time.sleep(.01)
        return True

    def reap(self):
        def signal_group(sig):
            try:
                os.killpg(self.proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
        if POSIX:
            # The child leads its own group: the supervisor alone, or the server when unsupervised.
            if not self.settle(EOF_GRACE):
                signal_group(signal.SIGTERM)
                self.settle(TERM_GRACE + 1)
            signal_group(signal.SIGKILL)  # unconditional: on Linux the leader is still unreaped
            self.proc.wait()
            if self.watchdog:
                try:
                    self.watchdog.stdin.write(b"done\n")
                    self.watchdog.stdin.close()
                except OSError:
                    pass
                self.watchdog.wait()
            return
        try:
            self.proc.wait(EOF_GRACE)
        except subprocess.TimeoutExpired:
            pass
        if self.cleanup:
            self.cleanup()
        try:
            self.proc.wait(TERM_GRACE + 1)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


def error(code, text):
    return {"error": {"code": code, "message": text}}


def is_id(value):
    return type(value) in (int, str, float) or isinstance(value, Decimal)


def params(m):
    return m["params"] if isinstance(m.get("params"), dict) else {}


def plain_list_params(m):
    """A listing without a cursor or other parameters. A progress token does not change the answer.
    Any other _meta member may select an account or a view, which the legacy key cannot see."""
    p = m.get("params")
    return p is None or (isinstance(p, dict) and all(
        k == "_meta" and (v is None or (isinstance(v, dict) and all(x == "progressToken" for x in v)))
        for k, v in p.items()))


REVERSE_SECS = 600  # how long the host may take to answer a server's request when calls are unbounded
# Restart backoff: from the second consecutive start that fails before the server answered anything,
# wait 1, 2, 4 ... seconds (at most this many) before launching it again.
BACKOFF_MAX_SECS = 30


def same_id(a, b):
    """Request IDs compared by value: strings exactly, numbers by exact decimal value."""
    return is_id(a) and is_id(b) and (type(a) is str) == (type(b) is str) and a == b


def listen_id(uid):
    """Upstream listens use their own string IDs, so a server's request IDs can never be mistaken
    for one (on stdio a server's notifications/cancelled ends a listen; a 2025-era server's
    cancels its own request)."""
    return "sleepy-listen-%d" % uid


def listen_uid(wire):
    """The listen behind an upstream id: only the exact string listen_id generates (no leading zero,
    at most 19 digits checked before conversion), so "sleepy-listen-01" is not listen 1."""
    if type(wire) is not str or not wire.startswith("sleepy-listen-"):
        return None
    digits = wire[14:]
    if not 1 <= len(digits) <= 19 or digits[0] == "0" or not (digits.isascii() and digits.isdigit()):
        return None
    uid = int(digits)
    return uid if uid < 2 ** 64 and listen_id(uid) == wire else None


def modern(m):
    meta = params(m).get("_meta")
    return isinstance(meta, dict) and isinstance(meta.get(VERSION_KEY), str)


def request(i, method, p):
    return {"jsonrpc": "2.0", "id": i, "method": method, "params": p}


def legacy_answer():
    """Answer to a versioned probe that a legacy server left unanswered."""
    return {"code": -32601, "message": "Method not found"}


def not_started():
    """Answer to a host's opening versioned probe when the server failed to start before answering
    anything: its era is unknown. The legacy code makes a discover-first host send initialize, whose
    failure it reports with the message. When both fail with other errors, Codex reports only
    "discover and legacy initialize both failed". Nothing about the era is recorded."""
    return {"code": -32601, "message": "MCP server did not start (initialize reports why)"}


def modern_profile(meta):
    """The context of a 2026-07-28 request: its whole _meta except a progress token and
    clientInfo.version (hosts update daily). A server may select an account or a view with any other
    member, so each distinct value is cached apart. Only its hash is ever stored."""
    out = {k: v for k, v in meta.items() if k != "progressToken"}
    info = out.get("io.modelcontextprotocol/clientInfo")
    if isinstance(info, dict):
        out["io.modelcontextprotocol/clientInfo"] = {k: v for k, v in info.items() if k != "version"}
    return out


def rejected(requested):
    """The rejection replayed from a marker, rebuilt without any server text."""
    return {"code": -32022, "message": "Unsupported protocol version",
            "data": {"supported": ["2026-07-28"], "requested": requested}}


def fingerprint(method, result):
    """What a host was served for a request, to compare with a later live answer."""
    return digest(result.get(LISTS[method][0]) if method in LISTS else result)


def sensitive(method):
    """Results that name what an account can reach."""
    return method in ("resources/list", "resources/templates/list")


def persistable(method, result):
    """Resource listings are reused across sessions only when the server marks them public with a
    positive lifetime."""
    ttl = result.get("ttlMs") if isinstance(result, dict) else None
    return not sensitive(method) or (result.get("cacheScope") == "public" and type(ttl) is int and ttl > 0)


def served(result, remaining_ms):
    """A cached 2026-era result as served to a host: sleepy-mcp's freshness, never beyond what is left
    of the entry's own validity, and the server's scope. A private result stays private, so a host that
    shares its own cache never shares this one."""
    return dict(result, ttlMs=min(SERVED_TTL_MS, remaining_ms),
                cacheScope="public" if result.get("cacheScope") == "public" else "private")


def honored(want, caps):
    """The listen filter a server honors, derived from its discovery capabilities as the TypeScript
    SDK does: a change type needs listChanged, resource updates need resources.subscribe."""
    def cap(name):
        c = caps.get(name) if isinstance(caps, dict) else None
        return c if isinstance(c, dict) else {}
    out = {}
    for key, name in (("toolsListChanged", "tools"), ("promptsListChanged", "prompts"),
                      ("resourcesListChanged", "resources")):
        if want.get(key) is True and cap(name).get("listChanged") is True:
            out[key] = True
    uris = want.get("resourceSubscriptions")
    if isinstance(uris, list) and uris and cap("resources").get("subscribe") is True:
        out["resourceSubscriptions"] = uris
    return out


def change_key(method):
    """The listen filter key announcing a change to this listing."""
    return {"tools": "toolsListChanged", "prompts": "promptsListChanged"}.get(LISTS[method][1], "resourcesListChanged")


class Group:
    """The answers of one batch, encoded, until the last arrives. Each member reserves, when the batch
    is admitted, the exact size of the short error that would replace its answer, so the reply
    (brackets, commas and newline included) always fits one frame. Answers and reservations count
    against the session."""
    def __init__(self, session):
        self.count, self.answers, self.bytes, self.reserved, self.session = 0, [], 0, 0, session

    def admit(self, ident):
        """One member that will be answered, with this id."""
        r = too_large_len(ident)
        self.count += 1
        self.reserved += r
        self.session[0] += r

    def admissible(self):
        """Whether even an all-error reply fits a frame and the session's budget."""
        return self.frame() <= LIMIT and self.session[0] <= SESSION_BATCH_BUDGET

    def frame(self, extra=0):
        """The reply's size: brackets, answers, reservations, commas and the newline."""
        return 2 + self.count + self.bytes + self.reserved + extra

    def room(self, r):
        """The longest answer that fits for a member whose reservation is r."""
        return min(LIMIT - (self.frame() - r), SESSION_BATCH_BUDGET - (self.session[0] - r))

    def add(self, data, r):
        r = min(r, self.reserved)
        self.bytes += len(data)
        self.reserved -= r
        self.session[0] += len(data) - r
        self.answers.append(data)

    def release(self):
        self.session[0] -= self.bytes + self.reserved
        self.bytes = self.reserved = 0

    def __del__(self):
        self.release()


def too_large_error(ident):
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32603, "message": "Response too large"}}


def too_large(m):
    """The short error that replaces an answer over its output budget."""
    if "method" in m or "id" not in m:
        return None
    return encode(too_large_error(m["id"]))


def too_large_len(ident):
    """Its encoded size; one past a frame when it cannot be encoded at all."""
    data = encode_frame(too_large_error(ident))
    return LIMIT + 1 if data is None else len(data)


def cost(v):
    """Bytes a retained value costs, as encoded."""
    data = encode_frame(v)
    return LIMIT + 1 if data is None else len(data)


def discovering(entry):
    """A client's pre-initialize server/discover, which only exists to learn the server's era."""
    return entry[3] == "client" and entry[0]["method"] == "server/discover"


class Sleepy:
    """Only the event loop mutates session state. Reader events carry a generation."""
    def __init__(self, name, spec, standalone=False):
        self.name, self.spec, self.standalone = name, spec, standalone
        # The executable as last resolved, and when; and the identity of the running process.
        self.ident = identity(spec)
        self.mode, self.resolved, self.spawned = self.ident["mode"], time.monotonic(), None
        # How long results are reused: 0 with --no-cache, or when the script cannot be told.
        self.ttl = 0 if spec.get("no_cache") or not self.ident["reusable"] else spec.get("cache_ttl", 604800)
        self.timeout = spec.get("start_timeout", 120)
        self.events = queue.Queue(8)
        self.out = None if standalone else Writer(sys.stdout.fileno())
        self.batch_bytes = [0]  # encoded batch answers held by this session
        self.up = self.init = self.notice = self.failure = None
        self.cache, self.slot, self.pending, self.reverse, self.reverse_due = {}, None, {}, {}, {}
        self.answered, self.failures, self.retry_at = False, 0, None
        self.previous = {}
        self.waiting, self.wait_size = [], 0
        self.replay = {}
        # 2026-era request contexts seen, by cache slot: {method, params, served, context, used, size}.
        self.modern, self.modern_bytes, self.used = {}, 0, 0
        # Host subscriptions/listen streams: {m, batch, acked, uid, path}. They outlive server
        # processes: parked (acknowledged locally) while it is stopped, reopened on every start.
        self.listens = []
        self.abandoned = {}  # probes the host gave up on, by upstream id: a late answer still teaches
        # Discovery slot of a client that fell back with its probe in flight, or after its probe
        # was answered from a legacy marker (replayed: no new evidence, the marker keeps its time).
        self.fallback, self.replayed = None, False
        # Discovery slots of probes refused as a legacy server would, or left unanswered. They become
        # legacy markers only once a legacy handshake works.
        self.evidence = []
        self.context = None  # the context of the host's latest 2026-era request
        self.legacy_listed = False
        self.generation = self.uid = self.sid = self.starts = 0
        self.invalidated = {}  # last upstream request id at each listing's most recent change
        self.ready = self.idled = False
        self.last = time.monotonic()
        self.saved = False
        self.lock = None
        self.reapers = []
        self.relist = {}  # listings changed by the live server, fetched again once changes settle
        self.relist_modern = {}
        # The host sent a 2026-era request other than discovery: legacy results are not read from the
        # cache for it. The running process has been sent a legacy handshake, or such a request.
        self.modern_seen = self.gen_legacy = self.gen_modern = False
        # Changes not yet persisted: the legacy snapshot's (method -> (result, ms)) and 2026-era
        # slots' (slot -> (method, result, ms)); a result of None is an invalidation.
        self.dirty, self.dirty_modern, self.save_due = {}, {}, None
        self.retries = 0  # failed cache writes in a row; pending changes are retried with backoff
        self.held = self.replay_bytes = 0

    def log(self, message):
        if self.spec.get("verbose") or os.environ.get("SLEEPY_MCP_LOG"):
            ERRLOG.put(("[sleepy-mcp] " + printable(message) + "\n").encode())

    def resolve(self):
        """Resolve the executable again: what the cache is read for while no process runs."""
        self.ident = identity(self.spec)
        self.mode, self.resolved = self.ident["mode"], time.monotonic()

    def read_path(self, slot):
        """Where a slot is read: for the running process, else for the executable as it is now."""
        if self.spawned is None and time.monotonic() - self.resolved >= IDENT_FRESH:
            self.resolve()
        return self.here(slot)

    def here(self, slot):
        """A slot's record for the identity this session last used (the running process's)."""
        return cache_path(self.name, self.spec, self.spawned or self.ident, slot)

    def profile(self, init):
        slot = legacy_slot(init)
        if slot != self.slot:
            self.slot = slot
            self.cache = {} if (self.standalone or self.spec.get("refresh") or not self.ttl
                                or self.modern_seen) else load(self.read_path(slot), self.ttl)

    def modern_slot(self, m):
        """The cache slot of a cacheable 2026-era request: discovery or a plain listing (only _meta),
        or a listen's acknowledgement for its filter. Discovery and listings are remembered for this
        session (bounded, least recently used first out)."""
        method, p = m["method"], params(m)
        rest = {k: v for k, v in p.items() if k != "_meta"}
        if (not self.ttl or not modern(m) or (method != LISTEN and rest)
                or (method not in (LISTEN, "server/discover") and method not in LISTS)):
            return None
        context = modern_profile(p["_meta"])
        slot = digest(["modern", method, context, rest])
        if method == LISTEN:
            return slot
        self.used += 1
        if slot in self.modern:
            self.modern[slot]["used"] = self.used
            return slot
        meta = {k: v for k, v in p["_meta"].items() if k != "progressToken"}
        entry_params = dict(p, _meta=meta)
        data = encode_frame(entry_params)
        size = len(data) - 1 + len(slot) if data else CONTEXT_BYTES
        if size > CONTEXT_BYTES // 16:
            return None  # an outsized context is never cached
        while self.modern and (len(self.modern) >= MAX_CONTEXTS or self.modern_bytes + size > CONTEXT_BYTES):
            old = min(self.modern, key=lambda k: self.modern[k]["used"])
            self.modern_bytes -= self.modern.pop(old)["size"]
            self.relist_modern.pop(old, None)
        self.modern_bytes += size
        self.modern[slot] = {"method": method, "params": entry_params, "served": None,
                             "context": context, "used": self.used, "size": size}
        return slot

    def caching(self):
        return not self.standalone and not self.spec.get("refresh") and bool(self.ttl)

    def modern_hit(self, m):
        """A cached discovery decision or listing, served without the server."""
        opening = not self.uid and not self.modern and not self.listens
        slot = self.modern_slot(m)
        if not slot:
            return None
        path = self.read_path(slot)
        if opening and m["method"] == "server/discover" and self.init is None and legacy_marker(path, self.ttl):
            self.fallback, self.replayed = path, True
            return {"error": legacy_answer()}
        entry = load_entry(path, self.ttl)
        hit = entry[0].get(m["method"]) if entry else None
        if hit is None or slot not in self.modern:
            return None
        self.modern[slot]["served"] = fingerprint(m["method"], hit)
        return {"result": served(hit, entry[1])}

    def late_probe(self, path, m):
        """A late probe proves modern support, but the host used the legacy catalog.
        Remember the choice only for this profile, once the host has actually listed."""
        info = params(m)["_meta"].get("io.modelcontextprotocol/clientInfo")
        client = (self.init or {}).get("clientInfo")
        if (isinstance(info, dict) and isinstance(info.get("name"), str)
                and isinstance(client, dict) and client.get("name") == info["name"]):
            self.fallback, self.replayed = path, False
            self.remember_fallback()

    def remember_fallback(self):
        """Save the marker for a live fallback. A marker that answered this session's probe is not
        saved again: its lifetime runs from the discovery evidence it was saved for."""
        if self.fallback and self.legacy_listed and not self.replayed:
            save_legacy_marker(self.fallback)
            self.log("remembering client fallback after late discovery")

    def cached_ack(self, listen):
        """The filter to acknowledge for a listen without the server: the server's own answer to
        this filter from an earlier run, else derived from its cached discovery capabilities."""
        p = params(listen["m"])
        if (not self.caching() or not isinstance(p.get("notifications"), dict) or not listen["slot"]
                or self.init is not None):
            return None
        ack = load(self.read_path(listen["slot"]), self.ttl).get(ACK)
        if ack is not None:
            return ack["notifications"]
        slot = self.modern_slot({"method": "server/discover", "params": {"_meta": p["_meta"]}})
        found = load(self.read_path(slot), self.ttl).get("server/discover") if slot else None
        return honored(p["notifications"], found["capabilities"]) if found else None

    def ack(self, listen, notifications):
        self.send(False, {"jsonrpc": "2.0", "method": ACK, "params": {
            "notifications": notifications, "_meta": {SUB_ID: listen["m"]["id"]}}})

    def listen(self, m, batch):
        """A host's listen never starts or pins the server. While it is stopped, a known filter is
        acknowledged locally and parked; otherwise (a cold cache) the server is needed."""
        data = encode_frame(m)
        size = len(data) - 1 if data else HELD_BYTES + 1
        if len(self.listens) >= MAX_PENDING or self.held + size > HELD_BYTES:
            return self.fail(m, batch, "Too many pending requests")
        self.held += size
        entry = {"m": m, "batch": batch, "acked": None, "uid": None, "opened": None, "slot": self.modern_slot(m),
                 "size": size}
        if not self.up:
            notifications = self.cached_ack(entry)
            if notifications is not None and self.held + cost(notifications) <= HELD_BYTES:
                self.ack(entry, notifications)
                entry["size"] += cost(notifications)
                self.held += cost(notifications)
                entry["acked"] = notifications
                self.listens.append(entry)
                return
        self.listens.append(entry)
        if not self.up:
            self.start()
        elif self.ready:
            self.open_listens()

    def open_listens(self):
        """Open every parked listen on the running server, with the host's own params."""
        for entry in self.listens:
            if entry["uid"] is None:
                # Never an id a server's outstanding request holds: its cancellation would be ambiguous.
                self.uid += 1
                while any(same_id(v[0]["id"], listen_id(self.uid)) for v in self.reverse.values()):
                    self.uid += 1
                entry["uid"], entry["opened"] = self.uid, time.monotonic()
                self.send(True, dict(entry["m"], id=listen_id(self.uid)))

    def on_ready(self):
        """The server is ready. Parked listens open first, like replayed subscriptions, so the
        server has the host's streams before its waiting calls. Then what this session's host was
        served from the cache is fetched again, so a difference reaches the host and the next
        session."""
        self.open_listens()
        self.flush_waiting()
        # Never with an earlier context's metadata: the host may have switched accounts since.
        for entry in [e for e in self.modern.values() if e["served"] is not None and e["context"] == self.context]:
            self.forward(request(0, entry["method"], entry["params"]), None, "refresh")

    def announce(self, slot, result):
        """A listing fetched after a start differs from what the host was served: tell the host on
        each of its streams that asked for that change."""
        entry = self.modern.get(slot)
        if not entry or entry["served"] is None:
            return
        old, entry["served"] = entry["served"], None
        if entry["method"] not in LISTS:
            return
        _, cap = LISTS[entry["method"]]
        if old == fingerprint(entry["method"], result):
            return
        change = change_key(entry["method"])
        for listen in self.listens:
            if isinstance(listen["acked"], dict) and listen["acked"].get(change) is True:
                self.send(False, {"jsonrpc": "2.0", "method": "notifications/%s/list_changed" % cap,
                                  "params": {"_meta": {SUB_ID: listen["m"]["id"]}}})

    def mark(self, method, result, t):
        """Note a change to the legacy snapshot: a result fetched by a request sent at t, or an
        invalidation learned at t. Resource listings stay in memory only: no legacy result says
        whether it is specific to an account."""
        if not self.ttl or (result is not None and sensitive(method)):
            return
        if method not in self.dirty or self.dirty[method][1] <= t:
            self.dirty[method] = (result, t)

    def mark_modern(self, slot, method, result, t):
        if self.ttl and (slot not in self.dirty_modern or self.dirty_modern[slot][2] <= t):
            self.dirty_modern[slot] = (method, result, t)

    def flush(self):
        """Persist noted changes. Results are saved only while the executable is still the one the
        process was started from; invalidations always are."""
        self.save_due = None
        if not self.dirty and not self.dirty_modern:
            return
        dirty, modern_changes = self.dirty, self.dirty_modern
        self.dirty, self.dirty_modern = {}, {}
        ident = self.spawned or self.ident
        results = any(r is not None for r, _ in dirty.values()) or any(
            r is not None for _, r, _ in modern_changes.values())
        same = not results or (self.spawned is not None and identity(self.spec) == self.spawned)
        if not same:
            self.log("the server's executable changed since it started; its results are not saved")
        # Changes whose write failed: kept for a retry. A failed invalidation first makes the record
        # unusable, so a stale entry is never served while its ordering is unknown.
        failed = []
        if self.slot:
            changes = [(m, r, t) for m, (r, t) in sorted(dirty.items()) if r is None or same]
            if changes:
                path = cache_path(self.name, self.spec, ident, self.slot)
                ok = commit(path, changes)
                if any(r is not None for _, r, _ in changes):
                    self.saved = ok
                if not ok:
                    self.log("cache unavailable")
                    if any(r is None for _, r, _ in changes):
                        discard(path)
                    failed += [(None, m, r, t) for m, r, t in changes]
        for slot, (m, r, t) in sorted(modern_changes.items()):
            if r is None or same:
                path = cache_path(self.name, self.spec, ident, slot)
                if not commit(path, [(m, r, t)]):
                    if r is None:
                        discard(path)
                    failed.append((slot, m, r, t))
        if not failed:
            self.retries = 0
            return
        self.retries += 1
        if self.retries > 5:
            return self.log("cache unavailable; pending changes dropped")
        for slot, m, r, t in failed:
            if slot is None:
                self.mark(m, r, t)
            else:
                self.mark_modern(slot, m, r, t)
        self.save_due = time.monotonic() + (1 << (self.retries - 1))

    def send(self, upstream, msg, batch=None):
        """Write one message, or add an answer to its batch and write the batch once complete. An answer
        over its budget becomes a short error."""
        # A frame, its newline included, is at most LIMIT bytes.
        if batch is not None:
            r = too_large_len(msg.get("id"))
            data = encode_frame(msg)
            if data is None or len(data) > batch.room(r):
                data = too_large(msg)
                if data is None:
                    return
            batch.add(data, r)
            if len(batch.answers) < batch.count:
                return
            data = b"[" + b",".join(batch.answers) + b"]"
            batch.answers = []
            batch.release()
            if len(data) >= LIMIT:  # unreachable by the reservations; never more than a frame regardless
                self.log("dropped a batch reply larger than a frame")
                data = encode(too_large_error(None))
        else:
            data = encode_frame(msg)
            if data is None or len(data) >= LIMIT:
                data = too_large(msg)
            if data is None or len(data) >= LIMIT:
                return self.log("dropped a message larger than a frame")
        writer = (self.up.writer if self.up else None) if upstream else self.out
        if writer:
            writer.send(data)

    def answer(self, m, batch, body):
        if "id" in m:
            if self.standalone and "error" in body:
                self.failure = body["error"]["message"]
            self.send(False, dict(body, jsonrpc="2.0", id=m["id"]), batch)

    def fail(self, m, batch, why):
        body = error(-32000, why)
        if m.get("method") == "tools/call":
            result = {"isError": True, "content": [{"type": "text", "text": why}]}
            if modern(m):
                result["resultType"] = "complete"
            body = {"result": result}
        self.answer(m, batch, body)

    def unlock(self):
        if self.lock:
            self.lock.close()
            self.lock = None

    def unstarted(self, m, batch, why, opening):
        """A request that a failed start leaves unanswered. opening: no handshake or other 2026-era
        traffic yet in this host session, and the server answered nothing."""
        if opening and m.get("method") == "server/discover" and modern(m):
            return self.answer(m, batch, {"error": not_started()})
        self.fail(m, batch, why)

    def stop(self, reason=None):
        opening = bool(reason) and not self.standalone and self.init is None and not self.modern_seen \
            and not self.answered
        self.flush()
        self.spawned = None
        self.unlock()
        if not self.ttl:  # --no-cache: nothing outlives the server, in memory either
            self.cache, self.previous = {}, {}
        self.relist.clear()
        self.relist_modern.clear()
        self.abandoned.clear()
        for entry in self.listens:
            entry["uid"] = entry["opened"] = None  # parked again; reopened by the next start
        if any(v[3] == "init" for v in self.pending.values()) or any(m["method"] == "initialize" for m, _ in self.waiting):
            self.init = None
        tail = ""
        if self.up:
            tail, reaper = self.up.stop(bool(reason))
            self.reapers.append(reaper)
            if self.answered:
                self.failures, self.retry_at = 0, None
            elif reason:
                self.failed_start()
        self.up = None
        self.ready = False
        self.held -= sum(cost(v[0]["id"]) for v in self.reverse.values())
        self.reverse.clear()
        self.reverse_due.clear()
        self.log("upstream stopped")
        if reason:
            # Fixed text: no configured name or server output reaches the model unless asked.
            why = "MCP server " + reason
            if tail and self.spec.get("stderr_tail"):
                why += ": " + tail
            elif tail:
                why += " (its stderr is in the client's MCP server log; --stderr-tail adds it here)"
            if self.standalone:
                self.failure = why
            for m, batch, _, kind, *_ in self.pending.values():
                if kind in ("init", "client"):
                    self.unstarted(m, batch, why, opening)
            for m, batch in self.waiting:
                self.unstarted(m, batch, why, opening)
            # A listen still waiting for its first acknowledgement needed this start.
            for entry in [e for e in self.listens if e["acked"] is None]:
                self.held -= entry["size"]
                self.fail(entry["m"], entry["batch"], why)
            self.listens = [e for e in self.listens if e["acked"] is not None]
        self.held -= sum(v[7] for v in self.pending.values())
        self.pending.clear()
        self.waiting.clear()
        self.wait_size = 0

    def reap(self):
        """Never overlap a restarted server with its predecessor (locks, ports, profiles)."""
        for reaper in self.reapers:
            reaper.join()
        self.reapers = []

    def failed_start(self):
        """A start failed before the server answered anything: back off from the second in a row."""
        self.failures += 1
        if self.failures >= 2:
            self.retry_at = time.monotonic() + min(2 ** min(self.failures - 2, 5), BACKOFF_MAX_SECS)

    def start(self, handshake=None):
        self.reap()
        self.generation += 1
        self.gen_legacy = self.gen_modern = False
        self.answered = False
        # The identity is captured before the process starts: a replacement after this point is seen
        # when its results would be saved.
        self.resolve()
        if self.retry_at is not None and time.monotonic() < self.retry_at:
            self.stop("keeps failing to start; sleepy-mcp waits a few seconds before the next attempt")
            return
        if self.mode == "missing":
            self.stop("is not installed on this machine (command not found)")
            return
        self.log("starting upstream (" + self.mode + ")")
        try:
            self.up = Upstream(self.ident["argv"], self.spec, self.ident["cwd"], self.events, self.generation)
            self.spawned = self.ident
        except (OSError, ValueError):
            self.failed_start()
            self.stop("cannot launch command (check executable, shebang, permissions and cwd)")
            return
        if self.init is None:
            self.ready = True
            self.on_ready()
        else:
            m, batch = handshake or (request(0, "initialize", self.init), None)
            self.forward(m, batch, "init" if handshake else "restart")

    def forward(self, m, batch=None, kind="client"):
        if "id" not in m:
            self.send(True, m)
            return
        self.uid += 1
        timeout = self.timeout if kind != "client" or m["method"] == "server/discover" else self.spec.get("call_timeout", 0)
        if m["method"] == LISTEN:
            timeout = 0
        deadline = time.monotonic() + timeout if timeout else float("inf")
        data = encode_frame(dict(m, id=self.uid))
        if data is None:
            return self.fail(m, batch, "Request too large")
        # What is held is the request with the host's own id.
        size = len(data) - len(str(self.uid)) + cost(m["id"])
        if m["method"] == "tools/call" and "arguments" in params(m):
            size = cost(dict(m, params={k: v for k, v in params(m).items() if k != "arguments"}))
        if kind != "restart" and self.held + size > HELD_BYTES:
            if kind in ("client", "init"):
                return self.fail(m, batch, "Too many pending requests")
            return self.log("skipped an internal request: too many pending requests")
        if self.up:
            self.up.writer.send(data)
        if m["method"] == "tools/call":
            params(m).pop("arguments", None)  # only needed upstream
        legacy, modern_before = self.gen_legacy, self.gen_modern
        if m["method"] == "initialize":
            self.gen_legacy = True
        elif modern(m) and m["method"] != "server/discover":
            self.gen_modern = True
        self.held += size
        # When it was sent (ms), and what this process had accepted before it: its answer may depend
        # on a legacy handshake or a 2026-era request other than discovery.
        self.pending[self.uid] = (m, batch, deadline, kind, now_ms(), legacy, modern_before, size)

    def take_pending(self, uid):
        entry = self.pending.pop(uid, None)
        if entry:
            self.held -= entry[7]
        return entry

    def flush_waiting(self):
        for m, batch in self.waiting:
            self.forward(m, batch)
        self.waiting.clear()
        self.wait_size = 0

    def initialized(self, result, sent, mixed):
        self.ready = True
        if self.starts and not self.spec.get("stateless"):
            why = "stopped after idle and was restarted" if self.idled else "exited and was restarted"
            self.notice = "[sleepy-mcp] The MCP server %s. In-memory state was reset." % why
        self.idled = False
        self.starts += 1
        self.send(True, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        for m in self.replay.values():
            self.forward(m, None, "replay")
        self.previous = self.cache
        self.cache = {"initialize": result}
        if not mixed:
            self.mark("initialize", result, sent)
        for method, (_, cap) in LISTS.items():
            if cap not in result["capabilities"]:
                self.mark(method, None, sent)  # a listing the server no longer offers is not served
        self.flush()
        self.on_ready()
        for method, (_, cap) in LISTS.items():
            if cap in result["capabilities"]:
                self.forward(request(0, method, {}), None, "refresh")

    def cancel(self, m, upstream):
        rid = params(m).get("requestId")
        if not is_id(rid):
            return
        if not upstream:
            for entry in self.listens:
                if same_id(entry["m"]["id"], rid):  # the host ends its stream: upstream too, if open there
                    self.listens.remove(entry)
                    self.held -= entry["size"]
                    if entry["uid"] is not None:
                        self.send(True, dict(m, params=dict(params(m), requestId=listen_id(entry["uid"]))))
                    self.cancel_batch(entry["m"], entry["batch"], False)
                    return
        if upstream:
            # On stdio a server ends a subscription stream by cancelling its listen request.
            entry = self.listen_of(rid)
            if entry:
                self.listens.remove(entry)
                self.held -= entry["size"]
                self.send(False, dict(m, params=dict(params(m), requestId=entry["m"]["id"])))
                self.cancel_batch(entry["m"], entry["batch"], False)
                return
        table = self.reverse if upstream else self.pending
        for key, entry in list(table.items()):
            if same_id(entry[0]["id"], rid) and (upstream or (entry[3] == "client" and entry[0]["method"] != "server/discover")):
                if upstream:
                    self.take_reverse(key)  # a 2025-era server cancels its own request
                else:
                    self.take_pending(key)
                # The notification goes to the other peer; the batch back to the canceller, its sender.
                self.send(not upstream, dict(m, params=dict(params(m), requestId=key)))
                self.cancel_batch(entry[0], entry[1], upstream)
                return
        if not upstream:
            for i, (req, batch) in enumerate(self.waiting):
                if same_id(req.get("id"), rid):
                    self.waiting.pop(i)
                    self.wait_size -= len(encode(req))
                    self.cancel_batch(req, batch, False)
                    return

    def cancel_batch(self, req, batch, upstream):
        if batch:
            self.send(upstream, dict(error(-32800, "Cancelled"), jsonrpc="2.0", id=req["id"]), batch)

    def listen_of(self, wire):
        """The host listen open upstream under this id."""
        uid = listen_uid(wire)
        return None if uid is None else next((e for e in self.listens if e["uid"] == uid), None)

    def take_reverse(self, sid):
        self.reverse_due.pop(sid, None)
        entry = self.reverse.pop(sid, None)
        if entry:
            self.held -= cost(entry[0]["id"])
        return entry

    def refuse(self, m, batch, code, why):
        """Answer a server's request that is not relayed (a notification needs nothing)."""
        if "id" in m:
            self.send(True, dict(error(code, why), jsonrpc="2.0", id=m["id"]), batch)

    def expire(self, now):
        """Reverse requests the host left unanswered, and listens the server never acknowledged,
        end with an error instead of holding a batch, a stream or the server's idle stop."""
        for sid in [k for k, due in self.reverse_due.items() if now >= due]:
            m, batch = self.take_reverse(sid)
            self.send(False, {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": sid}})
            self.refuse(m, batch, -32001, "Request timed out")
        limit = max(self.timeout, 1)
        for entry in [e for e in self.listens if e["acked"] is None and e["opened"] is not None
                      and now - e["opened"] >= limit]:
            self.listens.remove(entry)
            self.held -= entry["size"]
            self.send(True, {"jsonrpc": "2.0", "method": "notifications/cancelled",
                             "params": {"requestId": listen_id(entry["uid"])}})
            self.answer(entry["m"], entry["batch"], error(-32001, "Subscription not acknowledged in time"))

    def abandon_probes(self):
        """Drop discovery requests the client moved past; its own probe still gets an answer. An
        unanswered probe is evidence of a legacy server if the legacy handshake works."""
        for uid in [k for k, v in self.pending.items() if discovering(v)]:
            m, batch, _, kind, sent, legacy, _, _ = self.take_pending(uid)
            self.abandoned[uid] = (m, sent, legacy)
            slot = self.modern_slot(m)
            if slot:
                self.evidence.append(self.here(slot))
            self.answer(m, batch, error(-32601, "Method not found"))

    def legacy_confirmed(self):
        """A legacy handshake worked (live or cached) after this session's probes were refused or
        ignored: answer those clients' probes locally for a while."""
        for path in self.evidence:
            if self.ttl:
                save_legacy_marker(path)
        self.evidence = []

    def client(self, m, batch):
        method, cid, p = m["method"], m.get("id"), params(m)
        if cid is None:
            if method == "notifications/cancelled":
                self.cancel(m, False)
            elif not self.up and method in ("notifications/roots/list_changed", "notifications/progress"):
                pass  # a fresh process asks for roots itself and has no request to report on
            elif method not in ("initialize", "notifications/initialized", "ping") and (self.up or self.init):
                self.enqueue(m, None)
            return
        if any(same_id(v[0]["id"], cid) and v[3] in ("client", "init") for v in self.pending.values()) or any(
                same_id(v.get("id"), cid) for v, _ in self.waiting) or any(same_id(e["m"]["id"], cid) for e in self.listens):
            return self.answer(m, batch, error(-32600, "Duplicate outstanding request id"))
        if method == "initialize":
            if self.init is not None or any(v[3] == "init" for v in self.pending.values()):
                return self.answer(m, batch, error(-32600, "Already initialized or busy"))
            if not isinstance(p.get("protocolVersion"), str):
                return self.answer(m, batch, error(-32602, "Missing protocolVersion"))
            # Keep init unset so a subsequent modern call does not retry a legacy handshake.
            if self.caching() and not self.up and not self.uid and not self.modern and not self.listens:
                requested = rejection(self.read_path(rejection_slot(p)), self.ttl)
                if requested is not None and requested == p["protocolVersion"]:
                    return self.answer(m, batch, {"error": rejected(requested)})
            self.init = p
            self.profile(p)
            # After 2026-era traffic the legacy snapshot is not used: a live server saw that traffic.
            if (not self.standalone and not self.spec.get("refresh") and self.ttl and not self.modern_seen
                    and method not in self.cache):
                path = self.read_path(self.slot)
                self.lock = cold_lock(path)
                self.cache = load(path, self.ttl)
            if method in self.cache and not self.modern_seen:
                if self.up and all(discovering(v) for v in self.pending.values()) and all(
                        e["acked"] is not None for e in self.listens):
                    self.abandon_probes()  # a process started only for an abandoned probe
                    self.stop()
                self.legacy_confirmed()
                self.unlock()
                return self.answer(m, batch, {"result": self.cache[method]})
            if self.up:
                self.ready = False
                return self.forward(m, batch, "init")  # same process as the probe
            self.waiting.append((m, batch))
            self.start((m, batch))
            if self.up:
                self.waiting.clear()
            return
        if "params" in m and m["params"] is not None and not isinstance(m["params"], (list, dict)):
            return self.answer(m, batch, error(-32602, "Invalid params"))
        if method == "ping" and not modern(m):
            return self.answer(m, batch, {"result": {}})
        uri = p.get("uri")
        if method == "resources/subscribe" and isinstance(uri, str) and uri not in self.replay:
            subscriptions = sum(1 for k in self.replay if k is not None)
            # The whole request is what a replay keeps.
            if subscriptions >= MAX_SUBSCRIPTIONS or self.replay_bytes + cost(m) > REPLAY_BYTES:
                return self.answer(m, batch, error(-32000, "Too many resource subscriptions"))
        if method == LISTEN and batch is not None:
            # In any era: a stream never completes, and would hold its batch's answers forever.
            return self.answer(m, batch, error(-32600, "subscriptions/listen cannot be part of a batch"))
        if modern(m):  # a 2026-era request: the host keeps the era it chose
            self.context = modern_profile(p["_meta"])
            if method != "server/discover":
                self.modern_seen = True
            if method == LISTEN:
                return self.listen(m, batch)
            # After a legacy handshake 2026-era entries are not used: a live server saw it.
            if not self.up and self.caching() and self.init is None:
                hit = self.modern_hit(m)
                if hit is not None:
                    return self.answer(m, batch, hit)
        elif self.init is None:
            return self.answer(m, batch, error(-32601, "Method not found: " + method))
        elif not self.up and not self.modern_seen and plain_list_params(m) and method in self.cache:
            return self.answer(m, batch, {"result": self.cache[method]})
        self.enqueue(m, batch)

    def enqueue(self, m, batch):
        if len(self.pending) + len(self.waiting) >= MAX_PENDING:
            return self.fail(m, batch, "Too many pending requests")
        if self.ready:
            return self.forward(m, batch)
        size = len(encode(m))
        if self.wait_size + size > LIMIT:
            return self.fail(m, batch, "Startup queue full")
        self.wait_size += size
        self.waiting.append((m, batch))
        if not self.up:
            self.start()

    def server(self, m, batch):
        method = m["method"]
        meta = params(m).get("_meta")
        if isinstance(meta, dict) and SUB_ID in meta:
            entry = self.listen_of(meta[SUB_ID])
            if not entry:
                return self.refuse(m, batch, -32602, "Unknown subscription")  # it may complete a batch
            if method == ACK:
                notifications = params(m).get("notifications")
                if entry["slot"] and isinstance(notifications, dict) and not self.gen_legacy:
                    self.mark_modern(entry["slot"], ACK, {"notifications": notifications}, now_ms())
                    self.flush()
                if entry["acked"] is not None:  # the host was acknowledged while the server was stopped
                    return self.refuse(m, batch, -32600, "Already acknowledged")
                notifications = notifications if isinstance(notifications, dict) else {}
                extra = cost(notifications)  # kept while the stream lives: it counts like the request
                if self.held + extra > HELD_BYTES:
                    self.listens.remove(entry)
                    self.held -= entry["size"]
                    if entry["uid"] is not None:
                        self.send(True, {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {
                            "requestId": listen_id(entry["uid"]), "reason": "too many pending requests"}})
                    return self.fail(entry["m"], entry["batch"], "Too many pending requests")
                entry["size"] += extra
                self.held += extra
                entry["acked"] = notifications
            meta[SUB_ID] = entry["m"]["id"]
        if "id" in m:
            # One origin's IDs are unique while outstanding, and never an open listen's.
            if any(same_id(v[0]["id"], m["id"]) for v in self.reverse.values()) or any(
                    e["uid"] is not None and same_id(listen_id(e["uid"]), m["id"]) for e in self.listens):
                return self.refuse(m, batch, -32600, "Duplicate outstanding request id")
            size = cost(m["id"])
            if not self.standalone and method != "ping" and self.held + size > HELD_BYTES:
                return self.refuse(m, batch, -32000, "Too many pending requests")
            if self.standalone or method == "ping" or len(self.reverse) >= MAX_PENDING:
                body = {"result": {}} if method == "ping" else error(-32601, "Client unavailable")
                self.send(True, dict(body, jsonrpc="2.0", id=m["id"]), batch)
            else:
                self.sid += 1
                sid = "sleepy-%s" % self.sid
                self.held += size  # the server's id, kept until the host answers
                self.reverse[sid] = ({"id": m["id"]}, batch)
                self.reverse_due[sid] = time.monotonic() + (self.spec.get("call_timeout") or REVERSE_SECS)
                self.send(False, dict(m, id=sid))
        elif method == "notifications/cancelled":
            self.cancel(m, True)
        else:
            if method in ("notifications/tools/list_changed", "notifications/resources/list_changed",
                          "notifications/prompts/list_changed"):
                due, t = time.monotonic() + RELIST, now_ms()
                for key, (_, cap) in LISTS.items():
                    if cap == method.split("/")[1]:
                        self.invalidated[key] = self.uid
                        self.cache.pop(key, None)
                        self.mark(key, None, t)
                        self.previous.pop(key, None)  # announced by the server: nothing to synthesize
                        self.relist[key] = due  # in-flight results are stale
                        for slot, entry in self.modern.items():
                            if key == entry["method"]:
                                self.mark_modern(slot, key, None, t)
                                entry["served"] = None  # the host hears it from the server
                                self.relist_modern[slot] = due
                if self.save_due is None:
                    self.save_due = due  # coalesced: a burst of notifications is one write
            self.send(False, m)

    def response(self, msg, upstream):
        self.answered = self.answered or upstream
        uid = msg["id"]
        if not upstream:
            entry = self.take_reverse(uid) if type(uid) is str else None
            if entry:
                self.send(True, dict(msg, id=entry[0]["id"]), entry[1])
            return
        listen = self.listen_of(uid)
        if listen:  # the server ended (or refused) a stream: the host learns it under its own id
            self.listens.remove(listen)
            self.held -= listen["size"]
            result = msg.get("result")
            if isinstance(result, dict) and isinstance(result.get("_meta"), dict) and result["_meta"].get(SUB_ID) == uid:
                result["_meta"][SUB_ID] = listen["m"]["id"]
            return self.answer(listen["m"], listen["batch"], msg)
        if not is_id(uid) or type(uid) is str or not 0 <= uid < 9e15 or uid != int(uid):
            return  # our upstream ids are integers; a peer may echo 7 exactly, as 7.0
        probe = self.abandoned.pop(int(uid), None)
        if probe:  # the host gave up on this probe, but a late discovery result is still worth keeping
            m, sent, legacy = probe
            slot = None if self.standalone or legacy else self.modern_slot(m)
            if slot and "error" not in msg and valid_result("server/discover", msg.get("result")):
                self.mark_modern(slot, "server/discover", msg["result"], sent)
                self.flush()
                if uid == 1:
                    self.late_probe(self.here(slot), m)
            return
        entry = self.take_pending(int(uid))
        if not entry:
            return
        m, batch, _, kind, sent, legacy, mixed, _ = entry
        method, result = m["method"], msg.get("result")
        if method == "server/discover" and kind == "client" and modern(m) and legacy_probe_error(msg.get("error")):
            slot = self.modern_slot(m)
            if slot:
                self.evidence.append(self.here(slot))
        if kind in ("init", "restart"):
            path = self.here(rejection_slot(params(m)))
            if not valid_result("initialize", result):
                if self.ttl:  # it stopped accepting the legacy handshake: probe again next time
                    version = params(m).get("protocolVersion")
                    # Dual-era servers may reject initialize after other modern traffic.
                    if uid == 1 and kind == "init" and modern_only(msg.get("error"), version):
                        save_rejection(path, version)
                    else:
                        invalidate(path)
                    for marker_path in ([self.fallback] if self.fallback else []) + self.evidence:
                        if legacy_marker(marker_path, self.ttl):
                            invalidate(marker_path)
                    self.fallback, self.evidence = None, []
                    self.mark("initialize", None, now_ms())  # no stale snapshot outlives a failed handshake
                if kind == "init":
                    self.answer(m, batch, msg if "error" in msg else error(-32000, "Invalid initialize result"))
                    self.init = None
                self.stop("failed initialize")
                return
            if self.ttl and os.path.exists(path):
                invalidate(path)
            # A refused or unanswered probe plus a working legacy handshake identifies a legacy server
            # (2026-07-28 stdio backward compatibility), unless its answer still arrives.
            self.abandon_probes()
            self.legacy_confirmed()
            if kind == "init":
                self.answer(m, batch, {"result": result})
            self.initialized(result, sent, mixed)
            return
        p = params(m)
        fresh = uid > self.invalidated.get(method, 0)  # only a change to this listing makes it stale
        ok = "error" not in msg and valid_result(method, result)
        if modern(m):
            # Reused on sleepy-mcp's own policy, whatever ttlMs or cacheScope the server set (resource
            # listings: only public ones with a lifetime). A refused, incomplete or private answer makes
            # the slot unusable. Nothing is kept from a process that had accepted a legacy handshake
            # first. The host gets the live answer as sent.
            slot = None if legacy else self.modern_slot(m)
            if slot:
                if ok and fresh and persistable(method, result):
                    self.mark_modern(slot, method, result, sent)
                elif not ok or not persistable(method, result):
                    self.mark_modern(slot, method, None, now_ms())
                self.flush()
                if ok and fresh:
                    if (uid == 1 and method == "server/discover"
                            and any(e[3] == "init" for e in self.pending.values())):
                        self.late_probe(self.here(slot), m)
                    if kind == "refresh":
                        self.announce(slot, result)
        elif self.init is not None and method in LISTS and plain_list_params(m):
            if ok and fresh:
                old = self.cache.get(method)
                self.cache[method] = result
                if not mixed:
                    self.mark(method, result, sent)
                if kind == "refresh" and old is None:
                    key, cap = LISTS[method]
                    previous = self.previous.get(method)
                    info = self.cache["initialize"]["capabilities"].get(cap)
                    if (previous and encode(previous[key], True) != encode(result[key], True)
                            and isinstance(info, dict) and info.get("listChanged") is True):
                        self.send(False, {"jsonrpc": "2.0", "method": "notifications/%s/list_changed" % cap})
            elif not ok:
                self.cache.pop(method, None)
                self.mark(method, None, now_ms())
            self.flush()
            if ok and kind == "client" and self.saved and not self.legacy_listed and method in self.cache:
                self.legacy_listed = True
                self.remember_fallback()
        if "error" not in msg:
            uri = p.get("uri")
            # Replayed requests are kept whole, and counted whole.
            if method == "logging/setLevel":
                old = self.replay.pop(None, None)
                if old is not None:
                    self.replay_bytes -= cost(old)
                if self.replay_bytes + cost(m) <= REPLAY_BYTES:
                    self.replay_bytes += cost(m)
                    self.replay[None] = m
            if isinstance(uri, str):
                if method == "resources/subscribe" and uri not in self.replay:
                    subscriptions = sum(1 for k in self.replay if k is not None)
                    if subscriptions < MAX_SUBSCRIPTIONS and self.replay_bytes + cost(m) <= REPLAY_BYTES:
                        self.replay_bytes += cost(m)
                        self.replay[uri] = m
                    else:
                        self.log("subscription not kept for replay: too many")
                if method == "resources/unsubscribe":
                    old = self.replay.pop(uri, None)
                    if old is not None:
                        self.replay_bytes -= cost(old)
            # Only a successful legacy-era result: a 2026-07-28 request carries no session.
            if (method == "tools/call" and self.notice and not modern(m) and isinstance(result, dict)
                    and result.get("isError") is not True and isinstance(result.get("content"), list)):
                result["content"].append({"type": "text", "text": self.notice})
                self.notice = None
        elif kind == "refresh" and self.standalone and msg["error"]["code"] != -32601:
            self.failure = method + " failed"
        if kind == "client":
            self.answer(m, batch, msg)

    def unanswered(self, m, legacy):
        """A request ended without an answer (a deadline): its cache slot is no longer trusted."""
        if modern(m):
            slot = None if legacy else self.modern_slot(m)
            if slot:
                self.mark_modern(slot, m["method"], None, now_ms())
        elif self.init is not None and m["method"] in LISTS and plain_list_params(m):
            self.cache.pop(m["method"], None)
            self.mark(m["method"], None, now_ms())
        self.flush()

    def frame(self, raw, upstream):
        try:
            frame = decode_wire(raw)
            if b"\\u" in raw:
                encode(frame)  # reject lone surrogates
        except (ValueError, RecursionError, OverflowError) as exc:
            # Never leave a waiting peer hanging when the id is still recoverable.
            why = str(exc) if str(exc) in ("frame too large", "JSON too deep", "duplicate or reserved key",
                                           "number too long", "number out of range") \
                else "invalid JSON"
            ident, has_method = scan_id(raw)
            if upstream:
                if ident is not None and not has_method:
                    text = "MCP server sent a reply sleepy-mcp cannot relay (%s)" % why
                    self.response(dict(error(-32603, text), jsonrpc="2.0", id=ident), True)
            else:
                self.send(False, dict(error(-32700, "Parse error"), jsonrpc="2.0", id=ident))
            return
        many = isinstance(frame, list) and bool(frame)
        items = frame if many else [frame]
        if len(items) > MAX_PENDING:
            items, many = [None], False
        batch = Group(self.batch_bytes) if many else None
        actions = []
        for m in items:
            valid = isinstance(m, dict) and m.get("jsonrpc") == "2.0"
            if valid and "method" not in m and ("error" in m or "result" in m):
                if is_id(m.get("id")):
                    err = m.get("error")
                    if "error" in m and ("result" in m or not isinstance(err, dict) or
                                         type(err.get("code")) is not int or not isinstance(err.get("message"), str)):
                        m = dict(error(-32603, "Malformed response"), id=m["id"], jsonrpc="2.0")
                    actions.append(("reply", m))
                continue
            if not valid or not isinstance(m.get("method"), str) or ("id" in m and not is_id(m["id"])):
                if upstream:
                    continue
                m = {"id": None}
            if many and "id" in m:
                batch.admit(m["id"])
            actions.append(("request", m))
        if batch is not None and not batch.admissible():
            # Even a short error for every member would not fit one frame: one error answers all its
            # requests. Responses it carried are still relayed.
            self.send(upstream, dict(error(-32600, "Batch too large"), jsonrpc="2.0", id=None))
            for kind, m in actions:
                if kind == "reply":
                    self.response(m, upstream)
            return
        for kind, m in actions:
            if kind == "reply":
                self.response(m, upstream)
            elif "method" not in m:
                self.answer(m, batch, error(-32600, "Invalid Request"))
            elif upstream:
                if self.up:
                    self.server(m, batch)
            else:
                self.client(m, batch)

    def tick(self):
        if self.lock and not any(v[3] in ("init", "refresh") for v in self.pending.values()):
            self.unlock()
        now = time.monotonic()
        if self.save_due is not None and now >= self.save_due:
            self.flush()
        if not self.up:
            return
        self.up.poll()
        if self.up.writer.failed:
            return self.stop("upstream write failed or queue full")
        self.expire(now)
        for uid, (m, batch, deadline, kind, _, legacy, _, _) in list(self.pending.items()):
            if now < deadline:
                continue
            if kind in ("init", "restart"):
                self.mark("initialize", None, now_ms())
                return self.stop("initialize timed out. Increase --start-timeout for a cold install or run warm")
            self.take_pending(uid)
            self.unanswered(m, legacy)
            if m["method"] != "server/discover":
                self.send(True, {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": uid}})
            if kind == "client":
                self.fail(m, batch, m["method"] + " timed out")
            elif self.standalone:
                self.failure = m["method"] + " timed out"
        for key, due in list(self.relist.items()):
            if now < due:
                continue
            del self.relist[key]
            if not self.ready or self.init is None or not self.ttl:
                continue
            if any(v[3] == "refresh" and v[0]["method"] == key for v in self.pending.values()):
                self.relist[key] = now + RELIST  # that answer will be stale too
                continue
            self.forward(request(0, key, {}), None, "refresh")
        for path, due in list(self.relist_modern.items()):
            if now < due:
                continue
            del self.relist_modern[path]
            entry = self.modern.get(path)
            if not entry or not self.ready or not self.ttl or entry["context"] != self.context:
                continue
            if any(v[3] == "refresh" and v[0]["method"] == entry["method"] and v[0].get("params") == entry["params"]
                   for v in self.pending.values()):
                self.relist_modern[path] = now + RELIST
                continue
            self.forward(request(0, entry["method"], entry["params"]), None, "refresh")
        # A listen is not an open request: it is parked again when the server stops. One still
        # waiting for its first acknowledgement is.
        idle = self.spec.get("idle_stop", 0)
        if idle and self.ready and not self.relist and not self.relist_modern and all(
                e["acked"] is not None for e in self.listens) and not self.pending and not self.reverse and not any(
                k is not None for k in self.replay) and now - self.last >= idle:
            self.idled = True
            self.stop()

    def run(self, profile=WARM):
        parent, limit = os.getppid(), stall()
        if not self.standalone:
            worker(read_frames, sys.stdin.buffer, self.events, 0)
        if not self.ident["reusable"] and not self.spec.get("no_cache"):
            self.log(AMBIGUOUS)
        if self.ttl:  # bounded housekeeping of the cache directory while the first message arrives
            sweep(self.name, self.ttl)
        if self.standalone:
            self.client(request(1, "initialize", profile), None)
        try:
            while not terminated and (self.pending if self.standalone else not self.out.failed):
                if POSIX and parent > 1 and os.getppid() != parent:
                    break
                # While the host is behind, take no new work, but keep deadlines, input EOF, the parent
                # and signals running. A host that stops reading altogether ends the session.
                if self.out and self.out.pressured():
                    if client_eof:
                        break
                    if self.out.stalled(limit):
                        self.log("the client stopped reading its output; ending the session")
                        break
                    time.sleep(.02)
                    self.tick()
                    continue
                try:
                    gen, event, raw = self.events.get(timeout=.05)
                except queue.Empty:
                    self.tick()
                    continue
                if gen and (not self.up or gen != self.generation):
                    if raw is not None:
                        INFLIGHT.give(len(raw))
                    continue
                if event != "message":
                    if not gen:
                        if event == "oversize":
                            self.send(False, dict(error(-32700, "Frame too large"), jsonrpc="2.0", id=None))
                        break
                    self.stop("exited before answering" if event == "eof" else "sent an oversized frame")
                else:
                    self.last = time.monotonic()
                    try:
                        self.frame(raw, bool(gen))
                    finally:
                        INFLIGHT.give(len(raw))
                self.tick()
        finally:
            if self.out:
                self.out.close()
            if self.up:
                self.stop()
            self.flush()
            if self.out:
                self.out.thread.join(.3)
            self.reap()
            ERRLOG.flush(.2)
        return self.failure


NUMERIC = {"idle_stop", "start_timeout", "call_timeout", "cache_ttl"}
FLAGS = {"stateless", "no_cache", "refresh", "verbose", "stderr_tail", "in_place", "help", "version", "json",
         "all", "yes", "dry_run", "no_warm"}
VALUES = NUMERIC | {"name", "config", "launcher", "only", "skip", "cwd", "env", "cache_key_env", "client_init"}


def parse(args):
    pos, o, cmd = [], {}, None
    it = iter(args)
    for a in it:
        if a == "--":
            cmd = list(it)
            if not cmd or not cmd[0]:
                raise ValueError("nothing after '--'")
            break
        if not a.startswith("--"):
            pos.append(a)
            continue
        # The same words and messages as the Rust parser: options are spelled with dashes only.
        word, eq, v = a.partition("=")
        key = word[2:].replace("-", "_") if "_" not in word else ""
        if key in FLAGS:
            if eq:
                raise ValueError("unexpected value")
            o[key] = True
        elif key in VALUES:
            if not eq:
                v = next(it, None)
                if v is None:
                    raise ValueError("%s needs a value" % word)
            if key in NUMERIC:
                v = seconds(v, key == "start_timeout")
            if key == "env":
                k, sep, val = v.partition("=")
                if not k or not sep:
                    raise ValueError("expected --env KEY=VALUE")
                o.setdefault(key, {})[k] = val
            elif key == "cache_key_env":
                if not v or "=" in v:
                    raise ValueError("invalid variable name")
                o.setdefault(key, []).append(v)
            else:
                o[key] = v
        else:
            raise ValueError("unknown option")
    return pos, o, cmd


def stdio(obj):
    return isinstance(obj, dict) and obj.get("type", "stdio") in ("stdio", "local") and not any(
        k in obj for k in ("url", "httpUrl", "serverUrl", "sseUrl", "endpoint"))


def io_text(e):
    """An OSError in plain words, without the error number: what setup, status and the manifest
    messages show. The Rust launcher's io_text gives the same words."""
    if isinstance(e, (FileNotFoundError, NotADirectoryError)):
        return "not found"
    if isinstance(e, PermissionError):
        return "permission denied"
    if isinstance(e, IsADirectoryError):
        return "is a directory"
    return (e.strerror or str(e)).lower()


def missing(path):
    """Whether nothing is at the manifest path (an unreadable one is not missing)."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def manifest_source(o):
    """--config, then SLEEPY_MCP_CONFIG, then the user manifest. The current directory is never
    searched: a checkout must not be able to replace a server."""
    if o.get("config"):
        return o["config"], "--config"
    if os.getenv("SLEEPY_MCP_CONFIG"):
        return os.environ["SLEEPY_MCP_CONFIG"], "SLEEPY_MCP_CONFIG"
    if not USER_HOME:  # the current directory is never a user's home
        raise ValueError(NO_HOME)
    return os.path.join(USER_HOME, ".config/sleepy-mcp/servers.json"), "user"


def manifest(path, o):
    here = os.path.dirname(os.path.realpath(path))
    def expand(x):
        return x.replace("{{LIB}}", LIB).replace("{{HERE}}", here).replace("{{HOME}}", HOME)
    try:
        with open(path, "rb") as f:
            raw = f.read(LIMIT + 1)
    except OSError as e:
        raise ValueError("cannot read the servers manifest %s: %s" % (path, io_text(e))) from None
    data = decode(raw)
    out = {}
    servers = data.get("servers", data.get("mcpServers")) if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        raise ValueError("expected servers or mcpServers")
    for name, s in servers.items():
        if not stdio(s) or not ("run" in s or "command" in s):
            continue
        spec = {}
        if "run" not in s and not isinstance(s.get("args", []), list):
            raise ValueError("invalid args")
        for key in ["run", "fallback"]:
            if key == "fallback" and key not in s:
                continue
            args = s[key] if key in s else [s["command"]] + s.get("args", [])
            if not isinstance(args, list) or not args or not args[0] or not all(isinstance(x, str) for x in args):
                raise ValueError("invalid command")
            spec[key] = [expand(x) for x in args]
        env = s.get("env", {})
        if not isinstance(env, dict) or not all(k and "=" not in k and isinstance(v, str) for k, v in env.items()):
            raise ValueError("invalid env")
        spec["env"] = {k: expand(v) for k, v in env.items()}
        # A manifest's relative paths are relative to the manifest, never to the host's directory.
        spec["strict"], spec["root"] = True, here
        if "cwd" in s:
            if not isinstance(s["cwd"], str):
                raise ValueError("invalid cwd")
            spec["cwd"] = spec["root"] = os.path.realpath(os.path.join(here, expand(s["cwd"])))
        if o.get("cwd"):
            spec["root"] = os.path.realpath(o["cwd"])
        for k in NUMERIC:
            if k + "_sec" in s:
                val = s[k + "_sec"]
                if type(val) is not int or not int(k == "start_timeout") <= val <= 2147483647:
                    raise ValueError("invalid seconds")
                spec[k] = val
        for k in ("stateless", "no_cache"):
            if type(s.get(k, False)) is not bool:
                raise ValueError("invalid boolean")
            spec[k] = s.get(k, False)
        keys = s.get("cache_key_env", [])
        if not isinstance(keys, list) or not all(isinstance(k, str) and k and "=" not in k for k in keys):
            raise ValueError("invalid cache_key_env")
        spec["cache_key_env"] = keys + o.get("cache_key_env", [])
        spec["env"].update(o.get("env", {}))
        out[name] = dict(o, **{k: v for k, v in spec.items() if k not in o or k in ("env", "cache_key_env", "root")})
    return out


KNOWN_LAUNCHERS = ("sleepy-mcp", "sleepy_mcp.py", "sleepy-mcp.exe")
WRAP_NUMBERS = ("--idle-stop", "--start-timeout", "--call-timeout", "--cache-ttl")
WRAP_FLAGS = ("--stateless", "--no-cache", "--refresh", "--verbose", "--stderr-tail")
ENTRY_KEYS = ("command", "url", "httpUrl", "serverUrl", "sseUrl", "endpoint")
SHAPE = ("unrecognized configuration: expected mcpServers, servers, context_servers, "
         "projects, one server entry, or a map or list of server entries")


def env_keys(entry):
    """Every variable a host passes to this entry's server: `env` beside or inside a nested command
    object, and the names it inherits (`env_vars`). A source whose names cannot be known (an env
    file) cannot be keyed: (None, why)."""
    keys = []
    scopes = [entry] + ([entry["command"]] if isinstance(entry.get("command"), dict) else [])
    for scope in scopes:
        for k in ("envFile", "env_file"):
            if k in scope:
                return None, "variables from `%s` cannot join the cache key (list them in `env`)" % k
        names = []
        env = scope.get("env")
        if isinstance(env, dict):
            names += list(env)
        elif env is not None:
            return None, "its `env` is not an object"
        inherited = scope.get("env_vars")
        if isinstance(inherited, list) and all(isinstance(v, str) for v in inherited):
            names += inherited
        elif inherited is not None:
            return None, "its `env_vars` is not a list of names"
        for k in names:
            if k and "=" not in k and k not in keys:
                keys.append(k)
    return keys, None


def wrap_prefix(name, inline, numbers, flags, keys):
    """The launcher options `wrap` writes before `--`, in the order and form it writes them."""
    out = ["--name=" + name] if inline else ["--name", name]
    for opt, n in zip(WRAP_NUMBERS, numbers):
        if n is not None:
            out += [opt, str(n)]
    out += [opt for opt, enabled in zip(WRAP_FLAGS, flags) if enabled]
    for var in keys:
        out += ["--cache-key-env", var]
    return out


def seconds(v, positive):
    """A number of seconds on the command line: decimal digits, at most 2147483647, and positive for
    --start-timeout. `unwrap` applies the same rule to what it takes back."""
    digits = v.lstrip("0") or "0"  # never int() an unbounded string
    if not re.fullmatch("[0-9]+", v) or len(digits) > 10 or int(digits) > 2147483647 or (positive and digits == "0"):
        raise ValueError("invalid seconds")
    return int(digits)


def generated(args, name):
    """A wrapper exactly as `wrap` writes it for entry `name`: (index of its `--`, keyed variables),
    else (None, why). Its values must pass the launcher's own checks, and writing the options it
    read back out must give the same words."""
    def at(i):
        return args[i] if i < len(args) else None
    if at(0) == "--name" and at(1) == name:
        inline, i = False, 2
    elif at(0) == "--name=" + name:
        inline, i = True, 1
    else:
        return None, "its arguments do not start with --name %s" % name
    numbers = [None] * len(WRAP_NUMBERS)
    for n, opt in enumerate(WRAP_NUMBERS):
        if at(i) == opt:
            v = at(i + 1)
            if v is None:
                return None, "%s has no number" % opt
            try:
                numbers[n] = seconds(v, opt == "--start-timeout")
            except ValueError as e:
                return None, "%s %s: %s" % (opt, v, e)
            i += 2
    flags = [False] * len(WRAP_FLAGS)
    for n, opt in enumerate(WRAP_FLAGS):
        if at(i) == opt:
            flags[n] = True
            i += 1
    keys = []
    while at(i) == "--cache-key-env":
        k = at(i + 1)
        if not k or "=" in k:
            return None, "--cache-key-env has no name"
        keys.append(k)
        i += 2
    if at(i) is None:
        return None, "it has no -- separator"
    if at(i) != "--":
        return None, "`%s` is not an option wrap writes" % at(i)
    if not at(i + 1):
        return None, "no command follows --"
    if wrap_prefix(name, inline, numbers, flags, keys) != args[:i]:
        return None, "its options are not written as wrap writes them"
    return i, keys


def compact(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def preview(args):
    """What unwrapping would leave, for a declined entry's preview."""
    if "--" in args:
        i = args.index("--")
        if i + 1 < len(args):
            return "command %s args %s" % (compact(args[i + 1]), compact(args[i + 2:]))
    return "no command"


def survey(o, name, state, note="", launcher="", args=(), env=()):
    """What wrap_one found in an entry, collected in o["survey"] for setup, status and unwrap --all:
    the same decisions wrap makes, recorded before it acts on them. State: wrapped; stale (wrapped,
    but wrap would add --cache-key-env); custom (runs sleepy-mcp, not as wrap writes it);
    unwrapped; remote; or unsupported. `launcher` and `args` are what the entry runs once wrapped;
    `env` the variables the host sets for it, with their values (JSON configs only)."""
    if o.get("survey") is not None:
        o["survey"].append({"name": name, "state": state, "note": note, "launcher": launcher,
                            "args": list(args), "env": list(env)})


def env_values(entry):
    """String values of the variables an entry sets (`env` beside or inside a nested command)."""
    out = []
    for scope in [entry] + ([entry["command"]] if isinstance(entry.get("command"), dict) else []):
        env = scope.get("env")
        if isinstance(env, dict):
            for k, v in env.items():
                if isinstance(v, str) and k and "=" not in k:
                    out = [(have, x) for have, x in out if have != k] + [(k, v)]
    return out


def wrap_one(name, obj, o, launcher, undo, notes):
    """Wrap or unwrap one entry. What cannot be done safely is left unchanged and noted."""
    if not stdio(obj):
        survey(o, name, "remote")
        return
    if (o.get("only") and name not in o["only"].split(",")) or name in o.get("skip", "").split(","):
        return
    found, why = env_keys(obj)  # before descending into a nested command, whose host may read either
    values = env_values(obj) if o.get("survey") is not None else []
    key = "command"
    if isinstance(obj.get("command"), dict):
        key, obj = "path", obj["command"]
    cmd, args = obj.get(key), obj.get("args", [])
    if not isinstance(cmd, str) or not cmd:
        survey(o, name, "unsupported", "its command is not a non-empty string")
        return
    if not isinstance(args, list) or not all(isinstance(x, str) for x in args):
        survey(o, name, "unsupported", "its args are not a list of strings")
        return
    known = os.path.basename(cmd) in KNOWN_LAUNCHERS or cmd == launcher
    if undo:
        if not known:
            survey(o, name, "unwrapped")
            return
        sep, keys = generated(args, name)
        if sep is None:
            note = "not unwrapped: %s, so wrap did not write it (unwrapping would leave %s)" % (keys, preview(args))
            survey(o, name, "custom", note, cmd, args)
            notes.append("%s: %s" % (name, note))
            return
        survey(o, name, "wrapped", "", cmd, args)
        tail = args[sep + 1:]
        obj[key] = tail[0]
        if len(tail) == 1 and args[0] == "--name":
            obj.pop("args", None)
        else:
            obj["args"] = tail[1:]
        return
    keys = list(o.get("cache_key_env", []))
    if found is None:
        survey(o, name, "unsupported", "not wrapped: %s" % why)
        notes.append("%s: not wrapped: %s" % (name, why))
        return
    for k in found:
        if k not in keys:
            keys.append(k)
    if known:
        # Already wrapped: key any variable added since, or say why it cannot be checked.
        sep, have = generated(args, name)
        if sep is None:
            note = "already runs sleepy-mcp, but not as wrap writes it (%s); left unchanged" % have
            survey(o, name, "custom", note, cmd, args)
            notes.append("%s: %s" % (name, note))
            return
        missing = [k for k in keys if k not in have]
        if not missing:
            survey(o, name, "wrapped", "", cmd, args)
            return
        added = []
        for k in missing:
            added += ["--cache-key-env", k]
        following = args[:sep] + added + args[sep:]
        survey(o, name, "stale", "missing --cache-key-env for %s" % ", ".join(missing), cmd, following)
        obj["args"] = following
        if o.get("survey") is None:
            print("sleepy-mcp: " + printable("%s: added --cache-key-env for %s" % (name, ", ".join(missing))),
                  file=sys.stderr)
        return
    # Inline name distinguishes an originally empty args array from an absent key. The client
    # passes `env` to the launcher's environment, outside the cache key: key on each configured
    # variable, so editing it (a toolset, a token) refreshes the cache.
    prefix = wrap_prefix(name, "args" in obj and not args,
                         [o.get(opt[2:].replace("-", "_")) for opt in WRAP_NUMBERS],
                         [bool(o.get(opt[2:].replace("-", "_"))) for opt in WRAP_FLAGS], keys)
    wrapped = prefix + ["--", cmd] + args
    survey(o, name, "unwrapped", "", launcher, wrapped, values)
    obj[key], obj["args"] = launcher, wrapped


def server_shaped(v):
    return isinstance(v, dict) and any(k in v for k in ENTRY_KEYS)


def wrap_launcher(o):
    """The program a wrapped entry runs: --launcher; else a `sleepy-mcp` on PATH that is this script
    through links (a package manager's stable path rather than a versioned one behind it); else this
    script. Mirrors wrap::launcher."""
    if o.get("launcher"):
        return o["launcher"]
    me = os.path.realpath(__file__)
    for d in os.environ.get("PATH", "").split(os.pathsep) if os.environ.get("PATH") else []:
        if not os.path.isabs(d):
            continue
        p = os.path.join(d, "sleepy-mcp.exe" if os.name == "nt" else "sleepy-mcp")
        try:
            st = os.stat(p)
        except (OSError, ValueError):
            continue
        if stat.S_ISREG(st.st_mode) and (not POSIX or st.st_mode & 0o111) and os.path.realpath(p) == me:
            return p
    return me


def transform(data, o, undo, notes):
    launcher = wrap_launcher(o)
    default = o.get("name", "server")

    def single(obj):
        n = obj.get("name")
        wrap_one(n if isinstance(n, str) and n else default, obj, o, launcher, undo, notes)

    def group(obj):
        if not isinstance(obj, dict):
            return False
        seen = False
        for k in ("mcpServers", "servers", "context_servers"):
            if isinstance(obj.get(k), dict):
                seen = True
                for n, v in obj[k].items():
                    wrap_one(n, v, o, launcher, undo, notes)
        return seen
    if isinstance(data, list):
        if not all(server_shaped(v) for v in data):
            raise ValueError(SHAPE)
        for obj in data:
            single(obj)
    elif isinstance(data, dict):
        found = group(data)
        if isinstance(data.get("projects"), dict):
            for p in data["projects"].values():
                group(p)
            found = True
        if not found:
            if "command" in data:
                single(data)
            else:
                # A bare map only when every value is a server entry: never an unrelated object
                # that happens to have a command.
                if not all(server_shaped(v) for v in data.values()):
                    raise ValueError(SHAPE)
                for n, obj in data.items():
                    wrap_one(n, obj, o, launcher, undo, notes)
    else:
        raise ValueError(SHAPE)


# Codex TOML: every line is classified structurally (headers and keys are parsed as TOML keys,
# dotted or quoted); anything that could define a server, its command or its environment in a form
# this editor does not understand is refused instead of being round-tripped or silently skipped.
UNSUPPORTED = "unsupported TOML syntax (use simple [mcp_servers.NAME] tables and single-line JSON strings/arrays)"


def uncomment(line):
    quote, escaped = None, False
    for i, c in enumerate(line):
        if escaped:
            escaped = False
        elif quote == '"' and c == "\\":
            escaped = True
        elif quote == c:
            quote = None
        elif not quote:
            if c == "#":
                return line[:i]
            if c in ("'", '"'):
                quote = c
    return line


def unquoted(s, sep):
    """Offsets of `sep` outside quoted strings."""
    quote, escaped, at = None, False, []
    for i, c in enumerate(s):
        if escaped:
            escaped = False
        elif quote:
            if quote == '"' and c == "\\":
                escaped = True
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c == sep:
            at.append(i)
    return at


def toml_key(k):
    """A bare, basic-string or literal-string TOML key, else None."""
    k = k.strip()
    if k.startswith('"'):
        try:
            v = decode(k.encode())
        except ValueError:
            return None
        return v if isinstance(v, str) else None
    if len(k) >= 2 and k[0] == k[-1] == "'":
        return k[1:-1] if "'" not in k[1:-1] else None
    return k if re.fullmatch("[a-zA-Z0-9_-]+", k) else None


def dotted(k):
    """The parts of a dotted key such as `mcp_servers . "a.b" .env`, else None."""
    parts, start = [], 0
    for i in unquoted(k, ".") + [len(k)]:
        part = toml_key(k[start:i])
        if part is None:
            return None
        parts.append(part)
        start = i + 1
    return parts


def assignment(code):
    """A `key = value` line: (the key's parts, the value as written), else None."""
    eq = unquoted(code, "=")
    if not eq:
        return None
    key = dotted(code[:eq[0]])
    return None if key is None else (key, code[eq[0] + 1:])


def depth(code):
    """Brackets opened minus closed outside strings: a multi-line value continues while > 0."""
    return (len(unquoted(code, "[")) + len(unquoted(code, "{"))
            - len(unquoted(code, "]")) - len(unquoted(code, "}")))


def inline_pairs(v):
    """Keys and raw values of a single-line inline table such as { A = "1", "B" = 'x,y' }; a dotted
    key: None."""
    v = v.strip()
    if not (v.startswith("{") and v.endswith("}")):
        return None
    inner, parts, quote, escaped, level, start = v[1:-1], [], None, False, 0, 0
    for i, c in enumerate(inner):
        if escaped:
            escaped = False
        elif quote:
            if quote == '"' and c == "\\":
                escaped = True
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c in "{[":
            level += 1
        elif c in "}]":
            level -= 1
        elif c == "," and level == 0:
            parts.append(inner[start:i])
            start = i + 1
    parts.append(inner[start:])
    pairs = []
    for part in parts:
        if part.strip():
            eq = unquoted(part, "=")
            key = toml_key(part[:eq[0]]) if eq else None
            if key is None:
                return None
            pairs.append((key, part[eq[0] + 1:]))
    return pairs


def toml_string(raw):
    """A single-line TOML string: a literal '...', or a basic "..." read as JSON (a TOML-only form such
    as \\e, \\UXXXXXXXX or a raw tab gives None, as does any other kind of value)."""
    v = raw.strip()
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1] if "'" not in v[1:-1] else None
    if not v.startswith('"'):
        return None
    try:
        v = decode(v.encode())
    except (ValueError, RecursionError):
        return None
    return v if isinstance(v, str) else None


def toml_value(v):
    """Codex (toml_edit) style ["a", "b"], so an unwrap restores the bytes."""
    if isinstance(v, list):
        return "[" + ", ".join(compact(x) for x in v) + "]"
    return compact(v)


def codex_table(lines, start, end, name, env_table, o, undo, notes):
    """One [mcp_servers.NAME] table's lines (each a single-line `key = value`, checked when
    classifying), with its [mcp_servers.NAME.env] keys and raw values."""
    obj, spans, env = {}, {}, list(env_table)
    for i in range(start, end):
        code = uncomment(lines[i])
        if not code.strip():
            continue
        parsed = assignment(code)
        if parsed is None or len(parsed[0]) != 1:
            raise ValueError(UNSUPPORTED)
        (key,), raw = parsed
        if key in ("url", "httpUrl", "sseUrl", "serverUrl", "endpoint"):
            wrap_one(name, {"url": True}, o, wrap_launcher(o), undo, notes)  # reported to a survey only
            return
        if key == "env":
            pairs = inline_pairs(raw)
            if pairs is None:
                raise ValueError(UNSUPPORTED)
            env += pairs
        elif key == "env_vars":
            try:
                v = decode(raw.strip().encode())
            except ValueError:
                v = None
            if not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
                raise ValueError("%s: env_vars must be a list of names" % name)
            obj["env_vars"] = v
        elif key in ("env_file", "envFile"):
            obj[key] = raw.strip()
        elif key in ("command", "args", "type"):
            v = raw.strip()
            a = len(code) - len(raw.lstrip())
            if key in spans:
                raise ValueError(UNSUPPORTED)
            spans[key] = i, a, a + len(v)
            try:
                obj[key] = decode(v.encode())
            except ValueError:
                raise ValueError(UNSUPPORTED) from None
    if env:
        # wrap needs only the names. setup's server check also passes the values, as the host would:
        # TOML strings are read, and anything else stays None, which the check leaves out.
        obj["env"] = {}
        for k, raw in env:
            obj["env"][k] = toml_string(raw)
    before = encode(obj)
    wrap_one(name, obj, o, wrap_launcher(o), undo, notes)
    if encode(obj) == before:
        return
    for key in ("command", "args"):
        if key in spans:
            i, a, b = spans[key]
            lines[i] = lines[i][:a] + toml_value(obj[key]) + lines[i][b:] if key in obj else ""
        elif key == "args":
            i = spans["command"][0]
            eol = "\r\n" if lines[i].endswith("\r\n") else "\n"
            if not lines[i].endswith("\n"):
                lines[i] += "\n"
            lines[i] += "args = " + toml_value(obj[key]) + eol


def codex(raw, o, undo, notes):
    try:
        text = raw.decode()
    except UnicodeDecodeError:
        raise ValueError(UNSUPPORTED) from None
    if '"""' in text or "'''" in text:
        raise ValueError(UNSUPPORTED)
    pieces = text.split("\n")
    lines = [p + "\n" for p in pieces[:-1]] + ([pieces[-1]] if pieces[-1] else [])
    # Classify every line first: [mcp_servers.NAME.env] may follow NAME's own table.
    env, tables, seen, scope, opened = {}, [], set(), ("root",), 0
    for i, line in enumerate(lines):
        code = uncomment(line)
        mcp = scope[0] not in ("root", "other")
        if opened > 0:
            # Continuation of a multi-line value: only outside the server tables.
            if mcp:
                raise ValueError(UNSUPPORTED)
            opened += depth(code)
            if opened < 0:
                raise ValueError(UNSUPPORTED)
            continue
        t = code.strip()
        if not t:
            continue
        if t.startswith("["):
            array = t.startswith("[[")
            if array:
                inner = t[2:-2] if t.endswith("]]") and len(t) >= 4 else None
            else:
                inner = t[1:-1] if t.endswith("]") and len(t) >= 2 else None
            parts = dotted(inner) if inner is not None else None
            if parts is None:
                raise ValueError(UNSUPPORTED)
            if tables and scope == ("server", tables[-1][2]):
                tables[-1][1] = i
            rest = parts[1:]
            if parts[0] != "mcp_servers":
                scope = ("other",)
            elif array:
                raise ValueError(UNSUPPORTED)
            elif not rest:
                scope = ("servers",)
            elif len(rest) == 1:
                n = rest[0]
                if not n or n in seen:
                    raise ValueError(UNSUPPORTED)
                seen.add(n)
                tables.append([i + 1, len(lines), n])
                scope = ("server", n)
            elif rest[1] == "env":
                if len(rest) > 2:
                    raise ValueError(UNSUPPORTED)
                scope = ("env", rest[0])
            else:
                scope = ("other",)
            continue
        parsed = assignment(code)
        if parsed is None:
            raise ValueError(UNSUPPORTED)
        key, value = parsed
        if scope[0] == "root" and key[0] == "mcp_servers" or scope[0] == "servers" \
                or scope[0] == "server" and len(key) > 1 or scope[0] == "env" and len(key) > 1:
            raise ValueError(UNSUPPORTED)
        if scope[0] == "env":
            env.setdefault(scope[1], []).append((key[0], value))
        opened = depth(value)
        if opened < 0 or (opened > 0 and scope[0] not in ("root", "other")):
            raise ValueError(UNSUPPORTED)
    if opened or not seen:
        raise ValueError(UNSUPPORTED)
    for start, end, name in tables:
        codex_table(lines, start, end, name, env.get(name, []), o, undo, notes)
    return "".join(lines).encode()


def pretty(obj, level=0):
    """json.dumps(indent=2) for a document holding Decimal numbers, which encode keeps exact."""
    pad, end = b"\n" + b"  " * (level + 1), b"\n" + b"  " * level
    if isinstance(obj, dict) and obj:
        return b"{" + b",".join(pad + encode(k) + b": " + pretty(v, level + 1) for k, v in obj.items()) + end + b"}"
    if isinstance(obj, list) and obj:
        return b"[" + b",".join(pad + pretty(v, level + 1) for v in obj) + end + b"]"
    return encode(obj)


def produce(raw, toml, o, undo, notes):
    """The edited document, or the input unchanged."""
    if toml:
        out = codex(raw, o, undo, notes)
    else:
        data = decode(raw)
        before = encode(data)
        transform(data, o, undo, notes)
        if before == encode(data):
            return raw
        try:
            out = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()
        except TypeError:  # a Decimal: indented the same way, the number kept exact
            out = pretty(data) + b"\n"
    # The result must still be readable: within the size limit every reader enforces, and (for
    # JSON) accepted by this launcher's own parser.
    if len(out) > LIMIT:
        raise ValueError("the result would exceed the config size limit; nothing written")
    if not toml:
        try:
            decode(out)
        except ValueError:
            raise ValueError("the result would not be readable again; nothing written")
    return out


def read_fd(fd):
    chunks, size = [], 0
    while size <= LIMIT:
        chunk = os.read(fd, min(1 << 20, LIMIT + 1 - size))
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    if size > LIMIT:
        raise ValueError("config too large")
    return b"".join(chunks)


def read_pinned(d, name):
    """Read the real file through its directory handle, with what identifies this version of it:
    device, inode, size, modification and change times, mode and owner."""
    fd = d.openat(name, os.O_RDONLY)
    try:
        st = os.fstat(fd)
        if POSIX:
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("not a regular file")
            if st.st_nlink > 1:
                raise ValueError("has other hard links, which replacing it would split; edit it by hand")
        rev = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_mode,
               st.st_uid, st.st_gid) if POSIX else None
        return read_fd(fd), rev
    finally:
        os.close(fd)


def write_fd(fd, raw):
    view = memoryview(raw)
    while view:
        view = view[os.write(fd, view):]


def backup(d, name, raw):
    """A new private backup beside the file: NAME.bak, else the first free NAME.bak.N. An existing
    file (or link) is never replaced."""
    for n in range(1000):
        b = name + ".bak" if n == 0 else "%s.bak.%d" % (name, n)
        try:
            fd = d.openat(b, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        except FileExistsError:
            continue
        except OSError as e:
            raise ValueError("cannot write a backup: %s" % io_text(e)) from None
        try:
            write_fd(fd, raw)
            os.fsync(fd)
        except OSError as e:
            d.remove(b)
            raise ValueError("cannot write a backup: %s" % io_text(e)) from None
        finally:
            os.close(fd)
        return b
    raise ValueError("too many backups beside the file; remove old .bak files")


def replacement(d, tmp, output, rev):
    """The replacement, with the original's mode and owner, synced, under a temporary name."""
    fd = d.openat(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    try:
        write_fd(fd, output)
        if POSIX and rev:
            mode, uid, gid = rev[5:]
            st = os.fstat(fd)
            # A new file takes this user's (or a set-group-ID directory's) group: restore it.
            if (st.st_uid, st.st_gid) != (uid, gid):
                try:
                    os.fchown(fd, uid, gid)
                except OSError:
                    raise ValueError("cannot keep its owner and group; edit it by hand") from None
            try:
                os.fchmod(fd, mode & 0o7777)
            except OSError:
                raise ValueError("cannot keep its permissions") from None
        os.fsync(fd)
    finally:
        os.close(fd)


def in_place(src, o, undo, notes):
    """Edit src in place; the private backup's path when something changed."""
    # A link is followed: the edit, its lock and its backup all belong to the real file.
    target = os.path.realpath(src)
    try:
        os.stat(target)
    except OSError as e:
        raise ValueError("%s: %s" % (src, io_text(e))) from None
    if os.path.islink(src):
        print("sleepy-mcp: " + printable("%s is a link; editing %s" % (src, target)), file=sys.stderr)
    parent, name = os.path.split(target)
    if POSIX:
        try:
            dfd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            raise ValueError("%s: cannot open" % parent) from None
    else:
        dfd = None  # experimental: path operations, no cooperative lock
    d = Dir(dfd, parent)
    lock = ".%s.sleepy-mcp.lock" % name
    held = None
    try:
        if POSIX:
            held = d.lock(lock, 10)
            if not held:
                raise ValueError("%s: another sleepy-mcp edit holds %s, or its directory is not writable"
                                 % (target, lock))
        try:
            raw, rev = read_pinned(d, name)
        except (OSError, ValueError) as e:
            raise ValueError("%s: %s" % (target, io_text(e) if isinstance(e, OSError) else e)) from None
        output = produce(raw, src.endswith(".toml"), o, undo, notes)
        if output == raw:
            return None
        if os.environ.get("SLEEPY_MCP_TEST_FAULT") == "edit-pause":
            time.sleep(1.5)  # test-only: widen the race window
        try:
            saved = backup(d, name, raw)
        except ValueError as e:
            raise ValueError("%s: %s" % (target, e)) from None
        tmp = ".%s.sleepy-%d-%x" % (name, os.getpid(), time.time_ns())
        try:
            replacement(d, tmp, output, rev)
            # Only the version that was read may be replaced: another program may have saved it.
            try:
                now = read_pinned(d, name)
            except (OSError, ValueError):
                now = None
            if now != (raw, rev):
                raise ValueError("changed by another program during the edit; nothing written")
            if dfd is None:
                os.replace(os.path.join(parent, tmp), target)
            else:
                os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except (OSError, ValueError) as e:
            d.remove(tmp)
            d.remove(saved)
            raise ValueError("%s: %s" % (target, io_text(e) if isinstance(e, OSError) else e)) from None
        if dfd is not None:
            os.fsync(dfd)
        return os.path.join(parent, saved)
    finally:
        if held:
            # Only a lock file this edit created is removed (a file that was already there is
            # kept), and while still held: a waiter re-checks the name.
            if held.created:
                d.remove(lock)
            held.close()
        d.__exit__()


def rewrite(files, o, undo):
    src = files[0] if files else "-"
    if len(files) > 1 or (src == "-" and o.get("in_place")):
        raise ValueError("expected one file")
    notes = []
    if o.get("in_place"):
        saved = in_place(src, o, undo, notes)
        if saved:
            print("sleepy-mcp: backup " + printable(saved), file=sys.stderr)
    else:
        if src == "-":
            raw = sys.stdin.buffer.read(LIMIT + 1)
        else:
            with open(src, "rb") as f:
                raw = f.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("config too large")
        sys.stdout.buffer.write(produce(raw, src.endswith(".toml"), o, undo, notes))
        sys.stdout.buffer.flush()
    for n in notes:
        print("sleepy-mcp: " + printable(n), file=sys.stderr)
    return 1 if notes else 0


# setup, status and unwrap --all: find the MCP client configs under the user's home (and the project
# files .mcp.json and .agents/mcp_config.json in the current directory), show what sleepy-mcp would
# change, and change it with wrap's locked, backed-up, atomic in-place edit. None of this runs in
# serve mode, where stdout is the MCP channel. Mirrors src/setup.rs.


# The sleepy-mcp cat (artwork in assets/logo, copied here so the launcher never reads it): the first
# pose above --help, and a short animation at the top of setup and status on an interactive terminal.
# Only main's help and setup and status (not --json) use it: never serve or any proxy mode, where
# stdout is the MCP channel. Mirrors src/logo.rs; tests/test_logo.py holds both to the same bytes.

# Eight poses of nine lines, at most 28 columns, printable ASCII. The first is the static logo.
FRAMES = (
    r'''                   Z
               z
            z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''                    Z
                z
             z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''                     Z
                 z
              z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  _     _  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''
                  z
               z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  .     .  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''
                   z
                z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  o     o  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''                 Z
             z
          z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  .     .  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''                  Z
              z
           z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  _     _  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''                   Z
               z
            z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
)
# The only control sequences written: hide and show the cursor, erase to the end of the line, and go
# back up over the nine lines of a pose.
LOGO_HIDE, LOGO_SHOW, LOGO_ERASE, LOGO_UP = "\033[?25l", "\033[?25h", "\033[K", "\033[9A\r"
LOGO_PASSES, LOGO_POSE = 2, 0.08


def logo_still():
    """Whether the environment asks for no motion: TERM unset, empty or dumb, or CI or NO_COLOR set
    (even to an empty value)."""
    return os.environ.get("TERM", "") in ("", "dumb") or "CI" in os.environ or "NO_COLOR" in os.environ


def logo_fits():
    """Wider than 28 columns and taller than 9 rows, or of unknown size."""
    try:
        cols, rows = os.get_terminal_size(1)
    except (OSError, ValueError):
        return True
    return (cols == 0 or cols > 28) and (rows == 0 or rows > 9)


class LogoStop(Exception):
    """SIGINT or SIGTERM while the cat moves."""


def logo_animate(out):
    """Two passes, then the first pose again, the cursor hidden meanwhile. Returns the signal that
    cut it short (0: none), with the terminal restored: cursor shown, stdin's mode and the signal
    handlers put back, whatever happened."""
    import select
    try:
        import termios
    except ImportError:
        termios = None
    caught, restoring, handlers, keys = [], [], {}, None

    def stop(sig, _frame):
        caught.append(sig)
        if not restoring:
            raise LogoStop()

    def pose(frame):
        out.write("".join(line + LOGO_ERASE + "\n" for line in frame.split("\n")))
        out.flush()
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            old = signal.getsignal(sig)
            if old != signal.SIG_IGN:  # an ignored signal (a background job, nohup) stays ignored
                handlers[sig] = old
                signal.signal(sig, stop)
        # Keys are read only from a terminal on stdin, and only in the foreground: changing the
        # mode of a terminal from the background would stop this process.
        try:
            if termios is not None and os.isatty(0) and os.tcgetpgrp(0) == os.getpgrp():
                keys = termios.tcgetattr(0)
                raw = termios.tcgetattr(0)
                raw[3] &= ~(termios.ICANON | termios.ECHO)  # no line buffering or echo; Ctrl-C still signals
                raw[6][termios.VMIN], raw[6][termios.VTIME] = 0, 0
                termios.tcsetattr(0, termios.TCSANOW, raw)
        except (OSError, termios.error) if termios else OSError:
            pass
        out.write(LOGO_HIDE)
        for frame in FRAMES * LOGO_PASSES:
            pose(frame)
            pressed = False
            if keys is not None:
                if select.select([0], [], [], LOGO_POSE)[0]:
                    os.read(0, 64)
                    pressed = True
            else:
                time.sleep(LOGO_POSE)
            out.write(LOGO_UP)
            if pressed:
                break
        pose(FRAMES[0])
    except (LogoStop, OSError):
        pass
    finally:
        restoring.append(1)
        try:
            out.flush()
        except (OSError, ValueError):
            pass
        try:
            os.write(1, LOGO_SHOW.encode())
        except OSError:
            pass
        if keys is not None:
            try:
                termios.tcsetattr(0, termios.TCSANOW, keys)
            except (OSError, termios.error):
                pass
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
    return caught[0] if caught else 0


def banner():
    """The banner at the top of setup and status, on stdout, which those commands write for people.
    Nothing at all unless stdout is a terminal. There: the animation (two passes at 80 ms a pose,
    about 1.3 s; a key press ends it at once), or the first pose alone when motion is not wanted (see
    logo_still), the window is smaller than the cat, or this is not POSIX. Mirrors logo::banner."""
    out = sys.stdout
    try:
        if out is None or not out.isatty():
            return
    except ValueError:
        return
    if POSIX and not logo_still() and logo_fits() and threading.current_thread() is threading.main_thread():
        sig = logo_animate(out)
        if sig:
            # End as the signal would have ended the process, now that the terminal is restored.
            signal.signal(sig, signal.SIG_DFL)
            os.kill(os.getpid(), sig)
            os._exit(128 + sig)
        out.write("\n")
    else:
        out.write(FRAMES[0] + "\n\n")
    out.flush()


PARALLEL = 3  # servers checked at once after setup
CHECK_SECS = 150  # how long one check may take (doctor's own start deadline is 120 s)
DEFAULT_TTL = 604800
SESSIONS = ("Close running agent sessions first: a running client can rewrite its config and undo this "
            "(Claude Code rewrites ~/.claude.json while it runs).")
PROJECT_FILES = "./.mcp.json, ./.agents/mcp_config.json"  # in the current directory, as messages name them
CLIENT_ORDER = ("Claude Code", "Claude Desktop", "Codex CLI", "Antigravity CLI", "Gemini CLI", "pi", "Cursor",
                "Windsurf", "VS Code", "Zed")
VERSION_HEAD = b"\x01sleepy-mcp-version="  # the Rust binary's version marker, before the version


def client_label(client):
    """A client's name in setup's and status's tables. Gemini CLI is deprecated (its successor is
    Antigravity CLI, `agy`, which reads its own file); its config is still found and wrapped."""
    return "Gemini CLI (deprecated)" if client == "Gemini CLI" else client


def plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def shown(p, home):
    """~/... for a path under the home directory, else the path; escaped for one line of output."""
    h = home.rstrip("/")
    if h and p.startswith(h) and p[len(h):].startswith("/"):
        return printable("~" + p[len(h):])
    return printable(p)


def quote(s):
    """A word that a POSIX shell reads back unchanged."""
    if s and all(c.isascii() and c.isalnum() or c in "@%+=:,./-_" for c in s):
        return s
    return "'%s'" % s.replace("'", "'\\''")


def setup_home():
    if not USER_HOME:
        raise ValueError("no absolute HOME: client configs are looked for under it")
    return USER_HOME


def candidates(home, cwd):
    """Every file a supported client may read, in display order, whether or not it exists:
    (client, path, project), project being a project file's name relative to the current directory
    (else None); and the files setup cannot edit (YAML)."""
    app = os.path.join(home, "Library/Application Support") if sys.platform == "darwin" \
        else os.path.join(home, ".config")
    storage = os.path.join(app, "Code/User/globalStorage")
    out = [("Claude Code", os.path.join(home, ".claude.json"), None),
           ("Claude Code", os.path.join(cwd, ".mcp.json"), "./.mcp.json"),
           ("Claude Desktop", os.path.join(app, "Claude/claude_desktop_config.json"), None),
           ("Codex CLI", os.path.join(home, ".codex/config.toml"), None),
           # Antigravity CLI (agy): its own file under ~/.gemini, not Gemini CLI's settings.json.
           ("Antigravity CLI", os.path.join(home, ".gemini/config/mcp_config.json"), None),
           ("Antigravity CLI", os.path.join(cwd, ".agents/mcp_config.json"), "./.agents/mcp_config.json"),
           ("Gemini CLI", os.path.join(home, ".gemini/settings.json"), None),
           ("pi", os.path.join(home, ".pi/agent/mcp.json"), None),
           ("Cursor", os.path.join(home, ".cursor/mcp.json"), None),
           ("Windsurf", os.path.join(home, ".codeium/windsurf/mcp_config.json"), None),
           ("VS Code", os.path.join(app, "Code/User/mcp.json"), None),
           ("VS Code Insiders", os.path.join(app, "Code - Insiders/User/mcp.json"), None),
           ("Zed", os.path.join(home, ".config/zed/settings.json"), None),
           ("Cline", os.path.join(storage, "saoudrizwan.claude-dev/settings/cline_mcp_settings.json"), None),
           ("Roo Code", os.path.join(storage, "rooveterinaryinc.roo-cline/settings/mcp_settings.json"), None),
           ("Kilo Code", os.path.join(storage, "kilocode.kilo-code/settings/mcp_settings.json"), None)]
    continue_dir = os.path.join(home, ".continue/mcpServers")
    try:
        listed = sorted(n for n in os.listdir(continue_dir) if not n.startswith("."))
    except OSError:
        listed = []
    manual = [("Continue", os.path.join(home, ".continue/config.yaml"))]
    for n in listed:
        if n.endswith(".json"):
            out.append(("Continue", os.path.join(continue_dir, n), None))
        elif n.endswith(".yaml") or n.endswith(".yml"):
            manual.append(("Continue", os.path.join(continue_dir, n)))
    return out, [(c, p) for c, p in manual if os.path.isfile(p)]


def analyze(path, launcher, undo):
    """What wrap (or unwrap) would do to each entry of one file, without writing anything. A
    ValueError means setup leaves the whole file alone."""
    try:
        st = os.stat(path)
    except OSError as e:
        raise ValueError("cannot be read: " + io_text(e)) from None
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("not a regular file")
    if POSIX:
        if st.st_nlink > 1:
            raise ValueError("has other hard links, which replacing it would split")
        if st.st_uid != os.geteuid():
            raise ValueError("owned by another user")
    try:
        with open(path, "rb") as f:
            raw = f.read(LIMIT + 1)
    except OSError as e:
        raise ValueError("cannot be read: " + io_text(e)) from None
    if len(raw) > LIMIT:
        raise ValueError("config too large")
    if not raw.strip(b" \t\n\r"):  # an empty file holds no servers: agy creates an empty mcp_config.json
        return []
    toml = path.endswith(".toml")
    o = {"survey": [], "launcher": launcher}
    try:
        produce(raw, toml, o, undo, [])
    except (ValueError, RecursionError, OverflowError) as e:
        e = str(e) if isinstance(e, ValueError) else "invalid JSON"
        # A settings file without any server container holds no servers.
        if toml and "mcp_servers" not in raw.decode("utf-8", "replace") or not toml and e == SHAPE:
            return []
        if e == "invalid JSON":
            raise ValueError("not plain JSON (comments or trailing commas?), which setup cannot edit") from None
        raise ValueError(e) from None
    return o["survey"]


def scan(home, launcher, undo):
    """The existing candidates, each analyzed once (a file reached by two names counts once)."""
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = ""
    found, manual = candidates(home, cwd)
    seen, reports = [], []
    for client, path, project in found:
        # A file that is not there is skipped; one that cannot be looked at is reported.
        try:
            os.stat(path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            pass
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.append(real)
        try:
            entries, error = analyze(path, launcher, undo), None
        except ValueError as e:
            entries, error = [], str(e)
        reports.append({"client": client, "path": path, "shown": shown(path, home), "project": project,
                        "error": error, "found": entries})
    return reports, [(c, shown(p, home)) for c, p in manual]


def why(e, path):
    """An edit's error without the file name it starts with (the line already names the file)."""
    e = io_text(e) if isinstance(e, OSError) else str(e)
    for p in (os.path.realpath(path), path):
        if e.startswith(p + ": "):
            return e[len(p) + 2:]
    return e


def count(report, *states):
    return sum(1 for f in report["found"] if f["state"] in states)


def names(report, state):
    return [label(f["name"]) for f in report["found"] if f["state"] == state]


def columns(rows, numeric):
    """Rows as aligned columns; the numeric columns are right-aligned."""
    width = [max(len(r[c]) for r in rows) for c in range(len(rows[0]))] if rows else []
    out = []
    for r in rows:
        cells = [v.rjust(width[c]) if c in numeric else v.ljust(width[c]) for c, v in enumerate(r)]
        out.append(("  " + "  ".join(cells)).rstrip())
    return out


def ask(question, default):
    """Ask a yes/no question on the terminal: stdin when it is one, else the controlling terminal.
    None when there is no terminal at all. End of input answers no."""
    if sys.stdin is not None and sys.stdin.isatty():
        sys.stdout.write(question)
        sys.stdout.flush()
        try:
            line = sys.stdin.readline()
        except OSError:
            line = ""
    elif POSIX:
        try:
            fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
        except OSError:
            return None
        try:
            with os.fdopen(fd, "r+b", buffering=0) as tty:
                tty.write(question.encode())
                line = b""
                while not line.endswith(b"\n"):
                    c = tty.read(1)
                    if not c:
                        break
                    line += c
                line = line.decode("utf-8", "replace")
        except OSError:
            return None
    else:
        return None
    if not line:
        print()
        return False
    a = line.strip().lower()
    return default if not a else a in ("y", "yes")


def default_signals():
    """Default signal handling, so Ctrl-C ends a question at once."""
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    if POSIX:
        signal.signal(signal.SIGHUP, signal.SIG_DFL)


def capture(argv, secs, out_cap, err_tail, env=None, cwd=None):
    """Output of a command run to completion, at most secs seconds: (exit status, the first out_cap
    bytes of stdout, the last err_tail bytes of stderr), or None if it cannot start. Past the deadline
    the process (ours) gets SIGTERM, then SIGKILL; its status is then None."""
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE if err_tail else subprocess.DEVNULL, env=env, cwd=cwd)
    except (OSError, ValueError):
        return None
    bufs, done = [bytearray(), bytearray()], queue.Queue()

    def keep(stream, buf, head, cap):
        try:
            while True:
                chunk = stream.read1(8192) if hasattr(stream, "read1") else stream.read(8192)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > cap:
                    if head:
                        del buf[cap:]
                    else:
                        del buf[:len(buf) - cap]
        except (OSError, ValueError):
            pass
        done.put(None)
    readers = [threading.Thread(target=keep, args=(p.stdout, bufs[0], True, out_cap), daemon=True)]
    if err_tail:
        readers.append(threading.Thread(target=keep, args=(p.stderr, bufs[1], False, err_tail), daemon=True))
    for t in readers:
        t.start()
    deadline = time.monotonic() + secs
    status = None
    while True:
        code = p.poll()
        if code is not None:
            status = code if code >= 0 else None
            break
        if time.monotonic() >= deadline:
            if POSIX:
                try:
                    os.kill(p.pid, signal.SIGTERM)
                except OSError:
                    pass
            grace = time.monotonic() + 3
            while time.monotonic() < grace and p.poll() is None:
                time.sleep(.025)
            try:
                p.kill()
            except OSError:
                pass
            p.wait()
            status = None
            break
        time.sleep(.025)
    # A descendant may still hold a pipe open: wait a moment, then take what was read.
    until = time.monotonic() + 1
    for _ in readers:
        try:
            done.get(timeout=max(0, until - time.monotonic()))
        except queue.Empty:
            break
    return status, bytes(bufs[0]), bytes(bufs[1])


def running():
    """Clients that seem to be running, from the process list (best effort; never signalled)."""
    got = capture(["ps", "-A", "-o", "pid=", "-o", "args="], 3, 4 << 20, 0)
    if not got:
        return []
    me, found = str(os.getpid()), []
    for line in got[1].decode("utf-8", "replace").splitlines():
        line = line.lstrip()
        pid, _, args = line.partition(" ")
        if pid == me:
            continue
        c = client_of(args.lstrip())
        if c and c not in found:
            found.append(c)
    return [c for c in CLIENT_ORDER if c in found]


def client_of(args):
    """The client a process command line belongs to, if any."""
    for part, client in (("/Claude.app/Contents/MacOS/", "Claude Desktop"), ("/Cursor.app/Contents/MacOS/", "Cursor"),
                         ("/Windsurf.app/Contents/MacOS/", "Windsurf"),
                         ("/Visual Studio Code.app/Contents/MacOS/", "VS Code"), ("/Zed.app/Contents/MacOS/", "Zed")):
        if part in args:
            return client
    words = args.split()
    if not words:
        return None
    prog = words[0].rsplit("/", 1)[-1]
    if prog in ("node", "nodejs", "bun", "deno") and len(words) > 1:
        prog = words[1].rsplit("/", 1)[-1]
    return {"claude": "Claude Code", "Claude": "Claude Desktop", "codex": "Codex CLI", "agy": "Antigravity CLI",
            "gemini": "Gemini CLI", "pi": "pi", "cursor": "Cursor", "Cursor": "Cursor", "windsurf": "Windsurf",
            "Windsurf": "Windsurf", "code": "VS Code", "code-insiders": "VS Code", "zed": "Zed", "zed-editor": "Zed",
            "zeditor": "Zed", "Zed": "Zed"}.get(prog)


def warn_sessions():
    print(SESSIONS)
    now = running()
    if now:
        print("Running now (best effort): %s." % ", ".join(now))


def me():
    """This launcher's own command line, for advice and for the server checks."""
    return [sys.executable] + (["-S"] if sys.flags.no_site else []) + [os.path.realpath(__file__)]


def check(job):
    """Run doctor for one server: (started, what to show, the last line the server printed)."""
    env = dict(os.environ)
    env.update(job["env"])
    # --no-cache: the check runs as a synthetic client, whose listing no host would ever reuse.
    got = capture(me() + ["doctor", "--no-cache"] + job["args"], CHECK_SECS, 1 << 20, 8192, env, job["cwd"])
    if not got:
        return False, "could not run doctor", ""
    status, out, err = got
    last = next((bounded(printable(line.strip()), 200) for line in
                 reversed(err.decode("utf-8", "replace").splitlines()) if line.strip()), "")
    if status is None:
        return False, "no answer within %d s; stopped" % CHECK_SECS, last
    head = label(job["name"]) + " "
    rest = next((line[len(head):] for line in out.decode("utf-8", "replace").splitlines()
                 if line.startswith(head)), None)
    if rest is None:
        return False, "doctor exited with status %d" % status, last
    w = rest.split(" ")
    n = len(w)
    if n < 6 or w[n - 3] != "tools" or not w[n - 1].startswith("cache="):
        return False, "unexpected doctor output", last
    if w[1] == "ok" and n == 6:
        # Without a cache the check keeps no listing, so it has no tool count to show.
        return True, "started in %s" % w[n - 2], ""
    if w[1] != "FAIL":
        return False, "unexpected doctor output", last
    # doctor's pointer to the client's log does not apply here: the last line follows.
    return False, " ".join(w[2:n - 4]).split(" (its stderr is in the client's MCP server log")[0], last


def check_all(jobs):
    """Check each server with bounded parallelism, printing a line as each finishes."""
    total, pending, results = len(jobs), collections.deque(jobs), queue.Queue()
    lock = threading.Lock()

    def work():
        while not terminated:
            with lock:
                if not pending:
                    break
                job = pending.popleft()
            results.put((job["name"], check(job)))
        results.put(None)
    workers = min(PARALLEL, total)
    for _ in range(workers):
        threading.Thread(target=work, daemon=True).start()
    ok = i = finished = 0
    while finished < workers:
        got = results.get()
        if got is None:
            finished += 1
            continue
        name, (started, text, last) = got
        i += 1
        ok += started
        print("  [%d/%d] %s  %s: %s" % (i, total, "ok  " if started else "FAIL", label(name), text))
        if last:
            print("          last output: " + last)
        sys.stdout.flush()
    return ok


def setup(o):
    default_signals()
    home = setup_home()
    launcher = wrap_launcher(o)
    banner()  # the cat, on a terminal only (stdout is setup's output for people, never MCP)
    print("sleepy-mcp setup: MCP client configs under ~ (and %s)" % PROJECT_FILES)
    print()
    reports, manual = scan(home, launcher, False)
    if not reports and not manual:
        print("No MCP client configs found. Run setup again after adding a server to your client, or wrap a "
              "config by hand (`sleepy-mcp wrap FILE --in-place`).")
        return 0
    rows = [["CLIENT", "FILE", "STDIO", "WRAPPED", "TO WRAP", "LEFT ALONE"]]
    for r in reports:
        if r["error"] is not None:
            rows.append([client_label(r["client"]), r["shown"], "-", "-", "-", "whole file"])
            continue
        left = ["%d %s" % (count(r, state), state) for state in ("remote", "unsupported") if count(r, state)]
        rows.append([client_label(r["client"]), r["shown"],
                     str(count(r, "wrapped", "stale", "custom", "unwrapped", "unsupported")),
                     str(count(r, "wrapped", "stale", "custom")), str(count(r, "unwrapped")),
                     ", ".join(left) if left else "-"])
    for line in columns(rows, (2, 3, 4)):
        print(line)

    def section(title, lines):
        if lines:
            print()
            print("  " + title)
            for line in lines:
                print("    " + line)

    def notes(*states):
        out = []
        for r in reports:
            for f in r["found"]:
                if f["state"] in states:
                    note = "remote server" if f["state"] == "remote" else printable(f["note"])
                    out.append("%s: %s (%s)" % (r["shown"], label(f["name"]), note))
        return out
    section("To wrap:", ["%s: %s" % (r["shown"], ", ".join(names(r, "unwrapped")))
                         for r in reports if count(r, "unwrapped")])
    section("To update (wrapped, but a variable is not keyed yet):", notes("stale"))
    left = notes("remote", "unsupported", "custom")
    left += ["%s: %s" % (r["shown"], printable(r["error"])) for r in reports if r["error"] is not None]
    section("Left alone:", left)
    section("Not editable by setup (YAML; edit by hand):", ["%s: %s" % (c, p) for c, p in manual])
    print()
    wrap_n = sum(count(r, "unwrapped") for r in reports)
    update_n = sum(count(r, "stale") for r in reports)
    todo = [r for r in reports if count(r, "unwrapped", "stale")]
    if not todo:
        if not sum(count(r, "wrapped", "stale", "custom", "unwrapped") for r in reports):
            print("Nothing to wrap: no stdio MCP servers found.")
        else:
            print("Nothing to wrap: every stdio server found already goes through sleepy-mcp.")
        return 0
    if not update_n:
        what = "Wrap " + plural(wrap_n, "server")
    elif not wrap_n:
        what = "Update " + plural(update_n, "wrapped server")
    else:
        what = "Wrap %s and update %d" % (plural(wrap_n, "server"), update_n)
    what += " in " + plural(len(todo), "file")
    if o.get("dry_run"):
        print("Dry run: nothing changed. Run `sleepy-mcp setup` to %s." % (what[0].lower() + what[1:]))
        return 0
    warn_sessions()
    if not o.get("yes"):
        answer = ask(what + "? [y/N] ", False)
        if answer is None:
            print("No terminal to ask on; nothing changed. To go ahead without being asked, run:")
            print("  %s setup --yes" % " ".join(quote(w) for w in me()))
            return 1
        if not answer:
            print("Nothing changed.")
            return 0
    # Edits finish once started: a signal is noted and acted on between files.
    signals()
    failed, jobs, project_skipped, project_files = 0, [], 0, []
    for r in todo:
        if terminated:
            break
        w, u = count(r, "unwrapped"), count(r, "stale")
        try:
            saved = in_place(r["path"], {"in_place": True, "launcher": launcher}, False, [])
        except (OSError, ValueError) as e:
            failed += 1
            print("  FAILED %s: %s" % (r["shown"], printable(why(e, r["path"]))))
            continue
        if not saved:
            print("  %s: nothing to change any more" % r["shown"])
            continue
        print("  %s in %s (backup %s)" % ("wrapped %d" % w if w else "updated %d" % u, r["shown"], shown(saved, home)))
        for f in r["found"]:
            if f["state"] != "unwrapped":
                continue
            if r["project"]:
                project_skipped += 1
                if r["project"] not in project_files:
                    project_files.append(r["project"])
                continue
            job = {"name": f["name"], "args": f["args"], "env": dict(f["env"]), "cwd": home}
            if not any(j["args"] == job["args"] and j["env"] == job["env"] for j in jobs):
                jobs.append(job)
    if terminated:
        print("Interrupted.")
        return 130
    default_signals()
    checked, jobs_empty = False, not jobs
    if jobs and not o.get("no_warm"):
        print()
        one = len(jobs) == 1
        go = o.get("yes") or ask("Start %s once now, to check %s and pre-download %s? [Y/n] " % (
            "the newly wrapped server" if one else "each of the %d newly wrapped servers" % len(jobs),
            "it starts" if one else "they start", "its packages" if one else "their packages"), True) is True
        checked = go
        if go:
            signals()
            total = len(jobs)
            ok = check_all(jobs)
            if terminated:
                print("Interrupted.")
                return 130
            print("Started %d of %d." % (ok, total))
            if ok < total:
                print("A failed check changes nothing: the server may need a token or setting that only your agent "
                      "provides. It is wrapped either way.")
    if project_skipped and not o.get("no_warm") and (checked or jobs_empty):
        files, kind = (project_files[0], "a project file") if len(project_files) == 1 \
            else (" and ".join(project_files), "project files")
        print("Not started: %s from %s, %s (your agent asks before it starts project servers)."
              % (plural(project_skipped, "server"), files, kind))
    print()
    print("Done. Restart running agent sessions to use the change. Each server still starts once in a client's first "
          "session, to fill that client's cache; after that, a session starts it only when a tool needs it.")
    print("Check with `sleepy-mcp status`; undo with `sleepy-mcp unwrap --all`.")
    return 1 if failed else 0


def unwrap_all(o):
    default_signals()
    home = setup_home()
    launcher = wrap_launcher(o)
    print("sleepy-mcp unwrap --all: MCP client configs under ~ (and %s)" % PROJECT_FILES)
    reports, _ = scan(home, launcher, True)
    todo = [r for r in reports if count(r, "wrapped")]
    custom = ["%s: %s (%s)" % (r["shown"], label(f["name"]), printable(f["note"]))
              for r in reports for f in r["found"] if f["state"] == "custom"]
    unread = ["%s: %s" % (r["shown"], printable(r["error"])) for r in reports if r["error"] is not None]

    def section(title, lines):
        if lines:
            print("  " + title)
            for line in lines:
                print("    " + line)
    section("To unwrap:", ["%s: %s" % (r["shown"], ", ".join(names(r, "wrapped"))) for r in todo])
    section("Left alone (runs sleepy-mcp, but not as wrap writes it; edit by hand):", custom)
    section("Not checked (setup cannot edit these):", unread)
    rc = 1 if custom else 0
    if not todo:
        print("Nothing to unwrap: no server in %s goes through sleepy-mcp as wrap writes it."
              % plural(len(reports), "config file"))
        return rc
    if o.get("dry_run"):
        print("Dry run: nothing changed.")
        return rc
    warn_sessions()
    signals()
    failed, servers, files = False, 0, 0
    for r in todo:
        if terminated:
            print("Interrupted.")
            return 130
        try:
            saved = in_place(r["path"], {"in_place": True, "launcher": launcher}, True, [])
        except (OSError, ValueError) as e:
            failed = True
            print("  FAILED %s: %s" % (r["shown"], printable(why(e, r["path"]))))
            continue
        if not saved:
            print("  %s: nothing to change any more" % r["shown"])
            continue
        n = count(r, "wrapped")
        servers, files = servers + n, files + 1
        print("  unwrapped %d in %s (backup %s)" % (n, r["shown"], shown(saved, home)))
    print("Unwrapped %s in %s. Restart running agent sessions to use the original commands."
          % (plural(servers, "server"), plural(files, "file")))
    return 1 if failed else rc


def valid_version(v):
    return 1 <= len(v) <= 64 and v[:1].isdigit() and all(chr(c).isalnum() and c < 128 or c in b".+-" for c in v)


def file_version(path):
    """The version an installed launcher declares, read from the file without running it: the Rust
    binary's marker, or the Python launcher's VERSION = "..." line."""
    try:
        with open(path, "rb") as f:
            raw = f.read(LIMIT)
    except OSError:
        return None
    i = raw.find(VERSION_HEAD)
    if i >= 0:
        rest = raw[i + len(VERSION_HEAD):]
        end = rest.find(b"\x01", 0, 65)
        if end >= 0 and valid_version(rest[:end]):
            return rest[:end].decode()
    for line in raw.split(b"\n"):
        if line.endswith(b"\r"):
            line = line[:-1]
        if line.startswith(b'VERSION = "') and line.endswith(b'"') and len(line) > 12:
            v = line[11:-1]
            if valid_version(v):
                return v.decode()
    return None


def on_path(name):
    """A bare program name found the way a host finds it: the first executable file on PATH."""
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if d and os.path.isabs(d):
            p = os.path.join(d, name)
            if os.path.isfile(p) and (not POSIX or os.stat(p).st_mode & 0o111):
                return p
    return None


def launcher_state(cmd, mine):
    """Whether a wrapped entry's launcher is still there, and which version it is."""
    found = cmd if os.path.isabs(cmd) or os.sep in cmd else on_path(cmd)
    if not found or not os.path.isfile(found):
        return {"path": cmd, "state": "missing", "version": None}
    real = os.path.realpath(found)
    if real == mine:
        return {"path": cmd, "state": "current", "version": VERSION}
    v = file_version(real)
    if v is None:
        return {"path": cmd, "state": "unknown", "version": None}
    return {"path": cmd, "state": "same" if v == VERSION else "other", "version": v}


def cache_summary(name):
    """What the cache holds for server `name`, for status: how many listing records it has (one per
    client profile or request context) and the newest one's (save time, results). Reads only."""
    d = Dir.open()
    if not d:
        return 0, None
    with d:
        mine = cache_prefix(name)
        found = sorted(n for n, _, _ in d.entries()
                       if n.startswith(mine) and (ours(n) or (0, 0, 1))[1:] == (str(FORMAT), False))
        count_, best = 0, None
        for n in found:
            raw = d.read(n)
            try:
                data = decode(raw) if raw is not None else None
            except (ValueError, RecursionError, OverflowError):
                continue
            if not isinstance(data, dict):
                continue
            saved, results = data.get("saved"), data.get("results")
            if type(saved) is not int or saved < 0 or not isinstance(results, dict):
                continue
            if data.get("format") != FORMAT or "era" in data:
                continue
            count_ += 1
            if best is None or saved > best[0]:
                best = (saved, results)
    return count_, best


def cache_state(name, args):
    """The cache state of a wrapped server under the options its entry passes."""
    opts = args[:args.index("--")] if "--" in args else args
    ttl = DEFAULT_TTL
    if "--cache-ttl" in opts:
        i = opts.index("--cache-ttl")
        v = opts[i + 1] if i + 1 < len(opts) else ""
        if re.fullmatch("[0-9]+", v) and len(v) <= 20 and int(v) < 2 ** 64:
            ttl = int(v)
    records, newest = cache_summary(name)
    empty = {"state": "disabled", "age": None, "records": records, "tools": None, "prompts": None, "resources": None}
    if ttl == 0 or "--no-cache" in opts:
        return empty
    if newest is None:
        return dict(empty, state="missing")
    saved, results = newest
    age = max(0, now_ms() // 1000 - saved)

    def number(method, key):
        r = results.get(method)
        return len(r[key]) if isinstance(r, dict) and isinstance(r.get(key), list) else None
    return {"state": "fresh" if age < ttl else "expired", "age": age, "records": records,
            "tools": number("tools/list", "tools"), "prompts": number("prompts/list", "prompts"),
            "resources": number("resources/list", "resources")}


def cache_info():
    """The cache directory: where, and whether it exists and is usable."""
    where = location()
    if not where:
        return {"dir": None, "state": "none", "files": 0, "bytes": 0}
    if not os.path.exists(where):
        return {"dir": where, "state": "missing", "files": 0, "bytes": 0}
    d = Dir.open()
    if not d:
        return {"dir": where, "state": "unusable", "files": 0, "bytes": 0}
    with d:
        e = d.entries()
    return {"dir": where, "state": "ok", "files": len(e), "bytes": sum(s for _, _, s in e)}


def age_text(s):
    if s < 60:
        return "%ds" % s
    if s < 3600:
        return "%dm" % (s // 60)
    if s < 86400:
        return "%dh" % (s // 3600)
    return "%dd" % (s // 86400)


def size_text(b):
    if b < 1024:
        return "%d B" % b
    if b < 1048576:
        return "%d KiB" % -(-b // 1024)
    tenths = (b * 10 + 524288) // 1048576
    return "%d.%d MiB" % (tenths // 10, tenths % 10)


def status(o):
    home = setup_home()
    reports, manual = scan(home, wrap_launcher(o), False)
    exe = os.path.realpath(__file__)
    checked, configs = {}, []
    for r in reports:
        servers = []
        for f in r["found"]:
            s = {"name": f["name"], "state": f["state"], "note": f["note"], "launcher": None, "cache": None}
            if f["state"] in ("wrapped", "stale", "custom"):
                if f["launcher"] not in checked:
                    checked[f["launcher"]] = launcher_state(f["launcher"], exe)
                s["launcher"] = checked[f["launcher"]]
            if f["state"] in ("wrapped", "stale"):
                s["cache"] = cache_state(f["name"], f["args"])
            servers.append(s)
        configs.append({"client": r["client"], "path": r["path"], "error": r["error"],
                        "counts": {"wrapped": count(r, "wrapped", "stale", "custom"),
                                   "unwrapped": count(r, "unwrapped"), "remote": count(r, "remote"),
                                   "unsupported": count(r, "unsupported")},
                        "servers": servers})
    doc = {"version": VERSION, "launcher": exe, "cache": cache_info(), "configs": configs,
           "manual": [{"client": c, "path": p, "format": "YAML"} for c, p in manual]}
    if o.get("json"):
        print(json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
        return 0
    banner()
    for line in render(doc, home):
        print(line)
    return 0


def render(doc, home):
    """status for people, from the same document --json prints."""
    def path(v):
        return shown(v or "", home)
    out = ["sleepy-mcp %s (%s)" % (doc["version"], path(doc["launcher"]))]
    c = doc["cache"]
    if c["state"] == "ok":
        out.append("cache: %s, %s, %s" % (path(c["dir"]), plural(c["files"], "file"), size_text(c["bytes"])))
    elif c["state"] == "missing":
        out.append("cache: %s (not created yet)" % path(c["dir"]))
    elif c["state"] == "unusable":
        out.append("cache: %s is unusable: it must be a directory (not a link) owned by you without group or other "
                   "access" % path(c["dir"]))
    else:
        out.append("cache: none (no absolute HOME or cache directory set)")
    unwrapped = stale = missing = 0
    if not doc["configs"] and not doc["manual"]:
        out += ["", "No MCP client configs found under ~ (or %s)." % PROJECT_FILES]
    for cfg in doc["configs"]:
        out.append("")
        head = "%s  %s" % (client_label(cfg["client"]), path(cfg["path"]))
        if cfg["error"] is not None:
            out.append("%s: left alone: %s" % (head, printable(cfg["error"])))
            continue
        k = cfg["counts"]
        parts = ["%d %s" % (k[key], word) for key, word in (("wrapped", "wrapped"), ("unwrapped", "not wrapped"),
                                                            ("remote", "remote"), ("unsupported", "unsupported"))
                 if k[key]]
        unwrapped += k["unwrapped"]
        out.append("%s: %s" % (head, ", ".join(parts)) if parts else "%s: no MCP servers" % head)
        rows = []
        for sv in cfg["servers"]:
            state, details = sv["state"], []
            cache = sv["cache"]
            if cache is not None:
                if cache["state"] == "disabled":
                    details.append("cache disabled for this server")
                elif cache["state"] == "missing":
                    details.append("not cached yet")
                else:
                    counts = [plural(cache[key], word) for key, word in
                              (("tools", "tool"), ("prompts", "prompt"), ("resources", "resource"))
                              if cache[key] is not None]
                    t = "cached %s ago%s" % (age_text(cache["age"]), ", expired" if cache["state"] == "expired" else "")
                    if counts:
                        t += ": " + ", ".join(counts)
                    if cache["records"] > 1:
                        t += " (%d records)" % cache["records"]
                    details.append(t)
            lnch = sv["launcher"]
            if lnch is not None:
                p = path(lnch["path"])
                if lnch["state"] == "same":
                    details.append("launcher %s (same version)" % p)
                elif lnch["state"] == "other":
                    details.append("launcher %s is version %s, this is %s" % (p, lnch["version"], doc["version"]))
                elif lnch["state"] == "unknown":
                    details.append("launcher %s, version unknown" % p)
                elif lnch["state"] == "missing":
                    missing += 1
                    details.append("LAUNCHER MISSING: " + p)
            note = printable(sv["note"])
            if state == "stale":
                stale += 1
                details.append(note)
            elif state in ("custom", "unsupported"):
                details.append(note)
            shown_state = {"wrapped": "wrapped", "stale": "wrapped", "custom": "custom", "unwrapped": "not wrapped",
                           "remote": "remote"}.get(state, "unsupported")
            rows.append([label(sv["name"]), shown_state, "; ".join(details)])
        if rows:
            out += columns(rows, ())
    for m in doc["manual"]:
        out += ["", "%s  %s: YAML, which setup cannot edit (edit by hand)" % (m["client"], m["path"])]
    advice = []
    if unwrapped:
        advice.append("%s not wrapped: run `sleepy-mcp setup` to wrap %s." % (
            "1 server is" if unwrapped == 1 else "%d servers are" % unwrapped, "it" if unwrapped == 1 else "them"))
    if stale:
        advice.append("%s a variable that is not keyed yet: run `sleepy-mcp setup` to add it." % (
            "1 wrapped server sets" if stale == 1 else "%d wrapped servers set" % stale))
    if missing:
        advice.append("%s a launcher that no longer exists, so the client cannot start %s: run `sleepy-mcp unwrap "
                      "--all`, then `sleepy-mcp setup`." % ("1 server names" if missing == 1 else
                                                           "%d servers name" % missing, "it" if missing == 1 else "them"))
    if advice:
        out += [""] + advice
    return out


def main(args):
    if POSIX and args[:1] == ["--internal-guard"] and len(args) >= 3:
        # Older launchers re-executed this file as their supervisor.
        sys.argv = [sys.argv[0]] + args
        exec(compile(GUARD, "<guard>", "exec"), {"__name__": "__guard__"})
        return 0
    fix_path()
    try:
        pos, o, cmd = parse(args)
    except ValueError as e:
        print("sleepy-mcp:", printable(e), file=sys.stderr)
        return 2
    sub = pos[0] if pos else None
    if o.get("version"):
        print("sleepy-mcp", VERSION)
        return 0
    if o.get("help") or sub == "-h" or (not pos and not cmd):
        # The cat's first pose, never animated: help also goes to logs and pipes.
        sys.stderr.write(FRAMES[0] + "\n\n" + HELP)
        sys.stderr.flush()
        return 0 if o.get("help") or sub == "-h" else 2
    # The options of setup, status and unwrap --all belong to them alone: the proxy takes none.
    for flag, allowed, opt, owner in (("all", sub == "unwrap", "--all", "unwrap"),
                                      ("yes", sub == "setup", "--yes", "setup"),
                                      ("no_warm", sub == "setup", "--no-warm", "setup"),
                                      ("dry_run", sub == "setup" or (sub == "unwrap" and o.get("all")), "--dry-run",
                                       "setup and unwrap --all")):
        if o.get(flag) and not allowed:
            print("sleepy-mcp: %s applies only to %s" % (opt, owner), file=sys.stderr)
            return 2
    if sub in ("setup", "status") or (sub == "unwrap" and o.get("all")):
        if len(pos) > 1 or cmd:
            print("sleepy-mcp: %s takes no file or command" % sub, file=sys.stderr)
            return 2
        try:
            return {"setup": setup, "status": status}.get(sub, unwrap_all)(o)
        except KeyboardInterrupt:
            print()
            print("Interrupted.")
            return 130
    if sub in ("wrap", "unwrap"):
        return rewrite(pos[1:], o, sub == "unwrap")
    if sub == "forget":
        forget(pos[1:])
        return 0
    signals()
    source = None
    if cmd:
        if sub not in (None, "warm", "doctor", "serve") or len(pos) > 1:
            return 2
        name = o.get("name", os.path.basename(cmd[0]) + "-" + digest(cmd)[:8])
        servers = {name: dict(o, run=cmd)}
        names = [name]
    else:
        source = manifest_source(o)
        if missing(source[0]):
            # No manifest is the usual state for configs wrapped in place: nothing to list.
            at = printable(source[0])
            hint = "Run `sleepy-mcp setup` to wrap your existing client configs, or see docs/USAGE.md."
            if sub == "list" and source[1] == "user":
                print("[]" if o.get("json") else "No servers manifest found at %s. %s" % (at, hint))
                return 0
            print("sleepy-mcp: no servers manifest found at %s%s" % (
                at, ". " + hint if source[1] == "user" else " (from %s)" % source[1]), file=sys.stderr)
            return 1
        try:
            servers = manifest(source[0], o)
        except ValueError as e:
            if not str(e).startswith("cannot read the servers manifest "):
                raise
            print("sleepy-mcp:", printable(e), file=sys.stderr)
            return 1
        names = pos[1:] or sorted(servers)
        name = pos[1] if sub == "serve" and len(pos) > 1 else sub
    profile = WARM
    if "client_init" in o:
        with open(o["client_init"], "rb") as f:
            profile = decode(f.read(LIMIT + 1))
        if not isinstance(profile, dict) or not isinstance(profile.get("protocolVersion"), str):
            raise ValueError("expected initialize params")
    if source and sub in ("list", "warm", "doctor") and not (sub == "list" and o.get("json")):
        print("manifest %s (%s)" % (printable(source[0]), source[1]))
    if sub == "list":
        rows = []
        for n, spec in sorted(servers.items()):
            ident = identity(spec)
            mode = ident["mode"]
            c = load(cache_path(n, spec, ident, legacy_slot(profile)), spec.get("cache_ttl", 604800)) \
                if not spec.get("no_cache") and ident["reusable"] else {}
            rows.append({"name": n, "mode": mode, "cached": bool(c), "tools": len(c.get("tools/list", {}).get("tools", [])),
                         "manifest": source[0] if source else "", "source": source[1] if source else ""})
        if o.get("json"):
            print(json.dumps(rows))
        else:
            for r in rows:
                print(label(r["name"]), r["mode"], ("%d tools cached" % r["tools"]) if r["cached"] else "no cache")
        return 0
    if sub in ("warm", "doctor"):
        rc = 0
        for n in names:
            if n not in servers:
                print(label(n), "unknown server")
                rc = 1
                continue
            t = time.monotonic()
            s = Sleepy(n, servers[n], True)
            failure = s.run(profile)
            if failure or (s.ttl and not s.saved):
                rc = 1
            print("%s %s %s %d tools %.3fs cache=%s" % (
                  label(n), s.mode, "FAIL " + bounded(printable(failure), 300) if failure else "ok",
                  len(s.cache.get("tools/list", {}).get("tools", [])), time.monotonic() - t,
                  "saved" if s.saved else "unavailable" if s.ttl else "disabled"))
            if s.ttl and not s.saved and not Dir.open():
                print("  cache directory unusable: " + printable(diagnose()))
            if terminated:
                return 1
        return rc
    if name not in servers:
        print("sleepy-mcp: unknown server", file=sys.stderr)
        return 2
    Sleepy(name, servers[name]).run()
    os._exit(0)  # a daemon reader can still own the stdin lock on a signal


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, RecursionError, OverflowError) as exc:
        print("sleepy-mcp: invalid input or file operation failed:", printable(exc), file=sys.stderr)
        sys.exit(1)
