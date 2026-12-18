//! Bounded newline framing and lifecycle management. Only worker threads block on pipes.
use crate::{config::Spec, LIMIT};
use serde_json::Value;
#[cfg(unix)]
use std::os::unix::process::CommandExt;
use std::{
    collections::VecDeque,
    io::{self, BufRead, BufReader, Read, Write},
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc::SyncSender,
        Arc, Condvar, Mutex, OnceLock,
    },
    thread,
    time::{Duration, Instant},
};

/// Grace periods of the stop sequence: stdin EOF, then SIGTERM to the process group, then SIGKILL.
/// The MCP stdio transport asks for "a reasonable time" at each step. Servers that flush state or
/// close a browser on EOF need well over the 250 ms an earlier draft allowed.
pub const EOF_GRACE_MS: u64 = 2000;
pub const TERM_GRACE_MS: u64 = 2000;

static TERMINATED: AtomicBool = AtomicBool::new(false);
pub fn terminated() -> bool {
    TERMINATED.load(Ordering::Relaxed)
}
/// The host closed our input. Set by its reader before the event is queued, so the lifecycle sees
/// it even while it is not consuming events (output backed up).
static CLIENT_EOF: AtomicBool = AtomicBool::new(false);
pub fn client_eof() -> bool {
    CLIENT_EOF.load(Ordering::Relaxed)
}

/// Encode one message, refusing before allocation to produce more than a frame (`LIMIT`).
pub fn encode(m: &Value) -> Option<Vec<u8>> {
    struct Capped(Vec<u8>);
    impl Write for Capped {
        fn write(&mut self, b: &[u8]) -> io::Result<usize> {
            if self.0.len() + b.len() > LIMIT {
                return Err(io::Error::other("message too large"));
            }
            self.0.extend_from_slice(b);
            Ok(b.len())
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    let mut out = Capped(Vec::new());
    serde_json::to_writer(&mut out, m).ok()?;
    Some(out.0)
}

/// Bytes of input frames read but not yet handled, across all readers. Readers wait for room, so
/// a fast peer cannot queue frames faster than the event loop retires them.
static INFLIGHT: (Mutex<usize>, Condvar) = (Mutex::new(0), Condvar::new());
const INFLIGHT_MAX: usize = 2 * LIMIT;

/// An input frame. Its bytes count against the shared in-flight budget until it is dropped.
pub struct Bytes(Vec<u8>);
impl Bytes {
    fn admit(buf: Vec<u8>) -> Self {
        let mut n = INFLIGHT.0.lock().unwrap_or_else(|e| e.into_inner());
        while *n > 0 && *n + buf.len() > INFLIGHT_MAX && !terminated() {
            n = INFLIGHT
                .1
                .wait_timeout(n, Duration::from_millis(50))
                .unwrap_or_else(|e| e.into_inner())
                .0;
        }
        *n += buf.len();
        Self(buf)
    }
}
impl std::ops::Deref for Bytes {
    type Target = [u8];
    fn deref(&self) -> &[u8] {
        &self.0
    }
}
impl Drop for Bytes {
    fn drop(&mut self) {
        let mut n = INFLIGHT.0.lock().unwrap_or_else(|e| e.into_inner());
        *n -= self.0.len();
        INFLIGHT.1.notify_all();
    }
}
extern "C" fn signal(_: libc::c_int) {
    TERMINATED.store(true, Ordering::Relaxed);
}

pub fn signals() {
    let mut sigs = vec![libc::SIGINT, libc::SIGTERM];
    if cfg!(unix) {
        sigs.push(1);
    }
    for sig in sigs {
        unsafe {
            libc::signal(
                sig,
                signal as extern "C" fn(libc::c_int) as libc::sighandler_t,
            );
        }
    }
}

/// Control characters as visible escapes (`\\x1b`, `\\u0085`), so diagnostics cannot drive a
/// terminal or a log viewer. Tabs are kept, and newlines when `newline`.
pub fn escape(bytes: &[u8], newline: bool) -> Vec<u8> {
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        let b = bytes[i];
        if (b < 0x20 && b != b'\t' && !(newline && b == b'\n')) || b == 0x7f {
            out.extend_from_slice(format!("\\x{b:02x}").as_bytes());
        } else if b == 0xc2 && matches!(bytes.get(i + 1), Some(0x80..=0x9f)) {
            out.extend_from_slice(format!("\\u{:04x}", bytes[i + 1]).as_bytes());
            i += 1;
        } else {
            out.push(b);
        }
        i += 1;
    }
    out
}

/// How many bytes at the end of `b` begin a UTF-8 sequence that is not complete yet. A pipe read
/// can end inside one; escaping it there would miss a control character split across reads.
pub fn incomplete(b: &[u8]) -> usize {
    for k in 1..=b.len().min(3) {
        let c = b[b.len() - k];
        if c & 0xc0 != 0x80 {
            let need = match c {
                0xc2..=0xdf => 2,
                0xe0..=0xef => 3,
                0xf0..=0xf4 => 4,
                _ => 1,
            };
            return if need > k { k } else { 0 };
        }
    }
    0
}

/// Text for one line of human-facing output.
pub fn printable(s: &str) -> String {
    String::from_utf8_lossy(&escape(s.as_bytes(), false)).into_owned()
}

/// A configured name in human-facing output: escaped and at most 64 characters.
pub fn label(s: &str) -> String {
    bounded(&printable(s), 64)
}

pub fn bounded(s: &str, max: usize) -> String {
    match s.char_indices().nth(max) {
        Some((i, _)) => format!("{}…", &s[..i]),
        None => s.to_string(),
    }
}

/// Lossy, never-blocking copy of diagnostics to our own stderr. A harness that does not drain
/// stderr must not stall the server (whose stderr we drain) or the event loop (which logs).
struct ErrLog {
    buf: Mutex<(VecDeque<u8>, bool)>,
    cv: Condvar,
}
const ERRLOG_CAP: usize = 1 << 20;
fn errlog_state() -> &'static ErrLog {
    static LOG: OnceLock<&'static ErrLog> = OnceLock::new();
    LOG.get_or_init(|| {
        let log: &'static ErrLog = Box::leak(Box::new(ErrLog {
            buf: Mutex::new((VecDeque::new(), false)),
            cv: Condvar::new(),
        }));
        thread::spawn(move || {
            let mut err = io::stderr();
            loop {
                let chunk: Vec<u8> = {
                    let mut g = log.buf.lock().unwrap_or_else(|e| e.into_inner());
                    while g.0.is_empty() {
                        g.1 = false;
                        log.cv.notify_all();
                        g = log.cv.wait(g).unwrap_or_else(|e| e.into_inner());
                    }
                    g.1 = true;
                    let n = g.0.len().min(64 * 1024);
                    g.0.drain(..n).collect()
                };
                let _ = err.write_all(&chunk).and_then(|_| err.flush());
            }
        });
        log
    })
}
pub fn errlog(bytes: &[u8]) {
    let log = errlog_state();
    let mut g = log.buf.lock().unwrap_or_else(|e| e.into_inner());
    g.0.extend(bytes);
    let excess = g.0.len().saturating_sub(ERRLOG_CAP);
    g.0.drain(..excess);
    log.cv.notify_all();
}
/// Give pending diagnostics a bounded chance to reach stderr before the process exits.
pub fn errlog_flush(ms: u64) {
    let log = errlog_state();
    let end = Instant::now() + Duration::from_millis(ms);
    let mut g = log.buf.lock().unwrap_or_else(|e| e.into_inner());
    while (!g.0.is_empty() || g.1) && Instant::now() < end {
        g = log
            .cv
            .wait_timeout(g, Duration::from_millis(10))
            .unwrap_or_else(|e| e.into_inner())
            .0;
    }
}

