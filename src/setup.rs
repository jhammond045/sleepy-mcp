//! `setup`, `status` and `unwrap --all`: find the MCP client configs under the user's home (and the
//! project files `.mcp.json` and `.agents/mcp_config.json` in the current directory), show what
//! sleepy-mcp would change, and change it with wrap's locked, backed-up, atomic in-place edit. None of this runs in serve mode, where
//! stdout is the MCP channel.
use crate::{cache, config, transport, wrap, Opts};
use serde_json::{json, Value};
use std::{
    cell::RefCell,
    collections::VecDeque,
    fs,
    io::{BufRead, IsTerminal, Read, Write},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::{mpsc, Arc, Mutex},
    thread,
    time::{Duration, Instant},
};

/// Servers checked at once after setup, and how long one check may take (doctor's own start
/// deadline is 120 s).
const PARALLEL: usize = 3;
const CHECK_SECS: u64 = 150;
const DEFAULT_TTL: u64 = 604800;
const SESSIONS: &str = "Close running agent sessions first: a running client can rewrite its \
config and undo this (Claude Code rewrites ~/.claude.json while it runs).";
/// The project files setup looks for in the current directory, as messages name them.
const PROJECT_FILES: &str = "./.mcp.json, ./.agents/mcp_config.json";
const ORDER: [&str; 10] = [
    "Claude Code",
    "Claude Desktop",
    "Codex CLI",
    "Antigravity CLI",
    "Gemini CLI",
    "pi",
    "Cursor",
    "Windsurf",
    "VS Code",
    "Zed",
];

/// A config file a client reads and, for a project file (from the current directory), its name
/// relative to that directory.
struct Candidate {
    client: &'static str,
    path: PathBuf,
    project: Option<&'static str>,
}

/// A discovered file: what wrap found in it, or why the whole file is left alone.
struct Report {
    client: &'static str,
    path: PathBuf,
    shown: String,
    project: Option<&'static str>,
    error: Option<String>,
    found: Vec<wrap::Found>,
}

impl Report {
    fn count(&self, states: &[&str]) -> usize {
        self.found
            .iter()
            .filter(|f| states.contains(&f.state))
            .count()
    }
    fn names(&self, state: &str) -> Vec<String> {
        self.found
            .iter()
            .filter(|f| f.state == state)
            .map(|f| transport::label(&f.name))
            .collect()
    }
}

/// A client's name in setup's and status's tables. Gemini CLI is deprecated (its successor is
/// Antigravity CLI, `agy`, which reads its own file); its config is still found and wrapped.
fn client_label(client: &str) -> String {
    if client == "Gemini CLI" {
        "Gemini CLI (deprecated)".into()
    } else {
        client.into()
    }
}

fn plural(n: usize, word: &str) -> String {
    format!("{n} {word}{}", if n == 1 { "" } else { "s" })
}

/// `~/...` for a path under the home directory, else the path; escaped for one line of output.
fn shown(p: &Path, home: &str) -> String {
    let s = p.to_string_lossy();
    let h = home.trim_end_matches('/');
    if !h.is_empty() {
        if let Some(rest) = s.strip_prefix(h).filter(|r| r.starts_with('/')) {
            return transport::printable(&format!("~{rest}"));
        }
    }
    transport::printable(&s)
}

/// A word that a POSIX shell reads back unchanged.
fn quote(s: &str) -> String {
    let safe = |c: char| c.is_ascii_alphanumeric() || "@%+=:,./-_".contains(c);
    if !s.is_empty() && s.chars().all(safe) {
        s.to_string()
    } else {
        format!("'{}'", s.replace('\'', "'\\''"))
    }
}

fn home() -> Result<String, String> {
    config::user_home()
        .ok_or_else(|| "no absolute HOME: client configs are looked for under it".into())
}

/// Every file a supported client may read, in display order, whether or not it exists; and the
/// files setup cannot edit (YAML), with their format.
fn candidates(home: &Path, cwd: &Path) -> (Vec<Candidate>, Vec<(&'static str, PathBuf)>) {
    let app = if cfg!(target_os = "macos") {
        home.join("Library/Application Support")
    } else {
        home.join(".config")
    };
    let storage = app.join("Code/User/globalStorage");
    let mut out = vec![];
    let mut add = |client, path: PathBuf, project: Option<&'static str>| {
        out.push(Candidate {
            client,
            path,
            project,
        })
    };
    add("Claude Code", home.join(".claude.json"), None);
    add("Claude Code", cwd.join(".mcp.json"), Some("./.mcp.json"));
    add(
        "Claude Desktop",
        app.join("Claude/claude_desktop_config.json"),
        None,
    );
    add("Codex CLI", home.join(".codex/config.toml"), None);
    // Antigravity CLI (agy): its own file under ~/.gemini, not Gemini CLI's settings.json.
    add(
        "Antigravity CLI",
        home.join(".gemini/config/mcp_config.json"),
        None,
    );
    add(
        "Antigravity CLI",
        cwd.join(".agents/mcp_config.json"),
        Some("./.agents/mcp_config.json"),
    );
    add("Gemini CLI", home.join(".gemini/settings.json"), None);
    add("pi", home.join(".pi/agent/mcp.json"), None);
    add("Cursor", home.join(".cursor/mcp.json"), None);
    add(
        "Windsurf",
        home.join(".codeium/windsurf/mcp_config.json"),
        None,
    );
    add("VS Code", app.join("Code/User/mcp.json"), None);
    add(
        "VS Code Insiders",
        app.join("Code - Insiders/User/mcp.json"),
        None,
    );
    add("Zed", home.join(".config/zed/settings.json"), None);
    add(
        "Cline",
        storage.join("saoudrizwan.claude-dev/settings/cline_mcp_settings.json"),
        None,
    );
    add(
        "Roo Code",
        storage.join("rooveterinaryinc.roo-cline/settings/mcp_settings.json"),
        None,
    );
    add(
        "Kilo Code",
        storage.join("kilocode.kilo-code/settings/mcp_settings.json"),
        None,
    );
    let continue_dir = home.join(".continue/mcpServers");
    let mut listed: Vec<String> = fs::read_dir(&continue_dir)
        .map(|d| {
            d.flatten()
                .filter_map(|e| e.file_name().into_string().ok())
                .filter(|n| !n.starts_with('.'))
                .collect()
        })
        .unwrap_or_default();
    listed.sort();
    let mut manual = vec![("Continue", home.join(".continue/config.yaml"))];
    for n in listed {
        if n.ends_with(".json") {
            add("Continue", continue_dir.join(&n), None);
        } else if n.ends_with(".yaml") || n.ends_with(".yml") {
            manual.push(("Continue", continue_dir.join(&n)));
        }
    }
    manual.retain(|(_, p)| p.is_file());
    (out, manual)
}

