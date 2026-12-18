//! All mutable session state is owned by the event loop. Pipe workers never touch
//! request maps. A late frame can only be consumed by its own server generation.
use crate::{
    cache,
    config::Spec,
    transport::{self, Event, Frame, Upstream, Writer},
    LIMIT,
};
use serde_json::{json, Map, Value};
use std::{
    cell::{Cell, RefCell},
    collections::BTreeMap,
    path::PathBuf,
    rc::Rc,
    sync::mpsc::{self, Receiver, SyncSender},
    thread::JoinHandle,
    time::{Duration, Instant},
};

const MAX: usize = 4096;
/// Bytes all open batches of a session may hold together: their encoded answers, and the short
/// error reserved for each member still unanswered.
const SESSION_BATCH_BUDGET: usize = LIMIT;
/// A host that makes no read progress for this long while our output to it is backed up has
/// stopped. The clock starts when the backlog does, never while the writer is idle.
const STALL: Duration = Duration::from_secs(60);
/// The stall limit. Tests shorten it with the hidden `SLEEPY_MCP_TEST_STALL_MS` (1 to 60000 ms);
/// it can never be made longer than `STALL`.
fn stall() -> Duration {
    match std::env::var("SLEEPY_MCP_TEST_STALL_MS") {
        Ok(v) if !v.is_empty() && v.len() <= 9 && v.bytes().all(|b| b.is_ascii_digit()) => {
            Duration::from_millis(v.parse().unwrap_or(0)).clamp(Duration::from_millis(1), STALL)
        }
        _ => STALL,
    }
}
/// Distinct 2026-era request contexts a session remembers; the least recently used is forgotten.
const MAX_CONTEXTS: usize = 256;
const CONTEXT_BYTES: usize = 4 << 20;
/// Resource subscriptions (and their bytes) a session keeps to replay after a restart.
const MAX_SUBSCRIPTIONS: usize = 1024;
const REPLAY_BYTES: usize = 4 << 20;
/// Bytes of requests kept while their answers are outstanding (pending requests and listens).
const HELD_BYTES: usize = LIMIT;
/// How long a resolved executable identity is reused for cache reads while the server is stopped.
const IDENT_FRESH: Duration = Duration::from_secs(1);
/// Quiet period after a live list-change notification before the list is fetched for the cache.
const RELIST_MS: u64 = 250;
/// Freshness given to a host for a 2026-era result served while the server is stopped. A stale
/// host asks again and is answered locally, so a short value costs nothing. It bounds how long a
/// host keeps a list after sleepy-mcp learned of a change (a new cache key or a refreshed listing).
pub const SERVED_TTL_MS: u64 = 300_000;
const SUB_ID: &str = "io.modelcontextprotocol/subscriptionId";
const VERSION: &str = "io.modelcontextprotocol/protocolVersion";
const ACK: &str = "notifications/subscriptions/acknowledged";
const LISTEN: &str = "subscriptions/listen";
const LISTS: [(&str, &str, &str); 4] = [
    ("tools/list", "tools", "tools"),
    ("prompts/list", "prompts", "prompts"),
    ("resources/list", "resources", "resources"),
    ("resources/templates/list", "resourceTemplates", "resources"),
];

fn listing(method: &str) -> Option<(&'static str, &'static str)> {
    LISTS
        .iter()
        .find(|(m, _, _)| *m == method)
        .map(|(_, key, cap)| (*key, *cap))
}
pub fn valid_result(method: &str, r: &Value) -> bool {
    if !r.is_object() || r.get("resultType").is_some_and(|t| t != "complete") {
        return false;
    }
    if let Some((key, _)) = listing(method) {
        return r[key].is_array() && r.get("nextCursor").is_none();
    }
    if method == "server/discover" {
        return r["supportedVersions"].is_array() && r["capabilities"].is_object();
    }
    if method == ACK {
        return r["notifications"].is_object();
    }
    method == "initialize"
        && r["serverInfo"].is_object()
        && r["capabilities"].is_object()
        && r["protocolVersion"].is_string()
}
pub fn tool_count(c: &Map<String, Value>) -> usize {
    c.get("tools/list")
        .and_then(|r| r["tools"].as_array())
        .map_or(0, Vec::len)
}