#[cfg(windows)]
fn wait(child: &mut Child, ms: u64) -> bool {
    let start = Instant::now();
    loop {
        if matches!(child.try_wait(), Ok(Some(_))) {
            return true;
        }
        if start.elapsed() >= Duration::from_millis(ms) {
            return false;
        }
        thread::sleep(Duration::from_millis(10));
    }
}

#[cfg(unix)]
pub fn guard(parent: i32, argv: &[String]) -> i32 {
    // Single-threaded supervisor. Do not leak harness descriptors into the server.
    unsafe {
        if libc::getppid() != parent {
            return 1;
        }
        #[cfg(target_os = "linux")]
        {
            // Re-executed via /proc/self/exe the process would be listed as "exe".
            if let Some(a0) = std::env::args_os().next() {
                use std::os::unix::ffi::OsStrExt;
                let base = std::path::Path::new(&a0).file_name().unwrap_or(&a0);
                let mut comm = [0u8; 16];
                let n = base.as_bytes().len().min(15);
                comm[..n].copy_from_slice(&base.as_bytes()[..n]);
                libc::prctl(libc::PR_SET_NAME, comm.as_ptr());
            }
            libc::prctl(libc::PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0);
            if libc::syscall(libc::SYS_close_range, 3u32, u32::MAX, 0) != 0 {
                for fd in 3..libc::sysconf(libc::_SC_OPEN_MAX) as i32 {
                    libc::close(fd);
                }
            }
        }
        #[cfg(not(target_os = "linux"))]
        for fd in 3..libc::sysconf(libc::_SC_OPEN_MAX).min(65536) as i32 {
            libc::close(fd);
        }
    }
    let mut child = match Command::new(&argv[0])
        .args(&argv[1..])
        .process_group(0)
        .spawn()
    {
        Ok(c) => c,
        Err(e) => {
            // fd 2 is the launcher's stderr pipe: this line reaches the client's MCP log.
            let name = std::path::Path::new(&argv[0])
                .file_name()
                .map_or_else(String::new, |n| n.to_string_lossy().into_owned());
            eprintln!("sleepy-mcp: cannot execute {}: {e}", label(&name));
            return 127;
        }
    };
    let pid = child.id() as i32;
    unsafe {
        for fd in 0..=2 {
            libc::close(fd);
        }
    }
    // The server's leader is never reaped before its group is signalled for the last time: its PID,
    // and so the group's ID, stays reserved until then.
    let mut orphaned = false;
    let mut ended = false;
    while !terminated() {
        if unsafe { libc::getppid() } != parent {
            orphaned = true;
            break;
        }
        group::drain_adopted(pid);
        if group::exited(pid) {
            ended = true;
            break;
        }
        thread::sleep(Duration::from_millis(50));
    }
    // A dead launcher closed the server's stdin: let it finish like a normal EOF first.
    if !ended && !(orphaned && group::settle(pid, EOF_GRACE_MS, true)) {
        unsafe {
            libc::killpg(pid, libc::SIGTERM);
        }
        group::settle(pid, TERM_GRACE_MS, true);
    }
    unsafe {
        libc::killpg(pid, libc::SIGKILL);
    }
    let _ = child.wait();
    group::drain(pid);
    0
}