/// What wrap (or unwrap) would do to each entry of one file, without writing anything. An error
/// means setup leaves the whole file alone.
fn analyze(path: &Path, launcher: &str, undo: bool) -> Result<Vec<wrap::Found>, String> {
    let unreadable = |e: std::io::Error| format!("cannot be read: {}", crate::io_text(&e));
    let meta = fs::metadata(path).map_err(unreadable)?;
    if !meta.is_file() {
        return Err("not a regular file".into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if meta.nlink() > 1 {
            return Err("has other hard links, which replacing it would split".into());
        }
        if meta.uid() != unsafe { libc::geteuid() } {
            return Err("owned by another user".into());
        }
    }
    let mut raw = vec![];
    fs::File::open(path)
        .and_then(|f| f.take(crate::LIMIT as u64 + 1).read_to_end(&mut raw))
        .map_err(unreadable)?;
    if raw.len() > crate::LIMIT {
        return Err("config too large".into());
    }
    // An empty file holds no servers: Antigravity CLI creates an empty mcp_config.json.
    if raw
        .iter()
        .all(|b| matches!(b, b' ' | b'\t' | b'\n' | b'\r'))
    {
        return Ok(vec![]);
    }
    let toml = path.to_string_lossy().ends_with(".toml");
    let o = Opts {
        survey: Some(RefCell::new(vec![])),
        ..Opts::default()
    };
    let done = wrap::produce(&raw, toml, &o, launcher, undo, &mut vec![]);
    let found = o.survey.map(RefCell::into_inner).unwrap_or_default();
    match done {
        Ok(_) => Ok(found),
        // A settings file without any server container holds no servers.
        Err(_) if toml && !String::from_utf8_lossy(&raw).contains("mcp_servers") => Ok(vec![]),
        Err(e) if !toml && e == wrap::SHAPE => Ok(vec![]),
        Err(e) if e == "invalid JSON" => {
            Err("not plain JSON (comments or trailing commas?), which setup cannot edit".into())
        }
        Err(e) => Err(e),
    }
}

/// The existing candidates, each analyzed once (a file reached by two names counts once).
fn scan(home: &str, launcher: &str, undo: bool) -> (Vec<Report>, Vec<(&'static str, String)>) {
    let cwd = std::env::current_dir().unwrap_or_default();
    let (all, manual) = candidates(Path::new(home), &cwd);
    let mut seen = vec![];
    let mut reports = vec![];
    for c in all {
        // A file that is not there is skipped; one that cannot be looked at is reported.
        if matches!(c.path.try_exists(), Ok(false)) {
            continue;
        }
        let real = fs::canonicalize(&c.path).unwrap_or_else(|_| c.path.clone());
        if seen.contains(&real) {
            continue;
        }
        seen.push(real);
        let (error, found) = match analyze(&c.path, launcher, undo) {
            Ok(found) => (None, found),
            Err(e) => (Some(e), vec![]),
        };
        reports.push(Report {
            client: c.client,
            shown: shown(&c.path, home),
            path: c.path,
            project: c.project,
            error,
            found,
        });
    }
    let manual = manual
        .into_iter()
        .map(|(client, p)| (client, shown(&p, home)))
        .collect();
    (reports, manual)
}

/// An edit's error without the file name it starts with (the line already names the file).
fn why(e: &str, path: &Path) -> String {
    let real = fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    for p in [real, path.to_path_buf()] {
        if let Some(rest) = e.strip_prefix(&format!("{}: ", p.to_string_lossy())) {
            return rest.to_string();
        }
    }
    e.to_string()
}

/// Rows as aligned columns; the `numeric` columns are right-aligned.
fn columns(rows: &[Vec<String>], numeric: &[usize]) -> Vec<String> {
    let n = rows.first().map_or(0, Vec::len);
    let width: Vec<usize> = (0..n)
        .map(|c| rows.iter().map(|r| r[c].chars().count()).max().unwrap_or(0))
        .collect();
    rows.iter()
        .map(|r| {
            let cells: Vec<String> = r
                .iter()
                .enumerate()
                .map(|(c, v)| {
                    let pad = " ".repeat(width[c] - v.chars().count());
                    if numeric.contains(&c) {
                        format!("{pad}{v}")
                    } else {
                        format!("{v}{pad}")
                    }
                })
                .collect();
            format!("  {}", cells.join("  ")).trim_end().to_string()
        })
        .collect()
}

/// Ask a yes/no question on the terminal: stdin when it is one, else the controlling terminal.
/// None when there is no terminal at all. End of input answers no.
fn ask(question: &str, default: bool) -> Option<bool> {
    let mut line = String::new();
    if std::io::stdin().is_terminal() {
        print!("{question}");
        let _ = std::io::stdout().flush();
        if std::io::stdin().lock().read_line(&mut line).is_err() {
            line.clear();
        }
    } else {
        #[cfg(unix)]
        {
            let mut tty = fs::OpenOptions::new()
                .read(true)
                .write(true)
                .open("/dev/tty")
                .ok()?;
            tty.write_all(question.as_bytes()).ok()?;
            if std::io::BufReader::new(&tty).read_line(&mut line).is_err() {
                line.clear();
            }
        }
        #[cfg(not(unix))]
        return None;
    }
    if line.is_empty() {
        println!();
        return Some(false);
    }
    let a = line.trim().to_ascii_lowercase();
    Some(if a.is_empty() {
        default
    } else {
        a == "y" || a == "yes"
    })
}

/// Default signal handling, so Ctrl-C ends a question at once.
fn default_signals() {
    #[cfg(unix)]
    let sigs = [libc::SIGINT, libc::SIGTERM, libc::SIGHUP];
    #[cfg(not(unix))]
    let sigs = [libc::SIGINT, libc::SIGTERM];
    for sig in sigs {
        unsafe {
            libc::signal(sig, libc::SIG_DFL);
        }
    }
}

/// Output of a command run to completion, at most `secs` seconds: (exit status, the first
/// `out_cap` bytes of stdout, the last `err_tail` bytes of stderr). Past the deadline the process
/// (ours) gets SIGTERM, then SIGKILL; its status is then None.
fn capture(
    mut cmd: Command,
    secs: u64,
    out_cap: usize,
    err_tail: usize,
) -> Option<(Option<i32>, Vec<u8>, Vec<u8>)> {
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(if err_tail > 0 {
            Stdio::piped()
        } else {
            Stdio::null()
        });
    let mut child = cmd.spawn().ok()?;
    let (done_tx, done_rx) = mpsc::channel::<()>();
    let mut readers = 0;
    let keep = |r: Box<dyn Read + Send>, head: bool, cap: usize| {
        let buf = Arc::new(Mutex::new(Vec::<u8>::new()));
        let (b, tx) = (buf.clone(), done_tx.clone());
        thread::spawn(move || {
            let mut r = r;
            let mut chunk = [0u8; 8192];
            while let Ok(n) = r.read(&mut chunk) {
                if n == 0 {
                    break;
                }
                let mut b = b.lock().unwrap_or_else(|e| e.into_inner());
                b.extend_from_slice(&chunk[..n]);
                if b.len() > cap {
                    if head {
                        b.truncate(cap);
                    } else {
                        let cut = b.len() - cap;
                        b.drain(..cut);
                    }
                }
            }
            let _ = tx.send(());
        });
        buf
    };
    let out = keep(Box::new(child.stdout.take()?), true, out_cap);
    readers += 1;
    let err = match child.stderr.take() {
        Some(e) => {
            readers += 1;
            keep(Box::new(e), false, err_tail)
        }
        None => Arc::new(Mutex::new(vec![])),
    };
    let deadline = Instant::now() + Duration::from_secs(secs);
    let status = loop {
        match child.try_wait() {
            Ok(Some(s)) => break s.code(),
            Ok(None) if Instant::now() < deadline => thread::sleep(Duration::from_millis(25)),
            Ok(None) => {
                #[cfg(unix)]
                unsafe {
                    libc::kill(child.id() as i32, libc::SIGTERM);
                }
                let grace = Instant::now() + Duration::from_secs(3);
                while Instant::now() < grace && matches!(child.try_wait(), Ok(None)) {
                    thread::sleep(Duration::from_millis(25));
                }
                let _ = child.kill();
                let _ = child.wait();
                break None;
            }
            Err(_) => break None,
        }
    };
    // A descendant may still hold a pipe open: wait a moment, then take what was read.
    let until = Instant::now() + Duration::from_secs(1);
    for _ in 0..readers {
        let left = until.saturating_duration_since(Instant::now());
        if done_rx.recv_timeout(left).is_err() {
            break;
        }
    }
    let take = |b: &Arc<Mutex<Vec<u8>>>| b.lock().unwrap_or_else(|e| e.into_inner()).clone();
    Some((status, take(&out), take(&err)))
}

/// Clients that seem to be running, from the process list (best effort; never signalled).
fn running() -> Vec<&'static str> {
    let mut cmd = Command::new("ps");
    cmd.args(["-A", "-o", "pid=", "-o", "args="]);
    let Some((_, out, _)) = capture(cmd, 3, 4 << 20, 0) else {
        return vec![];
    };
    let me = std::process::id().to_string();
    let mut found = vec![];
    for line in String::from_utf8_lossy(&out).lines() {
        let line = line.trim_start();
        let (pid, args) = line.split_once(' ').unwrap_or((line, ""));
        if pid == me {
            continue;
        }
        if let Some(c) = client_of(args.trim_start()) {
            if !found.contains(&c) {
                found.push(c);
            }
        }
    }
    ORDER.into_iter().filter(|c| found.contains(c)).collect()
}

/// The client a process command line belongs to, if any.
fn client_of(args: &str) -> Option<&'static str> {
    const APPS: [(&str, &str); 5] = [
        ("/Claude.app/Contents/MacOS/", "Claude Desktop"),
        ("/Cursor.app/Contents/MacOS/", "Cursor"),
        ("/Windsurf.app/Contents/MacOS/", "Windsurf"),
        ("/Visual Studio Code.app/Contents/MacOS/", "VS Code"),
        ("/Zed.app/Contents/MacOS/", "Zed"),
    ];
    if let Some((_, c)) = APPS.iter().find(|(p, _)| args.contains(p)) {
        return Some(c);
    }
    let words: Vec<&str> = args.split_whitespace().collect();
    let base = |w: &str| w.rsplit('/').next().unwrap_or(w).to_string();
    let mut prog = base(words.first()?);
    if matches!(prog.as_str(), "node" | "nodejs" | "bun" | "deno") && words.len() > 1 {
        prog = base(words[1]);
    }
    Some(match prog.as_str() {
        "claude" => "Claude Code",
        "Claude" => "Claude Desktop",
        "codex" => "Codex CLI",
        "agy" => "Antigravity CLI",
        "gemini" => "Gemini CLI",
        "pi" => "pi",
        "cursor" | "Cursor" => "Cursor",
        "windsurf" | "Windsurf" => "Windsurf",
        "code" | "code-insiders" => "VS Code",
        "zed" | "zed-editor" | "zeditor" | "Zed" => "Zed",
        _ => return None,
    })
}

