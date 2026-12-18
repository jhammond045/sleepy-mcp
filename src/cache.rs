//! Per-machine cache of listings and negotiation outcomes. Every file is reached through a pinned,
//! private directory handle: opened without following links, checked by descriptor, and written,
//! renamed and removed relative to that handle.
use crate::config::{cache_dir, Spec};
use serde_json::{json, Map, Value};
#[cfg(unix)]
use std::{
    ffi::CString,
    os::{
        fd::{AsRawFd, FromRawFd, OwnedFd},
        unix::{ffi::OsStrExt, fs::DirBuilderExt},
    },
};
use std::{
    fs,
    io::{self, Read, Write},
    path::{Component, Path, PathBuf},
    time::{Duration, SystemTime, UNIX_EPOCH},
};

pub fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_millis() as u64)
}

/// SHA-256, so the key is identical to the one sleepy_mcp.py computes and both implementations share caches.
fn sha256(data: &[u8]) -> [u8; 32] {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
        0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
        0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
        0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
        0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
        0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
        0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
        0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
        0xc67178f2,
    ];
    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
        0x5be0cd19,
    ];
    let mut msg = data.to_vec();
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&((data.len() as u64) * 8).to_be_bytes());
    for chunk in msg.chunks(64) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[4 * i],
                chunk[4 * i + 1],
                chunk[4 * i + 2],
                chunk[4 * i + 3],
            ]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let mut v = h;
        for i in 0..64 {
            let s1 = v[4].rotate_right(6) ^ v[4].rotate_right(11) ^ v[4].rotate_right(25);
            let ch = (v[4] & v[5]) ^ (!v[4] & v[6]);
            let t1 = v[7]
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = v[0].rotate_right(2) ^ v[0].rotate_right(13) ^ v[0].rotate_right(22);
            let maj = (v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]);
            let t2 = s0.wrapping_add(maj);
            v = [
                t1.wrapping_add(t2),
                v[0],
                v[1],
                v[2],
                v[3].wrapping_add(t1),
                v[4],
                v[5],
                v[6],
            ];
        }
        for i in 0..8 {
            h[i] = h[i].wrapping_add(v[i]);
        }
    }
    let mut out = [0u8; 32];
    for (i, x) in h.iter().enumerate() {
        out[4 * i..4 * i + 4].copy_from_slice(&x.to_be_bytes());
    }
    out
}

pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

pub fn digest(mut v: Value) -> String {
    v.sort_all_objects();
    hex(&sha256(&serde_json::to_vec(&v).unwrap()))
}

pub fn prefix(name: &str) -> String {
    let safe: String = name
        .chars()
        .take(48)
        .map(|c| {
            if c.is_ascii_alphanumeric() || "._-".contains(c) {
                c
            } else {
                '_'
            }
        })
        .collect();
    format!("{}-{}-", safe, &digest(json!(name))[..16])
}

/// Cache generation. Bumped whenever the key composition, file layout or meaning changes; it is
/// part of every file name, so files of another generation are recognised without reading them.
/// 6: per-client negotiation markers without server text, full 2026 `_meta` keys, no private
/// resource listings, executable digests, per-entry fetch times and invalidations.
pub const FORMAT: u64 = 6;
/// A modern-only rejection is derived from a server error: replayed for at most an hour.
pub const REJECTION_TTL: u64 = 3600;
/// A legacy marker records an affirmative outcome (the legacy handshake worked after this client's
/// probe was refused or ignored). A day keeps daily use of a legacy-only server lazy; staleness
/// costs 2026 features, never data.
pub const LEGACY_TTL: u64 = 86400;
/// Ceilings of the whole cache directory. The sweep evicts the least recently written files.
const MAX_FILES: usize = 2048;
const MAX_TOTAL: u64 = 256 << 20;
/// Files of other servers untouched this long are removed by the sweep.
const ABANDONED_SECS: u64 = 30 * 86400;
/// Executables and script arguments up to this size are identified by a content digest too.
const DIGEST_MAX: u64 = 1 << 20;
/// Serializes record merges across sessions; held only around one read and one write.
#[cfg(unix)]
const DIR_LOCK: &str = ".sleepy-mcp.lock";

/// What a server process is: its resolved command line and the identity of its executable and,
/// for an interpreter, of its script: size, modification time and, for small files, a digest.
/// Captured when a server is spawned and checked again before anything it said is persisted.
/// Packages a launcher resolves at run time (npx, uvx) are not covered (docs/DESIGN.md).
#[derive(Clone, PartialEq, Debug)]
pub struct Ident {
    pub argv: Vec<String>,
    pub mode: &'static str,
    pub stamp: Value,
    /// False when the script an interpreter runs cannot be told: nothing is read or saved.
    pub reusable: bool,
}

/// Executables whose first operand is the program they run.
const INTERPRETERS: [&str; 11] = [
    "python", "pypy", "node", "nodejs", "bun", "ruby", "perl", "php", "sh", "bash", "zsh",
];
/// More candidate files than this (a run of unknown options, each followed by a file) and the
/// script cannot be told: no reuse.
const MAX_CANDIDATES: usize = 4;

/// What an interpreter command line runs.
#[derive(PartialEq, Debug)]
pub enum Script {
    /// Not an interpreter, or code given inline (`-c`, `-e`, `-m` ...): nothing to bind.
    None,
    /// Every operand that may be the script; the ones that are files are bound to the identity.
    Candidates(Vec<String>),
}

/// How an interpreter's option word is read.
#[derive(PartialEq)]
enum Opt {
    Flag,
    /// Takes the next word (none when the value is attached).
    Operand(bool),
    /// Inline code or a module: there is no script file.
    Code,
    /// Its operand is the script (`php -f FILE`).
    Script,
    /// Not known: its operand, if it takes one, may be the next word.
    Unknown,
}