/// Process-group lifetime without reaping too early. A reaped leader's PID, and so its process
/// group ID, may be reused by an unrelated process: the leader is only peeked at
/// (`waitid(WNOWAIT)`) until its group has been signalled for the last time.
#[cfg(unix)]
pub mod group {
    use super::*;

    fn peek(id: libc::idtype_t, pid: i32) -> Option<i32> {
        unsafe {
            let mut info: libc::siginfo_t = std::mem::zeroed();
            let flags = libc::WEXITED | libc::WNOHANG | libc::WNOWAIT;
            if libc::waitid(id, pid as libc::id_t, &mut info, flags) != 0 {
                return None;
            }
            #[cfg(any(target_os = "linux", target_os = "android"))]
            let found = info.si_pid();
            #[cfg(not(any(target_os = "linux", target_os = "android")))]
            let found = info.si_pid;
            if found != 0 {
                Some(found)
            } else if info.si_signo == libc::SIGCHLD {
                Some(pid) // some systems leave si_pid unset; si_signo still says a child exited
            } else {
                None
            }
        }
    }

    /// Has our child `pid` exited? It stays unreaped.
    pub fn exited(pid: i32) -> bool {
        peek(libc::P_PID, pid).is_some()
    }

    /// Reap exited descendants the guard adopted as a subreaper, leaving the leader alone.
    pub fn drain_adopted(leader: i32) {
        for _ in 0..64 {
            match peek(libc::P_ALL, 0) {
                Some(p) if p != leader && p > 0 => unsafe {
                    libc::waitpid(p, std::ptr::null_mut(), libc::WNOHANG);
                },
                _ => return,
            }
        }
    }

    /// Wait up to `ms` for `pid` to exit, reaping adopted descendants meanwhile when asked.
    pub fn settle(pid: i32, ms: u64, adopted: bool) -> bool {
        let start = Instant::now();
        loop {
            if adopted {
                drain_adopted(pid);
            }
            if exited(pid) {
                return true;
            }
            if start.elapsed() >= Duration::from_millis(ms) {
                return false;
            }
            thread::sleep(Duration::from_millis(10));
        }
    }

    /// After the group's final SIGKILL: reap its members (bounded; escaped sessions are left to
    /// the next subreaper).
    pub fn drain(pgid: i32) {
        let start = Instant::now();
        while start.elapsed() < Duration::from_millis(1000) {
            let r = unsafe { libc::waitpid(-1, std::ptr::null_mut(), libc::WNOHANG) };
            if r > 0 {
                continue;
            }
            if r < 0 || unsafe { libc::killpg(pgid, 0) } != 0 {
                return;
            }
            thread::sleep(Duration::from_millis(5));
        }
    }
}