fn warn_sessions() {
    println!("{SESSIONS}");
    let now = running();
    if !now.is_empty() {
        println!("Running now (best effort): {}.", now.join(", "));
    }
}

/// This launcher's own command line, for advice and for the server checks.
fn me() -> (PathBuf, Vec<String>) {
    (
        std::env::current_exe().unwrap_or_else(|_| PathBuf::from("sleepy-mcp")),
        vec![],
    )
}

fn me_shown() -> String {
    let (exe, pre) = me();
    std::iter::once(exe.to_string_lossy().into_owned())
        .chain(pre)
        .map(|w| quote(&w))
        .collect::<Vec<_>>()
        .join(" ")
}

/// A newly wrapped server to check: the launcher arguments wrap wrote and the host's variables.
#[derive(Clone)]
struct Job {
    name: String,
    args: Vec<String>,
    env: Vec<(String, String)>,
    cwd: PathBuf,
}

/// Run `doctor` for one server: (started, what to show, the last line the server printed).
fn check(job: &Job) -> (bool, String, String) {
    let (exe, pre) = me();
    let mut cmd = Command::new(exe);
    // --no-cache: the check runs as a synthetic client, whose listing no host would ever reuse.
    cmd.args(pre)
        .arg("doctor")
        .arg("--no-cache")
        .args(&job.args)
        .envs(job.env.iter().map(|(k, v)| (k, v)))
        .current_dir(&job.cwd);
    let Some((status, out, err)) = capture(cmd, CHECK_SECS, 1 << 20, 8192) else {
        return (false, "could not run doctor".into(), String::new());
    };
    let last = String::from_utf8_lossy(&err)
        .lines()
        .rev()
        .map(str::trim)
        .find(|l| !l.is_empty())
        .map(|l| transport::bounded(&transport::printable(l), 200))
        .unwrap_or_default();
    if status.is_none() {
        return (
            false,
            format!("no answer within {CHECK_SECS} s; stopped"),
            last,
        );
    }
    let text = String::from_utf8_lossy(&out);
    let head = format!("{} ", transport::label(&job.name));
    let Some(rest) = text.lines().find_map(|l| l.strip_prefix(head.as_str())) else {
        return (
            false,
            format!("doctor exited with status {}", status.unwrap_or(-1)),
            last,
        );
    };
    let w: Vec<&str> = rest.split(' ').collect();
    let n = w.len();
    if n < 6 || w[n - 3] != "tools" || !w[n - 1].starts_with("cache=") {
        return (false, "unexpected doctor output".into(), last);
    }
    if w[1] == "ok" && n == 6 {
        // Without a cache the check keeps no listing, so it has no tool count to show.
        return (true, format!("started in {}", w[n - 2]), String::new());
    }
    let why = if w[1] == "FAIL" {
        // doctor's pointer to the client's log does not apply here: the last line follows.
        let why = w[2..n - 4].join(" ");
        match why.split_once(" (its stderr is in the client's MCP server log") {
            Some((head, _)) => head.to_string(),
            None => why,
        }
    } else {
        "unexpected doctor output".into()
    };
    (false, why, last)
}