fn request(method: &str, p: &Value) -> Value {
    json!({"jsonrpc":"2.0","id":0,"method":method,"params":p})
}
fn error(code: i32, reason: &str) -> Value {
    json!({"error":{"code":code,"message":reason}})
}
/// A listing request without a cursor or other parameters. A progress token (Codex sends one) does
/// not change the answer. Any other `_meta` member may select an account or a view, and the legacy
/// cache key cannot see it, so such a request always goes to the server.
fn plain_list_params(p: &Value) -> bool {
    p.is_null()
        || p.as_object().is_some_and(|o| {
            o.iter().all(|(k, v)| {
                k == "_meta"
                    && (v.is_null()
                        || v.as_object()
                            .is_some_and(|m| m.keys().all(|k| k == "progressToken")))
            })
        })
}
fn modern(m: &Value) -> bool {
    m["params"]["_meta"][VERSION].is_string()
}
fn method(m: &Value) -> &str {
    m["method"].as_str().unwrap_or_default()
}
fn is_id(v: &Value) -> bool {
    v.is_number() || v.is_string()
}
/// An exact decimal value: (negative, significant digits without leading or trailing zeros,
/// exponent). Zero is (false, "0", 0) whatever its spelling.
fn decimal(text: &str) -> Option<(bool, String, i64)> {
    let (neg, t) = text.strip_prefix('-').map_or((false, text), |r| (true, r));
    let (mantissa, exp) = match t.find(['e', 'E']) {
        Some(i) => (&t[..i], t[i + 1..].parse::<i64>().ok()?),
        None => (t, 0),
    };
    let (int, frac) = mantissa.split_once('.').unwrap_or((mantissa, ""));
    let digits = format!("{int}{frac}");
    let digits = digits.trim_start_matches('0');
    if digits.is_empty() {
        return Some((false, "0".into(), 0));
    }
    let significant = digits.trim_end_matches('0');
    let exp = exp
        .checked_sub(frac.len() as i64)?
        .checked_add((digits.len() - significant.len()) as i64)?;
    Some((neg, significant.into(), exp))
}
/// A request ID compared by value, like the Python launcher: strings exactly, numbers by exact
/// decimal value (7, 7.0 and 70e-1 are one ID; 7.0000000000000001 is another).
fn id_key(v: &Value) -> Option<String> {
    match v {
        Value::String(s) => Some(format!("s{s}")),
        Value::Number(n) => decimal(&n.to_string())
            .map(|(neg, d, e)| format!("n{}{d}e{e}", if neg { "-" } else { "" })),
        _ => None,
    }
}
fn same_id(a: &Value, b: &Value) -> bool {
    id_key(a).is_some_and(|k| Some(k) == id_key(b))
}
/// Our own upstream ids are integers. Accept a peer that echoes one as `7.0`, but only an exact
/// echo: never a nearby value that binary floating point would round to it.
fn uid_of(v: &Value) -> Option<u64> {
    let (neg, d, e) = decimal(&v.as_number()?.to_string())?;
    if neg || !(0..=16).contains(&e) || d.len() as i64 + e > 16 {
        return None;
    }
    let n: u64 = format!("{d}{}", "0".repeat(e as usize)).parse().ok()?;
    (n < 9_000_000_000_000_000).then_some(n)
}
/// Upstream listens use their own string IDs, so a server's request IDs can never be mistaken
/// for one (a server's `notifications/cancelled` on stdio ends a listen; a 2025-era server's
/// cancels its own request).
fn listen_id(uid: u64) -> Value {
    json!(format!("sleepy-listen-{uid}"))
}
/// The listen behind an upstream id: only the exact string `listen_id` generates (no leading
/// zero, at most 19 digits checked before conversion), so `sleepy-listen-01` is not listen 1.
fn listen_uid(v: &Value) -> Option<u64> {
    let digits = v.as_str()?.strip_prefix("sleepy-listen-")?;
    if !(1..=19).contains(&digits.len())
        || digits.starts_with('0')
        || !digits.bytes().all(|b| b.is_ascii_digit())
    {
        return None;
    }
    let uid = digits.parse().ok()?;
    (listen_id(uid) == *v).then_some(uid)
}
/// How long the host may take to answer a server's request when calls are not otherwise bounded.
const REVERSE_SECS: u64 = 600;
/// Restart backoff: from the second consecutive start that fails before the server answered
/// anything, wait 1, 2, 4 ... seconds (at most this many) before launching it again.
const BACKOFF_MAX_SECS: u64 = 30;
/// A probe error that a legacy-only server gives: evidence of the legacy era only once the legacy
/// handshake then works. Any other error (an authorization or transient failure, a local parse
/// failure) says nothing about the protocol.
fn legacy_probe_error(e: &Value) -> bool {
    matches!(e["code"].as_i64(), Some(-32601 | -32602))
}
/// Answer to a versioned probe for a server known to speak only the legacy protocol.
fn legacy_answer() -> Value {
    json!({"code":-32601,"message":"Method not found"})
}
/// Answer to a host's opening versioned probe when the server failed to start before answering
/// anything: its era is unknown. The legacy code makes a discover-first host send `initialize`,
/// whose failure it reports with the message. When both fail with other errors, Codex reports only
/// "discover and legacy initialize both failed". Nothing about the era is recorded.
fn not_started() -> Value {
    json!({"code":-32601,"message":"MCP server did not start (initialize reports why)"})
}
/// A server's rejection of a legacy handshake because it speaks only 2026-07-28. A generic
/// version mismatch (including a server offering another legacy version) does not qualify.
pub fn modern_only(error: &Value, requested: &Value) -> bool {
    requested
        .as_str()
        .is_some_and(|s| !s.is_empty() && s != "2026-07-28")
        && error["code"].as_i64() == Some(-32022)
        && error["message"].is_string()
        && error["data"]["supported"] == json!(["2026-07-28"])
        && error["data"]
            .get("requested")
            .is_none_or(|r| r == requested)
}
/// The rejection replayed from a marker, rebuilt without any server text.
fn rejected(requested: &str) -> Value {
    json!({"code":-32022,"message":"Unsupported protocol version",
           "data":{"supported":["2026-07-28"],"requested":requested}})
}
/// The context of a 2026-07-28 request: its whole `_meta` except a progress token and
/// `clientInfo.version` (hosts update daily). A server may select an account or a view with any
/// other member, so each distinct value is cached apart. Only its hash is ever stored.
fn modern_profile(meta: &Value) -> Value {
    let mut m = meta.clone();
    if let Some(o) = m.as_object_mut() {
        o.remove("progressToken");
        if let Some(info) = o
            .get_mut("io.modelcontextprotocol/clientInfo")
            .and_then(Value::as_object_mut)
        {
            info.remove("version");
        }
    }
    m
}
/// What a host was served for a request, to compare with a later live answer.
fn fingerprint(name: &str, r: &Value) -> String {
    cache::digest(listing(name).map_or_else(|| r.clone(), |(key, _)| r[key].clone()))
}
fn now_ms() -> u64 {
    cache::now_ms()
}
/// Results that name what an account can reach. Reused across sessions only when the server
/// itself marks them public with a positive lifetime.
pub(crate) fn sensitive(method: &str) -> bool {
    matches!(method, "resources/list" | "resources/templates/list")
}
fn persistable(method: &str, r: &Value) -> bool {
    !sensitive(method)
        || (r["cacheScope"] == "public" && r["ttlMs"].as_u64().is_some_and(|t| t > 0))
}
/// A cached 2026-era result as served to a host: sleepy-mcp's freshness, never beyond what is left
/// of the cache entry's own validity, and the server's scope. A private result stays private, so a
/// host that shares its own cache never shares this one.
fn served(r: &Value, remaining_ms: u64) -> Value {
    let mut r = r.clone();
    r["ttlMs"] = json!(SERVED_TTL_MS.min(remaining_ms));
    if r["cacheScope"] != "public" {
        r["cacheScope"] = json!("private");
    }
    r
}
/// The listen filter a server honors, derived from its discovery capabilities as the TypeScript
/// SDK does: a change type needs `listChanged`, resource updates need `resources.subscribe`.
fn honored(want: &Value, caps: &Value) -> Value {
    let mut out = Map::new();
    for (key, cap) in [
        ("toolsListChanged", "tools"),
        ("promptsListChanged", "prompts"),
        ("resourcesListChanged", "resources"),
    ] {
        if want[key] == true && caps[cap]["listChanged"] == true {
            out.insert(key.into(), json!(true));
        }
    }
    let uris = &want["resourceSubscriptions"];
    if uris.as_array().is_some_and(|a| !a.is_empty()) && caps["resources"]["subscribe"] == true {
        out.insert("resourceSubscriptions".into(), uris.clone());
    }
    Value::Object(out)
}
/// The listen filter key announcing a change to this listing.
fn change_key(list: &str) -> &'static str {
    match listing(list).map(|(_, cap)| cap) {
        Some("tools") => "toolsListChanged",
        Some("prompts") => "promptsListChanged",
        _ => "resourcesListChanged",
    }
}
/// The answers of one batch, encoded, until the last arrives. Each member reserves, when the batch
/// is admitted, the exact size of the short error that would replace its answer, so the reply
/// (brackets, commas and newline included) always fits one frame. Answers and reservations count
/// against the session.
struct Group {
    count: usize,
    answers: Vec<Vec<u8>>,
    bytes: usize,
    reserved: usize,
    session: Rc<Cell<usize>>,
}
impl Group {
    fn new(session: Rc<Cell<usize>>) -> Self {
        Self {
            count: 0,
            answers: vec![],
            bytes: 0,
            reserved: 0,
            session,
        }
    }
    /// One member that will be answered, with this id.
    fn admit(&mut self, id: &Value) {
        let r = too_large_len(id);
        self.count += 1;
        self.reserved = self.reserved.saturating_add(r);
        self.session.set(self.session.get().saturating_add(r));
    }
    /// Whether even an all-error reply fits a frame and the session's budget.
    fn admissible(&self) -> bool {
        self.frame(0) <= LIMIT && self.session.get() <= SESSION_BATCH_BUDGET
    }
    /// The reply's size with `extra` more answer bytes: brackets, answers, reservations, commas
    /// and the newline.
    fn frame(&self, extra: usize) -> usize {
        (2 + self.count)
            .saturating_add(self.bytes)
            .saturating_add(self.reserved)
            .saturating_add(extra)
    }
    /// The longest answer that fits for a member whose reservation is `r`.
    fn room(&self, r: usize) -> usize {
        let base = self.frame(0).saturating_sub(r);
        LIMIT
            .saturating_sub(base)
            .min(SESSION_BATCH_BUDGET.saturating_sub(self.session.get().saturating_sub(r)))
    }
    fn add(&mut self, answer: Vec<u8>, r: usize) {
        let r = r.min(self.reserved);
        self.bytes += answer.len();
        self.reserved -= r;
        self.session
            .set((self.session.get() - r).saturating_add(answer.len()));
        self.answers.push(answer);
    }
    fn release(&mut self) {
        self.session.set(
            self.session
                .get()
                .saturating_sub(self.bytes + self.reserved),
        );
        self.bytes = 0;
        self.reserved = 0;
    }
}
impl Drop for Group {
    fn drop(&mut self) {
        self.release();
    }
}
/// The short error that replaces an answer over its output budget.
fn too_large(m: &Value) -> Option<Vec<u8>> {
    if m.get("method").is_some() || m.get("id").is_none() {
        return None;
    }
    transport::encode(&too_large_error(&m["id"]))
}
fn too_large_error(id: &Value) -> Value {
    json!({"jsonrpc":"2.0","id":id,"error":{"code":-32603,"message":"Response too large"}})
}
/// Its encoded size; one past a frame when it cannot be encoded at all.
fn too_large_len(id: &Value) -> usize {
    transport::encode(&too_large_error(id)).map_or(LIMIT + 1, |b| b.len())
}
/// Bytes a retained value costs, as encoded.
fn cost(v: &Value) -> usize {
    transport::encode(v).map_or(LIMIT + 1, |b| b.len())
}
type Batch = Option<Rc<RefCell<Group>>>;
struct Request {
    msg: Value,
    batch: Batch,
}
#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Init,
    Restart,
    Client,
    Refresh,
    Replay,
}
/// A host's `subscriptions/listen` stream. It outlives server processes: while the server is
/// stopped it is parked, acknowledged locally, and it is reopened upstream on every start.
struct Listen {
    request: Request,
    /// The filter acknowledged to the host, once it has been.
    acked: Option<Value>,
    /// Upstream request id while the stream is open on the running server.
    uid: Option<u64>,
    /// When it was opened upstream: its first acknowledgement has a deadline.
    opened: Option<Instant>,
    /// Where the server's acknowledgement for this filter is remembered.
    slot: Option<String>,
    /// Bytes held for this request.
    size: usize,
}
/// A cacheable 2026-era request seen in this session.
struct Modern {
    method: String,
    /// The host's params, to fetch the result again after a change or a start.
    params: Value,
    /// Fingerprint of what this session's host was served from the cache, if anything.
    served: Option<String>,
    /// The request context. Only the host's current context is ever fetched again.
    context: Value,
    /// Last use, for eviction, and bytes held.
    used: u64,
    size: usize,
}
struct Pending {
    request: Request,
    kind: Kind,
    deadline: Option<Instant>,
    /// When it was sent (ms): an answer never replaces newer information about its slot.
    sent: u64,
    /// This process had already accepted a legacy handshake (`legacy`) or a 2026-era request
    /// other than discovery (`modern`) when it was sent: its answer may depend on that.
    legacy: bool,
    modern: bool,
    /// Bytes held for this request.
    size: usize,
}
/// Changes to persist: by result, the newest result (`Some`) or invalidation (`None`) and its time.
type Dirty = BTreeMap<String, (Option<Value>, u64)>;
/// A late answer to a probe the host gave up on: the request, when it was sent, and whether a
/// legacy handshake had reached the process first.
type Abandoned = (Value, u64, bool);

/// Logged when an interpreter's options leave its script undetermined.
const AMBIGUOUS: &str =
    "cannot tell which script the interpreter runs from its options; results are not reused";

pub struct Sleepy<'a> {
    name: &'a str,
    spec: &'a Spec,
    /// The executable as last resolved, and when; and the identity of the running process.
    ident: cache::Ident,
    resolved: Instant,
    spawned: Option<cache::Ident>,
    pub mode: &'static str,
    /// How long results are reused: 0 with `--no-cache`, or when the script cannot be told.
    pub ttl: u64,
    pub cache: Map<String, Value>,
    previous: Map<String, Value>,
    /// 2026-era request contexts seen, by cache slot.
    modern: BTreeMap<String, Modern>,
    modern_bytes: usize,
    used: u64,
    listens: Vec<Listen>,
    /// Probes the host gave up on, by upstream id. A late answer still teaches the era.
    abandoned: BTreeMap<u64, Abandoned>,
    /// Discovery slot for a host that fell back while its opening probe was in flight, or after
    /// its probe was answered from a legacy marker.
    fallback: Option<PathBuf>,
    /// The fallback was a replayed marker: no new evidence, so the marker keeps its own time.
    replayed: bool,
    /// Discovery slots of this session's probes that a server refused as a legacy server would, or
    /// left unanswered. They become legacy markers only once a legacy handshake works.
    evidence: Vec<PathBuf>,
    /// The context of the host's latest 2026-era request.
    context: Option<Value>,
    legacy_listed: bool,
    /// The host sent a 2026-era request other than discovery: legacy results are not read from
    /// the cache for it, since a live server would have seen that traffic.
    modern_seen: bool,
    /// The running process has been sent a legacy handshake, or a 2026-era request other than
    /// discovery.
    gen_legacy: bool,
    gen_modern: bool,
    /// Legacy snapshot slot of this session's client profile.
    slot: Option<String>,
    lock: Option<cache::Lock>,
    pub saved: bool,
    /// Changes not yet persisted: the legacy snapshot's, and 2026-era slots' (with their method).
    dirty: Dirty,
    dirty_modern: BTreeMap<String, (String, Option<Value>, u64)>,
    /// When coalesced invalidations are persisted.
    save_due: Option<Instant>,
    /// Failed cache writes in a row; pending changes are retried with backoff a few times.
    retries: u32,
    /// Bytes of pending requests and listens, and of replayed subscriptions.
    held: usize,
    replay_bytes: usize,
    tx: SyncSender<Event>,
    rx: Receiver<Event>,
    out: Option<Writer>,
    up: Option<Upstream>,
    init: Option<Value>,
    pending: BTreeMap<u64, Pending>,
    reverse: BTreeMap<String, Request>,
    /// When each reverse request expires unanswered.
    reverse_due: BTreeMap<String, Instant>,
    /// The running server has answered something; else a failure counts towards the backoff.
    answered: bool,
    failures: u32,
    retry_at: Option<Instant>,
    waiting: Vec<Request>,
    wait_size: usize,
    replay: BTreeMap<Option<String>, Value>,
    generation: u64,
    uid: u64,
    sid: u64,
    starts: u64,
    /// Last upstream request id at each listing's most recent change notification.
    invalidated: [u64; LISTS.len()],
    ready: bool,
    idled: bool,
    last: Instant,
    notice: Option<String>,
    failure: Option<String>,
    reapers: Vec<JoinHandle<()>>,
    /// Encoded batch answers held by this session.
    batch_bytes: Rc<Cell<usize>>,
    /// Listings changed by the live server, fetched again for the cache once changes settle.
    relist: BTreeMap<&'static str, Instant>,
    relist_modern: BTreeMap<String, Instant>,
}