#[cfg(windows)]
mod windows {
    use super::*;
    use std::{ffi::c_void, os::windows::io::AsRawHandle, ptr::null_mut};
    type Handle = *mut c_void;
    #[link(name = "kernel32")]
    extern "system" {
        fn CreateJobObjectW(attributes: Handle, name: *const u16) -> Handle;
        fn SetInformationJobObject(job: Handle, class: u32, data: Handle, size: u32) -> i32;
        fn AssignProcessToJobObject(job: Handle, process: Handle) -> i32;
        fn CloseHandle(handle: Handle) -> i32;
    }
    pub struct Job(Handle);
    // The handle is only used to close the job; moving it to the reaper thread is sound.
    unsafe impl Send for Job {}
    impl Job {
        pub fn new(child: &Child) -> Self {
            unsafe {
                let job = CreateJobObjectW(null_mut(), null_mut());
                // JOBOBJECT_EXTENDED_LIMIT_INFORMATION, LimitFlags at offset 16.
                let mut data = [0u64; if usize::BITS == 64 { 18 } else { 14 }];
                data[2] = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                if !job.is_null() {
                    if SetInformationJobObject(
                        job,
                        9,
                        data.as_mut_ptr().cast(),
                        std::mem::size_of_val(&data) as u32,
                    ) != 0
                        && AssignProcessToJobObject(job, child.as_raw_handle()) != 0
                    {
                        return Self(job);
                    }
                    CloseHandle(job);
                }
                Self(null_mut())
            }
        }
        pub fn fallback(&self, child: &Child) {
            if self.0.is_null() {
                let _ = Command::new("taskkill")
                    .args(["/PID", &child.id().to_string(), "/T", "/F"])
                    .output();
            }
        }
    }
    impl Drop for Job {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    CloseHandle(self.0);
                }
            }
        }
    }
}

pub enum Frame {
    Message(Bytes),
    Eof,
    Oversize,
}
pub type Event = (u64, Frame);

/// Frames of the host read ahead of the event loop, so its EOF is seen even while the loop takes no
/// input (output backed up). Their bytes are still bounded by the shared in-flight budget.
const HOST_AHEAD: usize = 4096;

pub fn reader(r: impl Read + Send + 'static, tx: SyncSender<Event>, generation: u64) {
    // The host's frames go through a read-ahead queue and a forwarder; a server's go straight to
    // the event loop, so a server that floods it waits for the loop.
    type Ahead = Arc<(Mutex<(VecDeque<Frame>, bool)>, Condvar)>;
    let (ahead, direct): (Option<Ahead>, _) = if generation != 0 {
        (None, Some(tx))
    } else {
        let ahead: Ahead = Arc::new((Mutex::new((VecDeque::new(), false)), Condvar::new()));
        let q = ahead.clone();
        thread::spawn(move || loop {
            let frame = {
                let mut g = q.0.lock().unwrap_or_else(|e| e.into_inner());
                loop {
                    if let Some(f) = g.0.pop_front() {
                        q.1.notify_all();
                        break f;
                    }
                    if g.1 {
                        return;
                    }
                    g = q.1.wait(g).unwrap_or_else(|e| e.into_inner());
                }
            };
            if tx.send((0, frame)).is_err() {
                let mut g = q.0.lock().unwrap_or_else(|e| e.into_inner());
                g.0.clear();
                g.1 = true;
                q.1.notify_all();
                return;
            }
        });
        (Some(ahead), None)
    };
    thread::spawn(move || {
        // false once the event loop is gone.
        let push = |frame: Frame| -> bool {
            let Some(q) = &ahead else {
                return direct
                    .as_ref()
                    .is_some_and(|tx| tx.send((generation, frame)).is_ok());
            };
            let mut g = q.0.lock().unwrap_or_else(|e| e.into_inner());
            while g.0.len() >= HOST_AHEAD && !g.1 {
                g = q.1.wait(g).unwrap_or_else(|e| e.into_inner());
            }
            if g.1 {
                return false;
            }
            g.0.push_back(frame);
            q.1.notify_all();
            true
        };
        let eof = |frame| {
            if generation == 0 {
                CLIENT_EOF.store(true, Ordering::Relaxed);
            }
            push(frame);
            if let Some(q) = &ahead {
                let mut g = q.0.lock().unwrap_or_else(|e| e.into_inner());
                g.1 = true;
                q.1.notify_all();
            }
        };
        let mut r = BufReader::new(r);
        loop {
            let mut buf = vec![];
            match (&mut r).take(LIMIT as u64 + 1).read_until(b'\n', &mut buf) {
                Ok(0) | Err(_) => break,
                _ if buf.len() > LIMIT => return eof(Frame::Oversize),
                _ if buf.trim_ascii().is_empty() => continue,
                _ => {
                    if !push(Frame::Message(Bytes::admit(buf))) {
                        return;
                    }
                }
            }
        }
        eof(Frame::Eof);
    });
}