/// Check each server with bounded parallelism, printing a line as each finishes.
fn check_all(jobs: Vec<Job>) -> usize {
    let total = jobs.len();
    let queue = Arc::new(Mutex::new(jobs.into_iter().collect::<VecDeque<_>>()));
    let (tx, rx) = mpsc::channel();
    for _ in 0..PARALLEL.min(total) {
        let (queue, tx) = (queue.clone(), tx.clone());
        thread::spawn(move || loop {
            if transport::terminated() {
                break;
            }
            let Some(job) = queue.lock().unwrap_or_else(|e| e.into_inner()).pop_front() else {
                break;
            };
            let result = check(&job);
            if tx.send((job.name, result)).is_err() {
                break;
            }
        });
    }
    drop(tx);
    let mut ok = 0;
    for (i, (name, (started, text, last))) in rx.iter().enumerate() {
        ok += usize::from(started);
        println!(
            "  [{}/{total}] {}  {}: {text}",
            i + 1,
            if started { "ok  " } else { "FAIL" },
            transport::label(&name)
        );
        if !last.is_empty() {
            println!("          last output: {last}");
        }
    }
    ok
}

pub fn setup(o: &Opts) -> Result<i32, String> {
    default_signals();
    let home = home()?;
    let launcher = wrap::launcher(o);
    // The cat, on a terminal only (stdout is setup's output for people, never MCP).
    crate::logo::banner();
    println!("sleepy-mcp setup: MCP client configs under ~ (and {PROJECT_FILES})");
    println!();
    let (reports, manual) = scan(&home, &launcher, false);
    if reports.is_empty() && manual.is_empty() {
        println!("No MCP client configs found. Run setup again after adding a server to your client, or wrap a config by hand (`sleepy-mcp wrap FILE --in-place`).");
        return Ok(0);
    }
    let mut rows = vec![vec![
        "CLIENT".to_string(),
        "FILE".into(),
        "STDIO".into(),
        "WRAPPED".into(),
        "TO WRAP".into(),
        "LEFT ALONE".into(),
    ]];
    for r in &reports {
        if r.error.is_some() {
            rows.push(vec![
                client_label(r.client),
                r.shown.clone(),
                "-".into(),
                "-".into(),
                "-".into(),
                "whole file".into(),
            ]);
            continue;
        }
        let mut left = vec![];
        for (state, word) in [("remote", "remote"), ("unsupported", "unsupported")] {
            let n = r.count(&[state]);
            if n > 0 {
                left.push(format!("{n} {word}"));
            }
        }
        rows.push(vec![
            client_label(r.client),
            r.shown.clone(),
            r.count(&["wrapped", "stale", "custom", "unwrapped", "unsupported"])
                .to_string(),
            r.count(&["wrapped", "stale", "custom"]).to_string(),
            r.count(&["unwrapped"]).to_string(),
            if left.is_empty() {
                "-".into()
            } else {
                left.join(", ")
            },
        ]);
    }
    for line in columns(&rows, &[2, 3, 4]) {
        println!("{line}");
    }
    let section = |title: &str, lines: Vec<String>| {
        if !lines.is_empty() {
            println!();
            println!("  {title}");
            for l in lines {
                println!("    {l}");
            }
        }
    };
    let per_file = |state: &str| -> Vec<String> {
        reports
            .iter()
            .filter(|r| r.count(&[state]) > 0)
            .map(|r| format!("{}: {}", r.shown, r.names(state).join(", ")))
            .collect()
    };
    section("To wrap:", per_file("unwrapped"));
    let notes = |states: &[&str]| -> Vec<String> {
        let mut out = vec![];
        for r in &reports {
            for f in r.found.iter().filter(|f| states.contains(&f.state)) {
                let note = if f.state == "remote" {
                    "remote server".to_string()
                } else {
                    transport::printable(&f.note)
                };
                out.push(format!(
                    "{}: {} ({note})",
                    r.shown,
                    transport::label(&f.name)
                ));
            }
        }
        out
    };
    section(
        "To update (wrapped, but a variable is not keyed yet):",
        notes(&["stale"]),
    );
    let mut left = notes(&["remote", "unsupported", "custom"]);
    for r in &reports {
        if let Some(e) = &r.error {
            left.push(format!("{}: {}", r.shown, transport::printable(e)));
        }
    }
    section("Left alone:", left);
    section(
        "Not editable by setup (YAML; edit by hand):",
        manual.iter().map(|(c, p)| format!("{c}: {p}")).collect(),
    );
    println!();
    let wrap_n: usize = reports.iter().map(|r| r.count(&["unwrapped"])).sum();
    let update_n: usize = reports.iter().map(|r| r.count(&["stale"])).sum();
    let todo: Vec<&Report> = reports
        .iter()
        .filter(|r| r.count(&["unwrapped", "stale"]) > 0)
        .collect();
    if todo.is_empty() {
        let stdio: usize = reports
            .iter()
            .map(|r| r.count(&["wrapped", "stale", "custom", "unwrapped"]))
            .sum();
        if stdio == 0 {
            println!("Nothing to wrap: no stdio MCP servers found.");
        } else {
            println!("Nothing to wrap: every stdio server found already goes through sleepy-mcp.");
        }
        return Ok(0);
    }
    let what = match (wrap_n, update_n) {
        (w, 0) => format!("Wrap {}", plural(w, "server")),
        (0, u) => format!("Update {}", plural(u, "wrapped server")),
        (w, u) => format!("Wrap {} and update {u}", plural(w, "server")),
    };
    let what = format!("{what} in {}", plural(todo.len(), "file"));
    if o.dry_run {
        println!("Dry run: nothing changed. Run `sleepy-mcp setup` to {}.", {
            let mut w = what.clone();
            w[..1].make_ascii_lowercase();
            w
        });
        return Ok(0);
    }
    warn_sessions();
    if !o.yes {
        match ask(&format!("{what}? [y/N] "), false) {
            None => {
                println!(
                    "No terminal to ask on; nothing changed. To go ahead without being asked, run:"
                );
                println!("  {} setup --yes", me_shown());
                return Ok(1);
            }
            Some(false) => {
                println!("Nothing changed.");
                return Ok(0);
            }
            Some(true) => {}
        }
    }
    // Edits finish once started: a signal is noted and acted on between files.
    transport::signals();
    let mut failed = 0;
    let mut jobs = vec![];
    let mut project_skipped = 0;
    let mut project_files: Vec<&str> = vec![];
    for r in &todo {
        if transport::terminated() {
            break;
        }
        let edit = Opts {
            in_place: true,
            ..Opts::default()
        };
        let src = r.path.to_string_lossy();
        let (w, u) = (r.count(&["unwrapped"]), r.count(&["stale"]));
        match wrap::in_place(&src, &edit, &launcher, false, &mut vec![]) {
            Ok(Some(backup)) => {
                let did = if w > 0 {
                    format!("wrapped {w}")
                } else {
                    format!("updated {u}")
                };
                println!("  {did} in {} (backup {})", r.shown, shown(&backup, &home));
                for f in r.found.iter().filter(|f| f.state == "unwrapped") {
                    if let Some(file) = r.project {
                        project_skipped += 1;
                        if !project_files.contains(&file) {
                            project_files.push(file);
                        }
                        continue;
                    }
                    let job = Job {
                        name: f.name.clone(),
                        args: f.args.clone(),
                        env: f.env.clone(),
                        cwd: PathBuf::from(&home),
                    };
                    if !jobs
                        .iter()
                        .any(|j: &Job| j.args == job.args && j.env == job.env)
                    {
                        jobs.push(job);
                    }
                }
            }
            Ok(None) => println!("  {}: nothing to change any more", r.shown),
            Err(e) => {
                failed += 1;
                println!(
                    "  FAILED {}: {}",
                    r.shown,
                    transport::printable(&why(&e, &r.path))
                );
            }
        }
    }
    if transport::terminated() {
        println!("Interrupted.");
        return Ok(130);
    }
    default_signals();
    let (mut checked, jobs_empty) = (false, jobs.is_empty());
    if !jobs.is_empty() && !o.no_warm {
        println!();
        let go = o.yes
            || ask(
                &format!(
                    "Start {} once now, to check {} and pre-download {}? [Y/n] ",
                    if jobs.len() == 1 {
                        "the newly wrapped server".to_string()
                    } else {
                        format!("each of the {} newly wrapped servers", jobs.len())
                    },
                    if jobs.len() == 1 {
                        "it starts"
                    } else {
                        "they start"
                    },
                    if jobs.len() == 1 {
                        "its packages"
                    } else {
                        "their packages"
                    },
                ),
                true,
            ) == Some(true);
        checked = go;
        if go {
            transport::signals();
            let total = jobs.len();
            let ok = check_all(jobs);
            if transport::terminated() {
                println!("Interrupted.");
                return Ok(130);
            }
            println!("Started {ok} of {total}.");
            if ok < total {
                println!("A failed check changes nothing: the server may need a token or setting that only your agent provides. It is wrapped either way.");
            }
        }
    }
    if project_skipped > 0 && !o.no_warm && (checked || jobs_empty) {
        let (files, kind) = match project_files.as_slice() {
            [one] => (one.to_string(), "a project file"),
            many => (many.join(" and "), "project files"),
        };
        println!(
            "Not started: {} from {files}, {kind} (your agent asks before it starts project servers).",
            plural(project_skipped, "server")
        );
    }
    println!();
    println!("Done. Restart running agent sessions to use the change. Each server still starts once in a client's first session, to fill that client's cache; after that, a session starts it only when a tool needs it.");
    println!("Check with `sleepy-mcp status`; undo with `sleepy-mcp unwrap --all`.");
    Ok(i32::from(failed > 0))
}

