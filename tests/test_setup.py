"""Tests for `setup`, `status` and `unwrap --all` against made-up client configs.

Run: python3 tests/test_setup.py (Python launcher) or with SLEEPY_MCP_BIN=/path/to/sleepy-mcp
(Rust launcher). Every test has its own temporary HOME, cache and project directory; no real
client config is read. PATH starts with a fake `ps`, so the "running now" line is fixed, except
in the one test that checks a real process is named and never signalled (it reads the real
process list, and signals only the process it started)."""
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import warnings

from test_protocol import HERE, INIT, LAUNCH, PY, age_cache

warnings.filterwarnings("ignore", "This process .* is multi-threaded", DeprecationWarning)

FAKE = str(HERE / "fake_server.py")
APP = "Library/Application Support" if sys.platform == "darwin" else ".config"
SELF = os.path.realpath(os.environ["SLEEPY_MCP_BIN"] if os.environ.get("SLEEPY_MCP_BIN") else PY[-1])
VERSION = re.search(r'^version = "([^"]+)"', (HERE.parent / "Cargo.toml").read_text(), re.M).group(1)
WAIT = 120


def script(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)
    return path


def tree(root, skip=()):
    """{relative path: (mode, size, mtime_ns, inode)} for everything under root; just the mode for
    directories, whose times change when a lock or temporary file comes and goes."""
    found = {}
    for dirpath, dirs, files in os.walk(str(root)):
        dirs[:] = [d for d in dirs if os.path.join(dirpath, d) not in skip]
        for name in dirs + [f for f in files if os.path.join(dirpath, f) not in skip]:
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            found[os.path.relpath(p, str(root))] = (
                (st.st_mode,) if name in dirs else (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino))
    return found


def exit_code(status):
    return -os.WTERMSIG(status) if os.WIFSIGNALED(status) else os.WEXITSTATUS(status)


def run_pty(argv, env, cwd, answers=(), stdin_null=False, timeout=WAIT):
    """argv with a controlling terminal; `answers` pairs a prompt with the line to type. With
    stdin_null, stdin is /dev/null and questions can only go to /dev/tty."""
    pid, fd = pty.fork()
    if pid == 0:
        try:
            if stdin_null:
                os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
            os.chdir(str(cwd))
            os.execve(argv[0], argv, env)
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
    text = out.decode(errors="replace").replace("\r\n", "\n")
    return exit_code(status), text, [p for p, _ in pending]


@unittest.skipUnless(os.name == "posix", "POSIX fixtures")
class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        self.home = self.root / "home"
        self.home.mkdir()
        self.proj = self.root / "proj"
        self.proj.mkdir()
        self.cache = self.root / "cache"
        (self.root / "tmp").mkdir()
        fakebin = self.root / "fakebin"
        script(fakebin / "ps", '#!/bin/sh\necho "ps $*" >> "%s"\ncat "%s" 2>/dev/null\nexit 0\n'
               % (self.root / "ps-calls", self.root / "ps-out"))
        (self.root / "ps-out").write_text("  123 /usr/bin/claude --resume\n  124 node /x/bin/gemini -p\n"
                                          "  125 /usr/bin/vim notes\n  126 /x/.local/bin/agy -p hi\n")
        self.path = [str(fakebin), os.path.dirname(sys.executable), "/usr/bin", "/bin"]
        self.env = {"HOME": str(self.home), "PATH": os.pathsep.join(self.path), "LANG": "C.UTF-8",
                    "SLEEPY_MCP_CACHE": str(self.cache), "XDG_CACHE_HOME": str(self.root / "xdg"),
                    "TMPDIR": str(self.root / "tmp")}
        if shutil.which("sleepy-mcp", path=self.env["PATH"]):
            self.skipTest("a sleepy-mcp on the system PATH would become the default launcher")

    def run_(self, *args, env=None, cwd=None, timeout=WAIT):
        p = subprocess.run(LAUNCH + list(args), stdin=subprocess.DEVNULL, capture_output=True,
                           env=dict(self.env, **(env or {})), cwd=str(cwd or self.proj),
                           timeout=timeout, start_new_session=True)
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def pty(self, *args, answers=(), stdin_null=False):
        rc, out, left = run_pty(LAUNCH + list(args), self.env, self.proj, answers, stdin_null)
        self.assertEqual(left, [], out)
        return rc, out

    def write(self, rel, data, base=None):
        path = (base or self.home) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data, indent=1))
        return path

    def server(self, log, *extra):
        """A stdio entry for the fake MCP server; each start appends a line to `log`."""
        return {"command": sys.executable, "args": ["-S", FAKE] + list(extra),
                "env": {"FAKE_MCP_STARTLOG": str(self.root / log)}}

    def starts(self, log="starts"):
        path = self.root / log
        return len(path.read_text().splitlines()) if path.exists() else 0

    def wrapped(self, name, launcher=SELF, env=None):
        """An entry exactly as wrap writes it."""
        entry = {"command": launcher, "args": ["--name", name]}
        for k in sorted(env or {}):
            entry["args"] += ["--cache-key-env", k]
        entry["args"] += ["--", sys.executable, "-S", FAKE]
        if env:
            entry["env"] = env
        return entry

    def full_home(self):
        """One config for every client setup knows, plus the project files .mcp.json and
        .agents/mcp_config.json: 18 servers to wrap in 17 files, 4 remote entries, 1 YAML file."""
        s = self.server
        files = {
            ".claude.json": {"numStartups": 4, "mcpServers": {"fake": s("starts"),
                                                              "docs": {"type": "http", "url": "https://example.invalid/mcp"}},
                             "projects": {"/work/p": {"mcpServers": {"nested": s("starts")}}}},
            APP + "/Claude/claude_desktop_config.json": {"mcpServers": {"desktop": s("starts")}},
            ".gemini/config/mcp_config.json": {"mcpServers": {"agy1": dict(s("starts"), disabled=False),
                                                              "web": {"serverUrl": "https://example.invalid/mcp"}}},
            ".gemini/settings.json": {"theme": "dark", "mcpServers": {"gem": s("starts"),
                                                                       "far": {"httpUrl": "https://example.invalid/mcp"}}},
            ".pi/agent/mcp.json": {"mcpServers": {"pi1": s("starts")}},
            ".cursor/mcp.json": {"mcpServers": {"cur": s("starts")}},
            ".codeium/windsurf/mcp_config.json": {"mcpServers": {"wind": s("starts")}},
            APP + "/Code/User/mcp.json": {"servers": {"vs": dict(s("starts"), type="stdio")}, "inputs": []},
            APP + "/Code - Insiders/User/mcp.json": {"servers": {"vsi": s("starts")}},
            ".config/zed/settings.json": {"context_servers": {"zed1": s("starts")}},
            APP + "/Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json":
                {"mcpServers": {"cline1": s("starts")}},
            APP + "/Code/User/globalStorage/rooveterinaryinc.roo-cline/settings/mcp_settings.json":
                {"mcpServers": {"roo1": s("starts")}},
            APP + "/Code/User/globalStorage/kilocode.kilo-code/settings/mcp_settings.json":
                {"mcpServers": {"kilo1": s("starts")}},
            ".continue/mcpServers/tools.json": {"mcpServers": {"cont1": s("starts")}},
        }
        paths = {rel: self.write(rel, data) for rel, data in files.items()}
        paths[".codex/config.toml"] = self.write(".codex/config.toml", (
            'model = "o3"\n\n[mcp_servers.cx]\ncommand = "%s"\nargs = ["-S", "%s"]\n\n'
            '[mcp_servers.cx.env]\nFAKE_MCP_STARTLOG = "%s"\n\n[mcp_servers.remote]\nurl = "https://example.invalid/mcp"\n'
            % (sys.executable, FAKE, self.root / "starts")))
        paths[".mcp.json"] = self.write(".mcp.json", {"mcpServers": {"projsrv": s("starts-project")}}, base=self.proj)
        paths[".agents/mcp_config.json"] = self.write(".agents/mcp_config.json",
                                                      {"mcpServers": {"agyproj": s("starts-project")}}, base=self.proj)
        self.write(".continue/config.yaml", "name: mine\n")
        return {rel: p.read_bytes() for rel, p in paths.items()}, paths