struct Queue {
    items: VecDeque<Vec<u8>>,
    /// Queued bytes plus the item being written, so an empty deque is not an empty writer.
    bytes: usize,
    closed: bool,
}
struct Shared {
    q: Mutex<Queue>,
    cv: Condvar,
    failed: AtomicBool,
    /// Milliseconds since `EPOCH` of the last write progress, or of the moment the writer last
    /// went from idle to busy: time spent idle never counts as a stall.
    progress: std::sync::atomic::AtomicU64,
}
/// Hard ceilings of one writer's queue: exceeding either fails the writer.
const MAX_ITEMS: usize = 4096;
const MAX_BYTES: usize = 2 * LIMIT;
/// Above these the queue is under pressure: the event loop stops taking new work until it drains.
const SOFT_ITEMS: usize = 1024;
const SOFT_BYTES: usize = 8 << 20;
/// Writes are issued in pieces of this size, so a reader that is slow but reading shows progress.
const PIECE: usize = 64 << 10;

fn millis() -> u64 {
    static EPOCH: OnceLock<Instant> = OnceLock::new();
    EPOCH.get_or_init(Instant::now).elapsed().as_millis() as u64
}

/// FIFO writer on its own thread. It never blocks the event loop: a reader that falls behind puts
/// the queue under pressure, and the loop stops admitting work (but keeps handling deadlines, input
/// EOF, its parent and signals) until it drains. Past the hard ceilings the writer fails.
pub struct Writer {
    shared: Arc<Shared>,
    thread: thread::JoinHandle<()>,
}

impl Writer {
    pub fn new(mut w: impl Write + Send + 'static) -> Self {
        let shared = Arc::new(Shared {
            q: Mutex::new(Queue {
                items: VecDeque::new(),
                bytes: 0,
                closed: false,
            }),
            cv: Condvar::new(),
            failed: AtomicBool::new(false),
            progress: millis().into(),
        });
        let state = shared.clone();
        let thread = thread::spawn(move || loop {
            let buf = {
                let mut q = state.q.lock().unwrap_or_else(|e| e.into_inner());
                loop {
                    if let Some(b) = q.items.pop_front() {
                        break b;
                    }
                    if q.closed {
                        return;
                    }
                    q = state.cv.wait(q).unwrap_or_else(|e| e.into_inner());
                }
            };
            let ok = buf
                .chunks(PIECE)
                .try_for_each(|piece| {
                    w.write_all(piece)?;
                    state.progress.store(millis(), Ordering::Relaxed);
                    Ok::<_, io::Error>(())
                })
                .and_then(|_| w.flush())
                .is_ok();
            state.progress.store(millis(), Ordering::Relaxed);
            let mut q = state.q.lock().unwrap_or_else(|e| e.into_inner());
            q.bytes -= buf.len();
            if !ok {
                state.failed.store(true, Ordering::Relaxed);
                q.items.clear();
                q.bytes = 0;
                q.closed = true;
            }
            state.cv.notify_all();
            if !ok {
                return;
            }
        });
        Self { shared, thread }
    }
    pub fn failed(&self) -> bool {
        self.shared.failed.load(Ordering::Relaxed)
    }
    /// Queue one encoded message (a newline is added). Never waits; past a ceiling the writer fails.
    pub fn send(&self, mut buf: Vec<u8>) {
        buf.push(b'\n');
        let mut q = self.shared.q.lock().unwrap_or_else(|e| e.into_inner());
        if self.failed() || q.closed {
            return;
        }
        if q.items.len() >= MAX_ITEMS || (q.bytes > 0 && q.bytes + buf.len() > MAX_BYTES) {
            self.shared.failed.store(true, Ordering::Relaxed);
            return;
        }
        if q.bytes == 0 {
            // Idle until now: a backlog, if one develops, starts here.
            self.shared.progress.store(millis(), Ordering::Relaxed);
        }
        q.bytes += buf.len();
        q.items.push_back(buf);
        self.shared.cv.notify_all();
    }
    /// The reader is behind: take no new work until the queue drains.
    pub fn pressured(&self) -> bool {
        let q = self.shared.q.lock().unwrap_or_else(|e| e.into_inner());
        q.items.len() >= SOFT_ITEMS || q.bytes >= SOFT_BYTES
    }
    /// Under pressure with no write progress for this long since the backlog began: the reader has
    /// stopped. A reader that drained everything and then sat idle is never stalled.
    pub fn stalled(&self, limit: Duration) -> bool {
        self.pressured()
            && millis().saturating_sub(self.shared.progress.load(Ordering::Relaxed))
                >= limit.as_millis() as u64
    }
    fn close(&self) {
        let mut q = self.shared.q.lock().unwrap_or_else(|e| e.into_inner());
        q.closed = true;
        self.shared.cv.notify_all();
    }
    /// Close after the queued messages are written; wait a bounded time for them.
    pub fn finish(self, ms: u64) {
        self.close();
        let t = Instant::now();
        while !self.thread.is_finished() && t.elapsed() < Duration::from_millis(ms) {
            thread::sleep(Duration::from_millis(5));
        }
    }
}