const NODE_CODE: [&str; 4] = ["-e", "-p", "--eval", "--print"];
const NODE_FLAGS: [&str; 8] = [
    "-c",
    "-i",
    "-v",
    "-h",
    "--check",
    "--interactive",
    "--version",
    "--help",
];
const NODE_OPERAND: [&str; 39] = [
    "-r",
    "--require",
    "--import",
    "--loader",
    "--experimental-loader",
    "-C",
    "--conditions",
    "--input-type",
    "--title",
    "--env-file",
    "--env-file-if-exists",
    "--inspect-port",
    "--debug-port",
    "--watch-path",
    "--disable-warning",
    "--redirect-warnings",
    "--trace-event-categories",
    "--trace-event-file-pattern",
    "--unhandled-rejections",
    "--dns-result-order",
    "--disable-proto",
    "--icu-data-dir",
    "--openssl-config",
    "--report-dir",
    "--report-directory",
    "--report-filename",
    "--report-signal",
    "--diagnostic-dir",
    "--cpu-prof-dir",
    "--cpu-prof-name",
    "--heap-prof-dir",
    "--heap-prof-name",
    "--secure-heap",
    "--secure-heap-min",
    "--tls-cipher-list",
    "--tls-keylog",
    "--localstorage-file",
    "--experimental-config-file",
    "--max-http-header-size",
];

/// One option word of interpreter `family` (CPython's getopt for python and pypy).
fn option(family: &str, a: &str) -> Opt {
    let attached = a.contains('=');
    match family {
        "python" | "pypy" => {
            if let Some(long) = a.strip_prefix("--") {
                return match long.split('=').next().unwrap_or_default() {
                    "check-hash-based-pycs" => Opt::Operand(attached),
                    "help" | "help-env" | "help-xoptions" | "help-all" | "version" => Opt::Flag,
                    _ => Opt::Unknown,
                };
            }
            for (i, c) in a.char_indices().skip(1) {
                match c {
                    'c' | 'm' => return Opt::Code,
                    'W' | 'X' => return Opt::Operand(i + 1 < a.len()),
                    _ if "bBdEhiIOPqRsStuvVx?".contains(c) => {}
                    _ => return Opt::Unknown,
                }
            }
            Opt::Flag
        }
        "node" | "nodejs" | "bun" => {
            let word = a.split('=').next().unwrap_or_default();
            if NODE_CODE.contains(&word) {
                Opt::Code
            } else if NODE_OPERAND.contains(&word) {
                Opt::Operand(attached)
            } else if NODE_FLAGS.contains(&a) {
                Opt::Flag
            } else {
                Opt::Unknown
            }
        }
        "ruby" | "perl" | "php" => {
            let (code, operand): (&[&str], &[&str]) = match family {
                "ruby" => (&["-e"], &["-I", "-r", "-C", "-E", "-F"]),
                "perl" => (&["-e", "-E"], &["-I"]),
                _ => (&["-r"], &["-c", "-d", "-z"]),
            };
            if code.contains(&a) {
                Opt::Code
            } else if operand.contains(&a) {
                Opt::Operand(false)
            } else if family == "php" && a == "-f" {
                Opt::Script
            } else if a.len() > 2
                && !a.starts_with("--")
                && a.get(..2).is_some_and(|p| operand.contains(&p))
            {
                Opt::Operand(true) // the value is attached: `-Ilib`
            } else {
                Opt::Unknown
            }
        }
        _ => {
            // sh, bash, zsh: letter clusters (`-eu`, `+x`); `c` runs inline code, `o`/`O` take
            // an option name.
            if a.starts_with("--") {
                return Opt::Unknown;
            }
            for (i, c) in a.char_indices().skip(1) {
                match c {
                    'c' => return Opt::Code,
                    'o' | 'O' => return Opt::Operand(i + 1 < a.len()),
                    _ if c.is_ascii_alphabetic() => {}
                    _ => return Opt::Unknown,
                }
            }
            Opt::Flag
        }
    }
}

/// The script an interpreter command line runs. Options that take an operand are skipped; after
/// an unknown option the next operand may be its value or the script, so both are candidates.
pub fn script(argv: &[String]) -> Script {
    let Some(exe) = argv
        .first()
        .and_then(|a| Path::new(a).file_name())
        .and_then(|n| n.to_str())
    else {
        return Script::None;
    };
    let exe = exe.strip_suffix(".exe").unwrap_or(exe);
    let family = exe.trim_end_matches(|c: char| c.is_ascii_digit() || c == '.');
    if !INTERPRETERS.contains(&family) {
        return Script::None;
    }
    let shell = matches!(family, "sh" | "bash" | "zsh");
    let (mut out, mut unknown, mut i) = (vec![], 0usize, 1);
    while i < argv.len() {
        let a = argv[i].as_str();
        i += 1;
        if a == "--" {
            out.extend(argv.get(i).cloned());
            break;
        }
        if a == "-" {
            break; // the program comes from standard input
        }
        if a.len() > 1 && (a.starts_with('-') || (shell && a.starts_with('+'))) {
            match option(family, a) {
                Opt::Flag => {}
                Opt::Operand(attached) => i += usize::from(!attached),
                Opt::Code => return Script::None,
                Opt::Script => {
                    out.extend(argv.get(i).cloned());
                    break;
                }
                // `--name=value` carries its value; any other unknown option may take the next word.
                Opt::Unknown => unknown += usize::from(!(a.starts_with("--") && a.contains('='))),
            }
            continue;
        }
        if family == "bun" && out.is_empty() && unknown == 0 && a == "run" {
            continue; // `bun run FILE`
        }
        out.push(a.to_string());
        if unknown == 0 {
            break;
        }
        unknown -= 1;
    }
    Script::Candidates(out)
}

impl Ident {
    pub fn of(spec: &Spec) -> Self {
        let (argv, mode) = spec.resolve();
        let mut stamp = vec![file_stamp(&argv[0]).unwrap_or_else(|| json!([]))];
        let (mut reusable, mut files) = (true, 0);
        if let Script::Candidates(found) = script(&argv) {
            // Only a file can be the script: every candidate file is bound, up to a few.
            for f in found {
                let p = spec.cwd.join(&f);
                if !p.is_file() {
                    continue;
                }
                files += 1;
                if files > MAX_CANDIDATES {
                    reusable = false;
                    break;
                }
                if let Some(st) = file_stamp(&p.to_string_lossy()) {
                    stamp.push(st);
                }
            }
        }
        Self {
            argv,
            mode,
            stamp: Value::Array(stamp),
            reusable,
        }
    }
}

