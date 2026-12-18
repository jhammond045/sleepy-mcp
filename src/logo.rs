//! The sleepy-mcp cat (artwork in assets/logo, copied here so the binary never reads it): the
//! first pose above `--help`, and a short animation at the top of `setup` and `status` on an
//! interactive terminal. Only `main`'s help and `setup` and `status` (not `--json`) call this
//! module: never serve or any proxy mode, where stdout is the MCP channel. The Python launcher's
//! logo section mirrors it; tests/test_logo.py holds both (and install.sh) to the same bytes.
use std::io::{self, IsTerminal, Write};

/// Eight poses of nine lines, at most 28 columns, printable ASCII. The first is the static logo.
pub const FRAMES: [&str; 8] = [
    r#"                   Z
               z
            z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp"#,
    r#"                    Z
                z
             z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp"#,
    r#"                     Z
                 z
              z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  _     _  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp"#,
    r#"
                  z
               z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  .     .  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp"#,
    r#"
                   z
                z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  o     o  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp"#,
    r#"                 Z
             z
          z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  .     .  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp"#,
    r#"                  Z
              z
           z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  _     _  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp"#,
    r#"                   Z
               z
            z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp"#,
];

/// Whether the environment asks for no motion: TERM unset, empty or `dumb`, or CI or NO_COLOR
/// set (even to an empty value).
#[cfg(unix)]
fn still() -> bool {
    let term = std::env::var_os("TERM").unwrap_or_default();
    term.is_empty()
        || term == "dumb"
        || std::env::var_os("CI").is_some()
        || std::env::var_os("NO_COLOR").is_some()
}

/// The banner at the top of `setup` and `status`, on stdout, which those commands write for
/// people. Nothing at all unless stdout is a terminal. There: the animation (two passes at 80 ms
/// a pose, about 1.3 s; a key press ends it at once), or the first pose alone when motion is not
/// wanted (see `still`), the window is smaller than the cat, or this is not Unix.
pub fn banner() {
    let stdout = io::stdout();
    if !stdout.is_terminal() {
        return;
    }
    #[cfg(unix)]
    if !still() && motion::fits() {
        let caught = motion::animate();
        if caught != 0 {
            motion::die(caught);
        }
        let mut out = stdout.lock();
        let _ = out.write_all(b"\n").and_then(|_| out.flush());
        return;
    }
    let mut out = stdout.lock();
    let _ = write!(out, "{}\n\n", FRAMES[0]).and_then(|_| out.flush());
}

#[cfg(unix)]
mod motion {
    use super::FRAMES;
    use std::io::{self, IsTerminal, Write};
    use std::sync::atomic::{AtomicI32, Ordering::Relaxed};

    /// The only control sequences written: hide and show the cursor, erase to the end of the
    /// line, and go back up over the nine lines of a pose.
    const HIDE: &[u8] = b"\x1b[?25l";
    const SHOW: &[u8] = b"\x1b[?25h";
    const ERASE: &[u8] = b"\x1b[K";
    const UP: &[u8] = b"\x1b[9A\r";
    const PASSES: usize = 2;
    const POSE_MS: i32 = 80;

    /// SIGINT or SIGTERM received while the cat moves (0: none). The handler only stores it.
    static CAUGHT: AtomicI32 = AtomicI32::new(0);
    extern "C" fn caught(sig: libc::c_int) {
        CAUGHT.store(sig, Relaxed);
    }

    /// Wider than 28 columns and taller than 9 rows, or of unknown size.
    pub fn fits() -> bool {
        let mut size: libc::winsize = unsafe { std::mem::zeroed() };
        if unsafe { libc::ioctl(1, libc::TIOCGWINSZ, &mut size) } != 0 {
            return true;
        }
        (size.ws_col == 0 || size.ws_col > 28) && (size.ws_row == 0 || size.ws_row > 9)
    }

    /// The terminal as the animation found it: signal dispositions, and stdin's mode when it is
    /// read for a key press. Dropping it (also on a panic) shows the cursor and restores both.
    struct Terminal {
        handlers: Vec<(libc::c_int, libc::sighandler_t)>,
        keys: Option<libc::termios>,
    }

