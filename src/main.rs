//! sleepy-mcp: a tiny stdio MCP front that starts the real server only when it is needed.
//! See README.md in the parent folder for usage; `sleepy-mcp --help` prints a summary.
mod cache;
mod codex;
mod config;
mod logo;
mod proxy;
mod setup;
mod wrap;

use config::Spec;
use proxy::Sleepy;
mod transport;
use serde_json::{json, Value};
use std::{collections::BTreeMap, path::Path, time::Instant};
const LIMIT: usize = 64 * 1024 * 1024;
/// The version as `status` reads it from an installed copy without running it. `--version` prints
/// from this string, so the linker keeps it whole.
pub static VERSION_MARK: &str =
    concat!("\x01sleepy-mcp-version=", env!("CARGO_PKG_VERSION"), "\x01");
/// Bytes of `VERSION_MARK` before the version.
pub const MARK_HEAD: usize = 20;
const HELP: &str = r#"sleepy-mcp [options] -- COMMAND [ARGS...]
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
"#;

/// Structural element ceiling (commas and colons outside strings). Bounds parse memory (about
/// 100-250 MB peak at the ceiling, measured) without penalising large text such as CSV inside a
/// tool result: commas and colons inside strings are not counted.
const MAX_ELEMENTS: usize = 1_000_000;

/// Characters in one number: both launchers refuse longer numbers (identical budgets).
const MAX_NUMBER: usize = 1024;
/// Significant digits in a number's exponent: both launchers refuse a magnitude above 99999.
const MAX_EXPONENT: u8 = 5;
/// Bytes of an `id` recovered from a frame that could not be decoded.
const MAX_ID: usize = 1024;
/// serde_json's arbitrary-precision sentinel: as a key it would turn an object into a number.
const RESERVED: &str = "$serde_json::private::Number";

fn reserved(token: &[u8]) -> bool {
    match token.contains(&b'\\') {
        false => {
            token.len() == RESERVED.len() + 2 && &token[1..token.len() - 1] == RESERVED.as_bytes()
        }
        true => {
            token.len() <= RESERVED.len() * 6 + 2
                && serde_json::from_slice::<String>(token).is_ok_and(|k| k == RESERVED)
        }
    }
}

/// Where an exponent is, outside strings: just after `e`/`E`, after its sign, among its leading
/// zeros, or n significant digits in.
#[derive(Clone, Copy, PartialEq)]
enum Exp {
    No,
    E,
    Sign,
    Zeros,
    Digits(u8),
}

/// One bounded pass over the raw bytes: (object members, structural commas), both outside
/// strings. Refuses a number longer than `MAX_NUMBER`, an exponent above 99999 in magnitude
/// (`e`, an optional sign, zeros, then more than `MAX_EXPONENT` digits) and the reserved key at
/// any depth.
fn structure(raw: &[u8]) -> Result<(usize, usize), &'static str> {
    let (mut quoted, mut escape, mut keys, mut commas) = (false, false, 0, 0);
    let (mut start, mut run, mut last, mut exp) = (0, 0, None, Exp::No);
    for (i, &c) in raw.iter().enumerate() {
        if escape {
            escape = false;
        } else if quoted {
            if c == b'\\' {
                escape = true;
            } else if c == b'"' {
                quoted = false;
                last = Some((start, i + 1));
            }
        } else {
            match c {
                b'"' => {
                    quoted = true;
                    start = i;
                    run = 0;
                    exp = Exp::No;
                }
                b':' => {
                    keys += 1;
                    if last.take().is_some_and(|(a, b)| reserved(&raw[a..b])) {
                        return Err("duplicate or reserved key");
                    }
                    run = 0;
                    exp = Exp::No;
                }
                b'0'..=b'9' | b'-' | b'+' | b'.' | b'e' | b'E' => {
                    run += 1;
                    if run > MAX_NUMBER {
                        return Err("number too long");
                    }
                    exp = match (exp, c) {
                        (_, b'e' | b'E') => Exp::E,
                        (Exp::E, b'+' | b'-') => Exp::Sign,
                        (Exp::E | Exp::Sign | Exp::Zeros, b'0') => Exp::Zeros,
                        (Exp::E | Exp::Sign | Exp::Zeros, b'1'..=b'9') => Exp::Digits(1),
                        (Exp::Digits(n), b'0'..=b'9') => Exp::Digits(n + 1),
                        _ => Exp::No,
                    };
                    if exp == Exp::Digits(MAX_EXPONENT + 1) {
                        return Err("number out of range");
                    }
                }
                _ => {
                    commas += usize::from(c == b',');
                    run = 0;
                    exp = Exp::No;
                    if !c.is_ascii_whitespace() {
                        last = None;
                    }
                }
            }
        }
    }
    Ok((keys, commas))
}