impl<'a> Sleepy<'a> {
    pub fn new(name: &'a str, spec: &'a Spec, standalone: bool) -> Self {
        let ident = cache::Ident::of(spec);
        let (tx, rx) = mpsc::sync_channel(8);
        Self {
            name,
            spec,
            mode: ident.mode,
            ttl: if ident.reusable { spec.ttl } else { 0 },
            ident,
            resolved: Instant::now(),
            spawned: None,
            cache: Map::new(),
            previous: Map::new(),
            modern: BTreeMap::new(),
            modern_bytes: 0,
            used: 0,
            listens: vec![],
            abandoned: BTreeMap::new(),
            fallback: None,
            replayed: false,
            evidence: vec![],
            context: None,
            legacy_listed: false,
            modern_seen: false,
            gen_legacy: false,
            gen_modern: false,
            slot: None,
            lock: None,
            saved: false,
            dirty: BTreeMap::new(),
            dirty_modern: BTreeMap::new(),
            save_due: None,
            retries: 0,
            held: 0,
            replay_bytes: 0,
            tx,
            rx,
            out: (!standalone).then(|| Writer::new(std::io::stdout())),
            up: None,
            init: None,
            pending: BTreeMap::new(),
            reverse: BTreeMap::new(),
            reverse_due: BTreeMap::new(),
            answered: false,
            failures: 0,
            retry_at: None,
            waiting: vec![],
            wait_size: 0,
            replay: BTreeMap::new(),
            generation: 0,
            uid: 0,
            sid: 0,
            starts: 0,
            invalidated: [0; LISTS.len()],
            ready: false,
            idled: false,
            last: Instant::now(),
            notice: None,
            failure: None,
            reapers: vec![],
            batch_bytes: Rc::new(Cell::new(0)),
            relist: BTreeMap::new(),
            relist_modern: BTreeMap::new(),
        }
    }

    fn log(&self, s: &str) {
        if self.spec.verbose {
            transport::errlog(format!("[sleepy-mcp] {}\n", transport::printable(s)).as_bytes());
        }
    }

    /// Resolve the executable again: what the cache is read for while no process runs.
    fn resolve(&mut self) {
        self.ident = cache::Ident::of(self.spec);
        self.mode = self.ident.mode;
        self.resolved = Instant::now();
    }

    /// Where a slot is read: for the running process, else for the executable as it is now.
    fn read_path(&mut self, slot: &str) -> PathBuf {
        if self.spawned.is_none() && self.resolved.elapsed() >= IDENT_FRESH {
            self.resolve();
        }
        self.here(slot)
    }

    /// A slot's record for the identity this session last used (the running process's).
    fn here(&self, slot: &str) -> PathBuf {
        let id = self.spawned.as_ref().unwrap_or(&self.ident);
        cache::path(self.name, self.spec, id, slot)
    }

    fn profile(&mut self, init: &Value) {
        let slot = cache::legacy_slot(init);
        if self.slot.as_ref() != Some(&slot) {
            self.cache = if self.out.is_none() || self.spec.refresh || self.modern_seen {
                Map::new()
            } else {
                let path = self.read_path(&slot);
                cache::load(&path, self.ttl)
            };
            self.slot = Some(slot);
        }
    }

    /// The cache slot of a cacheable 2026-era request: discovery or a plain listing (only
    /// `_meta`), or a listen's acknowledgement for its filter. Discovery and listings are
    /// remembered for this session (bounded, least recently used first out).
    fn modern_slot(&mut self, m: &Value) -> Option<String> {
        let name = method(m);
        let mut rest = m["params"].as_object()?.clone();
        let meta = rest.remove("_meta")?;
        if self.ttl == 0
            || !modern(m)
            || (name != LISTEN && !rest.is_empty())
            || (name != LISTEN && name != "server/discover" && listing(name).is_none())
        {
            return None;
        }
        let context = modern_profile(&meta);
        let slot = cache::slot(&json!(["modern", name, context, rest]));
        if name == LISTEN {
            return Some(slot);
        }
        self.used += 1;
        if let Some(e) = self.modern.get_mut(&slot) {
            e.used = self.used;
            return Some(slot);
        }
        let mut params = m["params"].clone();
        if let Some(meta) = params["_meta"].as_object_mut() {
            meta.remove("progressToken");
        }
        let size = transport::encode(&params).map_or(usize::MAX, |b| b.len() + slot.len());
        if size > CONTEXT_BYTES / 16 {
            return None; // an outsized context is never cached
        }
        while self.modern.len() >= MAX_CONTEXTS || self.modern_bytes + size > CONTEXT_BYTES {
            let Some(old) = self
                .modern
                .iter()
                .min_by_key(|(_, e)| e.used)
                .map(|(k, _)| k.clone())
            else {
                break;
            };
            let e = self.modern.remove(&old).unwrap();
            self.modern_bytes -= e.size;
            self.relist_modern.remove(&old);
        }
        self.modern_bytes += size;
        let entry = Modern {
            method: name.into(),
            params,
            served: None,
            context,
            used: self.used,
            size,
        };
        self.modern.insert(slot.clone(), entry);
        Some(slot)
    }

    fn caching(&self) -> bool {
        self.out.is_some() && !self.spec.refresh && self.ttl > 0
    }

    /// A cached discovery decision or listing, served without the server.
    fn modern_hit(&mut self, m: &Value) -> Option<Value> {
        let opening = self.uid == 0 && self.modern.is_empty() && self.listens.is_empty();
        let slot = self.modern_slot(m)?;
        let path = self.read_path(&slot);
        let name = method(m);
        if opening
            && name == "server/discover"
            && self.init.is_none()
            && cache::legacy_marker(&path, self.ttl)
        {
            self.fallback = Some(path);
            self.replayed = true;
            return Some(json!({ "error": legacy_answer() }));
        }
        let (mut cached, remaining) = cache::load_entry(&path, self.ttl)?;
        let hit = cached.remove(name)?;
        let answer = served(&hit, remaining);
        self.modern.get_mut(&slot)?.served = Some(fingerprint(name, &hit));
        Some(json!({"result":answer}))
    }

    /// A late positive probe proves modern support, but only the legacy catalog was
    /// fetched. Remember that choice for this probe profile only once the host has
    /// actually listed in the legacy era. Either reply can arrive first.
    fn late_probe(&mut self, path: PathBuf, m: &Value) {
        let info = &m["params"]["_meta"]["io.modelcontextprotocol/clientInfo"];
        if info["name"].is_string()
            && self
                .init
                .as_ref()
                .is_some_and(|p| p["clientInfo"]["name"] == info["name"])
        {
            self.fallback = Some(path);
            self.replayed = false;
            self.remember_fallback();
        }
    }

    /// Save the marker for a live fallback. A marker that answered this session's probe is not
    /// saved again: its lifetime runs from the discovery evidence it was saved for.
    fn remember_fallback(&self) {
        if let Some(path) = &self.fallback {
            if self.legacy_listed && !self.replayed {
                cache::save_legacy_marker(path);
                self.log("remembering client fallback after late discovery");
            }
        }
    }

    /// The filter to acknowledge for a listen without the server: the server's own answer to
    /// this filter from an earlier run, else derived from its cached discovery capabilities.
    fn cached_ack(&mut self, l: &Listen) -> Option<Value> {
        let m = &l.request.msg;
        if !self.caching() || !m["params"]["notifications"].is_object() || self.init.is_some() {
            return None;
        }
        let path = self.read_path(l.slot.as_ref()?);
        if let Some(a) = cache::load(&path, self.ttl).remove(ACK) {
            return Some(a["notifications"].clone());
        }
        let probe = json!({"method":"server/discover","params":{"_meta":m["params"]["_meta"]}});
        let slot = self.modern_slot(&probe)?;
        let path = self.read_path(&slot);
        let found = cache::load(&path, self.ttl).remove("server/discover")?;
        Some(honored(
            &m["params"]["notifications"],
            &found["capabilities"],
        ))
    }

    fn ack(&self, l: &Listen, filter: &Value) {
        let mut meta = Map::new();
        meta.insert(SUB_ID.into(), l.request.msg["id"].clone());
        let params = json!({"notifications":filter,"_meta":meta});
        self.send(
            false,
            json!({"jsonrpc":"2.0","method":ACK,"params":params}),
            None,
        );
    }

    /// A host's listen never starts or pins the server. While it is stopped, a known filter is
    /// acknowledged locally and parked; otherwise (a cold cache) the server is needed.
    fn listen(&mut self, r: Request) {
        let size = transport::encode(&r.msg).map_or(usize::MAX, |b| b.len());
        if self.listens.len() >= MAX || self.held.saturating_add(size) > HELD_BYTES {
            return self.fail(r, "Too many pending requests");
        }
        self.held += size;
        let slot = self.modern_slot(&r.msg);
        let mut l = Listen {
            request: r,
            acked: None,
            uid: None,
            opened: None,
            slot,
            size,
        };
        if self.up.is_none() {
            if let Some(filter) = self.cached_ack(&l) {
                let extra = cost(&filter);
                if self.held.saturating_add(extra) <= HELD_BYTES {
                    self.ack(&l, &filter);
                    (l.size, self.held) = (l.size + extra, self.held + extra);
                    l.acked = Some(filter);
                    self.listens.push(l);
                    return;
                }
            }
        }
        self.listens.push(l);
        if self.up.is_none() {
            self.start(None);
        } else if self.ready {
            self.open_listens();
        }
    }

    /// Open every parked listen on the running server, with the host's own params.
    fn open_listens(&mut self) {
        for i in 0..self.listens.len() {
            if self.listens[i].uid.is_none() {
                // Never an id a server's outstanding request holds: a cancellation of it would be
                // ambiguous.
                self.uid += 1;
                while self
                    .reverse
                    .values()
                    .any(|v| same_id(&v.msg["id"], &listen_id(self.uid)))
                {
                    self.uid += 1;
                }
                self.listens[i].uid = Some(self.uid);
                self.listens[i].opened = Some(Instant::now());
                let mut msg = self.listens[i].request.msg.clone();
                msg["id"] = listen_id(self.uid);
                self.send(true, msg, None);
            }
        }
    }

    /// The server is ready. Parked listens open first, like replayed subscriptions, so the
    /// server has the host's streams before its waiting calls. Then what this session's host
    /// was served from the cache is fetched again, so a difference reaches the host and the
    /// next session.
    fn on_ready(&mut self) {
        self.open_listens();
        self.flush_waiting();
        // Never with an earlier context's metadata: the host may have switched accounts since.
        let stale: Vec<(String, Value)> = self
            .modern
            .values()
            .filter(|e| e.served.is_some() && Some(&e.context) == self.context.as_ref())
            .map(|e| (e.method.clone(), e.params.clone()))
            .collect();
        for (name, params) in stale {
            self.forward(
                Request {
                    msg: request(&name, &params),
                    batch: None,
                },
                Kind::Refresh,
            );
        }
    }