impl Drop for Writer {
    fn drop(&mut self) {
        self.close();
    }
}

pub struct Upstream {
    proc: Child,
    pub writer: Writer,
    tail: Arc<Mutex<Vec<u8>>>,
    drained: Arc<AtomicBool>,
    /// Degraded supervision: watches this launcher when the supervisor could not start.
    #[cfg(unix)]
    watchdog: Option<Child>,
    #[cfg(unix)]
    ended: bool,
    checked: Instant,
    #[cfg(windows)]
    job: windows::Job,
}

/// The executable this process was started from, and its identity at the time.
#[cfg(unix)]
static EXE: OnceLock<Option<(std::path::PathBuf, u64, u64)>> = OnceLock::new();

/// Run first in main, before any thread or descriptor of our own exists.
pub fn startup() {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        EXE.get_or_init(|| {
            let path = std::env::current_exe().ok()?;
            let m = std::fs::metadata(&path).ok()?;
            Some((path, m.dev(), m.ino()))
        });
        cloexec();
    }
}

/// Descriptors a host leaked to us must reach no server, whichever way it is launched.
#[cfg(unix)]
fn cloexec() {
    let mark = |fd: i32| unsafe {
        let flags = libc::fcntl(fd, libc::F_GETFD);
        if flags >= 0 && flags & libc::FD_CLOEXEC == 0 {
            libc::fcntl(fd, libc::F_SETFD, flags | libc::FD_CLOEXEC);
        }
    };
    #[cfg(target_os = "linux")]
    {
        const CLOSE_RANGE_CLOEXEC: u32 = 4;
        if unsafe { libc::syscall(libc::SYS_close_range, 3u32, u32::MAX, CLOSE_RANGE_CLOEXEC) } == 0
        {
            return;
        }
        if let Ok(dir) = std::fs::read_dir("/proc/self/fd") {
            let fds: Vec<i32> = dir
                .filter_map(|e| e.ok()?.file_name().to_str()?.parse().ok())
                .collect();
            return fds.into_iter().filter(|&fd| fd > 2).for_each(mark);
        }
    }
    let max = unsafe { libc::sysconf(libc::_SC_OPEN_MAX) };
    let max = if max > 0 { max.min(65536) as i32 } else { 4096 };
    (3..max).for_each(mark);
}

/// Re-executing ourselves must survive an upgrade that replaced or deleted our file, and must
/// never run a different program as the supervisor.
#[cfg(unix)]
fn self_exe() -> io::Result<std::path::PathBuf> {
    #[cfg(target_os = "linux")]
    if std::path::Path::new("/proc/self/exe").exists() {
        return Ok("/proc/self/exe".into()); // this process's own image, even when unlinked
    }
    use std::os::unix::fs::MetadataExt;
    let Some(Some((path, dev, ino))) = EXE.get() else {
        return Err(io::Error::other("executable unknown"));
    };
    let m = std::fs::metadata(path)?;
    if (m.dev(), m.ino()) != (*dev, *ino) {
        return Err(io::Error::other("executable replaced since start"));
    }
    Ok(path.clone())
}

/// Degraded supervision: a shell that stops the server's group once this launcher dies (its
/// stdin, whose only writer we hold, reaches EOF). A normal stop tells it "done" instead.
#[cfg(unix)]
fn watchdog(pgid: i32) -> io::Result<Child> {
    const SCRIPT: &str = "read -r done; [ -n \"$done\" ] && exit 0; sleep \"$2\"; \
        kill -s TERM -- \"-$1\" 2>/dev/null || exit 0; sleep \"$3\"; \
        kill -s KILL -- \"-$1\" 2>/dev/null; exit 0";
    Command::new("/bin/sh")
        .args(["-c", SCRIPT, "sleepy-mcp-watchdog", &pgid.to_string()])
        .arg(EOF_GRACE_MS.div_ceil(1000).to_string())
        .arg(TERM_GRACE_MS.div_ceil(1000).to_string())
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .process_group(0)
        .spawn()
}