pub fn unwrap_all(o: &Opts) -> Result<i32, String> {
    default_signals();
    let home = home()?;
    let launcher = wrap::launcher(o);
    println!("sleepy-mcp unwrap --all: MCP client configs under ~ (and {PROJECT_FILES})");
    let (reports, _) = scan(&home, &launcher, true);
    let todo: Vec<&Report> = reports
        .iter()
        .filter(|r| r.count(&["wrapped"]) > 0)
        .collect();
    let mut custom = vec![];
    let mut unread = vec![];
    for r in &reports {
        for f in r.found.iter().filter(|f| f.state == "custom") {
            custom.push(format!(
                "{}: {} ({})",
                r.shown,
                transport::label(&f.name),
                transport::printable(&f.note)
            ));
        }
        if let Some(e) = &r.error {
            unread.push(format!("{}: {}", r.shown, transport::printable(e)));
        }
    }
    let list = |title: &str, lines: &[String]| {
        if !lines.is_empty() {
            println!("  {title}");
            for l in lines {
                println!("    {l}");
            }
        }
    };
    let names: Vec<String> = todo
        .iter()
        .map(|r| format!("{}: {}", r.shown, r.names("wrapped").join(", ")))
        .collect();
    list("To unwrap:", &names);
    list(
        "Left alone (runs sleepy-mcp, but not as wrap writes it; edit by hand):",
        &custom,
    );
    list("Not checked (setup cannot edit these):", &unread);
    let rc = i32::from(!custom.is_empty());
    if todo.is_empty() {
        println!(
            "Nothing to unwrap: no server in {} goes through sleepy-mcp as wrap writes it.",
            plural(reports.len(), "config file")
        );
        return Ok(rc);
    }
    if o.dry_run {
        println!("Dry run: nothing changed.");
        return Ok(rc);
    }
    warn_sessions();
    transport::signals();
    let (mut failed, mut servers, mut files) = (false, 0, 0);
    for r in &todo {
        if transport::terminated() {
            println!("Interrupted.");
            return Ok(130);
        }
        let edit = Opts {
            in_place: true,
            ..Opts::default()
        };
        let src = r.path.to_string_lossy();
        match wrap::in_place(&src, &edit, &launcher, true, &mut vec![]) {
            Ok(Some(backup)) => {
                let n = r.count(&["wrapped"]);
                servers += n;
                files += 1;
                println!(
                    "  unwrapped {n} in {} (backup {})",
                    r.shown,
                    shown(&backup, &home)
                );
            }
            Ok(None) => println!("  {}: nothing to change any more", r.shown),
            Err(e) => {
                failed = true;
                println!(
                    "  FAILED {}: {}",
                    r.shown,
                    transport::printable(&why(&e, &r.path))
                );
            }
        }
    }
    println!(
        "Unwrapped {} in {}. Restart running agent sessions to use the original commands.",
        plural(servers, "server"),
        plural(files, "file")
    );
    Ok(if failed { 1 } else { rc })
}