    /// A listing fetched after a start differs from what the host was served: tell the host
    /// on each of its streams that asked for that change.
    fn announce(&mut self, slot: &str, result: &Value) {
        let Some(entry) = self.modern.get_mut(slot) else {
            return;
        };
        let name = entry.method.clone();
        let Some(old) = entry.served.take() else {
            return;
        };
        let Some((_, cap)) = listing(&name) else {
            return;
        };
        if old == fingerprint(&name, result) {
            return;
        }
        let change = change_key(&name);
        for l in &self.listens {
            if l.acked.as_ref().is_some_and(|f| f[change] == true) {
                let mut meta = Map::new();
                meta.insert(SUB_ID.into(), l.request.msg["id"].clone());
                let note = json!({"jsonrpc":"2.0","method":format!("notifications/{cap}/list_changed"),"params":{"_meta":meta}});
                self.send(false, note, None);
            }
        }
    }

    /// Note a change to the legacy snapshot: a result fetched by a request sent at `t`, or an
    /// invalidation learned at `t`. Resource listings stay in memory only: no legacy result says
    /// whether it is specific to an account.
    fn mark(&mut self, method: &str, result: Option<Value>, t: u64) {
        if self.ttl == 0 || (result.is_some() && sensitive(method)) {
            return;
        }
        if self.dirty.get(method).is_none_or(|(_, old)| *old <= t) {
            self.dirty.insert(method.into(), (result, t));
        }
    }

    /// The same for a 2026-era slot.
    fn mark_modern(&mut self, slot: &str, method: &str, result: Option<Value>, t: u64) {
        if self.ttl == 0 {
            return;
        }
        if self
            .dirty_modern
            .get(slot)
            .is_none_or(|(_, _, old)| *old <= t)
        {
            self.dirty_modern
                .insert(slot.into(), (method.into(), result, t));
        }
    }

    /// Persist noted changes. Results are saved only while the executable is still the one the
    /// process was started from; invalidations always are.
    fn flush(&mut self) {
        self.save_due = None;
        if self.dirty.is_empty() && self.dirty_modern.is_empty() {
            return;
        }
        let dirty = std::mem::take(&mut self.dirty);
        let modern = std::mem::take(&mut self.dirty_modern);
        let id = self.spawned.clone().unwrap_or_else(|| self.ident.clone());
        let results = dirty.values().any(|(r, _)| r.is_some())
            || modern.values().any(|(_, r, _)| r.is_some());
        let same = !results || self.spawned.is_some() && cache::Ident::of(self.spec) == id;
        if !same {
            self.log("the server's executable changed since it started; its results are not saved");
        }
        let keep = |r: &Option<Value>| r.is_none() || same;
        // Changes whose write failed: kept for a retry. A failed invalidation first makes the
        // record unusable, so a stale entry is never served while its ordering is unknown.
        let mut failed: Vec<(Option<String>, String, Option<Value>, u64)> = vec![];
        if let Some(slot) = &self.slot {
            let changes: Vec<cache::Change> = dirty
                .iter()
                .filter(|(_, (r, _))| keep(r))
                .map(|(m, (r, t))| (m.as_str(), r.as_ref(), *t))
                .collect();
            if !changes.is_empty() {
                let path = cache::path(self.name, self.spec, &id, slot);
                let ok = cache::commit(&path, &changes);
                if changes.iter().any(|(_, r, _)| r.is_some()) {
                    self.saved = ok;
                }
                if !ok {
                    self.log("cache unavailable");
                    if changes.iter().any(|(_, r, _)| r.is_none()) {
                        cache::discard(&path);
                    }
                    failed.extend(
                        changes
                            .iter()
                            .map(|(m, r, t)| (None, m.to_string(), r.cloned(), *t)),
                    );
                }
            }
        }
        for (slot, (m, r, t)) in &modern {
            if keep(r) {
                let path = cache::path(self.name, self.spec, &id, slot);
                if !cache::commit(&path, &[(m.as_str(), r.as_ref(), *t)]) {
                    if r.is_none() {
                        cache::discard(&path);
                    }
                    failed.push((Some(slot.clone()), m.clone(), r.clone(), *t));
                }
            }
        }
        if failed.is_empty() {
            self.retries = 0;
            return;
        }
        self.retries += 1;
        if self.retries > 5 {
            self.log("cache unavailable; pending changes dropped");
            return;
        }
        for (slot, m, r, t) in failed {
            match slot {
                Some(slot) => self.mark_modern(&slot, &m, r, t),
                None => self.mark(&m, r, t),
            }
        }
        self.save_due = Some(Instant::now() + Duration::from_secs(1 << (self.retries - 1)));
    }

    /// Write one message, or add an answer to its batch and write the batch once complete. Nothing
    /// larger than a frame is ever encoded; an answer over its budget becomes a short error.
    fn send(&self, up: bool, msg: Value, batch: Batch) {
        // A frame, its newline included, is at most LIMIT bytes.
        let buf = if let Some(group) = batch {
            let mut b = group.borrow_mut();
            let r = too_large_len(&msg["id"]);
            let room = b.room(r);
            let Some(answer) = transport::encode(&msg)
                .filter(|a| a.len() <= room)
                .or_else(|| too_large(&msg))
            else {
                return;
            };
            b.add(answer, r);
            if b.answers.len() < b.count {
                return;
            }
            let mut buf = Vec::with_capacity(b.bytes + b.answers.len() + 1);
            buf.push(b'[');
            for (i, a) in std::mem::take(&mut b.answers).into_iter().enumerate() {
                if i > 0 {
                    buf.push(b',');
                }
                buf.extend(a);
            }
            buf.push(b']');
            b.release();
            if buf.len() >= LIMIT {
                // Unreachable by the reservations; never send more than a frame regardless.
                self.log("dropped a batch reply larger than a frame");
                br#"{"jsonrpc":"2.0","id":null,"error":{"code":-32603,"message":"Response too large"}}"#.to_vec()
            } else {
                buf
            }
        } else if let Some(buf) = transport::encode(&msg)
            .filter(|b| b.len() < LIMIT)
            .or_else(|| too_large(&msg).filter(|b| b.len() < LIMIT))
        {
            buf
        } else {
            return self.log("dropped a message larger than a frame");
        };
        let writer = if up {
            self.up.as_ref().map(|u| &u.writer)
        } else {
            self.out.as_ref()
        };
        if let Some(w) = writer {
            w.send(buf);
        }
    }

    fn answer(&mut self, r: Request, mut body: Value) {
        let Some(cid) = r.msg.get("id") else {
            return;
        };
        if self.out.is_none() {
            if let Some(e) = body["error"]["message"].as_str() {
                self.failure = Some(e.into());
            }
        }
        body["jsonrpc"] = json!("2.0");
        body["id"] = cid.clone();
        self.send(false, body, r.batch);
    }

    fn fail(&mut self, r: Request, why: &str) {
        let mut body = error(-32000, why);
        if method(&r.msg) == "tools/call" {
            body = json!({"result":{"isError":true,"content":[{"type":"text","text":why}]}});
            if modern(&r.msg) {
                body["result"]["resultType"] = json!("complete");
            }
        }
        self.answer(r, body);
    }

    /// A request that a failed start leaves unanswered. `opening`: no handshake or other 2026-era
    /// traffic yet in this host session, and the server answered nothing.
    fn unstarted(&mut self, r: Request, why: &str, opening: bool) {
        if opening && method(&r.msg) == "server/discover" && modern(&r.msg) {
            return self.answer(r, json!({ "error": not_started() }));
        }
        self.fail(r, why);
    }

    fn stop(&mut self, reason: Option<&str>) {
        let opening = reason.is_some()
            && self.out.is_some()
            && self.init.is_none()
            && !self.modern_seen
            && !self.answered;
        self.flush();
        self.spawned = None;
        self.lock = None;
        if self.ttl == 0 {
            // --no-cache: nothing outlives the server, in memory either.
            self.cache.clear();
            self.previous.clear();
        }
        self.relist.clear();
        self.relist_modern.clear();
        self.abandoned.clear();
        for l in &mut self.listens {
            l.uid = None; // parked again; reopened by the next start
            l.opened = None;
        }
        if self.pending.values().any(|v| v.kind == Kind::Init)
            || self.waiting.iter().any(|r| method(&r.msg) == "initialize")
        {
            self.init = None;
        }
        let mut tail = String::new();
        if let Some(up) = self.up.take() {
            let (text, reaper) = up.stop(reason.is_some());
            tail = text;
            self.reapers.push(reaper);
            if self.answered {
                (self.failures, self.retry_at) = (0, None);
            } else if reason.is_some() {
                self.failed_start();
            }
        }
        self.ready = false;
        self.held -= self
            .reverse
            .values()
            .map(|r| cost(&r.msg["id"]))
            .sum::<usize>();
        self.reverse.clear();
        self.reverse_due.clear();
        self.log("upstream stopped");
        let pending = std::mem::take(&mut self.pending);
        self.held -= pending.values().map(|p| p.size).sum::<usize>();
        let waiting = std::mem::take(&mut self.waiting);
        self.wait_size = 0;
        if let Some(reason) = reason {
            // Fixed text: no configured name or server output reaches the model unless asked.
            let mut why = format!("MCP server {reason}");
            if !tail.is_empty() && self.spec.tail {
                why.push_str(": ");
                why.push_str(&tail);
            } else if !tail.is_empty() {
                why.push_str(
                    " (its stderr is in the client's MCP server log; --stderr-tail adds it here)",
                );
            }
            if self.out.is_none() {
                self.failure = Some(why.clone());
            }
            for p in pending.into_values() {
                if matches!(p.kind, Kind::Client | Kind::Init) {
                    self.unstarted(p.request, &why, opening);
                }
            }
            for r in waiting {
                self.unstarted(r, &why, opening);
            }
            // A listen still waiting for its first acknowledgement needed this start.
            let (acked, waiting): (Vec<_>, Vec<_>) = std::mem::take(&mut self.listens)
                .into_iter()
                .partition(|l| l.acked.is_some());
            self.listens = acked;
            for l in waiting {
                self.held -= l.size;
                self.fail(l.request, &why);
            }
        }
    }

    /// Wait for stopped processes to exit (bounded by the stop grace periods), so a restarted
    /// server never overlaps its predecessor's profile, lock files or ports.
    fn reap(&mut self) {
        for r in self.reapers.drain(..) {
            let _ = r.join();
        }
    }

    /// A start failed before the server answered anything: back off from the second in a row.
    fn failed_start(&mut self) {
        self.failures = self.failures.saturating_add(1);
        if self.failures >= 2 {
            let secs = (1u64 << (self.failures - 2).min(5)).min(BACKOFF_MAX_SECS);
            self.retry_at = Some(Instant::now() + Duration::from_secs(secs));
        }
    }

