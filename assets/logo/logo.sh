#!/bin/sh
# Source or paste into an installer. Call sleepy_logo before interactive setup.
# The subshell keeps the installer's traps, variables and positional args intact.
sleepy_logo() (
    [ "${1-}" != --quiet ] || exit 0
    animate=false
    if [ -t 2 ] && [ "${TERM-}" != dumb ] && [ -z "${NO_COLOR+x}${CI+x}" ]; then
        size=$(stty size <&2 2>/dev/null) || size="0 ${COLUMNS:-0}"
        set -- "${size%% *}" "${size##* }"
        if { [ "$1" -eq 0 ] || [ "$1" -gt 9 ]; } &&
           { [ "$2" -eq 0 ] || [ "$2" -gt 28 ]; }; then
            animate=true
            trap 'printf "\033[?25h" >&2' 0
            trap 'exit 130' INT
            trap 'exit 143' TERM
            printf '\033[?25l' >&2
        fi
    fi

    for pass in 1 2 final; do
        while IFS= read -r line; do
            if [ "$line" = --- ]; then
                if [ "$animate" = false ] || [ "$pass" = final ]; then
                    exit 0
                fi
                sleep 0.08 || exit 0
                printf '\033[9A\r' >&2
            elif [ "$animate" = true ]; then
                printf '%s\033[K\n' "$line" >&2
            else
                printf '%s\n' "$line" >&2
            fi
        done <<'SLEEPY_FRAMES'
                   Z
               z
            z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---
                    Z
                z
             z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---
                     Z
                 z
              z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  _     _  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---

                  z
               z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  .     .  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---

                   z
                z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  o     o  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---
                 Z
             z
          z
   /\_____/\      .-~~~-.
  /         \_.-'        '.
 (  .     .  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---
                  Z
              z
           z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  _     _  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---
                   Z
               z
            z
   /\_____/\      .-"""-.
  /         \__.-'       '.
 (  -     -  )       __    )
= \    w    / =   .-'  )  /
   '(_)-(_)'-----(_____.-'
         sleepy-mcp
---
SLEEPY_FRAMES
    done
)