fn members(v: &Value, depth: usize) -> Option<usize> {
    if depth >= 120 && (v.is_array() || v.is_object()) {
        return None;
    }
    match v {
        Value::Array(a) => a.iter().map(|x| members(x, depth + 1)).sum(),
        Value::Object(o) => Some(
            o.len()
                + o.values()
                    .map(|x| members(x, depth + 1))
                    .sum::<Option<usize>>()?,
        ),
        _ => Some(0),
    }
}

fn parse(raw: &[u8], strict: bool) -> Result<Value, String> {
    // Size first: a reader takes LIMIT + 1 bytes, and a stripped mark must not hide the excess.
    if raw.len() > LIMIT {
        return Err("frame too large".into());
    }
    let raw = raw.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(raw);
    let (keys, commas) = structure(raw)?;
    if keys > MAX_ELEMENTS || commas > MAX_ELEMENTS {
        return Err("frame too large".into());
    }
    let v: Value = serde_json::from_slice(raw).map_err(|e| {
        if e.to_string().starts_with("recursion limit exceeded") {
            "JSON too deep"
        } else {
            "invalid JSON"
        }
    })?;
    // serde_json maps keep the last duplicate. Strict mode refuses that lossy parse (and the
    // reserved arbitrary-precision key) before a user's config is rewritten. On the wire,
    // duplicate members are tolerated like JavaScript's JSON.parse: dropping a response
    // would leave the request hanging.
    match members(&v, 0) {
        None => Err("JSON too deep".into()),
        Some(n) if strict && n != keys => Err("duplicate or reserved key".into()),
        _ => Ok(v),
    }
}

/// Strict decoding for files: config, manifests, client-init profiles and cache snapshots.
pub fn decode(raw: &[u8]) -> Result<Value, String> {
    parse(raw, true)
}

/// Lenient decoding for JSON-RPC frames from either peer.
pub fn decode_wire(raw: &[u8]) -> Result<Value, String> {
    parse(raw, false)
}

/// Best-effort `id` (and whether a `method` member exists) at the top level of an object frame
/// that could not be decoded, so the waiting peer gets an error instead of silence.
pub fn scan_id(raw: &[u8]) -> (Option<Value>, bool) {
    let (mut depth, mut i, mut id, mut method) = (0usize, 0usize, None, false);
    let skip_ws = |mut j: usize| {
        while j < raw.len() && raw[j].is_ascii_whitespace() {
            j += 1;
        }
        j
    };
    let string_end = |mut j: usize| {
        // j is just after the opening quote; returns the index of the closing quote.
        while j < raw.len() {
            match raw[j] {
                b'\\' => j += 2,
                b'"' => return Some(j),
                _ => j += 1,
            }
        }
        None
    };
    while i < raw.len() {
        match raw[i] {
            b'"' => {
                let Some(end) = string_end(i + 1) else {
                    break;
                };
                let after = skip_ws(end + 1);
                if depth == 1 && after < raw.len() && raw[after] == b':' {
                    let key = &raw[i + 1..end];
                    if key == b"method" {
                        method = true;
                    } else if key == b"id" {
                        let start = skip_ws(after + 1);
                        let stop = if raw.get(start) == Some(&b'"') {
                            string_end(start + 1).map(|e| e + 1)
                        } else {
                            let mut e = start;
                            while e < raw.len() && !b",}] \t\r\n".contains(&raw[e]) {
                                e += 1;
                            }
                            Some(e)
                        };
                        // An unencodable (lone surrogate) or oversized ID is answered as null.
                        id = stop
                            .filter(|&stop| stop - start <= MAX_ID)
                            .and_then(|stop| {
                                serde_json::from_slice::<Value>(&raw[start..stop]).ok()
                            })
                            .filter(|v| v.is_number() || v.is_string());
                    }
                }
                i = end + 1;
                continue;
            }
            b'{' | b'[' => depth += 1,
            b'}' | b']' => depth = depth.saturating_sub(1),
            _ => {}
        }
        i += 1;
    }
    (id, method)
}