class Setup(Base):
    def test_dry_run_finds_every_client_and_changes_nothing(self):
        self.full_home()
        before = tree(self.root)
        rc, out, err = self.run_(*["setup", "--dry-run"])
        self.assertEqual((rc, err), (0, ""), out)
        for client, shown in [("Claude Code", "~/.claude.json"), ("Claude Code", ".mcp.json"),
                              ("Claude Desktop", "claude_desktop_config.json"), ("Codex CLI", "~/.codex/config.toml"),
                              ("Antigravity CLI", "~/.gemini/config/mcp_config.json"),
                              ("Antigravity CLI", "/proj/.agents/mcp_config.json"),
                              ("Gemini CLI (deprecated)", "~/.gemini/settings.json"), ("pi", "~/.pi/agent/mcp.json"),
                              ("Cursor", "~/.cursor/mcp.json"), ("Windsurf", "~/.codeium/windsurf/mcp_config.json"),
                              ("VS Code", "Code/User/mcp.json"), ("VS Code Insiders", "Code - Insiders/User/mcp.json"),
                              ("Zed", "~/.config/zed/settings.json"), ("Cline", "cline_mcp_settings.json"),
                              ("Roo Code", "rooveterinaryinc.roo-cline"), ("Kilo Code", "kilocode.kilo-code"),
                              ("Continue", "~/.continue/mcpServers/tools.json")]:
            self.assertTrue(any(line.lstrip().startswith(client) and shown in line for line in out.splitlines()),
                            "%s %s not in the table:\n%s" % (client, shown, out))
        self.assertRegex(out, r"Claude Code\s+~/\.claude\.json\s+2\s+0\s+2\s+1 remote\n")
        self.assertRegex(out, r"Codex CLI\s+~/\.codex/config\.toml\s+1\s+0\s+1\s+1 remote\n")
        self.assertRegex(out, r"Antigravity CLI\s+~/\.gemini/config/mcp_config\.json\s+1\s+0\s+1\s+1 remote\n")
        self.assertRegex(out, r"Gemini CLI \(deprecated\)\s+~/\.gemini/settings\.json\s+1\s+0\s+1\s+1 remote\n")
        self.assertIn("~/.claude.json: fake, nested", out)
        self.assertIn("~/.gemini/config/mcp_config.json: agy1", out)
        self.assertIn("~/.gemini/config/mcp_config.json: web (remote server)", out)
        self.assertIn("~/.gemini/settings.json: far (remote server)", out)
        self.assertIn("Not editable by setup (YAML; edit by hand):\n    Continue: ~/.continue/config.yaml", out)
        self.assertIn("Dry run: nothing changed. Run `sleepy-mcp setup` to wrap 18 servers in 17 files.", out)
        self.assertEqual(tree(self.root), before)

    def test_without_a_terminal_it_changes_nothing_and_prints_the_yes_command(self):
        self.full_home()
        before = tree(self.root, skip={str(self.root / "ps-calls")})
        rc, out, err = self.run_("setup")
        self.assertEqual(rc, 1, out + err)
        self.assertIn("Close running agent sessions first", out)
        self.assertIn("Running now (best effort): Claude Code, Antigravity CLI, Gemini CLI.", out)
        self.assertIn("No terminal to ask on; nothing changed. To go ahead without being asked, run:", out)
        line = out.splitlines()[out.splitlines().index(
            "No terminal to ask on; nothing changed. To go ahead without being asked, run:") + 1]
        self.assertTrue(line.startswith("  ") and line.endswith(" setup --yes") and SELF in line, line)
        self.assertEqual(tree(self.root, skip={str(self.root / "ps-calls")}), before)
        self.assertEqual(self.starts() + self.starts("starts-project"), 0)

    def test_yes_wraps_with_private_backups_and_is_idempotent(self):
        original, paths = self.full_home()
        rc, out, err = self.run_("setup", "--yes", "--no-warm")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn("  wrapped 2 in ~/.claude.json (backup ~/.claude.json.bak)", out)
        self.assertIn("Done. Restart running agent sessions", out)
        self.assertNotIn("Start ", out)
        for rel, path in paths.items():
            backup = Path(str(path) + ".bak")
            self.assertEqual(backup.read_bytes(), original[rel], rel)
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600, rel)
            text = path.read_text()
            if rel.endswith(".toml"):
                self.assertIn('command = "%s"' % SELF, text)
                self.assertIn('url = "https://example.invalid/mcp"', text)
                continue
            data = json.loads(text)
            entries = [data.get(k) or {} for k in ("mcpServers", "servers", "context_servers")]
            entries += [p["mcpServers"] for p in data.get("projects", {}).values()]
            stdio = [e for group in entries for e in group.values() if "command" in e]
            self.assertTrue(stdio, rel)
            for e in stdio:
                self.assertEqual(e["command"], SELF, rel)
                self.assertEqual(e["args"][-3:], [sys.executable, "-S", FAKE], rel)
                self.assertIn("FAKE_MCP_STARTLOG", e["args"], rel)
        self.assertEqual(json.loads(paths[".claude.json"].read_text())["numStartups"], 4)
        agy = json.loads(paths[".gemini/config/mcp_config.json"].read_text())["mcpServers"]
        self.assertIs(agy["agy1"]["disabled"], False, "client keys stay on the outer entry")
        self.assertEqual(agy["web"], {"serverUrl": "https://example.invalid/mcp"})
        self.assertEqual(self.starts() + self.starts("starts-project"), 0, "--no-warm starts nothing")
        after = tree(self.root, skip={str(self.root / "ps-calls")})
        for args in (["setup", "--yes", "--no-warm"], ["setup", "--yes"], ["setup", "--dry-run"], ["setup"]):
            rc, out, err = self.run_(*args)
            self.assertEqual((rc, err), (0, ""), out)
            self.assertIn("Nothing to wrap: every stdio server found already goes through sleepy-mcp.", out)
        self.assertEqual(tree(self.root, skip={str(self.root / "ps-calls")}), after)
        self.assertEqual(self.starts(), 0)

    def test_server_checks_never_fail_setup_and_skip_project_servers(self):
        self.write(".claude.json", {"mcpServers": {
            "good": self.server("starts-good"),
            "broken": {"command": sys.executable,
                       "args": ["-S", "-c", "import sys; sys.stderr.write('need a token\\n'); sys.exit(3)"]}}})
        self.write(".gemini/settings.json", {"mcpServers": {"good2": self.server("starts-good2")}})
        self.write(".mcp.json", {"mcpServers": {"proj": self.server("starts-project")}}, base=self.proj)
        rc, out, err = self.run_("setup", "--yes")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertRegex(out, r"\[\d/3\] ok    good: started in \d")
        self.assertRegex(out, r"\[\d/3\] ok    good2: started in \d")
        self.assertRegex(out, r"\[\d/3\] FAIL  broken: .+\n          last output: need a token\n")
        self.assertNotIn("MCP server log", out, "doctor's pointer to the client's log does not apply to setup")
        self.assertIn("Started 2 of 3.", out)
        self.assertIn("A failed check changes nothing", out)
        self.assertIn("Not started: 1 server from ./.mcp.json, a project file", out)
        self.assertEqual((self.starts("starts-good"), self.starts("starts-good2"), self.starts("starts-project")),
                         (1, 1, 0))
        self.assertEqual(list(self.cache.glob("*.json")) if self.cache.exists() else [], [],
                         "a check keeps no listing: no host would ever reuse a synthetic client's")
        self.assertIn(SELF, (self.proj / ".mcp.json").read_text(), "the project file is wrapped all the same")

    def test_the_check_passes_a_codex_entrys_env_to_the_server(self):
        """Codex starts a server with its table's `env` (an [env] sub-table or an inline table), so
        the check does too, as it does for a JSON entry's env. The server here starts only with
        both values exactly as written (a basic string with an escape and a literal string)."""
        token, other = 'se"cret', "c:\\dir y"
        gate = script(self.root / "gate.py", "import os, sys\n"
                      "if (os.environ.get('TOKEN'), os.environ.get('OTHER')) != (%r, %r):\n"
                      "    sys.stderr.write('need a token\\n'); sys.exit(3)\n"
                      "os.execv(sys.executable, [sys.executable, '-S', %r] + sys.argv[1:])\n" % (token, other, FAKE))

        def head(name, *extra):
            return "[mcp_servers.%s]\ncommand = %s\nargs = %s\n" % (
                name, json.dumps(sys.executable), json.dumps(["-S", str(gate)] + list(extra)))
        self.write(".codex/config.toml", "".join([
            head("table"), "\n[mcp_servers.table.env]\n",
            r'TOKEN = "se\"cret"  # a comment' "\n",
            r"OTHER = 'c:\dir y'" "\n\n",
            head("inline", "--era", "dual"),
            r"""env = { TOKEN = "se\"cret", OTHER = 'c:\dir y' }""" "\n\n",
            head("unread", "--era", "modern"),
            r"""env = { TOKEN = "se\u0022cret\e", OTHER = 'c:\dir y' }""" "\n"]))
        rc, out, err = self.run_("setup", "--yes")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertRegex(out, r"\[\d/3\] ok    table: started in \d")
        self.assertRegex(out, r"\[\d/3\] ok    inline: started in \d")
        # A TOML-only escape (\e) is not read, so that value is left out and the check says why.
        self.assertRegex(out, r"\[\d/3\] FAIL  unread: .+\n          last output: need a token\n")
        self.assertIn("Started 2 of 3.", out)

    def test_names_a_link_on_path_to_itself_rather_than_the_real_file(self):
        """A `sleepy-mcp` on PATH that leads to this launcher (as Homebrew's bin link leads to its
        versioned Cellar copy) is what configs name, so an upgrade keeps them working; another
        `sleepy-mcp` earlier on PATH is not this launcher and is passed over."""
        decoy = script(self.root / "decoy" / "sleepy-mcp", "#!/bin/sh\nexit 0\n")
        brew = self.root / "brew" / "bin"
        brew.mkdir(parents=True)
        (brew / "sleepy-mcp").symlink_to(SELF)
        cfg = self.write(".claude.json", {"mcpServers": {"fake": self.server("starts")}})
        env = {"PATH": os.pathsep.join([str(decoy.parent), "relative", str(brew)] + self.path)}
        rc, out, err = self.run_("setup", "--yes", "--no-warm", env=env)
        self.assertEqual((rc, err), (0, ""), out)
        self.assertEqual(json.loads(cfg.read_text())["mcpServers"]["fake"]["command"], str(brew / "sleepy-mcp"))
        rc, out, err = self.run_("status", "--json", env=env)
        self.assertEqual(json.loads(out)["configs"][0]["servers"][0]["launcher"]["state"], "current")
        rc, out, err = self.run_("setup", "--dry-run", env=env)
        self.assertIn("Nothing to wrap", out)
        # Without the link (only the decoy on PATH), the launcher's own file.
        rc, out, err = self.run_("wrap", str(self.write("other.json", {"mcpServers": {"s": self.server("x")}})),
                                 env={"PATH": os.pathsep.join([str(decoy.parent)] + self.path)})
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["mcpServers"]["s"]["command"], SELF)

    def test_asks_on_the_terminal(self):
        self.write(".claude.json", {"mcpServers": {"good": self.server("starts")}})
        rc, out = self.pty("setup", answers=[("Wrap 1 server in 1 file? [y/N] ", "")])
        self.assertEqual(rc, 0, out)
        self.assertIn("Nothing changed.", out)
        self.assertNotIn(SELF, (self.home / ".claude.json").read_text())
        rc, out = self.pty("setup", answers=[("Wrap 1 server in 1 file? [y/N] ", "y"),
                                             ("Start the newly wrapped server once now, to check it starts and "
                                              "pre-download its packages? [Y/n] ", "n")])
        self.assertEqual(rc, 0, out)
        self.assertIn(SELF, (self.home / ".claude.json").read_text())
        self.assertNotIn("Started", out)
        self.assertEqual(self.starts(), 0)

    def test_asks_on_dev_tty_when_stdin_is_not_a_terminal(self):
        self.write(".claude.json", {"mcpServers": {"good": self.server("starts")}})
        rc, out = self.pty("setup", stdin_null=True, answers=[("[y/N] ", "yes"), ("[Y/n] ", "")])
        self.assertEqual(rc, 0, out)
        self.assertIn(SELF, (self.home / ".claude.json").read_text())
        self.assertIn("Started 1 of 1.", out)
        self.assertEqual(self.starts(), 1)

    def test_files_it_cannot_edit_safely_are_left_alone(self):
        real = self.write("elsewhere/claude.json", {"mcpServers": {"linked": self.server("starts")}}, base=self.root)
        (self.home / ".claude.json").symlink_to(real)
        cursor = self.write(".cursor/mcp.json", {"mcpServers": {"hard": self.server("starts")}})
        os.link(str(cursor), str(self.root / "second-name.json"))
        zed = self.write(".config/zed/settings.json", '// Zed settings\n{"context_servers": {}}\n')
        codex = self.write(".codex/config.toml", 'model = "o3"\n')
        gemini = self.write(".gemini/settings.json", {"mcpServers": {
            "keyed": {"command": "x", "envFile": ".env"}, "odd": {"command": ["x"]},
            "far": {"url": "https://example.invalid/mcp"}}})
        (self.home / ".pi/agent/mcp.json").mkdir(parents=True)
        untouched = {p: p.read_bytes() for p in (cursor, zed, codex, gemini)}
        rc, out, err = self.run_("setup", "--yes", "--no-warm")
        self.assertEqual(rc, 0, out)
        self.assertEqual(err, "sleepy-mcp: %s is a link; editing %s\n" % (self.home / ".claude.json", real))
        self.assertRegex(out, r"Cursor\s+~/\.cursor/mcp\.json\s+-\s+-\s+-\s+whole file\n")
        self.assertIn("~/.cursor/mcp.json: has other hard links, which replacing it would split", out)
        self.assertIn("~/.config/zed/settings.json: not plain JSON (comments or trailing commas?), which setup cannot edit", out)
        self.assertIn("~/.pi/agent/mcp.json: not a regular file", out)
        self.assertRegex(out, r"Codex CLI\s+~/\.codex/config\.toml\s+0\s+0\s+0\s+-\n")
        self.assertRegex(out, r"Gemini CLI \(deprecated\)\s+~/\.gemini/settings\.json\s+2\s+0\s+0\s+1 remote, 2 unsupported\n")
        self.assertIn("~/.gemini/settings.json: keyed (not wrapped: ", out)
        self.assertIn("~/.gemini/settings.json: odd (its command is not a non-empty string)", out)
        self.assertIn("  wrapped 1 in ~/.claude.json (backup %s.bak)" % real, out)
        self.assertTrue((self.home / ".claude.json").is_symlink(), "the link stays a link")
        self.assertIn(SELF, real.read_text())
        for p, data in untouched.items():
            self.assertEqual(p.read_bytes(), data, p)

    def test_updates_an_entry_whose_variable_is_not_keyed_yet(self):
        entry = self.wrapped("old", env={"TOKEN": "x"})
        entry["args"] = entry["args"][:2] + entry["args"][4:]  # as an older wrap wrote it
        self.write(".claude.json", {"mcpServers": {"old": entry, "new": self.wrapped("new")}})
        rc, out, _ = self.run_("setup", "--dry-run")
        self.assertEqual(rc, 0, out)
        self.assertIn("To update (wrapped, but a variable is not keyed yet):\n"
                      "    ~/.claude.json: old (missing --cache-key-env for TOKEN)", out)
        self.assertIn("Run `sleepy-mcp setup` to update 1 wrapped server in 1 file.", out)
        rc, out, _ = self.run_("setup", "--yes")
        self.assertEqual(rc, 0, out)
        self.assertIn("  updated 1 in ~/.claude.json", out)
        self.assertNotIn("Start", out, "only newly wrapped servers are checked")
        args = json.loads((self.home / ".claude.json").read_text())["mcpServers"]["old"]["args"]
        self.assertEqual(args[:4], ["--name", "old", "--cache-key-env", "TOKEN"])

    def test_nothing_to_do(self):
        rc, out, _ = self.run_("setup")
        self.assertEqual(rc, 0, out)
        self.assertIn("No MCP client configs found.", out)
        self.write(".gemini/settings.json", {"theme": "dark"})
        # Antigravity CLI creates an empty mcp_config.json on its first start: no servers, not an error.
        self.write(".gemini/config/mcp_config.json", "")
        self.write(".agents/mcp_config.json", " \n\t\r\n", base=self.proj)
        rc, out, _ = self.run_("setup")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"Antigravity CLI\s+~/\.gemini/config/mcp_config\.json\s+0\s+0\s+0\s+-\n")
        self.assertNotIn("Left alone", out)
        self.assertIn("Nothing to wrap: no stdio MCP servers found.", out)
        self.assertFalse((self.root / "ps-calls").exists())
        rc, out, _ = self.run_("status")
        self.assertEqual(rc, 0, out)
        self.assertIn("Antigravity CLI  ~/.gemini/config/mcp_config.json: no MCP servers\n", out)

    def test_running_clients_are_named_and_never_signalled(self):
        # Processes whose command lines start with ".../gemini" and ".../agy" (Antigravity CLI). Not
        # links to `sleep`: coreutils that dispatch on argv[0] (uutils, as on newer Ubuntu) refuse an
        # unknown name and exit at once.
        realbin = self.root / "realbin"
        realbin.mkdir()
        children = []
        for name in ("gemini", "agy"):
            if sys.platform == "darwin":  # BSD sleep ignores its name; a venv or toolcache python may re-exec
                (realbin / name).symlink_to(shutil.which("sleep"))
                argv = [str(realbin / name), "120"]
            else:
                (realbin / name).symlink_to(sys.executable)
                argv = [str(realbin / name), "-c", "import time; time.sleep(120)"]
            child = subprocess.Popen(argv, start_new_session=True)
            self.addCleanup(child.wait)
            self.addCleanup(child.kill)
            children.append(child)
        self.write(".claude.json", {"mcpServers": {"good": self.server("starts")}})
        path = os.pathsep.join(self.path[1:])  # the real ps
        rc, out, _ = self.run_("setup", "--yes", "--no-warm", env={"PATH": path})
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"Running now \(best effort\): .*Antigravity CLI, .*Gemini CLI")
        for child in children:
            self.assertIsNone(child.poll(), "setup must never signal a client")
        self.assertIn(SELF, (self.home / ".claude.json").read_text())

    def test_antigravity_cli_files_and_the_deprecated_gemini_cli(self):
        """Antigravity CLI (agy) reads ~/.gemini/config/mcp_config.json and a project's
        .agents/mcp_config.json: mcpServers with command, args and env, `serverUrl` or `url` for a
        remote server. It never reads Gemini CLI's ~/.gemini/settings.json, which keeps its own row,
        marked deprecated. agy writes its file 0600; the edit keeps that."""
        agy = self.write(".gemini/config/mcp_config.json", {"mcpServers": {
            "a1": dict(self.server("starts-a1"), disabled=False),
            "web": {"serverUrl": "https://example.invalid/mcp", "disabled": False},
            "web2": {"url": "https://example.invalid/mcp", "headers": {"X": "y"}}}})
        agy.chmod(0o600)
        self.write(".gemini/settings.json", {"mcpServers": {"g1": self.server("starts-g1")}})
        self.write(".agents/mcp_config.json", {"mcpServers": {"p1": self.server("starts-project")}}, base=self.proj)
        self.write(".mcp.json", {"mcpServers": {"p2": self.server("starts-project")}}, base=self.proj)
        rc, out, err = self.run_("setup", "--dry-run")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn("sleepy-mcp setup: MCP client configs under ~ (and ./.mcp.json, ./.agents/mcp_config.json)", out)
        self.assertRegex(out, r"Antigravity CLI\s+~/\.gemini/config/mcp_config\.json\s+1\s+0\s+1\s+2 remote\n")
        self.assertRegex(out, r"Antigravity CLI\s+\S+/proj/\.agents/mcp_config\.json\s+1\s+0\s+1\s+-\n")
        self.assertRegex(out, r"Gemini CLI \(deprecated\)\s+~/\.gemini/settings\.json\s+1\s+0\s+1\s+-\n")
        rc, out, err = self.run_("setup", "--yes")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertRegex(out, r"\[\d/2\] ok    a1: started in \d")
        self.assertRegex(out, r"\[\d/2\] ok    g1: started in \d")
        self.assertIn("Not started: 2 servers from ./.mcp.json and ./.agents/mcp_config.json, project files "
                      "(your agent asks before it starts project servers).", out)
        self.assertEqual((self.starts("starts-a1"), self.starts("starts-g1"), self.starts("starts-project")), (1, 1, 0))
        data = json.loads(agy.read_text())["mcpServers"]
        self.assertEqual((data["a1"]["command"], data["a1"]["args"][:2]), (SELF, ["--name", "a1"]))
        self.assertIs(data["a1"]["disabled"], False)
        self.assertEqual(data["web"], {"serverUrl": "https://example.invalid/mcp", "disabled": False})
        self.assertEqual(data["web2"], {"url": "https://example.invalid/mcp", "headers": {"X": "y"}})
        self.assertEqual(agy.stat().st_mode & 0o777, 0o600)
        self.assertIn(SELF, (self.proj / ".agents/mcp_config.json").read_text())
        rc, out, err = self.run_("status")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn("Antigravity CLI  ~/.gemini/config/mcp_config.json: 1 wrapped, 2 remote\n", out)
        self.assertIn("Gemini CLI (deprecated)  ~/.gemini/settings.json: 1 wrapped\n", out)
        doc = json.loads(self.run_("status", "--json")[1])
        self.assertEqual([c["client"] for c in doc["configs"]],
                         ["Claude Code", "Antigravity CLI", "Antigravity CLI", "Gemini CLI"])
        rc, out, err = self.run_("unwrap", "--all")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn("Unwrapped 4 servers in 4 files.", out)
        self.assertEqual(json.loads(agy.read_text())["mcpServers"]["a1"], dict(self.server("starts-a1"), disabled=False))