fn file_stamp(p: &str) -> Option<Value> {
    let m = fs::metadata(p).ok().filter(fs::Metadata::is_file)?;
    let t = m
        .modified()
        .ok()?
        .duration_since(UNIX_EPOCH)
        .ok()?
        .as_nanos() as u64;
    let sum = (m.len() <= DIGEST_MAX)
        .then(|| {
            let mut raw = Vec::new();
            fs::File::open(p)
                .ok()?
                .take(DIGEST_MAX + 1)
                .read_to_end(&mut raw)
                .ok()?;
            Some(hex(&sha256(&raw)))
        })
        .flatten();
    Some(json!([m.len(), t, sum]))
}

/// A legacy client profile is the initialize params minus `clientInfo.version`: auto-updating
/// hosts change it daily, and a server's listing practically never depends on it.
fn legacy_profile(init: &Value) -> Value {
    let mut key = init.clone();
    if let Some(info) = key.get_mut("clientInfo").and_then(Value::as_object_mut) {
        info.remove("version");
    }
    key
}

/// A slot names what a record holds (a client profile, a 2026-era request context, a rejection)
/// independently of the executable; `path` binds it to one executable identity.
pub fn slot(profile: &Value) -> String {
    digest(profile.clone())
}

/// The legacy snapshot of this client profile.
pub fn legacy_slot(init: &Value) -> String {
    slot(&legacy_profile(init))
}

/// Where a modern-only rejection of this client's legacy handshake is remembered.
pub fn rejection_slot(init: &Value) -> String {
    slot(&json!(["rejected", legacy_profile(init)]))
}

pub fn path(name: &str, spec: &Spec, id: &Ident, slot: &str) -> PathBuf {
    let mut env = json!(spec.env);
    for k in &spec.keys {
        if env.get(k).is_none() {
            env[k] = json!(std::env::var(k).ok());
        }
    }
    let cwd = crate::config::tagged(spec.cwd.as_os_str());
    let key = digest(json!([FORMAT, name, id.argv, id.stamp, cwd, env, slot]));
    // Only the file name is used, through the pinned directory handle.
    cache_dir()
        .unwrap_or_default()
        .join(format!("{}{key}.{FORMAT}.json", prefix(name)))
}

/// The cache directory, normalized without following links: `.` and `..` are resolved lexically
/// and a relative setting is taken from the current directory.
pub fn location() -> Option<PathBuf> {
    let dir = cache_dir()?;
    let dir = if dir.is_absolute() {
        dir
    } else {
        std::env::current_dir().ok()?.join(dir)
    };
    let mut out = PathBuf::new();
    for c in dir.components() {
        match c {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            c => out.push(c),
        }
    }
    Some(out)
}

fn name_of(p: &Path) -> Option<&std::ffi::OsStr> {
    p.file_name()
}

/// Why the cache directory cannot be used, for `doctor`.
pub fn diagnose() -> String {
    match location() {
        None => "no absolute HOME or cache directory set".into(),
        Some(d) => format!(
            "{} must be a directory (not a link) owned by this user without group or other access",
            d.display()
        ),
    }
}

/// A pinned handle on the private cache directory.
pub struct Dir {
    #[cfg(unix)]
    fd: OwnedFd,
    /// The private cache directory, whose lock files must be private too.
    #[cfg(unix)]
    private: bool,
    #[cfg(windows)]
    path: PathBuf,
}

/// An advisory lock, released when dropped. `created` when this lock made its file (an exclusive
/// create), so only its maker ever removes it.
pub struct Lock {
    #[allow(dead_code)]
    file: fs::File,
    pub created: bool,
}

/// Seconds after which an unused temporary file, or a lock file without a record, is reclaimed.
const STALE_SECS: u64 = 3600;

/// Test-only: `SLEEPY_MCP_TEST_FAULT=lock-enoent` fails the first three creating lock opens of this
/// process with ENOENT, as macOS does when such an open races an unlink of the same name.
#[cfg(unix)]
fn injected_enoent() -> bool {
    static LEFT: std::sync::atomic::AtomicI32 = std::sync::atomic::AtomicI32::new(3);
    std::env::var_os("SLEEPY_MCP_TEST_FAULT").is_some_and(|v| v == "lock-enoent")
        && LEFT.fetch_sub(1, std::sync::atomic::Ordering::Relaxed) > 0
}

#[cfg(unix)]
fn cstr(name: &std::ffi::OsStr) -> Option<CString> {
    CString::new(name.as_bytes()).ok()
}

#[cfg(unix)]
fn euid() -> u32 {
    unsafe { libc::geteuid() }
}

impl Dir {
    /// The cache directory, created private if asked. It must be a directory (not a link) owned by
    /// this user with no group or other access; anything else disables the cache.
    pub fn open(create: bool) -> Option<Dir> {
        let dir = location()?;
        if create {
            let mut b = fs::DirBuilder::new();
            #[cfg(unix)]
            b.mode(0o700);
            let _ = b.recursive(true).create(&dir);
        }
        #[cfg(unix)]
        {
            let c = cstr(dir.as_os_str())?;
            let fd = unsafe {
                libc::open(
                    c.as_ptr(),
                    libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                )
            };
            if fd < 0 {
                return None;
            }
            let fd = unsafe { OwnedFd::from_raw_fd(fd) };
            let mut st: libc::stat = unsafe { std::mem::zeroed() };
            if unsafe { libc::fstat(fd.as_raw_fd(), &mut st) } != 0
                || st.st_mode & libc::S_IFMT != libc::S_IFDIR
                || st.st_uid != euid()
                || st.st_mode & 0o077 != 0
            {
                return None;
            }
            Some(Dir { fd, private: true })
        }
        #[cfg(windows)]
        {
            // Experimental: no descriptor-relative operations or ACL checks (docs/COMPATIBILITY.md).
            let m = fs::symlink_metadata(&dir).ok()?;
            (m.is_dir() && !m.file_type().is_symlink()).then_some(Dir { path: dir })
        }
    }

    #[cfg(unix)]
    fn openat(&self, name: &std::ffi::OsStr, flags: i32) -> Option<fs::File> {
        let c = cstr(name)?;
        let fd = unsafe {
            libc::openat(
                self.fd.as_raw_fd(),
                c.as_ptr(),
                flags | libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_CLOEXEC,
                0o600 as libc::c_uint,
            )
        };
        (fd >= 0).then(|| unsafe { fs::File::from_raw_fd(fd) })
    }