/// Has the child exited? Unix never reaps here: see `group`.
fn gone(proc: &mut Child) -> bool {
    #[cfg(unix)]
    return group::exited(proc.id() as i32);
    #[cfg(windows)]
    return matches!(proc.try_wait(), Ok(Some(_)));
}

impl Upstream {
    pub fn start(
        argv: &[String],
        spec: &Spec,
        events: SyncSender<Event>,
        generation: u64,
    ) -> io::Result<Self> {
        let spawn = |cmd: &mut Command| {
            cmd.current_dir(&spec.cwd).envs(&spec.env);
            if let Some(path) = spec.child_path() {
                cmd.env("PATH", path);
            }
            cmd.stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()
        };
        #[cfg(unix)]
        let (mut proc, watchdog) = {
            let arg0 = std::env::args_os()
                .next()
                .unwrap_or_else(|| "sleepy-mcp".into());
            let guarded = if std::env::var("SLEEPY_MCP_TEST_FAULT").as_deref() == Ok("guard-spawn")
            {
                Err(io::Error::other("test fault: supervisor spawn"))
            } else {
                self_exe().and_then(|exe| {
                    spawn(
                        Command::new(exe)
                            .arg0(arg0)
                            .arg("--internal-guard")
                            .arg(std::process::id().to_string())
                            .args(argv)
                            .process_group(0),
                    )
                })
            };
            match guarded {
                Ok(p) => (p, None),
                // Never silently unsupervised: the server runs in its own process group, the
                // launcher finishes that group when the leader exits, and a watchdog stops it if
                // the launcher itself dies.
                Err(_) => {
                    let mut p = spawn(Command::new(&argv[0]).args(&argv[1..]).process_group(0))?;
                    match watchdog(p.id() as i32) {
                        Ok(w) => {
                            static WARNED: AtomicBool = AtomicBool::new(false);
                            if !WARNED.swap(true, Ordering::Relaxed) {
                                errlog(b"sleepy-mcp: the process supervisor could not start; a watchdog stops the server if this launcher dies\n");
                            }
                            (p, Some(w))
                        }
                        Err(e) => {
                            unsafe {
                                libc::killpg(p.id() as i32, libc::SIGKILL);
                            }
                            let _ = p.wait();
                            return Err(e);
                        }
                    }
                }
            }
        };
        #[cfg(windows)]
        let mut proc = {
            if [".bat", ".cmd"]
                .iter()
                .any(|s| argv[0].to_ascii_lowercase().ends_with(s))
                && argv[1..].iter().any(|s| {
                    s.contains(['&', '|', '<', '>', '^', '%', '!', '"', '(', ')', '\r', '\n'])
                })
            {
                return Err(io::Error::other("unsafe batch arguments"));
            }
            spawn(Command::new(&argv[0]).args(&argv[1..]))?
        };
        #[cfg(windows)]
        let job = windows::Job::new(&proc);
        let writer = Writer::new(proc.stdin.take().unwrap());
        reader(proc.stdout.take().unwrap(), events, generation);
        let mut stderr = proc.stderr.take().unwrap();
        let tail = Arc::new(Mutex::new(Vec::new()));
        let drained = Arc::new(AtomicBool::new(false));
        let (buf, done) = (tail.clone(), drained.clone());
        thread::spawn(move || {
            let (mut chunk, mut held) = ([0; 8192], Vec::with_capacity(8195));
            while let Ok(n) = stderr.read(&mut chunk) {
                if n == 0 {
                    break;
                }
                // An unfinished UTF-8 sequence waits for the rest of it, so that it is escaped whole.
                held.extend_from_slice(&chunk[..n]);
                let ready = held.len() - incomplete(&held);
                errlog(&escape(&held[..ready], true));
                held.drain(..ready);
                let mut t = buf.lock().unwrap_or_else(|e| e.into_inner());
                t.extend_from_slice(&chunk[..n]);
                let skip = t.len().saturating_sub(2048);
                t.drain(..skip);
            }
            errlog(&escape(&held, true));
            done.store(true, Ordering::Relaxed);
        });
        Ok(Self {
            proc,
            writer,
            tail,
            drained,
            #[cfg(unix)]
            watchdog,
            #[cfg(unix)]
            ended: false,
            checked: Instant::now(),
            #[cfg(windows)]
            job,
        })
    }

