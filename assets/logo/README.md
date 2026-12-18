# The sleepy-mcp cat

A pair of tucked paws, a curled tail and a little `w` for a mouth. The back rises as the cat peeks out, then settles as the Zs drift away. The ears and closed eyes also appear in the site favicon.

Each of the eight frames fits in 28 columns by 9 rows, including the wordmark. Use a monospaced font with ligatures off. All artwork uses printable ASCII and LF. The plain first frame in [logo.txt](logo.txt) suits help text and redirected output.

## Using the snippets

> The snippets below are reference copies. The shipped implementations live in `src/logo.rs`, `python/sleepy_mcp.py` and `install.sh` and differ in a few deliberate ways: `setup` and `status` print the banner to stdout and print nothing at all when output is not a terminal; an unset `TERM` gets the still frame; a keypress skips the animation; and the signal handling re-raises the signal after restoring the terminal. Prefer the shipped code when in doubt.

Call a banner explicitly from an interactive command, before starting workers or installing application signal handlers. **Never call it in proxy or serve mode.** Standard output belongs to MCP or the command’s machine-readable output. For quiet mode, skip the call entirely.

- **Rust** — Paste [logo.rs](logo.rs) into a module named `logo`. Call `logo::animate(std::io::stderr().lock())?;`. Unix uses the project’s existing `libc` dependency for terminal size, temporary signal handlers and exit cleanup. Other platforms get the static frame. For help, use `logo::FRAMES[0]`.
- **Python 3.8+** — Paste [logo.py](logo.py) into the single-file launcher. Call `animate(sys.stderr)` on the main thread. The default stream is stderr. Use `FRAMES[0]` for help. No extra packages are required.
- **POSIX sh** — Paste the entire function from [logo.sh](logo.sh) into the installer and call `sleepy_logo` or `sleepy_logo --quiet`. It only writes to stderr and leaves stdin available for the installer. Its subshell isolates the traps. Animation uses the fractional-second `sleep` available on Linux and macOS.

The snippets show one static frame if the destination is redirected, the terminal is too small, `TERM=dumb`, or either `CI` or `NO_COLOR` is set (even to an empty string). Otherwise they play two passes at 80 ms per frame and return to the first pose. They leave the cursor visible on completion, error, SIGINT and SIGTERM. No terminal program can clean up after SIGKILL.

Preview from the repository root in a terminal:

```sh
sh -c '. ./assets/logo/logo.sh && sleepy_logo'
python3 -B -c 'from assets.logo.logo import animate; animate()'
```

## Editing the artwork

[frames.txt](frames.txt) is the source. Split at a line containing only `---` and preserve blank rows, leading spaces and literal backslashes. Keep the first frame in `logo.txt` and the site’s static `pre`. Mirror the frames in all three snippets and [site.js](../../site/site.js). Each snippet embeds its own copy so the installed CLI never needs this directory.

The terminal defaults to its own foreground color. If adding one accent, use lavender for the Zs on dark backgrounds or deep indigo on light backgrounds. Leave all styling off when `NO_COLOR` is set. The site uses a slower loop with a pause button and a static pose under reduced motion.