    /// A private regular file of this user, at most a frame long.
    pub fn read(&self, name: &std::ffi::OsStr) -> Option<Vec<u8>> {
        #[cfg(unix)]
        let f = {
            use std::os::unix::fs::MetadataExt;
            let f = self.openat(name, libc::O_RDONLY)?;
            let m = f.metadata().ok()?;
            if !m.is_file() || m.uid() != euid() || m.mode() & 0o077 != 0 {
                return None;
            }
            f
        };
        #[cfg(windows)]
        let f = {
            let p = self.path.join(name);
            let m = fs::symlink_metadata(&p).ok()?;
            if !m.is_file() {
                return None;
            }
            fs::File::open(p).ok()?
        };
        if f.metadata().ok()?.len() > crate::LIMIT as u64 {
            return None;
        }
        let mut raw = Vec::new();
        f.take(crate::LIMIT as u64 + 1).read_to_end(&mut raw).ok()?;
        (raw.len() <= crate::LIMIT).then_some(raw)
    }

    /// Replace a file atomically: a private temporary file, synced, then renamed over it.
    pub fn write(&self, name: &std::ffi::OsStr, raw: &[u8]) -> io::Result<()> {
        self.write_if(name, raw, None)
    }

    /// The device and inode at `name`, without following a link; None when nothing is there.
    #[cfg(unix)]
    fn identity(&self, name: &std::ffi::OsStr) -> Option<(u64, u64)> {
        let c = cstr(name)?;
        let mut st: libc::stat = unsafe { std::mem::zeroed() };
        (unsafe {
            libc::fstatat(
                self.fd.as_raw_fd(),
                c.as_ptr(),
                &mut st,
                libc::AT_SYMLINK_NOFOLLOW,
            )
        } == 0)
            .then_some((st.st_dev as u64, st.st_ino as u64))
    }

    /// `write`, replacing only the file that was there before (`expect`: its identity, or None for
    /// nothing): a record removed meanwhile is not brought back from an older read.
    #[allow(clippy::option_option)]
    fn write_if(
        &self,
        name: &std::ffi::OsStr,
        raw: &[u8],
        expect: Option<Option<(u64, u64)>>,
    ) -> io::Result<()> {
        let t = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos();
        let tmp = format!(".sleepy-{}-{t:x}", std::process::id());
        #[cfg(unix)]
        {
            let mut f = self
                .openat(tmp.as_ref(), libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL)
                .ok_or_else(io::Error::last_os_error)?;
            let result = (|| {
                f.write_all(raw)?;
                if unsafe { libc::fchmod(f.as_raw_fd(), 0o600) } != 0 {
                    return Err(io::Error::last_os_error());
                }
                f.sync_all()?;
                let (a, b) = (
                    cstr(tmp.as_ref()).unwrap(),
                    cstr(name).ok_or(io::ErrorKind::InvalidInput)?,
                );
                let fd = self.fd.as_raw_fd();
                if expect.is_some_and(|e| self.identity(name) != e) {
                    return Err(io::Error::other("changed during the write"));
                }
                if unsafe { libc::renameat(fd, a.as_ptr(), fd, b.as_ptr()) } != 0 {
                    return Err(io::Error::last_os_error());
                }
                Ok(())
            })();
            if result.is_err() {
                self.remove(tmp.as_ref());
            }
            result
        }
        #[cfg(windows)]
        {
            let _ = expect; // experimental: no identity check
            let p = self.path.join(&tmp);
            let result = (|| {
                let mut f = fs::OpenOptions::new()
                    .write(true)
                    .create_new(true)
                    .open(&p)?;
                f.write_all(raw)?;
                f.sync_all()?;
                drop(f);
                fs::rename(&p, self.path.join(name))
            })();
            if result.is_err() {
                let _ = fs::remove_file(&p);
            }
            result
        }
    }

    /// A handle on any existing directory (a config file's), without the cache's privacy rules.
    pub fn at(path: &Path) -> Option<Dir> {
        #[cfg(unix)]
        {
            let c = cstr(path.as_os_str())?;
            let fd = unsafe {
                libc::open(
                    c.as_ptr(),
                    libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
                )
            };
            (fd >= 0).then(|| Dir {
                fd: unsafe { OwnedFd::from_raw_fd(fd) },
                private: false,
            })
        }
        #[cfg(windows)]
        {
            fs::metadata(path)
                .ok()
                .filter(fs::Metadata::is_dir)
                .map(|_| Dir {
                    path: path.to_path_buf(),
                })
        }
    }

    /// Open an existing file for reading, never through a link.
    pub fn file(&self, name: &str) -> io::Result<fs::File> {
        #[cfg(unix)]
        {
            self.openat(name.as_ref(), libc::O_RDONLY)
                .ok_or_else(io::Error::last_os_error)
        }
        #[cfg(windows)]
        {
            fs::File::open(self.path.join(name))
        }
    }

    /// Create a new private file (0600); fails if the name exists, even as a dangling link.
    pub fn create(&self, name: &str) -> io::Result<fs::File> {
        #[cfg(unix)]
        {
            self.openat(name.as_ref(), libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL)
                .ok_or_else(io::Error::last_os_error)
        }
        #[cfg(windows)]
        {
            fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(self.path.join(name))
        }
    }

    pub fn rename(&self, from: &str, to: &str) -> io::Result<()> {
        #[cfg(unix)]
        {
            let (a, b) = (
                cstr(from.as_ref()).ok_or(io::ErrorKind::InvalidInput)?,
                cstr(to.as_ref()).ok_or(io::ErrorKind::InvalidInput)?,
            );
            let fd = self.fd.as_raw_fd();
            if unsafe { libc::renameat(fd, a.as_ptr(), fd, b.as_ptr()) } != 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        }
        #[cfg(windows)]
        {
            fs::rename(self.path.join(from), self.path.join(to))
        }
    }

    /// Make renames and new names durable.
    pub fn sync(&self) {
        #[cfg(unix)]
        unsafe {
            libc::fsync(self.fd.as_raw_fd());
        }
    }

    /// Whether `name` was removed.
    pub fn remove(&self, name: &std::ffi::OsStr) -> bool {
        #[cfg(unix)]
        {
            cstr(name)
                .is_some_and(|c| unsafe { libc::unlinkat(self.fd.as_raw_fd(), c.as_ptr(), 0) } == 0)
        }
        #[cfg(windows)]
        {
            fs::remove_file(self.path.join(name)).is_ok()
        }
    }

