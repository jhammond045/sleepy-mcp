// Call only from an interactive command, before starting any worker threads.
// Example: logo::animate(std::io::stderr().lock())?;
use std::io::{self, Write};

pub const FRAMES: &[&str] = &[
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

#[cfg(not(unix))]
pub fn animate(mut out: impl Write) -> io::Result<()> {
    writeln!(out, "{}", FRAMES[0])
}

#[cfg(unix)]
pub fn animate(mut out: impl Write + io::IsTerminal + std::os::fd::AsRawFd) -> io::Result<()> {
    use std::{env, thread, time::Duration};
    let fd = out.as_raw_fd();
    if !out.is_terminal()
        || env::var_os("TERM").is_some_and(|s| s == "dumb")
        || env::var_os("NO_COLOR").is_some()
        || env::var_os("CI").is_some()
        || !cursor::fits(fd)
    {
        return writeln!(out, "{}", FRAMES[0]);
    }
    let Some(_cursor) = cursor::Guard::install(fd) else {
        return writeln!(out, "{}", FRAMES[0]);
    };
    out.write_all(b"\x1b[?25l")?;
    for frame in FRAMES.iter().cycle().take(2 * FRAMES.len()) {
        writeln!(out, "{}", frame.replace('\n', "\x1b[K\n"))?;
        out.flush()?;
        thread::sleep(Duration::from_millis(80));
        out.write_all(b"\x1b[9A\r")?;
    }
    writeln!(out, "{}", FRAMES[0].replace('\n', "\x1b[K\n"))?;
    out.flush()
}

#[cfg(unix)]
mod cursor {
    use std::sync::atomic::{AtomicI32, Ordering::SeqCst};
    use std::sync::OnceLock;

    static FD: AtomicI32 = AtomicI32::new(-1);
    static AT_EXIT: OnceLock<bool> = OnceLock::new();

    pub fn fits(fd: i32) -> bool {
        unsafe {
            let mut size: libc::winsize = std::mem::zeroed();
            libc::ioctl(fd, libc::TIOCGWINSZ, &mut size) != 0
                || ((size.ws_col == 0 || size.ws_col > 28) && (size.ws_row == 0 || size.ws_row > 9))
        }
    }

    // Only async-signal-safe operations here. Never acquire a stdio lock.
    extern "C" fn show() {
        let fd = FD.load(SeqCst);
        if fd >= 0 {
            let bytes = b"\x1b[?25h";
            unsafe { libc::write(fd, bytes.as_ptr().cast(), bytes.len()) };
        }
    }

    extern "C" fn stop(sig: i32) {
        show();
        unsafe { libc::_exit(128 + sig) }
    }

    pub struct Guard(Vec<(i32, libc::sigaction)>);

    impl Guard {
        pub fn install(fd: i32) -> Option<Self> {
            if !*AT_EXIT.get_or_init(|| unsafe { libc::atexit(show) == 0 })
                || FD.compare_exchange(-1, fd, SeqCst, SeqCst).is_err()
            {
                return None;
            }
            let mut guard = Self(Vec::with_capacity(2));
            unsafe {
                let mut action: libc::sigaction = std::mem::zeroed();
                action.sa_sigaction = stop as *const () as libc::sighandler_t;
                libc::sigemptyset(&mut action.sa_mask);
                for sig in [libc::SIGINT, libc::SIGTERM] {
                    let mut old = std::mem::zeroed();
                    if libc::sigaction(sig, &action, &mut old) != 0 {
                        return None; // Drop rolls back a partial install.
                    }
                    guard.0.push((sig, old));
                }
            }
            Some(guard)
        }
    }

    impl Drop for Guard {
        fn drop(&mut self) {
            show();
            FD.store(-1, SeqCst);
            for (sig, old) in &self.0 {
                unsafe { libc::sigaction(*sig, old, std::ptr::null_mut()) };
            }
        }
    }
}