/// The version an installed launcher declares, read from the file without running it: the Rust
/// binary's marker, or the Python launcher's `VERSION = "..."` line.
fn file_version(path: &Path) -> Option<String> {
    let mut raw = vec![];
    fs::File::open(path)
        .ok()?
        .take(crate::LIMIT as u64)
        .read_to_end(&mut raw)
        .ok()?;
    let valid = |v: &[u8]| {
        (1..=64).contains(&v.len())
            && v[0].is_ascii_digit()
            && v.iter()
                .all(|c| c.is_ascii_alphanumeric() || b".+-".contains(c))
    };
    let head = &crate::VERSION_MARK.as_bytes()[..crate::MARK_HEAD];
    if let Some(i) = raw.windows(head.len()).position(|w| w == head) {
        let rest = &raw[i + head.len()..];
        if let Some(end) = rest.iter().take(65).position(|&b| b == 1) {
            if valid(&rest[..end]) {
                return Some(String::from_utf8_lossy(&rest[..end]).into_owned());
            }
        }
    }
    for line in raw.split(|&b| b == b'\n') {
        let line = line.strip_suffix(b"\r").unwrap_or(line);
        if let Some(v) = line
            .strip_prefix(b"VERSION = \"")
            .and_then(|r| r.strip_suffix(b"\""))
        {
            if valid(v) {
                return Some(String::from_utf8_lossy(v).into_owned());
            }
        }
    }
    None
}

/// A bare program name found the way a host finds it: the first executable file on PATH.
fn on_path(name: &str) -> Option<PathBuf> {
    let path = std::env::var_os("PATH")?;
    std::env::split_paths(&path)
        .filter(|d| d.is_absolute())
        .map(|d| d.join(name))
        .find(|p| {
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                fs::metadata(p).is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
            }
            #[cfg(not(unix))]
            p.is_file()
        })
}

/// Whether a wrapped entry's launcher is still there, and which version it is.
fn launcher_state(cmd: &str, mine: &Option<PathBuf>) -> Value {
    let p = Path::new(cmd);
    let found = if p.components().count() > 1 || p.is_absolute() {
        Some(p.to_path_buf())
    } else {
        on_path(cmd)
    };
    let Some(real) = found
        .filter(|f| f.is_file())
        .and_then(|f| fs::canonicalize(f).ok())
    else {
        return json!({"path": cmd, "state": "missing", "version": null});
    };
    let ours = env!("CARGO_PKG_VERSION");
    if mine.as_ref() == Some(&real) {
        return json!({"path": cmd, "state": "current", "version": ours});
    }
    match file_version(&real) {
        Some(v) if v == ours => json!({"path": cmd, "state": "same", "version": v}),
        Some(v) => json!({"path": cmd, "state": "other", "version": v}),
        None => json!({"path": cmd, "state": "unknown", "version": null}),
    }
}