    /// A regular file as `entries` lists it: name, modification time (seconds) and size.
    pub fn entry(&self, name: &str) -> Option<(String, u64, u64)> {
        #[cfg(unix)]
        {
            let c = cstr(name.as_ref())?;
            let mut st: libc::stat = unsafe { std::mem::zeroed() };
            let found = unsafe {
                libc::fstatat(
                    self.fd.as_raw_fd(),
                    c.as_ptr(),
                    &mut st,
                    libc::AT_SYMLINK_NOFOLLOW,
                )
            } == 0;
            (found && st.st_mode & libc::S_IFMT == libc::S_IFREG).then(|| {
                (
                    name.to_string(),
                    st.st_mtime.max(0) as u64,
                    st.st_size.max(0) as u64,
                )
            })
        }
        #[cfg(windows)]
        {
            let m = fs::symlink_metadata(self.path.join(name)).ok()?;
            let t = m
                .modified()
                .ok()
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok());
            m.is_file()
                .then(|| (name.to_string(), t.map_or(0, |d| d.as_secs()), m.len()))
        }
    }

    /// Regular files in the directory: name, modification time (seconds) and size.
    pub fn entries(&self) -> Vec<(String, u64, u64)> {
        let mut out = vec![];
        #[cfg(unix)]
        unsafe {
            let fd = libc::dup(self.fd.as_raw_fd());
            if fd < 0 {
                return out;
            }
            let d = libc::fdopendir(fd);
            if d.is_null() {
                libc::close(fd);
                return out;
            }
            libc::rewinddir(d);
            loop {
                let e = libc::readdir(d);
                if e.is_null() {
                    break;
                }
                let name = std::ffi::CStr::from_ptr((*e).d_name.as_ptr());
                let mut st: libc::stat = std::mem::zeroed();
                if libc::fstatat(
                    self.fd.as_raw_fd(),
                    name.as_ptr(),
                    &mut st,
                    libc::AT_SYMLINK_NOFOLLOW,
                ) == 0
                    && st.st_mode & libc::S_IFMT == libc::S_IFREG
                {
                    if let Ok(n) = name.to_str() {
                        out.push((
                            n.to_string(),
                            st.st_mtime.max(0) as u64,
                            st.st_size.max(0) as u64,
                        ));
                    }
                }
                if out.len() > 1 << 16 {
                    break;
                }
            }
            libc::closedir(d);
        }
        #[cfg(windows)]
        if let Ok(rd) = fs::read_dir(&self.path) {
            for e in rd.flatten().take(1 << 16) {
                if let (Ok(m), Ok(n)) = (e.metadata(), e.file_name().into_string()) {
                    if m.is_file() {
                        let t = m
                            .modified()
                            .ok()
                            .and_then(|t| t.duration_since(UNIX_EPOCH).ok());
                        out.push((n, t.map_or(0, |d| d.as_secs()), m.len()));
                    }
                }
            }
        }
        out
    }

    /// An exclusive advisory lock on `name`, waiting up to `wait`, creating the file if missing.
    /// The lock file must be this user's regular file (private, in the cache directory) and still
    /// be the file at that name once locked: a sweep may have reclaimed it, and a lock on an
    /// unlinked file would not exclude anyone. An open that races an unlink of the name (ENOENT,
    /// seen on macOS, or EEXIST after a lost exclusive create) is tried again until the deadline.
    pub fn lock(&self, name: &str, wait: Duration) -> Option<Lock> {
        self.acquire(name, wait, true)
    }

    /// The lock on an existing `name` when nobody holds it: never creates, never waits.
    pub fn probe(&self, name: &str) -> Option<Lock> {
        self.acquire(name, Duration::ZERO, false)
    }

    #[cfg(unix)]
    fn open_lock(&self, name: &str, create: bool) -> io::Result<(fs::File, bool)> {
        let open = |flags| {
            self.openat(name.as_ref(), flags)
                .ok_or_else(io::Error::last_os_error)
        };
        if create {
            if injected_enoent() {
                return Err(io::Error::from_raw_os_error(libc::ENOENT));
            }
            match open(libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL) {
                Ok(f) => return Ok((f, true)),
                Err(e) if e.raw_os_error() == Some(libc::EEXIST) => {}
                Err(e) => return Err(e),
            }
        }
        open(libc::O_WRONLY).map(|f| (f, false))
    }

    fn acquire(&self, name: &str, wait: Duration, create: bool) -> Option<Lock> {
        #[cfg(unix)]
        {
            use std::os::unix::fs::MetadataExt;
            let start = std::time::Instant::now();
            // A race with an unlink is retried until the deadline, and a few times without one.
            let mut spare = 3;
            let mut again = || {
                if start.elapsed() < wait && !crate::transport::terminated() {
                    std::thread::sleep(Duration::from_millis(1));
                    true
                } else {
                    spare -= 1;
                    spare >= 0
                }
            };
            loop {
                let (f, created) = match self.open_lock(name, create) {
                    Ok(v) => v,
                    Err(e)
                        if create
                            && matches!(e.raw_os_error(), Some(libc::ENOENT | libc::EEXIST)) =>
                    {
                        if again() {
                            continue;
                        }
                        return None;
                    }
                    Err(_) => return None,
                };
                let m = f.metadata().ok()?;
                if !m.is_file() || m.uid() != euid() {
                    return None;
                }
                // As strict as the directory: a lock file with group or other access is made private,
                // unless it has other links, whose mode would change with it.
                if self.private
                    && m.mode() & 0o077 != 0
                    && (m.nlink() > 1 || unsafe { libc::fchmod(f.as_raw_fd(), 0o600) } != 0)
                {
                    return None;
                }
                while unsafe { libc::flock(f.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
                    if io::Error::last_os_error().kind() != io::ErrorKind::WouldBlock
                        || start.elapsed() >= wait
                        || crate::transport::terminated()
                    {
                        return None;
                    }
                    std::thread::sleep(Duration::from_millis(20));
                }
                let c = cstr(name.as_ref())?;
                let mut st: libc::stat = unsafe { std::mem::zeroed() };
                let here = unsafe {
                    libc::fstatat(
                        self.fd.as_raw_fd(),
                        c.as_ptr(),
                        &mut st,
                        libc::AT_SYMLINK_NOFOLLOW,
                    )
                } == 0;
                if here && st.st_ino as u64 == m.ino() && st.st_dev as u64 == m.dev() {
                    return Some(Lock { file: f, created });
                }
                if !create || !again() {
                    return None;
                }
            }
        }
        #[cfg(windows)]
        {
            let _ = (name, wait, create);
            None
        }
    }
}

