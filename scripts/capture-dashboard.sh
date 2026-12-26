#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

# Captures the dashboard window for the README, in light and dark, by running
# a copy of the built app on a generated fixture
# (scripts/capture_scenarios.py --dashboard). Leaves the system appearance and
# the installed AgentBoard alone. Quiet: one summary line on success; on
# failure what failed plus the path to the full log.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
WORK_DIR="$ROOT_DIR/app/build/dashboard"
LOG="$WORK_DIR/capture-dashboard.log"
# The window's size in points, and the longest side of the saved images.
WIDTH=1100
HEIGHT=720
MAX_PIXELS=1600

usage() {
  cat <<USAGE
Usage: $0 [--binary PATH] [--out DIR] [--keep-full] [--verbose]

Runs a copy of the bare app binary once in light and once in dark on a
fixture built from app/Fixtures/snapshot.json (sessions on this Mac, a live
Mac mini and an offline Studio), opens the dashboard at ${WIDTH}x${HEIGHT} points with
one session selected, and saves the window as DIR/dashboard-light.png and
DIR/dashboard-dark.png, at most $MAX_PIXELS pixels wide.

  --binary PATH   the AgentBoard binary to run (default
                  app/.build/release/AgentBoard, from
                  scripts/build-app.sh --no-install)
  --out DIR       where the PNGs go (default app/build/dashboard/shots;
                  docs/images for the README's)
  --keep-full     also save each capture at full size, as
                  app/build/dashboard/dashboard-<light|dark>-full.png
  -v, --verbose   stream the full output (also: AGENTBOARD_VERBOSE=1)
  -h, --help      show this help

Needs Screen Recording and Accessibility permission for the terminal and a
Retina display. It may run beside the installed AgentBoard: it takes the focus
for a few seconds per capture (leave the Mac alone meanwhile) and shows a
second menu bar icon. The copy has a unique name, so a defaults domain of its
own, where light or dark is set through the app's own Appearance setting; a
temporary AGENTBOARD_HOME; and no hotkey. All of it is removed on exit.
Output is always written to $LOG.
USAGE
}

VERBOSE=0
case "${AGENTBOARD_VERBOSE:-}" in
  ''|0) ;;
  *) VERBOSE=1 ;;
esac
BINARY="$ROOT_DIR/app/.build/release/AgentBoard"
OUT_DIR="$WORK_DIR/shots"
KEEP_FULL=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    -v|--verbose) VERBOSE=1; shift ;;
    --binary) BINARY="${2:?--binary needs a path}"; shift 2 ;;
    --out) OUT_DIR="${2:?--out needs a directory}"; shift 2 ;;
    --keep-full) KEEP_FULL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 1 ;;
  esac
done

mkdir -p "$WORK_DIR/bin" "$WORK_DIR/tools"
: >"$LOG"

log() {
  printf '%s\n' "$*" >>"$LOG"
  if [[ "$VERBOSE" == 1 ]]; then printf '%s\n' "$*"; fi
}

fail() {
  log "FAILED: $*"
  echo "capture-dashboard: $*" >&2
  echo "full log: $LOG" >&2
  exit 1
}

if [[ "$(uname -s)" != Darwin ]]; then fail "macOS only"; fi
if [[ ! -x "$BINARY" ]]; then fail "no app binary at $BINARY (run scripts/build-app.sh --no-install)"; fi
PYTHON="$(command -v python3 || true)"
if [[ -z "$PYTHON" ]]; then fail "python3 not found"; fi
# Two runs would compete for the focus.
if pgrep -f "$WORK_DIR/bin/AgentBoardDashboard" >/dev/null 2>&1; then
  fail "another capture, or a copy it left behind, is running ($WORK_DIR/bin/AgentBoardDashboard*)"
fi

# A bundle-less binary's defaults domain is its name: it must be a new one,
# since cleanup deletes it.
NAME="AgentBoardDashboard$$"
DOMAINS_BEFORE="$(defaults domains | tr ',' '\n' | sed 's/^ *//')" || fail "could not list the defaults domains"
# Not a pipe into grep -q: it stops reading at the match, and under pipefail
# the writer's SIGPIPE would then turn that match into "no such domain".
if grep -qx "$NAME" <<<"$DOMAINS_BEFORE"; then
  fail "a defaults domain named $NAME already exists; run this again"
fi

TOOL="$WORK_DIR/tools/capture-tool"
if [[ ! -x "$TOOL" || "$SCRIPT_DIR/capture_tool.swift" -nt "$TOOL" ]]; then
  log "compiling $TOOL"
  swiftc -O "$SCRIPT_DIR/capture_tool.swift" -o "$TOOL" >>"$LOG" 2>&1 || fail "could not compile capture_tool.swift"
fi

APP="$WORK_DIR/bin/$NAME"
TEMP_ROOT=""
APP_PID=""

stop_app() {
  local i
  [[ -n "$APP_PID" ]] || return 0
  if kill "$APP_PID" 2>/dev/null; then
    for i in 1 2 3 4 5 6 7 8 9 10; do
      kill -0 "$APP_PID" 2>/dev/null || break
      /bin/sleep 0.3
    done
    kill -9 "$APP_PID" 2>/dev/null || true
  fi
  # Reaped here, so the shell prints no "Terminated" line.
  wait "$APP_PID" 2>/dev/null || true
  APP_PID=""
}

