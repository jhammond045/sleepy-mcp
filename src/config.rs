//! Config files, environment, and how a server's command line is resolved on this machine.
use serde_json::Value;
use std::collections::BTreeMap;
use std::env;
use std::fs;
#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};

pub fn home() -> String {
    env_first(&["HOME", "USERPROFILE"]).unwrap_or_default()
}

/// The user's home when it is an absolute path. Everything sleepy-mcp finds on its own (the user
/// manifest, the cache, tool directories) hangs off it: a relative home would be the current
/// directory, which a checkout controls.
pub fn user_home() -> Option<String> {
    Some(home()).filter(|h| Path::new(h).is_absolute())
}

fn env_first(names: &[&str]) -> Option<String> {
    names
        .iter()
        .find_map(|n| env::var(n).ok().filter(|v| !v.is_empty()))
}

pub fn lib_dir() -> String {
    env_first(&["SLEEPY_MCP_LIB"]).unwrap_or_else(|| format!("{}/.local/share/sleepy-mcp", home()))
}

/// A path for a cache key: its text, or the hex of its bytes when it is not valid UTF-8 (both
/// launchers derive the same key, and no path makes the key computation fail).
pub fn tagged(s: &std::ffi::OsStr) -> serde_json::Value {
    if let Some(t) = s.to_str() {
        return serde_json::json!(t);
    }
    #[cfg(unix)]
    {
        use std::os::unix::ffi::OsStrExt;
        let hex: String = s.as_bytes().iter().map(|b| format!("{b:02x}")).collect();
        serde_json::json!(["bytes", hex])
    }
    #[cfg(not(unix))]
    serde_json::json!(s.to_string_lossy())
}

/// The cache directory: `SLEEPY_MCP_CACHE` as given, else an absolute `XDG_CACHE_HOME` (a relative
/// one is ignored, as the XDG rules say), else the absolute home's `.cache`. None without any.
pub fn cache_dir() -> Option<PathBuf> {
    if let Some(p) = env_first(&["SLEEPY_MCP_CACHE"]) {
        return Some(PathBuf::from(p));
    }
    let base = env_first(&["XDG_CACHE_HOME"])
        .filter(|v| Path::new(v).is_absolute())
        .or_else(|| user_home().map(|h| format!("{h}/.cache")))?;
    Some(PathBuf::from(base).join("sleepy-mcp"))
}

/// GUI-launched clients (macOS launchd, desktop apps) have a thin PATH; add the usual tool locations.
pub fn fix_path() {
    if cfg!(windows) {
        return;
    }
    let h = user_home().unwrap_or_default();
    let extra = [
        format!("{}/.local/bin", h),
        format!("{}/.local/share/mise/shims", h),
        "/opt/homebrew/bin".to_string(),
        "/usr/local/bin".to_string(),
        "/usr/bin".to_string(),
        "/bin".to_string(),
    ];
    let cur = env::var_os("PATH").unwrap_or_default();
    let have: Vec<PathBuf> = if cur.is_empty() {
        vec![]
    } else {
        env::split_paths(&cur).collect()
    };
    let mut parts = have;
    for p in extra
        .into_iter()
        .skip(if h.is_empty() { 2 } else { 0 })
        .map(PathBuf::from)
    {
        if !parts.contains(&p) {
            parts.push(p);
        }
    }
    if let Ok(joined) = env::join_paths(parts) {
        env::set_var("PATH", joined);
    }
}

use crate::Opts;

#[derive(Clone, Debug)]
pub struct Spec {
    pub run: Vec<String>,
    pub fallback: Option<Vec<String>>,
    pub env: BTreeMap<String, String>,
    pub cwd: PathBuf,
    /// Base for a relative command path: the entry's cwd, else its manifest's directory.
    pub root: PathBuf,
    /// A manifest entry: relative or empty search-path entries are never used to find or run it.
    pub strict: bool,
    pub idle: u64,
    pub timeout: u64,
    pub call: u64,
    pub ttl: u64,
    pub keys: Vec<String>,
    pub stateless: bool,
    pub refresh: bool,
    pub verbose: bool,
    pub tail: bool,
}

pub fn stdio(v: &Value) -> bool {
    v.is_object()
        && v.get("type").is_none_or(|x| x == "stdio" || x == "local")
        && !["url", "httpUrl", "serverUrl", "sseUrl", "endpoint"]
            .iter()
            .any(|k| v.get(k).is_some())
}

fn expand(s: &str, here: &str) -> String {
    s.replace("{{LIB}}", &lib_dir())
        .replace("{{HERE}}", here)
        .replace("{{HOME}}", &home())
}