/// An I/O error in plain words, without the OS error number: what setup, status and the manifest
/// messages show. The Python launcher's io_text gives the same words.
pub fn io_text(e: &std::io::Error) -> String {
    use std::io::ErrorKind::*;
    match e.kind() {
        NotFound | NotADirectory => "not found".into(),
        PermissionDenied => "permission denied".into(),
        IsADirectory => "is a directory".into(),
        _ => {
            let s = e.to_string();
            s.split(" (os error").next().unwrap_or(&s).to_lowercase()
        }
    }
}

fn read_json(path: &Path) -> Result<Value, String> {
    use std::io::Read;
    let mut raw = Vec::new();
    std::fs::File::open(path)
        .and_then(|f| f.take(LIMIT as u64 + 1).read_to_end(&mut raw))
        .map_err(|e| e.to_string())?;
    decode(&raw)
}

#[derive(Default, Debug)]
pub struct Opts {
    pub name: Option<String>,
    pub idle_stop: Option<u64>,
    pub start_timeout: Option<u64>,
    pub config: Option<String>,
    pub launcher: Option<String>,
    pub only: Vec<String>,
    pub skip: Vec<String>,
    pub stateless: bool,
    pub in_place: bool,
    pub help: bool,
    pub json: bool,
    pub version: bool,
    pub no_cache: bool,
    pub refresh: bool,
    pub verbose: bool,
    pub stderr_tail: bool,
    pub cwd: Option<String>,
    pub client_init: Option<String>,
    pub call_timeout: Option<u64>,
    pub cache_ttl: Option<u64>,
    pub keys: Vec<String>,
    pub env: BTreeMap<String, String>,
    /// setup, status and unwrap --all only.
    pub all: bool,
    pub yes: bool,
    pub dry_run: bool,
    pub no_warm: bool,
    /// Set by setup and status: `wrap::one` records what it finds here.
    pub survey: Option<std::cell::RefCell<Vec<wrap::Found>>>,
}

/// -> (positionals, options, command after `--`)
type Parsed = (Vec<String>, Opts, Option<Vec<String>>);
fn parse_args(args: &[String]) -> Result<Parsed, String> {
    let (mut pos, mut o, mut cmd) = (Vec::new(), Opts::default(), None);
    let mut i = 0;
    while i < args.len() {
        let a = &args[i];
        if a == "--" {
            cmd = Some(args[i + 1..].to_vec());
            break;
        }
        if a.starts_with("--") {
            let (key, inline) = match a.split_once('=') {
                Some((k, v)) => (k, Some(v.to_string())),
                None => (a.as_str(), None),
            };
            if inline.is_some()
                && matches!(
                    key,
                    "--help"
                        | "--version"
                        | "--stateless"
                        | "--refresh"
                        | "--no-cache"
                        | "--json"
                        | "--verbose"
                        | "--stderr-tail"
                        | "--in-place"
                        | "--all"
                        | "--yes"
                        | "--dry-run"
                        | "--no-warm"
                )
            {
                return Err("unexpected value".into());
            }
            match key {
                "--json" => o.json = true,
                "--version" => o.version = true,
                "--no-cache" => o.no_cache = true,
                "--refresh" => o.refresh = true,
                "--verbose" => o.verbose = true,
                "--stderr-tail" => o.stderr_tail = true,
                "--stateless" => o.stateless = true,
                "--in-place" => o.in_place = true,
                "--all" => o.all = true,
                "--yes" => o.yes = true,
                "--dry-run" => o.dry_run = true,
                "--no-warm" => o.no_warm = true,
                "--help" => o.help = true,
                "--name" | "--idle-stop" | "--start-timeout" | "--config" | "--launcher"
                | "--cwd" | "--env" | "--cache-key-env" | "--client-init" | "--cache-ttl"
                | "--call-timeout" | "--only" | "--skip" => {
                    let val = match inline {
                        Some(v) => v,
                        None => {
                            i += 1;
                            args.get(i)
                                .cloned()
                                .ok_or(format!("{} needs a value", key))?
                        }
                    };
                    let num = |v: &str| seconds(v, key == "--start-timeout");
                    match key {
                        "--env" => {
                            let (k, v) = val
                                .split_once('=')
                                .filter(|p| !p.0.is_empty())
                                .ok_or("expected --env KEY=VALUE")?;
                            o.env.insert(k.into(), v.into());
                        }
                        "--cwd" => o.cwd = Some(val),
                        "--client-init" => o.client_init = Some(val),
                        "--cache-key-env" => {
                            if val.is_empty() || val.contains('=') {
                                return Err("invalid variable name".into());
                            }
                            o.keys.push(val);
                        }
                        "--call-timeout" => o.call_timeout = Some(num(&val)?),
                        "--cache-ttl" => o.cache_ttl = Some(num(&val)?),
                        "--name" => o.name = Some(val),
                        "--idle-stop" => o.idle_stop = Some(num(&val)?),
                        "--start-timeout" => o.start_timeout = Some(num(&val)?),
                        "--config" => o.config = Some(val),
                        "--launcher" => o.launcher = Some(val),
                        "--only" => {
                            o.only = val
                                .split(',')
                                .filter(|s| !s.is_empty())
                                .map(String::from)
                                .collect()
                        }
                        _ => {
                            o.skip = val
                                .split(',')
                                .filter(|s| !s.is_empty())
                                .map(String::from)
                                .collect()
                        }
                    }
                }
                _ => return Err("unknown option".into()),
            }
        } else {
            pos.push(a.clone());
        }
        i += 1;
    }
    if let Some(c) = &cmd {
        if c.first().is_none_or(String::is_empty) {
            return Err("nothing after '--'".into());
        }
    }
    Ok((pos, o, cmd))
}