class Status(Base):
    def launchers(self):
        same = self.root / "same" / os.path.basename(SELF)
        same.parent.mkdir()
        shutil.copy2(SELF, str(same))
        return {
            "cur": SELF, "same": str(same),
            "other": str(script(self.root / "other" / "sleepy-mcp", '#!/bin/sh\nVERSION = "0.0.1"\n')),
            "unknown": str(script(self.root / "unknown" / "sleepy-mcp", "#!/bin/sh\nexit 0\n")),
            "gone": str(self.root / "gone" / "sleepy-mcp"),
        }

    def doctor(self, name):
        p = subprocess.run(LAUNCH + ["doctor", "--name", name, "--", sys.executable, "-S", FAKE],
                           stdin=subprocess.DEVNULL, capture_output=True, env=self.env, timeout=WAIT,
                           start_new_session=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_cache_and_launcher_states(self):
        ls = self.launchers()
        servers = {
            "fresh": self.wrapped("fresh"), "expired": self.wrapped("expired"),
            "missing": self.wrapped("missing"),
            "disabled": dict(self.wrapped("disabled"), args=["--name", "disabled", "--cache-ttl", "0", "--",
                                                              sys.executable, "-S", FAKE]),
            "same": self.wrapped("same", ls["same"]), "other": self.wrapped("other", ls["other"]),
            "unknown": self.wrapped("unknown", ls["unknown"]), "gone": self.wrapped("gone", ls["gone"]),
            "plain": self.server("starts"), "far": {"url": "https://example.invalid/mcp"},
            "custom": {"command": SELF, "args": ["serve", "github"]},
        }
        self.write(".claude.json", {"mcpServers": servers})
        self.doctor("expired")
        age_cache(self.root, 8 * 86400)
        self.doctor("fresh")
        before = tree(self.root)
        rc, out, err = self.run_("status", "--json")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertEqual(out.count("\n"), 1, "one line of JSON")
        doc = json.loads(out)
        self.assertEqual((doc["version"], doc["launcher"]), (VERSION, SELF))
        self.assertEqual((doc["cache"]["dir"], doc["cache"]["state"]), (str(self.cache), "ok"))
        self.assertGreaterEqual(doc["cache"]["files"], 2)
        [cfg] = doc["configs"]
        self.assertEqual((cfg["client"], cfg["path"], cfg["error"]), ("Claude Code", str(self.home / ".claude.json"), None))
        self.assertEqual(cfg["counts"], {"wrapped": 9, "unwrapped": 1, "remote": 1, "unsupported": 0})
        got = {s["name"]: s for s in cfg["servers"]}
        self.assertEqual({n: s["state"] for n, s in got.items()},
                         dict({n: "wrapped" for n in servers}, plain="unwrapped", far="remote", custom="custom"))
        cache = {n: got[n]["cache"]["state"] for n in ("fresh", "expired", "missing", "disabled")}
        self.assertEqual(cache, {"fresh": "fresh", "expired": "expired", "missing": "missing", "disabled": "disabled"})
        self.assertEqual(got["fresh"]["cache"]["tools"], 3)
        self.assertLess(got["fresh"]["cache"]["age"], 600)
        self.assertGreaterEqual(got["expired"]["cache"]["age"], 8 * 86400)
        self.assertEqual(got["fresh"]["cache"]["records"], 1)
        self.assertIsNone(got["plain"]["cache"])
        self.assertIsNone(got["plain"]["launcher"])
        launcher = {n: (got[n]["launcher"]["state"], got[n]["launcher"]["version"])
                    for n in ("fresh", "same", "other", "unknown", "gone", "custom")}
        self.assertEqual(launcher, {"fresh": ("current", VERSION), "same": ("same", VERSION),
                                    "other": ("other", "0.0.1"), "unknown": ("unknown", None),
                                    "gone": ("missing", None), "custom": ("current", VERSION)})
        rc, out, err = self.run_("status")
        self.assertEqual((rc, err), (0, ""), out)
        lines = out.splitlines()
        self.assertEqual(lines[0], "sleepy-mcp %s (%s)" % (VERSION, SELF))
        self.assertRegex(lines[1], r"^cache: %s, \d+ files, " % re.escape(str(self.cache)))
        self.assertIn("Claude Code  ~/.claude.json: 9 wrapped, 1 not wrapped, 1 remote", out)
        self.assertRegex(out, r"\n  fresh +wrapped +cached \d+[sm] ago: 3 tools")
        self.assertRegex(out, r"\n  expired +wrapped +cached 8d ago, expired: 3 tools")
        self.assertRegex(out, r"\n  missing +wrapped +not cached yet\n")
        self.assertRegex(out, r"\n  disabled +wrapped +cache disabled for this server\n")
        self.assertIn("launcher %s (same version)" % ls["same"], out)
        self.assertIn("launcher %s is version 0.0.1, this is %s" % (ls["other"], VERSION), out)
        self.assertIn("launcher %s, version unknown" % ls["unknown"], out)
        self.assertIn("LAUNCHER MISSING: %s" % ls["gone"], out)
        self.assertRegex(out, r"\n  plain +not wrapped\n")
        self.assertRegex(out, r"\n  far +remote\n")
        self.assertRegex(out, r"\n  custom +custom +")
        self.assertIn("1 server is not wrapped: run `sleepy-mcp setup` to wrap it.", out)
        self.assertIn("1 server names a launcher that no longer exists, so the client cannot start it: "
                      "run `sleepy-mcp unwrap --all`, then `sleepy-mcp setup`.", out)
        self.assertEqual(tree(self.root), before, "status writes nothing")
        self.assertEqual(self.starts(), 0, "status starts no server")

    def test_never_creates_the_cache_and_reports_unreadable_files(self):
        self.write(".claude.json", {"mcpServers": {"plain": self.server("starts"), "w": self.wrapped("w")}})
        self.write(".config/zed/settings.json", "// comments\n{}\n")
        self.write(".continue/config.yaml", "name: x\n")
        for args in (["status"], ["status", "--json"]):
            rc, out, err = self.run_(*args)
            self.assertEqual((rc, err), (0, ""), out)
        self.assertFalse(self.cache.exists())
        rc, out, _ = self.run_("status")
        self.assertIn("cache: %s (not created yet)" % self.cache, out)
        self.assertIn("Zed  ~/.config/zed/settings.json: left alone: not plain JSON", out)
        self.assertIn("Continue  ~/.continue/config.yaml: YAML, which setup cannot edit (edit by hand)", out)
        self.assertRegex(out, r"\n  w +wrapped +not cached yet\n")
        doc = json.loads(self.run_("status", "--json")[1])
        self.assertEqual(doc["cache"], {"dir": str(self.cache), "state": "missing", "files": 0, "bytes": 0})
        self.assertEqual(doc["manual"], [{"client": "Continue", "path": "~/.continue/config.yaml", "format": "YAML"}])
        self.assertEqual(self.starts(), 0)

    def test_no_configs(self):
        rc, out, err = self.run_("status")
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("No MCP client configs found under ~ (or ./.mcp.json, ./.agents/mcp_config.json).", out)
        doc = json.loads(self.run_("status", "--json")[1])
        self.assertEqual((doc["configs"], doc["manual"]), ([], []))


class UnwrapAll(Base):
    def test_restores_every_file(self):
        original, paths = self.full_home()
        self.assertEqual(self.run_("setup", "--yes", "--no-warm")[0], 0)
        wrapped = tree(self.root, skip={str(self.root / "ps-calls")})
        rc, out, err = self.run_("unwrap", "--all", "--dry-run")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn("To unwrap:\n    ~/.claude.json: fake, nested\n", out)
        self.assertIn("Dry run: nothing changed.", out)
        self.assertEqual(tree(self.root, skip={str(self.root / "ps-calls")}), wrapped)
        rc, out, err = self.run_("unwrap", "--all")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn("Close running agent sessions first", out)
        self.assertIn("  unwrapped 2 in ~/.claude.json (backup ~/.claude.json.bak.1)", out)
        self.assertIn("Unwrapped 18 servers in 17 files. Restart running agent sessions to use the original commands.", out)
        for rel, path in paths.items():
            if rel.endswith(".toml"):
                self.assertEqual(path.read_bytes(), original[rel])
            else:
                self.assertEqual(json.loads(path.read_text()), json.loads(original[rel]), rel)
            self.assertEqual(Path(str(path) + ".bak.1").stat().st_mode & 0o777, 0o600)
        rc, out, _ = self.run_("unwrap", "--all")
        self.assertEqual(rc, 0, out)
        self.assertIn("Nothing to unwrap: no server in 17 config files goes through sleepy-mcp as wrap writes it.", out)

    def test_leaves_custom_entries_and_says_so(self):
        self.write(".claude.json", {"mcpServers": {"w": self.wrapped("w"),
                                                    "custom": {"command": SELF, "args": ["serve", "github"]}}})
        rc, out, _ = self.run_("unwrap", "--all")
        self.assertEqual(rc, 1, out)
        self.assertIn("Left alone (runs sleepy-mcp, but not as wrap writes it; edit by hand):\n"
                      "    ~/.claude.json: custom (", out)
        data = json.loads((self.home / ".claude.json").read_text())["mcpServers"]
        self.assertEqual(data["w"]["command"], sys.executable)
        self.assertEqual(data["custom"], {"command": SELF, "args": ["serve", "github"]})
        rc, out, _ = self.run_("unwrap", "--all", "--dry-run")
        self.assertEqual(rc, 1, out)
        self.assertIn("Nothing to unwrap", out)


RAW = re.compile(r"os error|Errno|No such file|Permission denied")


class Unreadable(Base):
    """Files that are missing or cannot be read get a plain message naming the file, never the
    operating system's error text."""

    def setUp(self):
        super().setUp()
        if os.geteuid() == 0:
            self.skipTest("root reads every file")

    def lock_out(self, path, mode=0):
        path.chmod(mode)
        self.addCleanup(path.chmod, 0o700 if path.is_dir() else 0o600)

    def test_unreadable_client_configs(self):
        claude = self.write(".claude.json", {"mcpServers": {"a": self.server("starts")}})
        self.lock_out(claude)
        self.write(".codex/config.toml", '[mcp_servers.cx]\ncommand = "x"\n')
        self.lock_out(self.home / ".codex")
        self.write(".gemini/settings.json", {"mcpServers": {"g": self.server("starts")}})
        (self.home / ".cursor").mkdir()
        (self.home / ".cursor/mcp.json").symlink_to(self.root / "nowhere.json")  # dangling: not there
        rc, out, err = self.run_("setup", "--dry-run")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn("~/.claude.json: cannot be read: permission denied", out)
        self.assertIn("~/.codex/config.toml: cannot be read: permission denied", out)
        self.assertNotIn("Cursor", out)
        rc, out, err = self.run_("status")
        self.assertEqual((rc, err), (0, ""), out)
        self.assertIn("Claude Code  ~/.claude.json: left alone: cannot be read: permission denied", out)
        self.assertIn("Codex CLI  ~/.codex/config.toml: left alone: cannot be read: permission denied", out)
        doc = json.loads(self.run_("status", "--json")[1])
        self.assertEqual({c["client"]: c["error"] for c in doc["configs"]},
                         {"Claude Code": "cannot be read: permission denied",
                          "Codex CLI": "cannot be read: permission denied", "Gemini CLI": None})
        for args in (["setup", "--dry-run"], ["status"], ["status", "--json"], ["unwrap", "--all"]):
            self.assertNotRegex("".join(map(str, self.run_(*args))), RAW, args)

    def test_a_failed_edit_names_the_file_once(self):
        self.write(".gemini/settings.json", {"mcpServers": {"g": self.server("starts")}})
        self.write(".claude.json", {"mcpServers": {"a": self.server("starts")}})
        self.lock_out(self.home / ".gemini", 0o500)
        rc, out, err = self.run_("setup", "--yes", "--no-warm")
        self.assertEqual(rc, 1, out + err)
        self.assertIn("  FAILED ~/.gemini/settings.json: another sleepy-mcp edit holds "
                      ".settings.json.sleepy-mcp.lock, or its directory is not writable\n", out)
        self.assertIn("  wrapped 1 in ~/.claude.json", out)
        self.assertNotRegex(out + err, RAW)

    def test_list_without_a_manifest(self):
        manifest = self.home / ".config/sleepy-mcp/servers.json"
        hint = "Run `sleepy-mcp setup` to wrap your existing client configs, or see docs/USAGE.md."
        self.assertEqual(self.run_("list"), (0, "No servers manifest found at %s. %s\n" % (manifest, hint), ""))
        self.assertEqual(self.run_("list", "--json"), (0, "[]\n", ""))
        for args in (["serve", "x"], ["doctor"], ["warm"], ["x"]):
            with self.subTest(args=args):
                self.assertEqual(self.run_(*args), (1, "", "sleepy-mcp: no servers manifest found at %s. %s\n"
                                                    % (manifest, hint)))
        nope = self.root / "nope.json"
        self.assertEqual(self.run_("--config", str(nope), "list"),
                         (1, "", "sleepy-mcp: no servers manifest found at %s (from --config)\n" % nope))
        self.assertEqual(self.run_("list", env={"SLEEPY_MCP_CONFIG": str(nope)}),
                         (1, "", "sleepy-mcp: no servers manifest found at %s (from SLEEPY_MCP_CONFIG)\n" % nope))
        self.write(".config/sleepy-mcp/servers.json", {"servers": {}})
        self.lock_out(manifest)
        for args in (["list"], ["serve", "x"]):
            self.assertEqual(self.run_(*args), (1, "", "sleepy-mcp: cannot read the servers manifest %s: "
                                                "permission denied\n" % manifest))
        manifest.chmod(0o600)
        self.assertEqual(self.run_("list"), (0, "manifest %s (user)\n" % manifest, ""))


class Options(Base):
    def test_options_belong_to_their_command(self):
        for args, message in [
                (["setup", "--all"], "--all applies only to unwrap"),
                (["status", "--yes"], "--yes applies only to setup"),
                (["status", "--no-warm"], "--no-warm applies only to setup"),
                (["status", "--dry-run"], "--dry-run applies only to setup and unwrap --all"),
                (["unwrap", "--dry-run", "x.json"], "--dry-run applies only to setup and unwrap --all"),
                (["wrap", "--yes", "x.json"], "--yes applies only to setup"),
                (["--yes", "--", sys.executable, FAKE], "--yes applies only to setup"),
                (["--all", "--", sys.executable, FAKE], "--all applies only to unwrap"),
                (["doctor", "--no-warm", "--", sys.executable, FAKE], "--no-warm applies only to setup"),
                (["setup", "extra"], "setup takes no file or command"),
                (["status", "x.json"], "status takes no file or command"),
                (["status", "--", "cmd"], "status takes no file or command"),
                (["unwrap", "--all", "x.json"], "unwrap takes no file or command"),
                (["setup", "--yes=1"], "unexpected value")]:
            with self.subTest(args=args):
                rc, out, err = self.run_(*args)
                self.assertEqual((rc, out), (2, ""), err)
                self.assertIn(message, err)
        self.assertEqual(self.starts(), 0)

    def test_help_lists_the_new_commands(self):
        rc, out, err = self.run_("--help")
        self.assertEqual(rc, 0)
        for line in ["setup [--yes] [--dry-run] [--no-warm]", "status [--json]", "unwrap --all [--dry-run]"]:
            self.assertIn(line, out + err)

    def test_a_manifest_server_named_setup_still_serves(self):
        self.write(".config/sleepy-mcp/servers.json",
                   {"servers": {"setup": {"command": sys.executable, "args": ["-S", FAKE]}}})
        p = subprocess.Popen(LAUNCH + ["serve", "setup"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=self.env, cwd=str(self.proj), start_new_session=True)
        try:
            p.stdin.write((json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": INIT}) + "\n").encode())
            p.stdin.flush()
            ready, _, _ = select.select([p.stdout], [], [], 30)
            self.assertTrue(ready, "no answer from serve setup")
            reply = json.loads(p.stdout.readline())
            self.assertEqual(reply["id"], 1)
            self.assertIn("serverInfo", reply["result"])
        finally:
            p.stdin.close()
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
            p.stdout.close()
            p.stderr.close()


if __name__ == "__main__":
    unittest.main()
