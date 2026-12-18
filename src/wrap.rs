//! Rewrite only stdio records. An in-place edit follows a link to the real file, serializes with
//! other sleepy-mcp edits through a sibling lock, keeps a private versioned backup beside the real
//! file, and replaces it only if nothing else changed it meanwhile and its metadata can be kept.
use crate::{cache, config, Opts};
use serde_json::{json, Value};
use std::{
    fs,
    io::{Read, Write},
    path::Path,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

/// Executable names of the launcher, whatever directory it was installed in.
const KNOWN: [&str; 3] = ["sleepy-mcp", "sleepy_mcp.py", "sleepy-mcp.exe"];
/// Options `wrap` writes, in the order it writes them.
const NUMBERS: [&str; 4] = [
    "--idle-stop",
    "--start-timeout",
    "--call-timeout",
    "--cache-ttl",
];
const FLAGS: [&str; 5] = [
    "--stateless",
    "--no-cache",
    "--refresh",
    "--verbose",
    "--stderr-tail",
];
/// Keys that name a server entry, for a map without a known container key.
const ENTRY: [&str; 6] = [
    "command",
    "url",
    "httpUrl",
    "serverUrl",
    "sseUrl",
    "endpoint",
];

/// Every variable a host passes to this entry's server: `env` beside or inside a nested command
/// object, and the names it inherits (`env_vars`). A source whose names cannot be known (an env
/// file) cannot be keyed, so the entry is declined.
fn env_keys(entry: &Value) -> Result<Vec<String>, String> {
    let mut keys: Vec<String> = vec![];
    let scopes = [Some(entry), entry.get("command").filter(|c| c.is_object())];
    for scope in scopes.into_iter().flatten() {
        for k in ["envFile", "env_file"] {
            if scope.get(k).is_some() {
                return Err(format!(
                    "variables from `{k}` cannot join the cache key (list them in `env`)"
                ));
            }
        }
        let mut names = vec![];
        match scope.get("env") {
            None | Some(Value::Null) => {}
            Some(Value::Object(m)) => names.extend(m.keys().cloned()),
            Some(_) => return Err("its `env` is not an object".into()),
        }
        match scope.get("env_vars") {
            None | Some(Value::Null) => {}
            Some(Value::Array(a)) if a.iter().all(Value::is_string) => {
                names.extend(a.iter().filter_map(|v| v.as_str().map(String::from)))
            }
            Some(_) => return Err("its `env_vars` is not a list of names".into()),
        }
        for k in names {
            if !k.is_empty() && !k.contains('=') && !keys.contains(&k) {
                keys.push(k);
            }
        }
    }
    Ok(keys)
}

/// The launcher options `wrap` writes before `--`, in the order and form it writes them.
fn prefix(
    name: &str,
    inline: bool,
    numbers: [Option<u64>; 4],
    flags: [bool; 5],
    keys: &[String],
) -> Vec<String> {
    let mut out = if inline {
        vec![format!("--name={name}")]
    } else {
        vec!["--name".into(), name.to_string()]
    };
    for (k, n) in NUMBERS.into_iter().zip(numbers) {
        if let Some(n) = n {
            out.extend([k.to_string(), n.to_string()]);
        }
    }
    for (k, enabled) in FLAGS.into_iter().zip(flags) {
        if enabled {
            out.push(k.to_string());
        }
    }
    for key in keys {
        out.extend(["--cache-key-env".to_string(), key.clone()]);
    }
    out
}

/// A wrapper exactly as `wrap` writes it for entry `name`: the index of its `--` separator and the
/// variables it keys on. Its values must pass the launcher's own checks, and writing the options
/// it read back out must give the same words.
fn generated(args: &[String], name: &str) -> Result<(usize, Vec<String>), String> {
    let at = |i: usize| args.get(i).map(String::as_str);
    let (inline, mut i) = match at(0) {
        Some("--name") if at(1) == Some(name) => (false, 2),
        Some(a) if a.strip_prefix("--name=") == Some(name) => (true, 1),
        _ => return Err(format!("its arguments do not start with --name {name}")),
    };
    let mut numbers = [None; 4];
    for (n, opt) in NUMBERS.into_iter().enumerate() {
        if at(i) == Some(opt) {
            let v = at(i + 1).ok_or(format!("{opt} has no number"))?;
            let ok = crate::seconds(v, opt == "--start-timeout");
            numbers[n] = Some(ok.map_err(|e| format!("{opt} {v}: {e}"))?);
            i += 2;
        }
    }
    let mut flags = [false; 5];
    for (n, opt) in FLAGS.into_iter().enumerate() {
        if at(i) == Some(opt) {
            flags[n] = true;
            i += 1;
        }
    }
    let mut keys = vec![];
    while at(i) == Some("--cache-key-env") {
        match at(i + 1) {
            Some(k) if !k.is_empty() && !k.contains('=') => keys.push(k.to_string()),
            _ => return Err("--cache-key-env has no name".into()),
        }
        i += 2;
    }
    match (at(i), at(i + 1)) {
        (Some("--"), Some(c)) if !c.is_empty() => {}
        (Some("--"), _) => return Err("no command follows --".into()),
        (Some(a), _) => return Err(format!("`{a}` is not an option wrap writes")),
        (None, _) => return Err("it has no -- separator".into()),
    }
    if prefix(name, inline, numbers, flags, &keys) != args[..i] {
        return Err("its options are not written as wrap writes them".into());
    }
    Ok((i, keys))
}

/// What unwrapping would leave, for a declined entry's preview.
fn preview(args: &[String]) -> String {
    match args.iter().position(|a| a == "--") {
        Some(i) if i + 1 < args.len() => format!(
            "command {} args {}",
            json!(args[i + 1]),
            json!(args[i + 2..])
        ),
        _ => "no command".into(),
    }
}

/// What `one` found in an entry, collected in `Opts::survey` for `setup`, `status` and
/// `unwrap --all`: the same decisions wrap makes, recorded before it acts on them.
#[derive(Clone, Debug, Default)]
pub struct Found {
    pub name: String,
    /// `wrapped`; `stale` (wrapped, but wrap would add `--cache-key-env`); `custom` (runs
    /// sleepy-mcp, not as wrap writes it); `unwrapped`; `remote`; or `unsupported`.
    pub state: &'static str,
    pub note: String,
    /// The program the entry runs once wrapped: the launcher it names (wrapped), else `launcher`.
    pub launcher: String,
    /// The launcher's arguments once wrapped, `--name` through the server's own arguments.
    pub args: Vec<String>,
    /// Variables the host sets for this entry, with their values (JSON configs only).
    pub env: Vec<(String, String)>,
}

fn record(o: &Opts, name: &str, state: &'static str, note: String, found: Found) {
    if let Some(s) = &o.survey {
        s.borrow_mut().push(Found {
            name: name.to_string(),
            state,
            note,
            ..found
        });
    }
}

/// String values of the variables an entry sets (`env` beside or inside a nested command).
fn env_values(entry: &Value) -> Vec<(String, String)> {
    let mut out: Vec<(String, String)> = vec![];
    let scopes = [Some(entry), entry.get("command").filter(|c| c.is_object())];
    for scope in scopes.into_iter().flatten() {
        if let Some(m) = scope.get("env").and_then(Value::as_object) {
            for (k, v) in m {
                if let Some(v) = v.as_str() {
                    if !k.is_empty() && !k.contains('=') {
                        out.retain(|(have, _)| have != k);
                        out.push((k.clone(), v.to_string()));
                    }
                }
            }
        }
    }
    out
}

/// Wrap or unwrap one entry. What cannot be done safely is left unchanged and reported in `notes`.
pub(crate) fn one(
    name: &str,
    obj: &mut Value,
    o: &Opts,
    launcher: &str,
    undo: bool,
    notes: &mut Vec<String>,
) {
    if !config::stdio(obj) {
        return record(o, name, "remote", String::new(), Found::default());
    }
    if (!o.only.is_empty() && !o.only.iter().any(|v| v == name)) || o.skip.iter().any(|v| v == name)
    {
        return;
    }
    // Collected before descending into a nested command object, whose host may read either.
    let found = env_keys(obj);
    let values = if o.survey.is_some() {
        env_values(obj)
    } else {
        vec![]
    };
    let (key, obj) = if obj["command"].is_object() {
        ("path", &mut obj["command"])
    } else {
        ("command", obj)
    };
    let unsupported = |why: &str| {
        record(o, name, "unsupported", why.into(), Found::default());
    };
    let Some(cmd) = obj[key].as_str().filter(|c| !c.is_empty()) else {
        return unsupported("its command is not a non-empty string");
    };
    let mut args = Vec::new();
    if let Some(a) = obj.get("args") {
        let Some(a) = a.as_array() else {
            return unsupported("its args are not a list of strings");
        };
        for v in a {
            let Some(s) = v.as_str() else {
                return unsupported("its args are not a list of strings");
            };
            args.push(s.to_string());
        }
    }
    let known = cmd == launcher
        || Path::new(cmd)
            .file_name()
            .and_then(|s| s.to_str())
            .is_some_and(|s| KNOWN.contains(&s));
    let mine = |args: &[String]| Found {
        launcher: cmd.to_string(),
        args: args.to_vec(),
        ..Found::default()
    };
    if undo {
        if !known {
            return record(o, name, "unwrapped", String::new(), Found::default());
        }
        match generated(&args, name) {
            Ok((sep, _)) => {
                record(o, name, "wrapped", String::new(), mine(&args));
                let tail = &args[sep + 1..];
                obj[key] = json!(tail[0]);
                if tail.len() == 1 && args[0] == "--name" {
                    obj.as_object_mut().unwrap().shift_remove("args");
                } else {
                    obj["args"] = json!(tail[1..]);
                }
            }
            Err(why) => {
                let note = format!(
                    "not unwrapped: {why}, so wrap did not write it (unwrapping would leave {})",
                    preview(&args)
                );
                record(o, name, "custom", note.clone(), mine(&args));
                notes.push(format!("{name}: {note}"));
            }
        }
        return;
    }
    let mut keys = o.keys.clone();
    match found {
        Ok(found) => {
            for k in found {
                if !keys.contains(&k) {
                    keys.push(k);
                }
            }
        }
        Err(why) => {
            unsupported(&format!("not wrapped: {why}"));
            return notes.push(format!("{name}: not wrapped: {why}"));
        }
    }
    if known {
        // Already wrapped: key any variable added since, or say why it cannot be checked.
        match generated(&args, name) {
            Ok((sep, have)) => {
                let missing: Vec<String> = keys.into_iter().filter(|k| !have.contains(k)).collect();
                if missing.is_empty() {
                    return record(o, name, "wrapped", String::new(), mine(&args));
                }
                let mut next = args[..sep].to_vec();
                for k in &missing {
                    next.extend(["--cache-key-env".to_string(), k.clone()]);
                }
                next.extend_from_slice(&args[sep..]);
                let vars = missing.join(", ");
                let note = format!("missing --cache-key-env for {vars}");
                record(o, name, "stale", note, mine(&next));
                obj["args"] = json!(next);
                if o.survey.is_none() {
                    eprintln!(
                        "sleepy-mcp: {}",
                        crate::transport::printable(&format!(
                            "{name}: added --cache-key-env for {vars}"
                        ))
                    );
                }
            }
            Err(why) => {
                let note = format!(
                    "already runs sleepy-mcp, but not as wrap writes it ({why}); left unchanged"
                );
                record(o, name, "custom", note.clone(), mine(&args));
                notes.push(format!("{name}: {note}"));
            }
        }
        return;
    }
    // Inline name distinguishes an originally empty args array from an absent key. The client
    // passes `env` to the launcher's process environment, outside the cache key: key on each
    // configured variable, so editing it (a toolset, a token) refreshes the cache.
    let mut wrapped = prefix(
        name,
        obj.get("args").is_some() && args.is_empty(),
        [o.idle_stop, o.start_timeout, o.call_timeout, o.cache_ttl],
        [o.stateless, o.no_cache, o.refresh, o.verbose, o.stderr_tail],
        &keys,
    );
    wrapped.extend(["--".to_string(), cmd.to_string()]);
    wrapped.extend(args);
    record(
        o,
        name,
        "unwrapped",
        String::new(),
        Found {
            launcher: launcher.to_string(),
            args: wrapped.clone(),
            env: values,
            ..Found::default()
        },
    );
    obj[key] = json!(launcher);
    obj["args"] = json!(wrapped);
}

fn server_shaped(v: &Value) -> bool {
    v.as_object()
        .is_some_and(|m| ENTRY.iter().any(|k| m.contains_key(*k)))
}

pub(crate) const SHAPE: &str =
    "unrecognized configuration: expected mcpServers, servers, context_servers, \
projects, one server entry, or a map or list of server entries";

fn transform(
    data: &mut Value,
    o: &Opts,
    launcher: &str,
    undo: bool,
    notes: &mut Vec<String>,
) -> Result<(), String> {
    let default = o.name.as_deref().unwrap_or("server");
    let single = |obj: &mut Value, notes: &mut Vec<String>| {
        let name = obj["name"]
            .as_str()
            .filter(|n| !n.is_empty())
            .unwrap_or(default)
            .to_string();
        one(&name, obj, o, launcher, undo, notes);
    };
    let group = |v: &mut Value, notes: &mut Vec<String>| {
        let mut found = false;
        for k in ["mcpServers", "servers", "context_servers"] {
            if let Some(m) = v.get_mut(k).and_then(Value::as_object_mut) {
                found = true;
                for (n, obj) in m {
                    one(n, obj, o, launcher, undo, notes);
                }
            }
        }
        found
    };
    match data {
        Value::Array(a) => {
            if !a.iter().all(server_shaped) {
                return Err(SHAPE.into());
            }
            for obj in a {
                single(obj, notes);
            }
        }
        Value::Object(_) => {
            let mut found = group(data, notes);
            if let Some(m) = data.get_mut("projects").and_then(Value::as_object_mut) {
                for p in m.values_mut() {
                    group(p, notes);
                }
                found = true;
            }
            if !found {
                if data.get("command").is_some() {
                    single(data, notes);
                } else {
                    // A bare map only when every value is a server entry: never an unrelated
                    // object that happens to have a command.
                    let map = data.as_object_mut().unwrap();
                    if !map.values().all(server_shaped) {
                        return Err(SHAPE.into());
                    }
                    for (n, obj) in map {
                        one(n, obj, o, launcher, undo, notes);
                    }
                }
            }
        }
        _ => return Err(SHAPE.into()),
    }
    Ok(())
}

/// The edited document, or the input unchanged. The result must still be readable: within the
/// size limit every reader enforces, and (for JSON) accepted by the launcher's own parser.
pub(crate) fn produce(
    raw: &[u8],
    toml: bool,
    o: &Opts,
    launcher: &str,
    undo: bool,
    notes: &mut Vec<String>,
) -> Result<Vec<u8>, String> {
    let out = if toml {
        crate::codex::rewrite(raw, o, launcher, undo, notes)?
    } else {
        let mut v = crate::decode(raw)?;
        let before = v.clone();
        transform(&mut v, o, launcher, undo, notes)?;
        if before == v {
            return Ok(raw.to_vec());
        }
        let mut b = serde_json::to_vec_pretty(&v).map_err(|e| e.to_string())?;
        b.push(b'\n');
        b
    };
    if out.len() > crate::LIMIT {
        return Err("the result would exceed the config size limit; nothing written".into());
    }
    if !toml && crate::decode(&out).is_err() {
        return Err("the result would not be readable again; nothing written".into());
    }
    Ok(out)
}

pub(crate) fn read_all(f: fs::File) -> Result<Vec<u8>, String> {
    let mut raw = vec![];
    f.take(crate::LIMIT as u64 + 1)
        .read_to_end(&mut raw)
        .map_err(|e| crate::io_text(&e))?;
    if raw.len() > crate::LIMIT {
        return Err("config too large".into());
    }
    Ok(raw)
}

/// What identifies a version of a file: device, inode, size, modification and change times, mode
/// and owner.
#[cfg(unix)]
#[allow(clippy::unnecessary_cast)] // field types differ between platforms
fn revision(st: &libc::stat) -> [i64; 10] {
    [
        st.st_dev as i64,
        st.st_ino as i64,
        st.st_size as i64,
        st.st_mtime as i64,
        st.st_mtime_nsec as i64,
        st.st_ctime as i64,
        st.st_ctime_nsec as i64,
        st.st_mode as i64,
        st.st_uid as i64,
        st.st_gid as i64,
    ]
}

/// Read the real file through its directory handle, with what identifies this version of it.
fn read_pinned(dir: &cache::Dir, name: &str) -> Result<(Vec<u8>, Option<[i64; 10]>), String> {
    let f = dir.file(name).map_err(|e| crate::io_text(&e))?;
    #[cfg(unix)]
    {
        use std::os::fd::AsRawFd;
        let mut st: libc::stat = unsafe { std::mem::zeroed() };
        if unsafe { libc::fstat(f.as_raw_fd(), &mut st) } != 0
            || st.st_mode & libc::S_IFMT != libc::S_IFREG
        {
            return Err("not a regular file".into());
        }
        if st.st_nlink > 1 {
            return Err(
                "has other hard links, which replacing it would split; edit it by hand".into(),
            );
        }
        let rev = revision(&st);
        Ok((read_all(f)?, Some(rev)))
    }
    #[cfg(windows)]
    Ok((read_all(f)?, None))
}

fn stamp() -> String {
    let t = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    format!("{}-{t:x}", std::process::id())
}

/// A new private backup beside the file: `NAME.bak`, else the first free `NAME.bak.N`. An existing
/// file (or link) is never replaced.
fn backup(dir: &cache::Dir, name: &str, raw: &[u8]) -> Result<String, String> {
    for n in 0..1000 {
        let b = if n == 0 {
            format!("{name}.bak")
        } else {
            format!("{name}.bak.{n}")
        };
        match dir.create(&b) {
            Ok(mut f) => {
                let done = f.write_all(raw).and_then(|_| f.sync_all());
                if let Err(e) = done {
                    dir.remove(b.as_ref());
                    return Err(format!("cannot write a backup: {}", crate::io_text(&e)));
                }
                return Ok(b);
            }
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(format!("cannot write a backup: {}", crate::io_text(&e))),
        }
    }
    Err("too many backups beside the file; remove old .bak files".into())
}

/// The replacement, with the original's mode and owner, synced, under a temporary name.
fn replacement(
    dir: &cache::Dir,
    tmp: &str,
    output: &[u8],
    rev: Option<[i64; 10]>,
) -> Result<(), String> {
    let mut f = dir.create(tmp).map_err(|e| crate::io_text(&e))?;
    f.write_all(output).map_err(|e| crate::io_text(&e))?;
    #[cfg(unix)]
    if let Some(rev) = rev {
        use std::os::fd::AsRawFd;
        let (uid, gid) = (rev[8] as libc::uid_t, rev[9] as libc::gid_t);
        let fd = f.as_raw_fd();
        let mut st: libc::stat = unsafe { std::mem::zeroed() };
        if unsafe { libc::fstat(fd, &mut st) } != 0 {
            return Err(crate::io_text(&std::io::Error::last_os_error()));
        }
        // A new file takes this user's (or a set-group-ID directory's) group: restore the original.
        if (st.st_uid != uid || st.st_gid != gid) && unsafe { libc::fchown(fd, uid, gid) } != 0 {
            return Err("cannot keep its owner and group; edit it by hand".into());
        }
        if unsafe { libc::fchmod(fd, (rev[7] as libc::mode_t) & 0o7777) } != 0 {
            return Err("cannot keep its permissions".into());
        }
    }
    #[cfg(windows)]
    let _ = rev;
    f.sync_all().map_err(|e| crate::io_text(&e))
}

/// Edit `src` in place; the private backup's path when something changed.
pub(crate) fn in_place(
    src: &str,
    o: &Opts,
    launcher: &str,
    undo: bool,
    notes: &mut Vec<String>,
) -> Result<Option<std::path::PathBuf>, String> {
    // A link is followed: the edit, its lock and its backup all belong to the real file.
    let target = fs::canonicalize(src).map_err(|e| format!("{src}: {}", crate::io_text(&e)))?;
    let shown = target.display();
    if fs::symlink_metadata(src).is_ok_and(|m| m.file_type().is_symlink()) {
        eprintln!(
            "sleepy-mcp: {}",
            crate::transport::printable(&format!("{src} is a link; editing {shown}"))
        );
    }
    let (Some(parent), Some(name)) = (target.parent(), target.file_name().and_then(|n| n.to_str()))
    else {
        return Err(format!("{shown}: unsupported file name"));
    };
    let dir = cache::Dir::at(parent).ok_or_else(|| format!("{}: cannot open", parent.display()))?;
    let lock = format!(".{name}.sleepy-mcp.lock");
    #[cfg(unix)]
    let held = Some(dir.lock(&lock, Duration::from_secs(10)).ok_or_else(|| {
        format!("{shown}: another sleepy-mcp edit holds {lock}, or its directory is not writable")
    })?);
    #[cfg(windows)]
    let held: Option<cache::Lock> = None; // experimental: no cooperative lock
    let result = (|| {
        let (raw, rev) = read_pinned(&dir, name).map_err(|e| format!("{shown}: {e}"))?;
        let output = produce(&raw, src.ends_with(".toml"), o, launcher, undo, notes)?;
        if output == raw {
            return Ok(None);
        }
        if std::env::var("SLEEPY_MCP_TEST_FAULT").as_deref() == Ok("edit-pause") {
            std::thread::sleep(Duration::from_millis(1500)); // test-only: widen the race window
        }
        let saved = backup(&dir, name, &raw).map_err(|e| format!("{shown}: {e}"))?;
        let tmp = format!(".{name}.sleepy-{}", stamp());
        let undo_all = |why: String| {
            dir.remove(tmp.as_ref());
            dir.remove(saved.as_ref());
            Err(format!("{shown}: {why}"))
        };
        if let Err(e) = replacement(&dir, &tmp, &output, rev) {
            return undo_all(e);
        }
        // Only the version that was read may be replaced: another program may have saved it.
        match read_pinned(&dir, name) {
            Ok((now, r)) if now == raw && r == rev => {}
            _ => {
                return undo_all(
                    "changed by another program during the edit; nothing written".into(),
                )
            }
        }
        if let Err(e) = dir.rename(&tmp, name) {
            return undo_all(crate::io_text(&e));
        }
        dir.sync();
        Ok(Some(parent.join(&saved)))
    })();
    // Only a lock file this edit created is removed (a file that was already there is kept), and
    // while still held: a waiter re-checks the name.
    if held.as_ref().is_some_and(|l| l.created) {
        dir.remove(lock.as_ref());
    }
    drop(held);
    result
}

/// The program a wrapped entry runs: `--launcher`; else a `sleepy-mcp` on PATH that is this
/// executable through links (a package manager's stable path, such as Homebrew's
/// /opt/homebrew/bin/sleepy-mcp, rather than the versioned Cellar path behind it); else this
/// executable. The Python launcher's `wrap_launcher` applies the same rule to its own script.
pub(crate) fn launcher(o: &Opts) -> String {
    if let Some(l) = &o.launcher {
        return l.clone();
    }
    let Ok(exe) = std::env::current_exe() else {
        return "sleepy-mcp".into();
    };
    linked(&exe).unwrap_or(exe).to_string_lossy().into_owned()
}

/// The first absolute PATH entry `sleepy-mcp` (an executable file) that resolves to `exe`.
fn linked(exe: &Path) -> Option<std::path::PathBuf> {
    let real = fs::canonicalize(exe).ok()?;
    let path = std::env::var_os("PATH")?;
    let name = if cfg!(windows) {
        "sleepy-mcp.exe"
    } else {
        "sleepy-mcp"
    };
    std::env::split_paths(&path)
        .filter(|d| d.is_absolute())
        .map(|d| d.join(name))
        .find(|p| {
            let runs = fs::metadata(p).is_ok_and(|m| {
                #[cfg(unix)]
                {
                    use std::os::unix::fs::PermissionsExt;
                    m.is_file() && m.permissions().mode() & 0o111 != 0
                }
                #[cfg(not(unix))]
                m.is_file()
            });
            runs && fs::canonicalize(p).is_ok_and(|r| r == real)
        })
}

pub fn run(files: &[String], o: &Opts, undo: bool) -> Result<i32, String> {
    let src = files.first().map(String::as_str).unwrap_or("-");
    if files.len() > 1 || (o.in_place && src == "-") {
        return Err("expected one file".into());
    }
    let launcher = launcher(o);
    let mut notes = vec![];
    if o.in_place {
        if let Some(path) = in_place(src, o, &launcher, undo, &mut notes)? {
            eprintln!(
                "sleepy-mcp: backup {}",
                crate::transport::printable(&path.to_string_lossy())
            );
        }
    } else {
        let raw = if src == "-" {
            read_all_stdin()?
        } else {
            read_all(fs::File::open(src).map_err(|e| e.to_string())?)?
        };
        let output = produce(&raw, src.ends_with(".toml"), o, &launcher, undo, &mut notes)?;
        std::io::stdout()
            .write_all(&output)
            .map_err(|e| e.to_string())?;
    }
    for n in &notes {
        eprintln!("sleepy-mcp: {}", crate::transport::printable(n));
    }
    Ok(i32::from(!notes.is_empty()))
}

fn read_all_stdin() -> Result<Vec<u8>, String> {
    let mut raw = vec![];
    std::io::stdin()
        .take(crate::LIMIT as u64 + 1)
        .read_to_end(&mut raw)
        .map_err(|e| e.to_string())?;
    if raw.len() > crate::LIMIT {
        return Err("config too large".into());
    }
    Ok(raw)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn v(a: &[&str]) -> Vec<String> {
        a.iter().map(|s| s.to_string()).collect()
    }
    #[test]
    fn generated_shapes() {
        assert_eq!(
            generated(
                &v(&[
                    "--name",
                    "z",
                    "--idle-stop",
                    "5",
                    "--no-cache",
                    "--cache-key-env",
                    "A",
                    "--",
                    "x"
                ]),
                "z"
            ),
            Ok((7, v(&["A"])))
        );
        assert!(generated(&v(&["--name=z", "--", "x"]), "z").is_ok());
        for bad in [
            &["--help", "--", "x"][..],
            &["--name", "y", "--", "x"],
            &["--name", "z", "--no-cache", "--idle-stop", "5", "--", "x"],
            &["--name", "z", "--idle-stop", "-1", "--", "x"],
            &["--name", "z", "--start-timeout", "0", "--", "x"],
            &["--name", "z", "--call-timeout", "2147483648", "--", "x"],
            &["--name", "z", "--idle-stop", "07", "--", "x"],
            &["--name", "z", "--"],
            &["--name", "z", "x"],
        ] {
            assert!(generated(&v(bad), "z").is_err(), "{bad:?}");
        }
    }
    #[test]
    fn env_locations() {
        let e =
            json!({"command":{"path":"x","env":{"IN":"1"}},"env":{"OUT":"2"},"env_vars":["INH"]});
        assert_eq!(env_keys(&e).unwrap(), v(&["OUT", "INH", "IN"]));
        assert!(env_keys(&json!({"command":"x","envFile":".env"})).is_err());
        assert!(env_keys(&json!({"command":"x","env":[]})).is_err());
    }
}