/// A number of seconds on the command line: decimal digits, at most 2147483647, and positive for
/// `--start-timeout`. `unwrap` applies the same rule to what it takes back.
pub fn seconds(v: &str, positive: bool) -> Result<u64, &'static str> {
    v.parse::<u64>()
        .ok()
        .filter(|n| {
            v.bytes().all(|c| c.is_ascii_digit()) && *n <= i32::MAX as u64 && (*n != 0 || !positive)
        })
        .ok_or("invalid seconds")
}

fn main() {
    let args: Vec<_> = std::env::args_os()
        .skip(1)
        .map(|a| a.to_string_lossy().into_owned())
        .collect();
    transport::startup();
    transport::signals();
    #[cfg(unix)]
    if args.len() >= 3 && args[0] == "--internal-guard" {
        std::process::exit(transport::guard(args[1].parse().unwrap_or(0), &args[2..]));
    }
    config::fix_path();
    let rc = match run(&args) {
        Ok(rc) => rc,
        Err(e) => {
            eprintln!("sleepy-mcp: {}", transport::printable(&e));
            1
        }
    };
    std::process::exit(rc);
}

fn run(args: &[String]) -> Result<i32, String> {
    let (pos, o, cmd) = match parse_args(args) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("sleepy-mcp: {}", transport::printable(&e));
            return Ok(2);
        }
    };
    let sub = pos.first().map(String::as_str);
    if o.version {
        println!(
            "sleepy-mcp {}",
            &VERSION_MARK[MARK_HEAD..VERSION_MARK.len() - 1]
        );
        return Ok(0);
    }
    if o.help || sub == Some("-h") || sub.is_none() && cmd.is_none() {
        // The cat's first pose, never animated: help also goes to logs and pipes.
        eprint!("{}\n\n{HELP}", logo::FRAMES[0]);
        return Ok(if o.help || sub.is_some() { 0 } else { 2 });
    }
    // The options of setup, status and unwrap --all belong to them alone: the proxy takes none.
    let only = |allowed: bool, opt: &str, owner: &str| -> Result<(), String> {
        match allowed {
            true => Ok(()),
            false => Err(format!("{opt} applies only to {owner}")),
        }
    };
    let checks = [
        (o.all, sub == Some("unwrap"), "--all", "unwrap"),
        (o.yes, sub == Some("setup"), "--yes", "setup"),
        (o.no_warm, sub == Some("setup"), "--no-warm", "setup"),
        (
            o.dry_run,
            sub == Some("setup") || (sub == Some("unwrap") && o.all),
            "--dry-run",
            "setup and unwrap --all",
        ),
    ];
    for (set, allowed, opt, owner) in checks {
        if let Err(e) = only(!set || allowed, opt, owner) {
            eprintln!("sleepy-mcp: {e}");
            return Ok(2);
        }
    }
    if matches!(sub, Some("setup" | "status")) || (sub == Some("unwrap") && o.all) {
        if pos.len() > 1 || cmd.is_some() {
            eprintln!("sleepy-mcp: {} takes no file or command", pos[0]);
            return Ok(2);
        }
        return match sub {
            Some("setup") => setup::setup(&o),
            Some("status") => setup::status(&o),
            _ => setup::unwrap_all(&o),
        };
    }
    match sub {
        Some("wrap" | "unwrap") => return wrap::run(&pos[1..], &o, sub == Some("unwrap")),
        Some("forget") => {
            cache::forget(&pos[1..]).map_err(|e| e.to_string())?;
            return Ok(0);
        }
        _ => {}
    }
    let mut source = None;
    let (servers, names, name) = if let Some(cmd) = cmd {
        if !matches!(sub, None | Some("warm" | "doctor" | "serve")) || pos.len() > 1 {
            return Ok(2);
        }
        let name = o.name.clone().unwrap_or_else(|| {
            format!(
                "{}-{}",
                Path::new(&cmd[0])
                    .file_name()
                    .unwrap_or_default()
                    .to_string_lossy(),
                &cache::digest(json!(cmd))[..8]
            )
        });
        let spec = Spec::new(&Value::Null, "", &o, Some(cmd))?;
        (
            BTreeMap::from([(name.clone(), spec)]),
            vec![name.clone()],
            name,
        )
    } else {
        let (path, from) = config::manifest_source(&o)?;
        if config::missing(&path) {
            // No manifest is the usual state for configs wrapped in place: nothing to list.
            let at = transport::printable(&path.to_string_lossy());
            let hint = "Run `sleepy-mcp setup` to wrap your existing client configs, or see docs/USAGE.md.";
            if sub == Some("list") && from == "user" {
                if o.json {
                    println!("[]");
                } else {
                    println!("No servers manifest found at {at}. {hint}");
                }
                return Ok(0);
            }
            return Err(if from == "user" {
                format!("no servers manifest found at {at}. {hint}")
            } else {
                format!("no servers manifest found at {at} (from {from})")
            });
        }
        let servers = config::manifest(&path, &o)?;
        source = Some((path.to_string_lossy().into_owned(), from));
        let names = if pos.len() > 1 {
            pos[1..].to_vec()
        } else {
            servers.keys().cloned().collect()
        };
        let name = if sub == Some("serve") && pos.len() > 1 {
            pos[1].clone()
        } else {
            pos[0].clone()
        };
        (servers, names, name)
    };
    let profile = if let Some(p) = &o.client_init {
        let v = read_json(Path::new(p))?;
        if !v["protocolVersion"].is_string() {
            return Err("expected initialize params".into());
        }
        v
    } else {
        json!({"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"sleepy-mcp-warm","version":"1"}})
    };
    if let (Some((path, from)), false) = (&source, o.json && sub == Some("list")) {
        if matches!(sub, Some("list" | "warm" | "doctor")) {
            println!("manifest {} ({from})", transport::printable(path));
        }
    }
    match sub {
        Some("list") => {
            let mut rows = vec![];
            for (n, s) in &servers {
                let id = cache::Ident::of(s);
                let mode = id.mode;
                let c = cache::load(
                    &cache::path(n, s, &id, &cache::legacy_slot(&profile)),
                    if id.reusable { s.ttl } else { 0 },
                );
                let tools = proxy::tool_count(&c);
                if o.json {
                    let (path, from) = source.clone().unwrap_or_default();
                    rows.push(
                        json!({"name":n,"mode":mode,"cached":!c.is_empty(),"tools":tools,
                        "manifest":path,"source":from}),
                    );
                } else {
                    println!(
                        "{} {mode} {}",
                        transport::label(n),
                        if c.is_empty() {
                            "no cache".into()
                        } else {
                            format!("{tools} tools cached")
                        }
                    );
                }
            }
            if o.json {
                println!("{}", Value::Array(rows));
            }
        }
        Some("warm" | "doctor") => {
            let mut rc = 0;
            for n in names {
                let Some(s) = servers.get(&n) else {
                    println!("{} unknown server", transport::label(&n));
                    rc = 1;
                    continue;
                };
                let t = Instant::now();
                let mut l = Sleepy::new(&n, s, true);
                let failure = l.run(&profile);
                let status = if let Some(err) = failure {
                    rc = 1;
                    format!(
                        "FAIL {}",
                        transport::bounded(&transport::printable(&err), 300)
                    )
                } else {
                    "ok".into()
                };
                let cache = if l.saved {
                    "saved"
                } else if l.ttl == 0 {
                    "disabled"
                } else {
                    rc = 1;
                    "unavailable"
                };
                println!(
                    "{} {} {} {} tools {:.3}s cache={}",
                    transport::label(&n),
                    l.mode,
                    status,
                    proxy::tool_count(&l.cache),
                    t.elapsed().as_secs_f64(),
                    cache
                );
                if cache == "unavailable" && cache::Dir::open(false).is_none() {
                    println!(
                        "  cache directory unusable: {}",
                        transport::printable(&cache::diagnose())
                    );
                }
                if transport::terminated() {
                    return Ok(1);
                }
            }
            return Ok(rc);
        }
        _ => {
            let Some(s) = servers.get(&name) else {
                eprintln!("sleepy-mcp: unknown server");
                return Ok(2);
            };
            Sleepy::new(&name, s, false).run(&profile);
        }
    }
    Ok(0)
}
#[cfg(test)]
mod tests {
    use super::*;
    fn v(a: &[&str]) -> Vec<String> {
        a.iter().map(|s| s.to_string()).collect()
    }
    #[test]
    fn parses_generic_command() {
        let (pos, o, cmd) = parse_args(&v(&[
            "--name",
            "x",
            "--idle-stop=30",
            "--stateless",
            "--",
            "npx",
            "-y",
            "pkg",
        ]))
        .unwrap();
        assert!(
            pos.is_empty()
                && o.stateless
                && o.idle_stop == Some(30)
                && o.name.as_deref() == Some("x")
        );
        assert_eq!(cmd.unwrap(), v(&["npx", "-y", "pkg"]));
    }
    #[test]
    fn rejects_bad_input() {
        assert!(parse_args(&v(&["--bogus"])).is_err());
        assert!(parse_args(&v(&["--idle-stop", "soon"])).is_err());
        assert!(parse_args(&v(&["--"])).is_err());
    }
    #[test]
    fn wire_decoding() {
        // Commas and colons inside strings do not count toward the structural ceiling.
        let csv = format!("{{\"t\":\"{}\"}}", "a,b:".repeat(MAX_ELEMENTS));
        assert!(decode_wire(csv.as_bytes()).is_ok());
        let wide = format!("[{}0]", "0,".repeat(MAX_ELEMENTS + 1));
        assert_eq!(decode_wire(wide.as_bytes()).unwrap_err(), "frame too large");
        // Duplicate members: tolerated on the wire (last wins), refused in files.
        assert_eq!(decode_wire(br#"{"k":1,"k":2}"#).unwrap()["k"], 2);
        assert!(decode(br#"{"k":1,"k":2}"#).is_err());
        assert!(decode(b"\xef\xbb\xbf{}").is_ok());
        for (n, ok) in [(120, true), (121, false), (130, false)] {
            let deep = format!("{}{}", "[".repeat(n), "]".repeat(n));
            assert_eq!(decode_wire(deep.as_bytes()).is_ok(), ok);
        }
        let deep = format!("{}{}", "[".repeat(130), "]".repeat(130));
        assert_eq!(decode_wire(deep.as_bytes()).unwrap_err(), "JSON too deep");
    }
    #[test]
    fn id_scanner() {
        let (id, m) = scan_id(br#"{"result":{"id":9,"method":"x"},"id":"a\"b",oops}"#);
        assert_eq!((id, m), (Some(serde_json::json!("a\"b")), false));
        assert_eq!(
            scan_id(br#"{"id":7,"method":"x","params":[1,}"#),
            (Some(serde_json::json!(7)), true)
        );
        assert_eq!(scan_id(br#"{"id":{"x":1}}"#).0, None);
        assert_eq!(scan_id(b"\xff\xfe").0, None);
    }
}