    fn start(&mut self, handshake: Option<Request>) {
        self.reap();
        self.generation += 1;
        self.gen_legacy = false;
        self.gen_modern = false;
        self.answered = false;
        // The identity is captured before the process starts: a replacement after this point is
        // seen when its results would be saved.
        self.resolve();
        let failure = if self.retry_at.is_some_and(|t| Instant::now() < t) {
            Some("keeps failing to start; sleepy-mcp waits a few seconds before the next attempt")
        } else if self.mode == "missing" {
            Some("is not installed on this machine (command not found)")
        } else {
            self.log(&format!("starting upstream ({})", self.mode));
            match Upstream::start(
                &self.ident.argv,
                self.spec,
                self.tx.clone(),
                self.generation,
            ) {
                Ok(u) => {
                    self.up = Some(u);
                    self.spawned = Some(self.ident.clone());
                    None
                }
                Err(_) => {
                    self.failed_start();
                    Some("cannot launch command (check executable, shebang, permissions and cwd)")
                }
            }
        };
        if let Some(why) = failure {
            if let Some(r) = handshake {
                self.waiting.push(r);
            }
            return self.stop(Some(why));
        }
        if let Some(r) = handshake {
            self.forward(r, Kind::Init);
        } else if let Some(init) = &self.init {
            self.forward(
                Request {
                    msg: request("initialize", init),
                    batch: None,
                },
                Kind::Restart,
            );
        } else {
            self.ready = true;
            self.on_ready();
        }
    }

    fn forward(&mut self, mut r: Request, kind: Kind) {
        if r.msg.get("id").is_none() {
            return self.send(true, r.msg, None);
        }
        self.uid += 1;
        let timeout = if method(&r.msg) == LISTEN {
            0
        } else if kind == Kind::Client && method(&r.msg) != "server/discover" {
            self.spec.call
        } else {
            self.spec.timeout
        };
        let deadline = (timeout > 0).then(|| Instant::now() + Duration::from_secs(timeout));
        let cid = r.msg["id"].take();
        r.msg["id"] = json!(self.uid);
        let encoded = transport::encode(&r.msg);
        r.msg["id"] = cid;
        let Some(buf) = encoded else {
            return self.fail(r, "Request too large");
        };
        // What is held is the request with the host's own id.
        let size = if method(&r.msg) == "tools/call" {
            if let Some(obj) = r.msg["params"].as_object_mut() {
                obj.remove("arguments"); // only needed upstream
            }
            cost(&r.msg)
        } else {
            (buf.len() - self.uid.to_string().len()).saturating_add(cost(&r.msg["id"]))
        };
        if kind != Kind::Restart && self.held + size > HELD_BYTES {
            if matches!(kind, Kind::Client | Kind::Init) {
                return self.fail(r, "Too many pending requests");
            }
            return self.log("skipped an internal request: too many pending requests");
        }
        if let Some(up) = &self.up {
            up.writer.send(buf);
        }
        let name = method(&r.msg);
        let (legacy, modern_before) = (self.gen_legacy, self.gen_modern);
        if name == "initialize" {
            self.gen_legacy = true;
        } else if modern(&r.msg) && name != "server/discover" {
            self.gen_modern = true;
        }
        self.held += size;
        self.pending.insert(
            self.uid,
            Pending {
                request: r,
                kind,
                deadline,
                sent: now_ms(),
                legacy,
                modern: modern_before,
                size,
            },
        );
    }

    fn take_pending(&mut self, uid: u64) -> Option<Pending> {
        let p = self.pending.remove(&uid)?;
        self.held -= p.size;
        Some(p)
    }

    fn take_reverse(&mut self, sid: &str) -> Option<Request> {
        self.reverse_due.remove(sid);
        let r = self.reverse.remove(sid)?;
        self.held -= cost(&r.msg["id"]);
        Some(r)
    }

    /// Answer a server's request that is not relayed (a notification needs nothing).
    fn refuse(&mut self, r: Request, code: i32, why: &str) {
        if let Some(id) = r.msg.get("id") {
            let mut body = error(code, why);
            body["jsonrpc"] = json!("2.0");
            body["id"] = id.clone();
            self.send(true, body, r.batch);
        }
    }

