#!/usr/bin/env bash
# Start x11vnc against the active Xvfb display used by MT5/Wine.
# The xvfb-run Xauthority path is temporary, so discover it from the Xvfb
# process instead of hard-coding a /tmp/xvfb-run.* path.
set -euo pipefail

DISPLAY_VALUE="${DISPLAY:-:99}"
DISPLAY_ID="${DISPLAY_VALUE%%.*}"
RFBPORT="${RFBPORT:-5901}"
PASSWD_FILE="${X11VNC_PASSWD:-${HOME}/.vnc/passwd}"
LOG_FILE="${X11VNC_LOG:-${HOME}/.vnc/x11vnc.log}"
AUTH_FILE="${XAUTHORITY:-}"

if ! command -v x11vnc >/dev/null 2>&1; then
    echo "x11vnc is not installed or not on PATH." >&2
    exit 1
fi
if [[ ! -r "$PASSWD_FILE" ]]; then
    echo "VNC password file not found/readable: $PASSWD_FILE" >&2
    echo "Create it with: x11vnc -storepasswd $PASSWD_FILE" >&2
    exit 1
fi

# If XAUTHORITY wasn't explicitly supplied, inspect running Xvfb command
# lines and pick the -auth file belonging to the requested display.
if [[ -z "$AUTH_FILE" ]]; then
    for cmdline in /proc/[0-9]*/cmdline; do
        [[ -r "$cmdline" ]] || continue
        args=()
        mapfile -d '' -t args < "$cmdline" 2>/dev/null || true
        ((${#args[@]} > 0)) || continue
        executable="${args[0]##*/}"
        [[ "$executable" == "Xvfb" ]] || continue

        found_display=0
        candidate_auth=""
        for ((i = 1; i < ${#args[@]}; i++)); do
            [[ "${args[i]}" == "$DISPLAY_ID" ]] && found_display=1
            if [[ "${args[i]}" == "-auth" ]] && ((i + 1 < ${#args[@]})); then
                candidate_auth="${args[i + 1]}"
            fi
        done
        if ((found_display)) && [[ -n "$candidate_auth" && -r "$candidate_auth" ]]; then
            AUTH_FILE="$candidate_auth"
            break
        fi
    done
fi

if [[ -z "$AUTH_FILE" || ! -r "$AUTH_FILE" ]]; then
    echo "Could not find a readable Xauthority file for display $DISPLAY_VALUE." >&2
    echo "If needed, run with: XAUTHORITY=/path/to/Xauthority $0" >&2
    exit 1
fi

mkdir -p "$(dirname "$LOG_FILE")"
echo "Starting x11vnc on display $DISPLAY_VALUE, localhost port $RFBPORT"
echo "Using Xauthority: $AUTH_FILE"
exec x11vnc \
    -display "$DISPLAY_VALUE" \
    -auth "$AUTH_FILE" \
    -localhost \
    -rfbport "$RFBPORT" \
    -rfbauth "$PASSWD_FILE" \
    -forever \
    -shared \
    -o "$LOG_FILE" \
    -bg