fn strings(v: &Value) -> Result<Vec<String>, String> {
    v.as_array()
        .ok_or("expected an array")?
        .iter()
        .map(|s| {
            s.as_str()
                .map(String::from)
                .ok_or("expected a string".into())
        })
        .collect()
}

impl Spec {
    pub fn new(v: &Value, here: &str, o: &Opts, cmd: Option<Vec<String>>) -> Result<Self, String> {
        let argv = |args: Vec<String>| -> Result<Vec<String>, String> {
            if args.first().is_none_or(String::is_empty) {
                return Err("invalid command".into());
            }
            Ok(args.iter().map(|a| expand(a, here)).collect())
        };
        let strict = cmd.is_none();
        let run = if let Some(cmd) = cmd {
            cmd
        } else if let Some(args) = v.get("run") {
            argv(strings(args)?)?
        } else {
            let mut args = vec![v["command"].as_str().ok_or("invalid command")?.into()];
            if let Some(a) = v.get("args") {
                args.extend(strings(a)?);
            }
            argv(args)?
        };
        let fallback = v.get("fallback").map(|a| argv(strings(a)?)).transpose()?;
        let mut env = BTreeMap::new();
        if let Some(ev) = v.get("env") {
            for (k, val) in ev.as_object().ok_or("invalid env")? {
                if k.is_empty() || k.contains('=') {
                    return Err("invalid env".into());
                }
                env.insert(
                    k.to_string(),
                    expand(val.as_str().ok_or("invalid env")?, here),
                );
            }
        }
        env.extend(o.env.clone());
        let mut keys = v
            .get("cache_key_env")
            .map(strings)
            .transpose()?
            .unwrap_or_default();
        keys.extend(o.keys.clone());
        if keys.iter().any(|k| k.is_empty() || k.contains('=')) {
            return Err("invalid variable name".into());
        }
        // A manifest's relative paths are relative to the manifest, never to the host's directory.
        let explicit = match (&o.cwd, v.get("cwd")) {
            (Some(d), _) => Some(PathBuf::from(d)),
            (_, Some(d)) => {
                Some(Path::new(here).join(expand(d.as_str().ok_or("invalid cwd")?, here)))
            }
            _ => None,
        };
        let canon = |p: PathBuf| fs::canonicalize(&p).unwrap_or(p);
        let cwd = canon(explicit.clone().unwrap_or_else(|| PathBuf::from(".")));
        let root = if strict {
            explicit.map_or_else(|| canon(PathBuf::from(here)), |_| cwd.clone())
        } else {
            cwd.clone()
        };
        let seconds = |key: &str, cli: Option<u64>, default: u64| -> Result<u64, String> {
            let val = match v.get(key) {
                Some(n) => n
                    .as_u64()
                    .filter(|n| *n <= i32::MAX as u64 && (*n != 0 || key != "start_timeout_sec"))
                    .ok_or("invalid seconds")?,
                None => default,
            };
            Ok(cli.unwrap_or(val))
        };
        let flag = |k: &str| {
            v.get(k)
                .map_or(Ok(false), |v| v.as_bool().ok_or("invalid boolean"))
        };
        Ok(Self {
            run,
            fallback,
            env,
            cwd,
            root,
            strict,
            keys,
            idle: seconds("idle_stop_sec", o.idle_stop, 0)?,
            timeout: seconds("start_timeout_sec", o.start_timeout, 120)?,
            call: seconds("call_timeout_sec", o.call_timeout, 0)?,
            ttl: if flag("no_cache")? || o.no_cache {
                0
            } else {
                seconds("cache_ttl_sec", o.cache_ttl, 604800)?
            },
            stateless: flag("stateless")? || o.stateless,
            refresh: o.refresh,
            verbose: o.verbose || env_first(&["SLEEPY_MCP_LOG"]).is_some(),
            tail: o.stderr_tail,
        })
    }

    /// The search path for this server's command. A manifest entry runs unattended, so a relative
    /// or empty entry (the host's current directory) is skipped.
    pub fn search_path(&self) -> Vec<PathBuf> {
        let path = self
            .env
            .get("PATH")
            .map(Into::into)
            .or_else(|| env::var_os("PATH"))
            .unwrap_or_default();
        env::split_paths(&path)
            .filter(|d| !self.strict || d.is_absolute())
            .collect()
    }