    /// Reverse requests the host left unanswered, and listens the server never acknowledged, end
    /// with an error instead of holding a batch, a stream or the server's idle stop forever.
    fn expire(&mut self, now: Instant) {
        let due: Vec<String> = self
            .reverse_due
            .iter()
            .filter(|(_, d)| now >= **d)
            .map(|(k, _)| k.clone())
            .collect();
        for sid in due {
            let r = self.take_reverse(&sid).unwrap();
            self.send(false, json!({"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":sid}}), None);
            self.refuse(r, -32001, "Request timed out");
        }
        let limit = Duration::from_secs(self.spec.timeout.max(1));
        while let Some(i) = self.listens.iter().position(|l| {
            l.acked.is_none() && l.opened.is_some_and(|t| now.duration_since(t) >= limit)
        }) {
            let l = self.take_listen(i);
            if let Some(uid) = l.uid {
                self.send(true, json!({"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":listen_id(uid)}}), None);
            }
            self.answer(
                l.request,
                error(-32001, "Subscription not acknowledged in time"),
            );
        }
    }

    fn take_listen(&mut self, i: usize) -> Listen {
        let l = self.listens.remove(i);
        self.held -= l.size;
        l
    }

    fn flush_waiting(&mut self) {
        for r in std::mem::take(&mut self.waiting) {
            self.forward(r, Kind::Client);
        }
        self.wait_size = 0;
    }

    fn initialized(&mut self, result: Value, sent: u64, mixed: bool) {
        self.ready = true;
        if self.starts > 0 && !self.spec.stateless {
            let why = if self.idled {
                "stopped after idle and was restarted"
            } else {
                "exited and was restarted"
            };
            self.notice = Some(format!(
                "[sleepy-mcp] The MCP server {why}. In-memory state was reset."
            ));
        }
        self.idled = false;
        self.starts += 1;
        self.send(
            true,
            json!({"jsonrpc":"2.0","method":"notifications/initialized"}),
            None,
        );
        for msg in self.replay.clone().into_values() {
            self.forward(Request { msg, batch: None }, Kind::Replay);
        }
        self.previous = std::mem::take(&mut self.cache);
        if !mixed {
            self.mark("initialize", Some(result.clone()), sent);
        }
        self.cache.insert("initialize".into(), result);
        // A listing the server no longer offers is no longer served.
        for (m, _, cap) in LISTS {
            if self.cache["initialize"]["capabilities"].get(cap).is_none() {
                self.mark(m, None, sent);
            }
        }
        self.flush();
        self.on_ready();
        for (m, _, cap) in LISTS {
            if self.cache["initialize"]["capabilities"].get(cap).is_some() {
                self.forward(
                    Request {
                        msg: request(m, &json!({})),
                        batch: None,
                    },
                    Kind::Refresh,
                );
            }
        }
    }

    fn cancel_batch(&self, r: Request, up: bool) {
        if r.batch.is_some() {
            let mut body = error(-32800, "Cancelled");
            body["jsonrpc"] = json!("2.0");
            body["id"] = r.msg["id"].clone();
            self.send(up, body, r.batch);
        }
    }
    fn cancel(&mut self, mut m: Value, up: bool) {
        let rid = &m["params"]["requestId"];
        if !is_id(rid) {
            return;
        }
        if up {
            if let Some(i) =
                listen_uid(rid).and_then(|uid| self.listens.iter().position(|l| l.uid == Some(uid)))
            {
                // On stdio a server ends a subscription stream by cancelling its listen request.
                let l = self.take_listen(i);
                m["params"]["requestId"] = l.request.msg["id"].clone();
                self.send(false, m, None);
                self.cancel_batch(l.request, false);
            } else if let Some(k) = self
                .reverse
                .iter()
                .find(|(_, v)| same_id(&v.msg["id"], rid))
                .map(|(k, _)| k.clone())
            {
                // A 2025-era server cancels its own request.
                let r = self.take_reverse(&k).unwrap();
                m["params"]["requestId"] = json!(k);
                self.send(false, m, None);
                self.cancel_batch(r, true);
            }
        } else if let Some(i) = self
            .listens
            .iter()
            .position(|l| same_id(&l.request.msg["id"], rid))
        {
            // The host ends its stream: upstream too, when it is open there.
            let l = self.take_listen(i);
            if let Some(uid) = l.uid {
                m["params"]["requestId"] = listen_id(uid);
                self.send(true, m, None);
            }
            self.cancel_batch(l.request, false);
        } else if let Some(uid) = self
            .pending
            .iter()
            .find(|(_, v)| {
                v.kind == Kind::Client
                    && method(&v.request.msg) != "server/discover"
                    && same_id(&v.request.msg["id"], rid)
            })
            .map(|(k, _)| *k)
        {
            let p = self.take_pending(uid).unwrap();
            m["params"]["requestId"] = json!(uid);
            self.send(true, m, None);
            self.cancel_batch(p.request, false);
        } else if let Some(i) = self.waiting.iter().position(|r| same_id(&r.msg["id"], rid)) {
            let r = self.waiting.remove(i);
            self.wait_size -= serde_json::to_vec(&r.msg).unwrap().len();
            self.cancel_batch(r, false);
        }
    }

    /// A client's pre-initialize `server/discover`, which only exists to learn the server's era.
    fn discovering(p: &Pending) -> bool {
        p.kind == Kind::Client && method(&p.request.msg) == "server/discover"
    }

    /// Drop discovery requests the client has moved past (it sent `initialize`). A client's
    /// own probe still gets the legacy answer, so no request is left without a response. An
    /// unanswered probe is evidence of a legacy server if the legacy handshake works.
    fn abandon_probes(&mut self) {
        let uids: Vec<u64> = self
            .pending
            .iter()
            .filter(|(_, v)| Self::discovering(v))
            .map(|(k, _)| *k)
            .collect();
        for uid in uids {
            let p = self.take_pending(uid).unwrap();
            self.abandoned
                .insert(uid, (p.request.msg.clone(), p.sent, p.legacy));
            if let Some(slot) = self.modern_slot(&p.request.msg) {
                self.evidence.push(self.here(&slot));
            }
            self.answer(p.request, error(-32601, "Method not found"));
        }
    }

    /// A legacy handshake worked (live, or from a cached one) after this session's probes were
    /// refused or ignored: answer those clients' probes locally for a while.
    fn legacy_confirmed(&mut self) {
        for path in std::mem::take(&mut self.evidence) {
            if self.ttl > 0 {
                cache::save_legacy_marker(&path);
            }
        }
    }

    fn client(&mut self, r: Request) {
        let m = &r.msg;
        let name = method(m);
        let p = &m["params"];
        let Some(cid) = m.get("id") else {
            if name == "notifications/cancelled" {
                self.cancel(r.msg, false);
            } else if self.up.is_none()
                && matches!(
                    name,
                    "notifications/roots/list_changed" | "notifications/progress"
                )
            {
                // A fresh process asks for roots itself and has no request to report on.
            } else if !matches!(name, "initialize" | "ping" | "notifications/initialized")
                && (self.up.is_some() || self.init.is_some())
            {
                self.enqueue(r);
            }
            return;
        };
        if self.pending.values().any(|v| {
            matches!(v.kind, Kind::Init | Kind::Client) && same_id(&v.request.msg["id"], cid)
        }) || self.waiting.iter().any(|r| same_id(&r.msg["id"], cid))
            || self
                .listens
                .iter()
                .any(|l| same_id(&l.request.msg["id"], cid))
        {
            return self.answer(r, error(-32600, "Duplicate outstanding request id"));
        }
        if name == "initialize" {
            if self.init.is_some() || self.pending.values().any(|p| p.kind == Kind::Init) {
                return self.answer(r, error(-32600, "Already initialized or busy"));
            }
            if !p["protocolVersion"].is_string() {
                return self.answer(r, error(-32602, "Missing protocolVersion"));
            }
            // A legacy-first client can now retry discovery on this same connection.
            // Do not set init or let a later tool call restart with a legacy handshake.
            if self.caching()
                && self.up.is_none()
                && self.uid == 0
                && self.modern.is_empty()
                && self.listens.is_empty()
            {
                let path = self.read_path(&cache::rejection_slot(p));
                if let Some(requested) = cache::rejection(&path, self.ttl) {
                    if p["protocolVersion"] == requested.as_str() {
                        return self.answer(r, json!({ "error": rejected(&requested) }));
                    }
                }
            }
            self.init = Some(p.clone());
            self.profile(p);
            // After 2026-era traffic the legacy snapshot is not used: a live server saw that traffic.
            if self.out.is_some()
                && !self.spec.refresh
                && self.ttl > 0
                && !self.modern_seen
                && !self.cache.contains_key(name)
            {
                if let Some(slot) = self.slot.clone() {
                    let path = self.read_path(&slot);
                    self.lock = cache::cold_lock(&path);
                    self.cache = cache::load(&path, self.ttl);
                }
            }
            if let Some(v) = self.cache.get(name).cloned().filter(|_| !self.modern_seen) {
                // A process started only for an abandoned probe is not needed any more.
                if self.up.is_some()
                    && self.pending.values().all(Self::discovering)
                    && self.listens.iter().all(|l| l.acked.is_some())
                {
                    self.abandon_probes();
                    self.stop(None);
                }
                self.legacy_confirmed();
                self.lock = None;
                return self.answer(r, json!({"result":v}));
            }
            if self.up.is_some() {
                // Same process as the probe, as a dual-era client expects (no second launch).
                self.ready = false;
                return self.forward(r, Kind::Init);
            }
            return self.start(Some(r));
        }
        if !p.is_null() && !p.is_array() && !p.is_object() {
            return self.answer(r, error(-32602, "Invalid params"));
        }
        if name == "ping" && !modern(m) {
            return self.answer(r, json!({"result":{}}));
        }
        if name == "resources/subscribe" {
            if let Some(uri) = p["uri"].as_str() {
                let known = self.replay.contains_key(&Some(uri.to_string()));
                let subscriptions = self.replay.keys().filter(|k| k.is_some()).count();
                // The whole request is what a replay keeps.
                if !known
                    && (subscriptions >= MAX_SUBSCRIPTIONS
                        || self.replay_bytes.saturating_add(cost(m)) > REPLAY_BYTES)
                {
                    return self.answer(r, error(-32000, "Too many resource subscriptions"));
                }
            }
        }
        if name == LISTEN && r.batch.is_some() {
            // In any era: a stream never completes, and would hold its batch's answers forever.
            let err = error(-32600, "subscriptions/listen cannot be part of a batch");
            return self.answer(r, err);
        }
        if modern(m) {
            // A 2026-era request: the host keeps the era it chose.
            self.context = Some(modern_profile(&p["_meta"]));
            if name != "server/discover" {
                self.modern_seen = true;
            }
            if name == LISTEN {
                return self.listen(r);
            }
            // After a legacy handshake 2026-era entries are not used: a live server saw it.
            if self.up.is_none() && self.caching() && self.init.is_none() {
                if let Some(hit) = self.modern_hit(&r.msg) {
                    return self.answer(r, hit);
                }
            }
        } else if self.init.is_none() {
            let err = error(-32601, &format!("Method not found: {name}"));
            return self.answer(r, err);
        } else if self.up.is_none() && !self.modern_seen && plain_list_params(p) {
            if let Some(v) = self.cache.get(name) {
                return self.answer(r, json!({"result":v}));
            }
        }
        self.enqueue(r);
    }

    fn enqueue(&mut self, r: Request) {
        if self.pending.len() + self.waiting.len() >= MAX {
            return self.fail(r, "Too many pending requests");
        }
        if self.ready {
            return self.forward(r, Kind::Client);
        }
        let size = serde_json::to_vec(&r.msg).unwrap().len();
        if self.wait_size + size > LIMIT {
            return self.fail(r, "Startup queue full");
        }
        self.wait_size += size;
        self.waiting.push(r);
        if self.up.is_none() {
            self.start(None);
        }
    }

    fn server(&mut self, mut r: Request) {
        if let Some(sid) = r.msg["params"]["_meta"].get(SUB_ID) {
            let Some(i) = listen_uid(sid)
                .and_then(|uid| self.listens.iter().position(|l| l.uid == Some(uid)))
            else {
                // Answered even so: it may be a member of a batch that must complete.
                return self.refuse(r, -32602, "Unknown subscription");
            };
            if method(&r.msg) == ACK {
                let filter = r.msg["params"]["notifications"].clone();
                if let (Some(slot), true, false) = (
                    self.listens[i].slot.clone(),
                    filter.is_object(),
                    self.gen_legacy,
                ) {
                    let ack = json!({ "notifications": filter });
                    self.mark_modern(&slot, ACK, Some(ack), now_ms());
                    self.flush();
                }
                if self.listens[i].acked.is_some() {
                    // The host was acknowledged while the server was stopped.
                    return self.refuse(r, -32600, "Already acknowledged");
                }
                let filter = if filter.is_object() {
                    filter
                } else {
                    json!({})
                };
                // The filter is kept while the stream lives: it counts like the request.
                let extra = cost(&filter);
                if self.held.saturating_add(extra) > HELD_BYTES {
                    let l = self.take_listen(i);
                    if let Some(uid) = l.uid {
                        let end = json!({"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":listen_id(uid),"reason":"too many pending requests"}});
                        self.send(true, end, None);
                    }
                    return self.fail(l.request, "Too many pending requests");
                }
                self.listens[i].size += extra;
                self.held += extra;
                self.listens[i].acked = Some(filter);
            }
            r.msg["params"]["_meta"][SUB_ID] = self.listens[i].request.msg["id"].clone();
        }
        let name = method(&r.msg);
        if let Some(id) = r.msg.get("id") {
            // One origin's IDs are unique while outstanding, and never an open listen's.
            if self.reverse.values().any(|v| same_id(&v.msg["id"], id))
                || self
                    .listens
                    .iter()
                    .any(|l| l.uid.is_some_and(|u| same_id(&listen_id(u), id)))
            {
                return self.refuse(r, -32600, "Duplicate outstanding request id");
            }
            let size = cost(id);
            if self.out.is_some() && name != "ping" && self.held.saturating_add(size) > HELD_BYTES {
                return self.refuse(r, -32000, "Too many pending requests");
            }
            if self.out.is_none() || name == "ping" || self.reverse.len() >= MAX {
                let mut body = if name == "ping" {
                    json!({"result":{}})
                } else {
                    error(-32601, "Client unavailable")
                };
                body["jsonrpc"] = json!("2.0");
                body["id"] = id.clone();
                self.send(true, body, r.batch);
            } else {
                self.sid += 1;
                let sid = format!("sleepy-{}", self.sid);
                let original = json!({"id":id});
                r.msg["id"] = json!(sid);
                let secs = if self.spec.call > 0 {
                    self.spec.call
                } else {
                    REVERSE_SECS
                };
                self.reverse_due
                    .insert(sid.clone(), Instant::now() + Duration::from_secs(secs));
                self.held += size; // the server's id, kept until the host answers
                self.reverse.insert(
                    sid,
                    Request {
                        msg: original,
                        batch: r.batch,
                    },
                );
                self.send(false, r.msg, None);
            }
        } else if name == "notifications/cancelled" {
            self.cancel(r.msg, true);
        } else {
            if matches!(
                name,
                "notifications/tools/list_changed"
                    | "notifications/resources/list_changed"
                    | "notifications/prompts/list_changed"
            ) {
                let due = Instant::now() + Duration::from_millis(RELIST_MS);
                let t = now_ms();
                for (i, (key, _, cap)) in LISTS.into_iter().enumerate() {
                    if name.split('/').nth(1) == Some(cap) {
                        self.invalidated[i] = self.uid;
                        self.cache.remove(key);
                        self.mark(key, None, t);
                        // The server announced it: no synthesized notification after a refresh.
                        self.previous.remove(key);
                        // Results in flight are stale; a host may never list again (Codex).
                        self.relist.insert(key, due);
                        let slots: Vec<String> = self
                            .modern
                            .iter_mut()
                            .filter(|(_, e)| e.method == key)
                            .map(|(slot, e)| {
                                e.served = None; // the host hears it from the server
                                slot.clone()
                            })
                            .collect();
                        for slot in slots {
                            self.mark_modern(&slot, key, None, t);
                            self.relist_modern.insert(slot, due);
                        }
                    }
                }
                // Coalesced: a burst of notifications is one write.
                self.save_due.get_or_insert(due);
            }
            self.send(false, r.msg, None);
        }
    }

    fn response(&mut self, mut msg: Value, up: bool) {
        self.answered |= up;
        if !up {
            if let Some(r) = msg["id"].as_str().and_then(|id| self.take_reverse(id)) {
                msg["id"] = r.msg["id"].clone();
                self.send(true, msg, r.batch);
            }
            return;
        }
        if let Some(i) = listen_uid(&msg["id"])
            .and_then(|uid| self.listens.iter().position(|l| l.uid == Some(uid)))
        {
            // The server ended (or refused) a stream: the host learns it under its own id.
            let l = self.take_listen(i);
            if msg["result"]["_meta"][SUB_ID] == msg["id"] {
                msg["result"]["_meta"][SUB_ID] = l.request.msg["id"].clone();
            }
            return self.answer(l.request, msg);
        }
        let Some(uid) = uid_of(&msg["id"]) else {
            return;
        };
        if let Some((m, sent, legacy)) = self.abandoned.remove(&uid) {
            // The host gave up on this probe, but a late discovery result is still worth keeping.
            let found =
                msg.get("error").is_none() && valid_result("server/discover", &msg["result"]);
            if found && self.out.is_some() && !legacy {
                if let Some(slot) = self.modern_slot(&m) {
                    self.mark_modern(&slot, "server/discover", Some(msg["result"].take()), sent);
                    self.flush();
                    if uid == 1 {
                        self.late_probe(self.here(&slot), &m);
                    }
                }
            }
            return;
        }
        let Some(p) = self.take_pending(uid) else {
            return;
        };
        let m = &p.request.msg;
        let name = method(m);
        if name == "server/discover"
            && p.kind == Kind::Client
            && modern(m)
            && legacy_probe_error(&msg["error"])
        {
            if let Some(slot) = self.modern_slot(m) {
                self.evidence.push(self.here(&slot));
            }
        }
        if matches!(p.kind, Kind::Init | Kind::Restart) {
            let path = self.here(&cache::rejection_slot(&m["params"]));
            if !valid_result("initialize", &msg["result"]) {
                // A server that stopped accepting the legacy handshake is probed again next time.
                if self.ttl > 0 {
                    let version = &m["params"]["protocolVersion"];
                    // Dual-era servers may reject initialize after other modern traffic.
                    if uid == 1 && p.kind == Kind::Init && modern_only(&msg["error"], version) {
                        cache::save_rejection(&path, version.as_str().unwrap_or_default());
                    } else {
                        cache::invalidate(&path);
                    }
                    for path in self
                        .fallback
                        .take()
                        .into_iter()
                        .chain(self.evidence.drain(..))
                    {
                        if cache::legacy_marker(&path, self.ttl) {
                            cache::invalidate(&path);
                        }
                    }
                    // No stale snapshot outlives a failed handshake.
                    self.mark("initialize", None, now_ms());
                }
                if p.kind == Kind::Init {
                    let body = if msg.get("error").is_some() {
                        msg
                    } else {
                        error(-32000, "Invalid initialize result")
                    };
                    self.answer(p.request, body);
                    self.init = None;
                }
                return self.stop(Some("failed initialize"));
            }
            if self.ttl > 0 && path.exists() {
                cache::invalidate(&path);
            }
            // A refused or unanswered probe plus a working legacy handshake identifies a legacy
            // server (2026-07-28 stdio backward compatibility), unless its answer still arrives.
            self.abandon_probes();
            self.legacy_confirmed();
            if p.kind == Kind::Init {
                self.answer(p.request, json!({"result":msg["result"]}));
            }
            self.initialized(msg["result"].take(), p.sent, p.modern);
            return;
        }
        let params = &m["params"];
        // Only a change to this listing makes its in-flight result stale.
        let fresh = LISTS
            .iter()
            .position(|(key, _, _)| *key == name)
            .is_none_or(|i| uid > self.invalidated[i]);
        let ok = msg.get("error").is_none() && valid_result(name, &msg["result"]);
        if modern(m) {
            // Reused on sleepy-mcp's own policy, whatever ttlMs or cacheScope the server set
            // (resource listings: only public ones with a lifetime). A refused, incomplete or
            // private answer makes the slot unusable. Nothing is kept from a process that had
            // accepted a legacy handshake first. The host gets the live answer as sent.
            if let (Some(slot), false) = (self.modern_slot(m), p.legacy) {
                if ok && fresh && persistable(name, &msg["result"]) {
                    self.mark_modern(&slot, name, Some(msg["result"].clone()), p.sent);
                } else if !ok || !persistable(name, &msg["result"]) {
                    self.mark_modern(&slot, name, None, now_ms());
                }
                self.flush();
                if ok && fresh {
                    if uid == 1
                        && name == "server/discover"
                        && self.pending.values().any(|p| p.kind == Kind::Init)
                    {
                        self.late_probe(self.here(&slot), m);
                    }
                    if p.kind == Kind::Refresh {
                        self.announce(&slot, &msg["result"]);
                    }
                }
            }
        } else if self.init.is_some() && listing(name).is_some() && plain_list_params(params) {
            if ok && fresh {
                let result = &msg["result"];
                let old = self.cache.insert(name.into(), result.clone());
                if !p.modern {
                    self.mark(name, Some(result.clone()), p.sent);
                }
                if p.kind == Kind::Refresh && old.is_none() {
                    let (key, cap) = listing(name).unwrap();
                    if self
                        .previous
                        .get(name)
                        .is_some_and(|v| v[key] != result[key])
                        && self.cache["initialize"]["capabilities"][cap]["listChanged"] == true
                    {
                        self.send(false,json!({"jsonrpc":"2.0","method":format!("notifications/{cap}/list_changed")}),None);
                    }
                }
            } else if !ok {
                self.cache.remove(name);
                self.mark(name, None, now_ms());
            }
            self.flush();
            if ok
                && p.kind == Kind::Client
                && self.saved
                && !self.legacy_listed
                && self.cache.contains_key(name)
            {
                self.legacy_listed = true;
                self.remember_fallback();
            }
        }
        if msg.get("error").is_none() {
            // Replayed requests are kept whole, and counted whole.
            if name == "logging/setLevel" {
                if let Some(old) = self.replay.remove(&None) {
                    self.replay_bytes -= cost(&old);
                }
                if self.replay_bytes.saturating_add(cost(m)) <= REPLAY_BYTES {
                    self.replay_bytes += cost(m);
                    self.replay.insert(None, m.clone());
                }
            }
            if let Some(uri) = params["uri"].as_str() {
                let key = Some(uri.to_string());
                if name == "resources/subscribe" && !self.replay.contains_key(&key) {
                    let subscriptions = self.replay.keys().filter(|k| k.is_some()).count();
                    if subscriptions < MAX_SUBSCRIPTIONS
                        && self.replay_bytes.saturating_add(cost(m)) <= REPLAY_BYTES
                    {
                        self.replay_bytes += cost(m);
                        self.replay.insert(key, m.clone());
                    } else {
                        self.log("subscription not kept for replay: too many");
                    }
                } else if name == "resources/unsubscribe" {
                    if let Some(old) = self.replay.remove(&key) {
                        self.replay_bytes -= cost(&old);
                    }
                }
            }
            // Only a successful legacy-era result: a 2026-07-28 request carries no session.
            if name == "tools/call"
                && !modern(m)
                && msg["result"]["isError"] != json!(true)
                && msg["result"]["content"].is_array()
            {
                if let Some(note) = self.notice.take() {
                    msg["result"]["content"]
                        .as_array_mut()
                        .unwrap()
                        .push(json!({"type":"text","text":note}));
                }
            }
        } else if p.kind == Kind::Refresh && self.out.is_none() && msg["error"]["code"] != -32601 {
            self.failure = Some(format!("{name} failed"));
        }
        if p.kind == Kind::Client {
            self.answer(p.request, msg);
        }
    }

    /// A request ended without an answer (a deadline): its cache slot is no longer trusted.
    fn unanswered(&mut self, p: &Pending) {
        let m = &p.request.msg;
        let name = method(m);
        if modern(m) {
            if let (Some(slot), false) = (self.modern_slot(m), p.legacy) {
                self.mark_modern(&slot, name, None, now_ms());
            }
        } else if self.init.is_some() && listing(name).is_some() && plain_list_params(&m["params"])
        {
            self.cache.remove(name);
            self.mark(name, None, now_ms());
        }
        self.flush();
    }

    fn frame(&mut self, raw: &[u8], up: bool) {
        let raw = raw.trim_ascii();
        let frame = match crate::decode_wire(raw) {
            Ok(frame) => frame,
            Err(why) => {
                // Never leave a waiting peer hanging when the id is still recoverable.
                let (id, has_method) = crate::scan_id(raw);
                if up {
                    if let (Some(id), false) = (id, has_method) {
                        let text =
                            format!("MCP server sent a reply sleepy-mcp cannot relay ({why})");
                        self.response(
                            json!({"jsonrpc":"2.0","id":id,"error":{"code":-32603,"message":text}}),
                            true,
                        );
                    }
                } else {
                    let id = id.unwrap_or(Value::Null);
                    self.send(false,json!({"jsonrpc":"2.0","id":id,"error":{"code":-32700,"message":"Parse error"}}),None);
                }
                return;
            }
        };
        let (items, batch) = match frame {
            Value::Array(v) if !v.is_empty() && v.len() <= MAX => (
                v,
                Some(Rc::new(RefCell::new(Group::new(self.batch_bytes.clone())))),
            ),
            v => (vec![v], None),
        };
        let mut actions = Vec::new();
        for mut m in items {
            let valid = m["jsonrpc"] == "2.0";
            if valid
                && m.get("method").is_none()
                && (m.get("error").is_some() || m.get("result").is_some())
            {
                if is_id(&m["id"]) {
                    if let Some(e) = m.get("error") {
                        if m.get("result").is_some()
                            || !e["code"].is_i64()
                            || !e["message"].is_string()
                        {
                            let mut err = error(-32603, "Malformed response");
                            err["id"] = m["id"].take();
                            err["jsonrpc"] = json!("2.0");
                            m = err;
                        }
                    }
                    actions.push((true, m));
                }
                continue;
            }
            if !valid || !m["method"].is_string() || m.get("id").is_some_and(|id| !is_id(id)) {
                if up {
                    continue;
                }
                m = json!({"id":null});
            }
            if let Some(b) = &batch {
                if let Some(id) = m.get("id") {
                    b.borrow_mut().admit(id);
                }
            }
            actions.push((false, m));
        }
        if batch.as_ref().is_some_and(|b| !b.borrow().admissible()) {
            // Even a short error for every member would not fit one frame: one error answers all
            // its requests. Responses it carried are still relayed.
            let body = json!({"jsonrpc":"2.0","id":null,"error":{"code":-32600,"message":"Batch too large"}});
            self.send(up, body, None);
            for (_, msg) in actions.into_iter().filter(|(reply, _)| *reply) {
                self.response(msg, up);
            }
            return;
        }
        for (reply, msg) in actions {
            if reply {
                self.response(msg, up);
                continue;
            }
            let r = Request {
                msg,
                batch: batch.clone(),
            };
            if r.msg.get("method").is_none() {
                self.answer(r, error(-32600, "Invalid Request"));
            } else if up {
                if self.up.is_some() {
                    self.server(r);
                }
            } else {
                self.client(r);
            }
        }
    }

    fn tick(&mut self) {
        if self.lock.is_some()
            && !self
                .pending
                .values()
                .any(|p| matches!(p.kind, Kind::Init | Kind::Refresh))
        {
            self.lock = None;
        }
        if self.save_due.is_some_and(|d| Instant::now() >= d) {
            self.flush();
        }
        let Some(up) = self.up.as_mut() else {
            return;
        };
        up.poll();
        if up.writer.failed() {
            return self.stop(Some("upstream write failed or queue full"));
        }
        let now = Instant::now();
        self.expire(now);
        let due: Vec<_> = self
            .pending
            .iter()
            .filter(|(_, p)| p.deadline.is_some_and(|d| now >= d))
            .map(|(uid, _)| *uid)
            .collect();
        for uid in due {
            if matches!(self.pending[&uid].kind, Kind::Init | Kind::Restart) {
                self.mark("initialize", None, now_ms());
                return self.stop(Some(
                    "initialize timed out. Increase --start-timeout for a cold install or run warm",
                ));
            }
            let p = self.take_pending(uid).unwrap();
            self.unanswered(&p);
            if method(&p.request.msg) != "server/discover" {
                self.send(true,json!({"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":uid}}),None);
            }
            let why = format!("{} timed out", method(&p.request.msg));
            if p.kind == Kind::Client {
                self.fail(p.request, &why);
            } else if self.out.is_none() {
                self.failure = Some(why);
            }
        }
        let settled: Vec<&'static str> = self
            .relist
            .iter()
            .filter(|(_, t)| now >= **t)
            .map(|(k, _)| *k)
            .collect();
        for key in settled {
            self.relist.remove(key);
            if !self.ready || self.init.is_none() || self.ttl == 0 {
                continue;
            }
            if self
                .pending
                .values()
                .any(|p| p.kind == Kind::Refresh && method(&p.request.msg) == key)
            {
                // That answer will be stale too: try again after it.
                self.relist
                    .insert(key, now + Duration::from_millis(RELIST_MS));
                continue;
            }
            self.forward(
                Request {
                    msg: request(key, &json!({})),
                    batch: None,
                },
                Kind::Refresh,
            );
        }
        let settled: Vec<String> = self
            .relist_modern
            .iter()
            .filter(|(_, t)| now >= **t)
            .map(|(k, _)| k.clone())
            .collect();
        for path in settled {
            self.relist_modern.remove(&path);
            let Some(entry) = self.modern.get(&path) else {
                continue;
            };
            if !self.ready || self.ttl == 0 || Some(&entry.context) != self.context.as_ref() {
                continue;
            }
            let msg = request(&entry.method, &entry.params);
            if self.pending.values().any(|p| {
                p.kind == Kind::Refresh
                    && p.request.msg["method"] == msg["method"]
                    && p.request.msg["params"] == msg["params"]
            }) {
                self.relist_modern
                    .insert(path, now + Duration::from_millis(RELIST_MS));
                continue;
            }
            self.forward(Request { msg, batch: None }, Kind::Refresh);
        }
        // A listen is not an open request: it is parked again when the server stops. One still
        // waiting for its first acknowledgement is.
        if self.spec.idle > 0
            && self.ready
            && self.relist.is_empty()
            && self.relist_modern.is_empty()
            && self.listens.iter().all(|l| l.acked.is_some())
            && self.pending.is_empty()
            && self.reverse.is_empty()
            && !self.replay.keys().any(Option::is_some)
            && self.last.elapsed().as_secs() >= self.spec.idle
        {
            self.idled = true;
            self.stop(None);
        }
    }

    pub fn run(&mut self, profile: &Value) -> Option<String> {
        if self.out.is_some() {
            transport::reader(std::io::stdin(), self.tx.clone(), 0);
        }
        if !self.ident.reusable && self.spec.ttl > 0 {
            self.log(AMBIGUOUS);
        }
        // Bounded housekeeping of the cache directory while the host's first message arrives.
        if self.ttl > 0 {
            cache::sweep(self.name, self.ttl);
        }
        if self.out.is_none() {
            self.client(Request {
                msg: request("initialize", profile),
                batch: None,
            });
        }
        #[cfg(unix)]
        let parent = unsafe { libc::getppid() };
        let stall = stall();
        while !transport::terminated()
            && self
                .out
                .as_ref()
                .map_or_else(|| !self.pending.is_empty(), |w| !w.failed())
        {
            #[cfg(unix)]
            if parent > 1 && unsafe { libc::getppid() } != parent {
                break;
            }
            // While the host is behind, take no new work, but keep deadlines, input EOF, the parent
            // and signals running. A host that stops reading altogether ends the session.
            if let Some(out) = self.out.as_ref().filter(|w| w.pressured()) {
                if transport::client_eof() {
                    break;
                }
                if out.stalled(stall) {
                    self.log("the client stopped reading its output; ending the session");
                    break;
                }
                std::thread::sleep(Duration::from_millis(20));
                self.tick();
                continue;
            }
            if let Ok((gen, event)) = self.rx.recv_timeout(Duration::from_millis(50)) {
                if gen != 0 && (self.up.is_none() || gen != self.generation) {
                    continue;
                }
                match event {
                    Frame::Message(raw) => {
                        self.last = Instant::now();
                        self.frame(&raw, gen != 0);
                    }
                    Frame::Eof if gen == 0 => break,
                    Frame::Oversize if gen == 0 => {
                        self.send(false,json!({"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"Frame too large"}}),None);
                        break;
                    }
                    Frame::Eof => self.stop(Some("exited before answering")),
                    Frame::Oversize => self.stop(Some("sent an oversized frame")),
                }
            }
            self.tick();
        }
        if self.up.is_some() {
            self.stop(None);
        }
        self.flush();
        if let Some(out) = self.out.take() {
            out.finish(300);
        }
        self.reap();
        transport::errlog_flush(200);
        self.failure.take()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn accept_only_complete_pages() {
        assert!(valid_result("tools/list", &json!({"tools":[]})));
        assert!(!valid_result(
            "tools/list",
            &json!({"tools":[],"nextCursor":"x"})
        ));
        assert!(!valid_result(
            "tools/list",
            &json!({"tools":[],"resultType":"input_required"})
        ));
    }
    #[test]
    fn list_params_and_ids() {
        assert!(plain_list_params(&Value::Null));
        assert!(plain_list_params(&json!({"_meta":{"progressToken":0}})));
        assert!(!plain_list_params(&json!({"cursor":"x"})));
        assert!(!plain_list_params(&json!({"_meta":1})));
        assert_eq!(uid_of(&json!(7)), Some(7));
        assert_eq!(uid_of(&json!(7.0)), Some(7));
        assert_eq!(uid_of(&json!(7.5)), None);
        assert_eq!(uid_of(&json!("7")), None);
        let num = |t: &str| serde_json::from_str::<Value>(t).unwrap();
        assert_eq!(uid_of(&num("7.0000000000000001")), None);
        assert_eq!(uid_of(&num("70e-1")), Some(7));
        assert_eq!(uid_of(&num("-0")), Some(0));
        assert!(same_id(&num("1"), &num("1.00")) && same_id(&num("-0.0"), &num("0")));
        assert!(
            !same_id(&num("1"), &json!("1")) && !same_id(&num("1"), &num("1.0000000000000001"))
        );
        assert_eq!(listen_uid(&listen_id(42)), Some(42));
        assert_eq!(listen_uid(&json!("sleepy-listen-+4")), None);
        for near in [
            "sleepy-listen-01",
            "sleepy-listen-0",
            "sleepy-listen-",
            "sleepy-listen-1 ",
        ] {
            assert_eq!(listen_uid(&json!(near)), None, "{near}");
        }
        assert_eq!(
            listen_uid(&json!(format!("sleepy-listen-{}", "9".repeat(5000)))),
            None
        );
        assert_eq!(
            listen_uid(&json!("sleepy-listen-99999999999999999999")),
            None
        );
        assert_eq!(listen_uid(&listen_id(u64::MAX)), None); // 20 digits
        assert_eq!(
            listen_uid(&listen_id(9_999_999_999_999_999_999)),
            Some(9_999_999_999_999_999_999)
        );
        assert!(!plain_list_params(
            &json!({"_meta":{"example.org/account":"a"}})
        ));
        assert!(legacy_probe_error(&json!({"code":-32602,"message":"bad"})));
        assert!(!legacy_probe_error(
            &json!({"code":-32001,"message":"auth"})
        ));
        assert!(!legacy_probe_error(
            &json!({"code":-32603,"message":"parse"})
        ));
        let rejection = json!({"code":-32022,"message":"x","data":{"supported":["2026-07-28"]}});
        assert!(modern_only(&rejection, &json!("2025-11-25")));
        assert!(!modern_only(&rejection, &json!("2026-07-28")));
    }
    #[test]
    fn modern_cache_policy() {
        let live = json!({"tools":[],"ttlMs":0,"cacheScope":"private","resultType":"complete"});
        let out = served(&live, u64::MAX);
        assert_eq!(
            (out["ttlMs"].as_u64(), &out["cacheScope"]),
            (Some(SERVED_TTL_MS), &json!("private"))
        );
        assert_eq!(served(&live, 5)["ttlMs"], 5);
        assert_eq!(
            served(&json!({"tools":[],"cacheScope":"public"}), u64::MAX)["cacheScope"],
            "public"
        );
        assert_eq!(
            served(&json!({"tools":[]}), u64::MAX)["cacheScope"],
            "private"
        );
        let a = json!({VERSION:"2026-07-28","io.modelcontextprotocol/clientInfo":{"name":"c","version":"1"},"progressToken":0});
        let b = json!({VERSION:"2026-07-28","io.modelcontextprotocol/clientInfo":{"name":"c","version":"2"}});
        let c = json!({VERSION:"2026-07-28","io.modelcontextprotocol/clientInfo":{"name":"c","version":"2"},"x-account":"t"});
        assert_eq!(modern_profile(&a), modern_profile(&b));
        assert_ne!(modern_profile(&a), modern_profile(&c));
        assert!(persistable("tools/list", &json!({"tools":[],"ttlMs":0})));
        assert!(!persistable(
            "resources/list",
            &json!({"resources":[],"ttlMs":1})
        ));
        assert!(persistable(
            "resources/list",
            &json!({"resources":[],"ttlMs":1,"cacheScope":"public"})
        ));
        assert!(valid_result(ACK, &json!({"notifications":{}})));
        assert!(!valid_result(ACK, &json!({"notifications":[]})));
    }
    #[test]
    fn honored_listen_filter() {
        let want = json!({"toolsListChanged":true,"promptsListChanged":true,"resourcesListChanged":false,
            "resourceSubscriptions":["a://b"]});
        let caps = json!({"tools":{"listChanged":true},"prompts":{},"resources":{"subscribe":true,"listChanged":true}});
        assert_eq!(
            honored(&want, &caps),
            json!({"toolsListChanged":true,"resourceSubscriptions":["a://b"]})
        );
        assert_eq!(honored(&want, &json!({})), json!({}));
        assert_eq!(
            change_key("resources/templates/list"),
            "resourcesListChanged"
        );
    }
    #[test]
    fn distinguish_probe() {
        assert!(!modern(&request("server/discover", &json!({"_meta":{}}))));
        assert!(modern(&request(
            "x",
            &json!({"_meta":{VERSION:"2026-07-28"}})
        )));
    }
}