    impl Terminal {
        fn take() -> Terminal {
            let mut handlers = vec![];
            for sig in [libc::SIGINT, libc::SIGTERM] {
                let ours = caught as extern "C" fn(libc::c_int) as libc::sighandler_t;
                let old = unsafe { libc::signal(sig, ours) };
                if old == libc::SIG_IGN {
                    // An ignored signal (a background job, nohup) stays ignored.
                    unsafe { libc::signal(sig, old) };
                } else if old != libc::SIG_ERR {
                    handlers.push((sig, old));
                }
            }
            // Keys are read only from a terminal on stdin, and only in the foreground: changing
            // the mode of a terminal from the background would stop this process.
            let mut keys = None;
            if io::stdin().is_terminal() && unsafe { libc::tcgetpgrp(0) == libc::getpgrp() } {
                let mut old: libc::termios = unsafe { std::mem::zeroed() };
                if unsafe { libc::tcgetattr(0, &mut old) } == 0 {
                    let mut raw = old;
                    // No line buffering and no echo; Ctrl-C still signals (ISIG stays on).
                    raw.c_lflag &= !(libc::ICANON | libc::ECHO);
                    raw.c_cc[libc::VMIN] = 0;
                    raw.c_cc[libc::VTIME] = 0;
                    if unsafe { libc::tcsetattr(0, libc::TCSANOW, &raw) } == 0 {
                        keys = Some(old);
                    }
                }
            }
            Terminal { handlers, keys }
        }

        /// Wait one pose. False when a key was pressed (and read) or a signal arrived.
        fn wait(&self) -> bool {
            if CAUGHT.load(Relaxed) != 0 {
                return false;
            }
            let n = match self.keys {
                Some(_) => {
                    let mut fd = libc::pollfd {
                        fd: 0,
                        events: libc::POLLIN,
                        revents: 0,
                    };
                    unsafe { libc::poll(&mut fd, 1, POSE_MS) }
                }
                None => unsafe { libc::poll(std::ptr::null_mut(), 0, POSE_MS) },
            };
            if n > 0 {
                let mut buf = [0u8; 64];
                unsafe { libc::read(0, buf.as_mut_ptr().cast(), buf.len()) };
                return false;
            }
            CAUGHT.load(Relaxed) == 0
        }
    }

    impl Drop for Terminal {
        fn drop(&mut self) {
            let _ = io::stdout().flush();
            unsafe { libc::write(1, SHOW.as_ptr().cast(), SHOW.len()) };
            if let Some(old) = &self.keys {
                unsafe { libc::tcsetattr(0, libc::TCSANOW, old) };
            }
            for &(sig, old) in &self.handlers {
                unsafe { libc::signal(sig, old) };
            }
        }
    }

    fn pose(out: &mut impl Write, frame: &str) -> io::Result<()> {
        for line in frame.split('\n') {
            out.write_all(line.as_bytes())?;
            out.write_all(ERASE)?;
            out.write_all(b"\n")?;
        }
        out.flush()
    }

    /// Two passes, then the first pose again, the cursor hidden meanwhile. Returns the signal
    /// that cut it short (0: none), with the terminal already restored.
    pub fn animate() -> i32 {
        CAUGHT.store(0, Relaxed);
        let terminal = Terminal::take();
        let mut out = io::stdout().lock();
        let mut run = || -> io::Result<()> {
            out.write_all(HIDE)?;
            for frame in FRAMES.iter().cycle().take(PASSES * FRAMES.len()) {
                pose(&mut out, frame)?;
                let more = terminal.wait();
                if CAUGHT.load(Relaxed) != 0 {
                    return Ok(());
                }
                out.write_all(UP)?;
                if !more {
                    break;
                }
            }
            pose(&mut out, FRAMES[0])
        };
        let _ = run();
        drop(out);
        drop(terminal);
        CAUGHT.swap(0, Relaxed)
    }

    /// End as the signal would have ended the process, now that the terminal is restored.
    pub fn die(sig: i32) -> ! {
        unsafe {
            libc::signal(sig, libc::SIG_DFL);
            libc::raise(sig);
        }
        std::process::exit(128 + sig)
    }
}

#[cfg(test)]
mod tests {
    use super::FRAMES;
    #[test]
    fn frames_fit_the_animation() {
        for f in FRAMES {
            let lines: Vec<&str> = f.split('\n').collect();
            assert_eq!(lines.len(), 9, "{f}");
            assert!(lines.iter().all(|l| l.len() <= 28));
            assert!(f.bytes().all(|c| c == b'\n' || (b' '..=b'~').contains(&c)));
            assert!(lines[8].ends_with("sleepy-mcp"));
        }
    }
}