cleanup() {
  stop_app
  defaults delete "$NAME" >/dev/null 2>&1 || true
  rm -f "$HOME/Library/Preferences/$NAME.plist" "$APP"
  if [[ -n "$TEMP_ROOT" && -d "$TEMP_ROOT" ]]; then rm -rf "$TEMP_ROOT"; fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM

TEMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/agentboard-dashboard.XXXXXX")"
mkdir -p "$TEMP_ROOT/data"
cp "$BINARY" "$APP"
SELECTED="$("$PYTHON" "$SCRIPT_DIR/capture_scenarios.py" "$ROOT_DIR/app/Fixtures/snapshot.json" \
  "$TEMP_ROOT" --dashboard 2>>"$LOG")" || fail "could not generate the fixture"

# Sizes the copy's window and prints the size it got ("w h").
size_window() {
  osascript - "$APP_PID" "$WIDTH" "$HEIGHT" 2>>"$LOG" <<'APPLESCRIPT'
on run argv
  tell application "System Events"
    tell (first process whose unix id is ((item 1 of argv) as integer))
      set position of window 1 to {60, 60}
      set size of window 1 to {(item 2 of argv) as integer, (item 3 of argv) as integer}
      set {w, h} to size of window 1
    end tell
  end tell
  return "" & w & " " & h
end run
APPLESCRIPT
}

# From LaunchServices: System Events' `frontmost` is never true for an
# accessory app, even while it is the active one.
frontmost_pid() {
  { lsappinfo info -only pid "$(lsappinfo front)" 2>>"$LOG" || true; } \
    | sed -n 's/.*pid"* *= *\([0-9][0-9]*\).*/\1/p' | head -1
}

require_front() {
  local front
  front="$(frontmost_pid)"
  [[ "$front" == "$APP_PID" ]] \
    || fail "the app copy is not the frontmost app (pid ${front:-unknown} is): leave the Mac alone during the run and try again"
}

pixel_size() {
  sips -g pixelWidth -g pixelHeight "$1" 2>>"$LOG" | awk '/pixel/ { printf "%s%s", sep, $2; sep = "x" }'
}

# Fails unless the tool says the image is not one flat color (exit 1).
require_not_flat() {
  local rc=0
  "$TOOL" is-flat "$1" 2>>"$LOG" || rc=$?
  case "$rc" in
    1) ;;
    0) fail "the capture is a single flat color: give the terminal Screen Recording permission" ;;
    *) fail "could not check the capture for a blank image (is-flat exited $rc)" ;;
  esac
}

capture() {
  local look="$1" appearance="$2" full="$TEMP_ROOT/dashboard-$1-full.png" id="" size got
  defaults delete "$NAME" >/dev/null 2>&1 || true
  defaults write "$NAME" appearance -string "$appearance"
  defaults write "$NAME" showClosedAndMergedPRs -bool true
  log "== $look: copy $NAME, selecting $SELECTED"
  AGENTBOARD_HOME="$TEMP_ROOT/data" AGENTBOARD_FIXTURE_PATH="$TEMP_ROOT/readme-dashboard.json" \
    AGENTBOARD_NO_HOTKEY=1 AGENTBOARD_OPEN_AT_LAUNCH="dashboard:$SELECTED" "$APP" >>"$LOG" 2>&1 &
  APP_PID=$!
  for _ in $(seq 1 40); do
    kill -0 "$APP_PID" 2>/dev/null || fail "the app copy exited early"
    id="$("$TOOL" main-window "$APP_PID" 2>/dev/null || true)"
    [[ -n "$id" ]] && break
    /bin/sleep 0.25
  done
  [[ -n "$id" ]] || fail "the dashboard did not open (does the binary support AGENTBOARD_OPEN_AT_LAUNCH?)"
  size="$(size_window)" \
    || fail "System Events cannot size the window: give the terminal Accessibility permission"
  [[ "$size" == "$WIDTH $HEIGHT" ]] || fail "the window is ${size:-of unknown size}, not $WIDTH $HEIGHT: the screen is too small"
  # Let the list, the selection's scroll and the detail pane settle.
  /bin/sleep 2
  require_front
  screencapture -x -o -l "$id" "$full" >>"$LOG" 2>&1 \
    || fail "could not capture the window: give the terminal Screen Recording permission"
  require_front
  stop_app
  got="$(pixel_size "$full")"
  if [[ "$got" == "${WIDTH}x$HEIGHT" ]]; then fail "the capture is not at 2x: make a Retina display the main one"; fi
  [[ "$got" == "$((2 * WIDTH))x$((2 * HEIGHT))" ]] \
    || fail "the capture is ${got:-unreadable}, not $((2 * WIDTH))x$((2 * HEIGHT)): give the terminal Screen Recording permission"
  require_not_flat "$full"
  sips -Z "$MAX_PIXELS" "$full" --out "$TEMP_ROOT/dashboard-$look.png" >>"$LOG" 2>&1 \
    || fail "could not downscale the capture"
}

capture light Light
capture dark Dark

# Only now, so a failed run never leaves one new and one old image.
mkdir -p "$OUT_DIR"
mv "$TEMP_ROOT/dashboard-light.png" "$TEMP_ROOT/dashboard-dark.png" "$OUT_DIR/"
if [[ "$KEEP_FULL" == 1 ]]; then mv "$TEMP_ROOT"/dashboard-*-full.png "$WORK_DIR/"; fi
summary="captured dashboard-light.png and dashboard-dark.png in $OUT_DIR"
if [[ "$KEEP_FULL" == 1 ]]; then summary="$summary (full size in $WORK_DIR)"; fi
log "$summary"
if [[ "$VERBOSE" == 0 ]]; then echo "$summary"; fi