/// The cache state of a wrapped server under the options its entry passes.
fn cache_state(name: &str, args: &[String]) -> Value {
    let end = args.iter().position(|a| a == "--").unwrap_or(args.len());
    let opts = &args[..end];
    let ttl = opts
        .iter()
        .position(|a| a == "--cache-ttl")
        .and_then(|i| opts.get(i + 1))
        .and_then(|v| v.parse::<u64>().ok())
        .unwrap_or(DEFAULT_TTL);
    let (records, newest) = cache::summary(name);
    let empty = json!({"state": "disabled", "age": null, "records": records,
        "tools": null, "prompts": null, "resources": null});
    if ttl == 0 || opts.iter().any(|a| a == "--no-cache") {
        return empty;
    }
    let Some((saved, results)) = newest else {
        let mut v = empty;
        v["state"] = json!("missing");
        return v;
    };
    let age = (cache::now_ms() / 1000).saturating_sub(saved);
    let count = |method: &str, key: &str| -> Value {
        results
            .get(method)
            .and_then(|r| r[key].as_array())
            .map_or(Value::Null, |a| json!(a.len()))
    };
    json!({"state": if age < ttl { "fresh" } else { "expired" }, "age": age, "records": records,
        "tools": count("tools/list", "tools"), "prompts": count("prompts/list", "prompts"),
        "resources": count("resources/list", "resources")})
}

/// The cache directory: where, and whether it exists and is usable.
fn cache_info() -> Value {
    let Some(dir) = cache::location() else {
        return json!({"dir": null, "state": "none", "files": 0, "bytes": 0});
    };
    let shown = dir.to_string_lossy().into_owned();
    if !dir.exists() {
        return json!({"dir": shown, "state": "missing", "files": 0, "bytes": 0});
    }
    match cache::Dir::open(false) {
        None => json!({"dir": shown, "state": "unusable", "files": 0, "bytes": 0}),
        Some(d) => {
            let e = d.entries();
            let bytes: u64 = e.iter().map(|(_, _, s)| s).sum();
            json!({"dir": shown, "state": "ok", "files": e.len(), "bytes": bytes})
        }
    }
}

fn age_text(s: u64) -> String {
    match s {
        0..=59 => format!("{s}s"),
        60..=3599 => format!("{}m", s / 60),
        3600..=86399 => format!("{}h", s / 3600),
        _ => format!("{}d", s / 86400),
    }
}

fn size_text(b: u64) -> String {
    match b {
        0..=1023 => format!("{b} B"),
        1024..=1048575 => format!("{} KiB", b.div_ceil(1024)),
        _ => {
            let tenths = (b * 10 + 524288) / 1048576;
            format!("{}.{} MiB", tenths / 10, tenths % 10)
        }
    }
}

pub fn status(o: &Opts) -> Result<i32, String> {
    let home = home()?;
    let launcher = wrap::launcher(o);
    let (reports, manual) = scan(&home, &launcher, false);
    let (exe, _) = me();
    let mine = fs::canonicalize(&exe).ok();
    let mut checked: Vec<(String, Value)> = vec![];
    let mut configs = vec![];
    for r in &reports {
        let mut servers = vec![];
        for f in &r.found {
            let mut s = json!({"name": f.name, "state": f.state, "note": f.note,
                "launcher": null, "cache": null});
            if matches!(f.state, "wrapped" | "stale" | "custom") {
                let l = match checked.iter().find(|(p, _)| *p == f.launcher) {
                    Some((_, v)) => v.clone(),
                    None => {
                        let v = launcher_state(&f.launcher, &mine);
                        checked.push((f.launcher.clone(), v.clone()));
                        v
                    }
                };
                s["launcher"] = l;
            }
            if matches!(f.state, "wrapped" | "stale") {
                s["cache"] = cache_state(&f.name, &f.args);
            }
            servers.push(s);
        }
        configs.push(json!({
            "client": r.client,
            "path": r.path.to_string_lossy(),
            "error": r.error,
            "counts": {
                "wrapped": r.count(&["wrapped", "stale", "custom"]),
                "unwrapped": r.count(&["unwrapped"]),
                "remote": r.count(&["remote"]),
                "unsupported": r.count(&["unsupported"]),
            },
            "servers": servers,
        }));
    }
    let manual: Vec<Value> = manual
        .iter()
        .map(|(c, p)| json!({"client": c, "path": p, "format": "YAML"}))
        .collect();
    let doc = json!({
        "version": env!("CARGO_PKG_VERSION"),
        "launcher": exe.to_string_lossy(),
        "cache": cache_info(),
        "configs": configs,
        "manual": manual,
    });
    if o.json {
        println!("{doc}");
        return Ok(0);
    }
    crate::logo::banner();
    for line in render(&doc, &home) {
        println!("{line}");
    }
    Ok(0)
}