/// A record of this cache generation: `format`, `saved` (seconds) and either a marker (`era`) or
/// `results` with the time each was requested (`fetched`, ms) and invalidations (`invalid`, ms).
fn record(path: &Path) -> Option<Value> {
    let dir = Dir::open(false)?;
    let data = crate::decode(&dir.read(name_of(path)?)?).ok()?;
    (data["format"] == FORMAT && data["saved"].is_u64()).then_some(data)
}

/// Cached results still valid under `ttl`, and the least validity left among them (ms). Each
/// result ages from when it was requested.
pub fn load_entry(p: &Path, ttl: u64) -> Option<(Map<String, Value>, u64)> {
    if ttl == 0 {
        return None;
    }
    let mut data = record(p)?;
    let saved = data["saved"].as_u64()?.saturating_mul(1000);
    let fetched = data["fetched"].take();
    let now = now_ms();
    if saved > now {
        return None; // written by a clock ahead of this one
    }
    let mut left = u64::MAX;
    let mut out = Map::new();
    for (k, v) in std::mem::take(data.get_mut("results")?.as_object_mut()?) {
        let t = fetched[&k].as_u64().unwrap_or(saved);
        let mut limit = ttl.saturating_mul(1000);
        // A resource listing is kept only because its server marked it public with a positive
        // lifetime: it is valid no longer than that lifetime either.
        if crate::proxy::sensitive(&k) {
            limit = limit.min(v["ttlMs"].as_u64().unwrap_or(0));
        }
        if t <= now && now - t < limit && crate::proxy::valid_result(&k, &v) {
            left = left.min(limit - (now - t));
            out.insert(k, v);
        }
    }
    (!out.is_empty()).then_some((out, left))
}

pub fn load(p: &Path, ttl: u64) -> Map<String, Value> {
    load_entry(p, ttl).map(|(m, _)| m).unwrap_or_default()
}

fn marker(p: &Path, ttl: u64, era: &str) -> Option<Value> {
    let data = record(p)?;
    let age = (now_ms() / 1000).checked_sub(data["saved"].as_u64()?)?;
    (data["era"] == era && age < ttl).then_some(data)
}

/// This client's probe is answered as a legacy server would answer it.
pub fn legacy_marker(p: &Path, ttl: u64) -> bool {
    marker(p, ttl.min(LEGACY_TTL), "legacy").is_some()
}

/// The protocol revision a modern-only server rejected for this client.
pub fn rejection(p: &Path, ttl: u64) -> Option<String> {
    let d = marker(p, ttl.min(REJECTION_TTL), "modern")?;
    let requested = d["requested"].as_str()?;
    (!requested.is_empty() && requested != "2026-07-28").then(|| requested.to_string())
}

fn write_marker(path: &Path, fields: Value) {
    let Some(dir) = Dir::open(true) else {
        return;
    };
    let mut data = json!({"format":FORMAT,"saved":now_ms() / 1000});
    data.as_object_mut()
        .unwrap()
        .extend(fields.as_object().unwrap().clone());
    let raw = serde_json::to_vec(&data).unwrap();
    if let (Some(name), true) = (name_of(path), raw.len() <= crate::LIMIT) {
        if dir.write(name, &raw).is_ok() {
            admit(&dir, name);
        }
    }
}

/// Remember that this client's probe should get a legacy server's answer. No server text is kept.
pub fn save_legacy_marker(path: &Path) {
    write_marker(path, json!({"era":"legacy"}));
}

/// Remember the revision a modern-only server rejected. The answer is rebuilt locally.
pub fn save_rejection(path: &Path, requested: &str) {
    write_marker(path, json!({"era":"modern","requested":requested}));
}

/// Remove a marker (or any record).
pub fn invalidate(path: &Path) {
    if let (Some(dir), Some(name)) = (Dir::open(false), name_of(path)) {
        dir.remove(name);
    }
}

/// One change to a record: a result (`Some`) or an invalidation (`None`), stamped with the time
/// its request was sent (an invalidation: when it was learned), in milliseconds.
pub type Change<'a> = (&'a str, Option<&'a Value>, u64);

/// Merge changes into the record at `path`. Under the directory lock, an older fetch never
/// replaces a newer result or invalidation, from this session or another. False when nothing could
/// be written (no private directory, contention or a record over a frame).
pub fn commit(path: &Path, changes: &[Change]) -> bool {
    let (Some(dir), Some(name)) = (Dir::open(true), name_of(path)) else {
        return false;
    };
    #[cfg(unix)]
    let Some(_lock) = dir.lock(DIR_LOCK, Duration::from_millis(800)) else {
        return false;
    };
    // A record can still be removed without the lock (`discard`): replace only what was read.
    for _ in 0..3 {
        #[cfg(unix)]
        let seen = Some(dir.identity(name));
        #[cfg(windows)]
        let seen = None;
        let old = dir.read(name).and_then(|raw| crate::decode(&raw).ok());
        let raw = serde_json::to_vec(&merge(old, changes)).unwrap();
        if raw.len() > crate::LIMIT {
            return false;
        }
        if dir.write_if(name, &raw, seen).is_ok() {
            admit(&dir, name);
            return true;
        }
    }
    false
}

/// Make a record unusable without the directory lock, when an invalidation could not be written:
/// it is removed, and the invalidation stays pending until a commit records its ordering.
pub fn discard(path: &Path) {
    if let (Some(dir), Some(name)) = (Dir::open(false), name_of(path)) {
        dir.remove(name);
    }
}

/// A record with `changes` applied: the newest information about each result wins.
fn merge(old: Option<Value>, changes: &[Change]) -> Value {
    let old = old.filter(|d| d["format"] == FORMAT && d.get("era").is_none());
    let field = |k: &str| {
        old.as_ref()
            .and_then(|d| d[k].as_object().cloned())
            .unwrap_or_default()
    };
    let (mut results, mut fetched, mut invalid) =
        (field("results"), field("fetched"), field("invalid"));
    for (m, r, t) in changes {
        let newest = fetched
            .get(*m)
            .and_then(Value::as_u64)
            .max(invalid.get(*m).and_then(Value::as_u64))
            .unwrap_or(0);
        if *t < newest {
            continue;
        }
        if let Some(r) = r {
            results.insert(m.to_string(), (*r).clone());
            fetched.insert(m.to_string(), json!(t));
            invalid.remove(*m);
        } else {
            results.remove(*m);
            fetched.remove(*m);
            invalid.insert(m.to_string(), json!(t));
        }
    }
    json!({"format":FORMAT,"saved":now_ms() / 1000,"results":results,"fetched":fetched,"invalid":invalid})
}

