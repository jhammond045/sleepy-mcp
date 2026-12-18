"""Optional interactive banner. Never call from the MCP transport."""
import os
import signal
import sys
import threading
import time

FRAMES = (
    r'''                   Z
               z
            z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''                    Z
                z
             z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''                     Z
                 z
              z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  _     _  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''
                  z
               z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  .     .  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''
                   z
                z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  o     o  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''                 Z
             z
          z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  .     .  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''                  Z
              z
           z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  _     _  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
    r'''                   Z
               z
            z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp''',
)


def animate(out=None):
    """Write to stderr by default. Call only from an interactive command."""
    if out is None:
        out = sys.stderr
    if (not out.isatty() or os.environ.get("TERM") == "dumb"
            or "CI" in os.environ or "NO_COLOR" in os.environ
            or threading.current_thread() is not threading.main_thread()):
        print(FRAMES[0], file=out)
        return
    try:
        cols, rows = os.get_terminal_size(out.fileno())
    except (AttributeError, OSError, ValueError):
        cols, rows = 0, 0
    if (0 < cols <= 28) or (0 < rows <= 9):
        print(FRAMES[0], file=out)
        return

    def stop(sig, _frame):
        raise SystemExit(128 + sig)

    previous = {}
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, stop)
        out.write("\033[?25l")
        for frame in FRAMES * 2:
            print(frame.replace("\n", "\033[K\n"), file=out, flush=True)
            time.sleep(0.08)
            out.write("\033[9A\r")
        print(FRAMES[0].replace("\n", "\033[K\n"), file=out)
    finally:
        try:
            out.write("\033[?25h")
            out.flush()
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