/// `status` for people, from the same document `--json` prints.
fn render(doc: &Value, home: &str) -> Vec<String> {
    let s = |v: &Value| v.as_str().unwrap_or_default().to_string();
    let path = |v: &Value| shown(Path::new(&s(v)), home);
    let n = |v: &Value| v.as_u64().unwrap_or(0);
    let mut out = vec![format!(
        "sleepy-mcp {} ({})",
        s(&doc["version"]),
        path(&doc["launcher"])
    )];
    let c = &doc["cache"];
    out.push(match s(&c["state"]).as_str() {
        "ok" => format!(
            "cache: {}, {}, {}",
            path(&c["dir"]),
            plural(n(&c["files"]) as usize, "file"),
            size_text(n(&c["bytes"]))
        ),
        "missing" => format!("cache: {} (not created yet)", path(&c["dir"])),
        "unusable" => format!(
            "cache: {} is unusable: it must be a directory (not a link) owned by you without group or other access",
            path(&c["dir"])
        ),
        _ => "cache: none (no absolute HOME or cache directory set)".into(),
    });
    let configs = doc["configs"].as_array().cloned().unwrap_or_default();
    let (mut unwrapped, mut stale, mut missing) = (0, 0, 0);
    if configs.is_empty() && doc["manual"].as_array().is_none_or(Vec::is_empty) {
        out.push(String::new());
        out.push(format!(
            "No MCP client configs found under ~ (or {PROJECT_FILES})."
        ));
    }
    for cfg in &configs {
        out.push(String::new());
        let head = format!(
            "{}  {}",
            client_label(&s(&cfg["client"])),
            path(&cfg["path"])
        );
        if !cfg["error"].is_null() {
            out.push(format!(
                "{head}: left alone: {}",
                transport::printable(&s(&cfg["error"]))
            ));
            continue;
        }
        let k = &cfg["counts"];
        let mut parts = vec![];
        for (key, word) in [
            ("wrapped", "wrapped"),
            ("unwrapped", "not wrapped"),
            ("remote", "remote"),
            ("unsupported", "unsupported"),
        ] {
            if n(&k[key]) > 0 {
                parts.push(format!("{} {word}", n(&k[key])));
            }
        }
        unwrapped += n(&k["unwrapped"]);
        out.push(if parts.is_empty() {
            format!("{head}: no MCP servers")
        } else {
            format!("{head}: {}", parts.join(", "))
        });
        let servers = cfg["servers"].as_array().cloned().unwrap_or_default();
        let mut rows = vec![];
        for sv in &servers {
            let state = s(&sv["state"]);
            let mut details = vec![];
            let cache = &sv["cache"];
            if !cache.is_null() {
                details.push(match s(&cache["state"]).as_str() {
                    "disabled" => "cache disabled for this server".to_string(),
                    "missing" => "not cached yet".to_string(),
                    st => {
                        let mut counts = vec![];
                        for (key, word) in [
                            ("tools", "tool"),
                            ("prompts", "prompt"),
                            ("resources", "resource"),
                        ] {
                            if !cache[key].is_null() {
                                counts.push(plural(n(&cache[key]) as usize, word));
                            }
                        }
                        let mut t = format!(
                            "cached {} ago{}",
                            age_text(n(&cache["age"])),
                            if st == "expired" { ", expired" } else { "" }
                        );
                        if !counts.is_empty() {
                            t.push_str(&format!(": {}", counts.join(", ")));
                        }
                        if n(&cache["records"]) > 1 {
                            t.push_str(&format!(" ({} records)", n(&cache["records"])));
                        }
                        t
                    }
                });
            }
            let l = &sv["launcher"];
            if !l.is_null() {
                let p = path(&l["path"]);
                match s(&l["state"]).as_str() {
                    "current" => {}
                    "same" => details.push(format!("launcher {p} (same version)")),
                    "other" => details.push(format!(
                        "launcher {p} is version {}, this is {}",
                        s(&l["version"]),
                        s(&doc["version"])
                    )),
                    "unknown" => details.push(format!("launcher {p}, version unknown")),
                    _ => {
                        missing += 1;
                        details.push(format!("LAUNCHER MISSING: {p}"));
                    }
                }
            }
            let note = transport::printable(&s(&sv["note"]));
            let shown_state = match state.as_str() {
                "wrapped" => "wrapped",
                "stale" => {
                    stale += 1;
                    details.push(note.clone());
                    "wrapped"
                }
                "custom" => {
                    details.push(note.clone());
                    "custom"
                }
                "unwrapped" => "not wrapped",
                "remote" => "remote",
                _ => {
                    details.push(note.clone());
                    "unsupported"
                }
            };
            rows.push(vec![
                transport::label(&s(&sv["name"])),
                shown_state.to_string(),
                details.join("; "),
            ]);
        }
        if !rows.is_empty() {
            out.extend(columns(&rows, &[]));
        }
    }
    for m in doc["manual"].as_array().cloned().unwrap_or_default() {
        out.push(String::new());
        out.push(format!(
            "{}  {}: YAML, which setup cannot edit (edit by hand)",
            s(&m["client"]),
            s(&m["path"])
        ));
    }
    let mut advice = vec![];
    if unwrapped > 0 {
        advice.push(format!(
            "{} not wrapped: run `sleepy-mcp setup` to wrap {}.",
            if unwrapped == 1 {
                "1 server is".to_string()
            } else {
                format!("{unwrapped} servers are")
            },
            if unwrapped == 1 { "it" } else { "them" }
        ));
    }
    if stale > 0 {
        advice.push(format!(
            "{} a variable that is not keyed yet: run `sleepy-mcp setup` to add it.",
            if stale == 1 {
                "1 wrapped server sets".to_string()
            } else {
                format!("{stale} wrapped servers set")
            }
        ));
    }
    if missing > 0 {
        advice.push(format!(
            "{} a launcher that no longer exists, so the client cannot start {}: run `sleepy-mcp unwrap --all`, then `sleepy-mcp setup`.",
            if missing == 1 {
                "1 server names".to_string()
            } else {
                format!("{missing} servers name")
            },
            if missing == 1 { "it" } else { "them" }
        ));
    }
    if !advice.is_empty() {
        out.push(String::new());
        out.extend(advice);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn quoting_and_sizes() {
        assert_eq!(quote("/usr/bin/sleepy-mcp"), "/usr/bin/sleepy-mcp");
        assert_eq!(quote("/a b/it's"), "'/a b/it'\\''s'");
        assert_eq!(size_text(1023), "1023 B");
        assert_eq!(size_text(1025), "2 KiB");
        assert_eq!(size_text(1572864), "1.5 MiB");
        assert_eq!(age_text(59), "59s");
        assert_eq!(age_text(7200), "2h");
    }
    #[test]
    fn clients_from_process_lines() {
        assert_eq!(client_of("/usr/bin/claude --resume"), Some("Claude Code"));
        assert_eq!(
            client_of("node /home/u/.npm/bin/gemini -p x"),
            Some("Gemini CLI")
        );
        assert_eq!(
            client_of("/home/u/.local/bin/agy -p x"),
            Some("Antigravity CLI")
        );
        assert_eq!(client_of("agy server run"), Some("Antigravity CLI"));
        assert_eq!(client_label("Gemini CLI"), "Gemini CLI (deprecated)");
        assert_eq!(client_label("Antigravity CLI"), "Antigravity CLI");
        assert_eq!(
            client_of("/Applications/Visual Studio Code.app/Contents/MacOS/Electron"),
            Some("VS Code")
        );
        assert_eq!(client_of("/usr/bin/vim notes"), None);
        assert_eq!(client_of(""), None);
    }
    #[test]
    fn version_marker() {
        assert!(crate::VERSION_MARK.starts_with("\x01sleepy-mcp-version="));
        assert_eq!(crate::MARK_HEAD, "\x01sleepy-mcp-version=".len());
        assert!(crate::VERSION_MARK.ends_with('\x01'));
    }
}