/// A temporary file of `Dir::write`, exactly: `.sleepy-<pid>-<hex time>`.
fn temporary(n: &str) -> bool {
    let Some((pid, t)) = n.strip_prefix(".sleepy-").and_then(|r| r.split_once('-')) else {
        return false;
    };
    (1..=10).contains(&pid.len())
        && !pid.starts_with('0')
        && pid.bytes().all(|b| b.is_ascii_digit())
        && (1..=32).contains(&t.len())
        && t.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// A cache file name of any generation: `<label>-<16 hex>-<64 hex>[.<format>].json[.lock]`.
fn ours(f: &str) -> Option<(&str, Option<&str>, bool)> {
    let (f, lock) = match f.strip_suffix(".lock") {
        Some(s) => (s, true),
        None => (f, false),
    };
    let stem = f.strip_suffix(".json")?;
    let (stem, format) = match stem.rsplit_once('.') {
        Some((s, n)) if !n.is_empty() && n.bytes().all(|c| c.is_ascii_digit()) => (s, Some(n)),
        _ => (stem, None),
    };
    let (label, key) = stem.rsplit_once('-')?;
    let hex = |s: &str, n| {
        s.len() == n
            && s.bytes()
                .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
    };
    (hex(key, 64) && label.rsplit_once('-').is_some_and(|(_, s)| hex(s, 16)))
        .then_some((stem, format, lock))
}

/// Bounded housekeeping: remove files of other cache generations, this server's expired files,
/// other servers' files untouched for 30 days, temporary files and lock files without a record
/// older than an hour (never a lock that is held), then evict the oldest files past the
/// directory's ceilings.
pub fn sweep(name: &str, ttl: u64) {
    sweep_stale(name, ttl, STALE_SECS)
}

/// `sweep`, reclaiming unheld lock files without a record once older than `stale` seconds.
fn sweep_stale(name: &str, ttl: u64, stale: u64) {
    let Some(dir) = Dir::open(false) else {
        return;
    };
    let now = now_ms() / 1000;
    let mine = prefix(name);
    let mut kept = vec![];
    let entries = dir.entries();
    let records: std::collections::BTreeSet<&str> =
        entries.iter().map(|(n, _, _)| n.as_str()).collect();
    for (n, mtime, size) in &entries {
        let age = now.saturating_sub(*mtime);
        // Records and locks first: a server's label may itself start with `.sleepy-`.
        let Some((stem, format, lock)) = ours(n) else {
            if temporary(n) && age > STALE_SECS {
                dir.remove(n.as_ref());
            }
            continue;
        };
        let current = format == Some(&FORMAT.to_string()[..]);
        if lock {
            let record = format!("{stem}.{}.json", format.unwrap_or_default());
            // A lock without a record may be a cold start in progress elsewhere: only an old one
            // that nobody holds is reclaimed, unlinked while held so a waiter re-checks the name.
            if (!current || !records.contains(record.as_str())) && age >= stale {
                if let Some(_held) = dir.probe(n) {
                    dir.remove(n.as_ref());
                }
            }
            continue;
        }
        let expired = if n.starts_with(&mine) {
            ttl > 0 && age >= ttl
        } else {
            age >= ABANDONED_SECS
        };
        if !current || expired {
            dir.remove(n.as_ref());
        } else {
            kept.push((*mtime, *size, n.clone()));
        }
    }
    trim(&dir, kept, None);
}

/// Remove the oldest records (`(mtime, size, name)`) until the directory is within its ceilings,
/// never `keep`. Lock files are empty and not counted.
fn trim(dir: &Dir, mut kept: Vec<(u64, u64, String)>, keep: Option<&std::ffi::OsStr>) {
    kept.sort();
    let mut total: u64 = kept.iter().map(|(_, s, _)| s).sum();
    let mut count = kept.len();
    for (_, size, n) in kept {
        if count <= MAX_FILES && total <= MAX_TOTAL {
            break;
        }
        if keep.is_some_and(|k| k == n.as_str()) || !dir.remove(n.as_ref()) {
            continue;
        }
        count -= 1;
        total -= size;
    }
}

/// The ceilings hold when a record is written, not only at the next session's sweep: the oldest
/// other records make room for the one just written, which counts even if the listing missed it.
fn admit(dir: &Dir, written: &std::ffi::OsStr) {
    let mut kept: Vec<_> = dir
        .entries()
        .into_iter()
        .filter(|(n, _, _)| n.as_str() != written && ours(n).is_some_and(|(_, _, lock)| !lock))
        .map(|(n, mtime, size)| (mtime, size, n))
        .collect();
    if let Some((n, mtime, size)) = written.to_str().and_then(|w| dir.entry(w)) {
        kept.push((mtime, size, n));
    }
    trim(dir, kept, Some(written));
}

/// A bounded advisory lock suppresses duplicate starts for simultaneous cold handshakes. Never
/// wait for a package download or require writable storage.
pub fn cold_lock(path: &Path) -> Option<Lock> {
    let dir = Dir::open(true)?;
    let name = format!("{}.lock", name_of(path)?.to_str()?);
    dir.lock(&name, Duration::from_millis(800))
}

/// A record's save time (seconds) and results.
pub type Newest = (u64, Map<String, Value>);

/// What the cache holds for server `name`, for `status`: how many listing records it has (one per
/// client profile or request context) and the newest one's save time (seconds) and results.
/// Reads only: never creates, locks or removes anything.
pub fn summary(name: &str) -> (usize, Option<Newest>) {
    let Some(dir) = Dir::open(false) else {
        return (0, None);
    };
    let (mine, format) = (prefix(name), FORMAT.to_string());
    let mut names: Vec<String> = dir
        .entries()
        .into_iter()
        .map(|(n, _, _)| n)
        .filter(|n| {
            n.starts_with(&mine)
                && ours(n).is_some_and(|(_, f, lock)| !lock && f == Some(format.as_str()))
        })
        .collect();
    names.sort();
    let (mut count, mut best): (usize, Option<Newest>) = (0, None);
    for n in names {
        let Some(data) = dir
            .read(n.as_ref())
            .and_then(|raw| crate::decode(&raw).ok())
        else {
            continue;
        };
        let (Some(saved), Some(results)) = (data["saved"].as_u64(), data["results"].as_object())
        else {
            continue;
        };
        if data["format"] != FORMAT || data.get("era").is_some() {
            continue;
        }
        count += 1;
        if best.as_ref().is_none_or(|(s, _)| saved > *s) {
            best = Some((saved, results.clone()));
        }
    }
    (count, best)
}

pub fn forget(names: &[String]) -> io::Result<()> {
    let Some(dir) = Dir::open(false) else {
        return Ok(());
    };
    for (f, _, _) in dir.entries() {
        if ours(&f).is_some()
            && (names.is_empty() || names.iter().any(|n| f.starts_with(&prefix(n))))
        {
            if f.ends_with(".lock") {
                // A held lock stays: its owner is still deciding.
                if let Some(_held) = dir.probe(&f) {
                    dir.remove(f.as_ref());
                }
            } else {
                dir.remove(f.as_ref());
            }
        }
    }
    // An explicit forget reclaims every unheld lock without a record, however recent.
    sweep_stale("", u64::MAX, 0);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sha256_known_vector() {
        assert_eq!(
            hex(&sha256(b"abc")),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
    }
    #[test]
    fn canonical_profile() {
        assert_eq!(
            digest(json!({"b":{"x":0,"a":1},"a":42})),
            digest(json!({"a":42,"b":{"a":1,"x":0}}))
        );
        assert_ne!(prefix("../test"), prefix(".._test"));
        assert!(!prefix("../test").contains('/'));
    }
    #[test]
    fn newer_information_wins() {
        let (a, b) = (json!({"tools":["a"]}), json!({"tools":["b"]}));
        let r = merge(None, &[("tools/list", Some(&a), 5)]);
        let r = merge(Some(r), &[("tools/list", None, 10)]);
        assert!(r["results"].get("tools/list").is_none());
        // An answer to a request sent before the invalidation was learned is stale.
        let r = merge(Some(r), &[("tools/list", Some(&b), 7)]);
        assert!(r["results"].get("tools/list").is_none());
        let r = merge(Some(r), &[("tools/list", Some(&b), 11)]);
        assert_eq!(r["results"]["tools/list"], b);
        assert_eq!(r["fetched"]["tools/list"], 11);
        let r = merge(Some(r), &[("tools/list", Some(&a), 9)]);
        assert_eq!(r["results"]["tools/list"], b);
        // Markers and other generations are replaced, never merged.
        let marker = json!({"format":FORMAT,"saved":1,"era":"legacy"});
        assert!(merge(Some(marker), &[]).get("era").is_none());
    }
    #[test]
    fn interpreter_scripts() {
        let argv = |v: &[&str]| v.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        let one = |v: &[&str]| match script(&argv(v)) {
            Script::Candidates(c) => c,
            other => panic!("{v:?}: {other:?}"),
        };
        assert_eq!(
            one(&["/usr/bin/python3.12", "-u", "Cargo.toml"]),
            ["Cargo.toml"]
        );
        assert_eq!(
            script(&argv(&["/usr/bin/python3", "-c", "Cargo.toml"])),
            Script::None
        );
        assert_eq!(
            script(&argv(&["/usr/bin/python3", "-m", "Cargo.toml"])),
            Script::None
        );
        assert_eq!(script(&argv(&["/usr/bin/env", "Cargo.toml"])), Script::None);
        assert_eq!(one(&["node", "node"]), ["node"]);
        assert!(one(&["node"]).is_empty());
        // Options that take an operand never hide the script.
        assert_eq!(one(&["python3", "-X", "dev", "s.py"]), ["s.py"]);
        assert_eq!(one(&["python3", "-Xdev", "-u", "s.py"]), ["s.py"]);
        assert_eq!(one(&["python3", "-uX", "dev", "s.py"]), ["s.py"]);
        assert_eq!(
            one(&["python3", "-W", "ignore", "s.py", "-X", "x"]),
            ["s.py"]
        );
        assert_eq!(script(&argv(&["python3", "-Wd", "-um", "x"])), Script::None);
        assert_eq!(one(&["node", "--require", "p", "s.js"]), ["s.js"]);
        assert_eq!(one(&["node", "--require=p", "s.js"]), ["s.js"]);
        assert_eq!(one(&["node", "--frob", "t", "s.js"]), ["t", "s.js"]);
        assert_eq!(script(&argv(&["node", "--eval=1"])), Script::None);
        assert_eq!(one(&["bun", "run", "s.ts"]), ["s.ts"]);
        assert_eq!(one(&["ruby", "-Ilib", "-r", "x", "s.rb"]), ["s.rb"]);
        assert_eq!(one(&["ruby", "-\u{e9}", "s.rb"]), ["s.rb"]);
        assert_eq!(one(&["php", "-d", "a=1", "-f", "s.php", "x"]), ["s.php"]);
        assert_eq!(one(&["bash", "-eu", "-o", "pipefail", "s.sh"]), ["s.sh"]);
        assert_eq!(script(&argv(&["bash", "-ec", "true"])), Script::None);
        assert_eq!(one(&["python3", "--", "-s.py"]), ["-s.py"]);
        assert!(one(&["python3", "-", "s.py"]).is_empty());
        let many = [
            "node", "--a", "1", "--b", "2", "--c", "3", "--d", "4", "--e", "5",
        ];
        assert_eq!(one(&many), ["1", "2", "3", "4", "5"]);
        assert_eq!(one(&["node", "--x=1", "s.js", "--y", "z"]), ["s.js"]);
        assert_eq!(one(&["node", "--x", "s.js", "--y", "z"]), ["s.js", "z"]);
    }
    #[test]
    fn file_names() {
        let k = "a".repeat(64);
        let p = prefix("srv");
        assert_eq!(ours(&format!("{p}{k}.6.json")).unwrap().1, Some("6"));
        assert_eq!(ours(&format!("{p}{k}.json")).unwrap().1, None);
        assert!(ours(&format!("{p}{k}.6.json.lock")).unwrap().2);
        assert!(ours("unrelated.json").is_none());
    }
}