    /// Called from the event loop. A leader that exited while a descendant still holds its pipes
    /// would otherwise go unnoticed: finish its group now, as the supervisor does.
    pub fn poll(&mut self) {
        if self.checked.elapsed() < Duration::from_millis(100) {
            return;
        }
        self.checked = Instant::now();
        #[cfg(unix)]
        if !self.ended && group::exited(self.proc.id() as i32) {
            self.ended = true;
            unsafe {
                libc::killpg(self.proc.id() as i32, libc::SIGKILL);
            }
        }
    }

    /// Begin the stop sequence. Returns the stderr tail at once and a handle that finishes the
    /// graceful shutdown in the background, so the event loop keeps serving local answers.
    pub fn stop(self, failed: bool) -> (String, thread::JoinHandle<()>) {
        let Self {
            mut proc,
            writer,
            tail,
            drained,
            #[cfg(unix)]
            watchdog,
            #[cfg(windows)]
            job,
            ..
        } = self;
        drop(writer); // stdin EOF
                      // A failure's diagnostics may still be in the pipe: give them a moment.
        if failed || gone(&mut proc) {
            let t = Instant::now();
            while !drained.load(Ordering::Relaxed) && t.elapsed() < Duration::from_millis(200) {
                thread::sleep(Duration::from_millis(5));
            }
        }
        let text = {
            let tail = tail.lock().unwrap_or_else(|e| e.into_inner());
            let s = String::from_utf8_lossy(&escape(&tail, true)).into_owned();
            let s = s.trim();
            s.chars()
                .skip(s.chars().count().saturating_sub(600))
                .collect()
        };
        let reaper = thread::spawn(move || {
            // The child leads its own process group: the supervisor alone (which then signals
            // the server's group), or the server itself when the supervisor was unavailable.
            #[cfg(unix)]
            {
                let pid = proc.id() as i32;
                if !group::settle(pid, EOF_GRACE_MS, false) {
                    unsafe {
                        libc::killpg(pid, libc::SIGTERM);
                    }
                    group::settle(pid, TERM_GRACE_MS + 1000, false);
                }
                // Unconditional: the leader is still unreaped, so the group ID is still ours.
                unsafe {
                    libc::killpg(pid, libc::SIGKILL);
                }
                let _ = proc.wait();
                if let Some(mut w) = watchdog {
                    if let Some(mut stdin) = w.stdin.take() {
                        let _ = stdin.write_all(b"done\n");
                    }
                    let _ = w.wait();
                }
            }
            #[cfg(windows)]
            {
                if !wait(&mut proc, EOF_GRACE_MS) {
                    job.fallback(&proc);
                }
                drop(job);
                if !wait(&mut proc, TERM_GRACE_MS + 1000) {
                    let _ = proc.kill();
                    let _ = proc.wait();
                }
            }
        });
        (text, reaper)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unfinished_utf8_is_held() {
        for (b, n) in [
            (&b"a\xc2"[..], 1),
            (b"a\xc2\x85", 0),
            (b"\xe2\x82", 2),
            (b"\xe2", 1),
            (b"\xe2\x82\xac", 0),
            (b"\xf0\x9f\x98", 3),
            (b"\xf0\x9f\x98\x80", 0),
            (b"\x85", 0),
            (b"\xff", 0),
            (b"\xc0", 0),
            (b"", 0),
        ] {
            assert_eq!(incomplete(b), n, "{b:?}");
        }
    }
    #[test]
    fn encoding_is_capped() {
        assert_eq!(encode(&serde_json::json!({"a":1})).unwrap(), br#"{"a":1}"#);
        let big = serde_json::json!("x".repeat(LIMIT));
        assert!(encode(&big).is_none());
    }
    #[test]
    fn in_flight_bytes_count_with_an_empty_queue() {
        // A writer whose reader never reads: the first item is taken off the queue and blocks.
        struct Stuck(std::sync::mpsc::Receiver<()>);
        impl Write for Stuck {
            fn write(&mut self, b: &[u8]) -> io::Result<usize> {
                let _ = self.0.recv();
                Ok(b.len())
            }
            fn flush(&mut self) -> io::Result<()> {
                Ok(())
            }
        }
        let (_tx, rx) = std::sync::mpsc::channel();
        let w = Writer::new(Stuck(rx));
        w.send(vec![b'x'; LIMIT]);
        let t = Instant::now();
        while !w.shared.q.lock().unwrap().items.is_empty() && t.elapsed().as_secs() < 5 {
            thread::sleep(Duration::from_millis(5));
        }
        assert!(w.pressured(), "the item being written still counts");
        w.send(vec![b'x'; LIMIT - 100]);
        assert!(!w.failed());
        w.send(vec![b'x'; 200]);
        assert!(w.failed(), "past the byte ceiling with an empty deque");
    }
}