    /// PATH for the child when relative entries had to be removed from it.
    pub fn child_path(&self) -> Option<std::ffi::OsString> {
        let path = self
            .env
            .get("PATH")
            .map(Into::into)
            .or_else(|| env::var_os("PATH"))?;
        let all: Vec<PathBuf> = env::split_paths(&path).collect();
        let kept = self.search_path();
        if !self.strict || kept.len() == all.len() {
            return None;
        }
        // An empty PATH can mean the current directory: give the child the system default instead.
        if kept.is_empty() {
            return Some(default_path());
        }
        env::join_paths(kept).ok()
    }

    pub fn resolve(&self) -> (Vec<String>, &'static str) {
        let find = |cmd: &str| {
            let dirs = if Path::new(cmd).is_absolute() || Path::new(cmd).components().count() > 1 {
                vec![PathBuf::new()]
            } else {
                self.search_path()
            };
            for d in dirs {
                let p = self.root.join(d).join(cmd);
                // Windows runs only these. npm ships an extensionless POSIX `npx` script
                // beside npx.cmd, so a bare name never matches the extensionless file.
                #[cfg(windows)]
                for ext in ["", ".com", ".exe", ".bat", ".cmd"] {
                    if ext.is_empty() && Path::new(cmd).extension().is_none() {
                        continue;
                    }
                    let candidate = PathBuf::from(format!("{}{ext}", p.display()));
                    if candidate.is_file() {
                        return Some(candidate);
                    }
                }
                #[cfg(unix)]
                if fs::metadata(&p)
                    .is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
                {
                    return Some(p);
                }
            }
            None
        };
        let mut args = self.run.clone();
        let mut mode = "direct";
        let mut path = find(&args[0]);
        if path.is_none() {
            if let Some(fb) = &self.fallback {
                args = fb.clone();
                mode = "fallback";
                path = find(&args[0]);
            }
        }
        if let Some(p) = path {
            args[0] = p.to_string_lossy().into_owned();
        } else {
            mode = "missing";
        }
        (args, mode)
    }
}

/// The search path a child gets when every entry of its own was relative.
fn default_path() -> std::ffi::OsString {
    if cfg!(windows) {
        let root = env_first(&["SystemRoot"])
            .filter(|r| Path::new(r).is_absolute())
            .unwrap_or_else(|| r"C:\Windows".into());
        format!(r"{root}\System32").into()
    } else {
        "/usr/bin:/bin".into()
    }
}

/// Where named servers come from: `--config`, then `SLEEPY_MCP_CONFIG`, then the user manifest.
/// The current directory is never searched: a checkout must not be able to replace a server, so
/// the user manifest needs an absolute home.
pub fn manifest_source(o: &Opts) -> Result<(PathBuf, &'static str), String> {
    if let Some(p) = &o.config {
        Ok((PathBuf::from(p), "--config"))
    } else if let Some(p) = env_first(&["SLEEPY_MCP_CONFIG"]) {
        Ok((PathBuf::from(p), "SLEEPY_MCP_CONFIG"))
    } else if let Some(h) = user_home() {
        Ok((
            PathBuf::from(format!("{h}/.config/sleepy-mcp/servers.json")),
            "user",
        ))
    } else {
        Err(NO_HOME.into())
    }
}
pub const NO_HOME: &str =
    "no absolute home directory for the user manifest; pass --config or set SLEEPY_MCP_CONFIG";

/// Whether nothing is at the manifest path (an unreadable one is not missing).
pub fn missing(path: &Path) -> bool {
    fs::metadata(path).is_err_and(|e| {
        matches!(
            e.kind(),
            std::io::ErrorKind::NotFound | std::io::ErrorKind::NotADirectory
        )
    })
}

pub fn manifest(path: &Path, o: &Opts) -> Result<BTreeMap<String, Spec>, String> {
    use std::io::Read;
    let unreadable = |e: std::io::Error| {
        format!(
            "cannot read the servers manifest {}: {}",
            path.display(),
            crate::io_text(&e)
        )
    };
    let here = fs::canonicalize(path).map_err(unreadable)?;
    let mut raw = vec![];
    fs::File::open(path)
        .and_then(|f| f.take(crate::LIMIT as u64 + 1).read_to_end(&mut raw))
        .map_err(unreadable)?;
    let data = crate::decode(&raw)?;
    let m = data
        .get("servers")
        .or_else(|| data.get("mcpServers"))
        .and_then(Value::as_object)
        .ok_or("expected servers or mcpServers")?;
    let mut out = BTreeMap::new();
    for (n, v) in m {
        if stdio(v) && (v.get("command").is_some() || v.get("run").is_some()) {
            out.insert(
                n.clone(),
                Spec::new(
                    v,
                    &here.parent().unwrap_or(Path::new(".")).to_string_lossy(),
                    o,
                    None,
                )?,
            );
        }
    }
    Ok(out)
}
