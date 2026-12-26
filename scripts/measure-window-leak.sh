#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

# Measures whether an open AgentBoard window builds up SwiftUI observation
# registrations: runs a copy of the built app on the sample fixture with one
# window open and counts them (heap) with the window in front, covered, and
# closed. Safe beside the installed AgentBoard: it only ever signals,
# inspects or closes the processes it started. Quiet: one summary line; on
# failure what failed plus the path to the full log.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
WORK_DIR="$ROOT_DIR/app/build/leak"
LOG="$WORK_DIR/measure-window-leak.log"
# What an idle Settings window may gain per phase. No other window has a
# default limit.
DEFAULT_SETTINGS_MAX_GROWTH=4
# capture-tool's backdrop exits by itself after 60 s; the phase and its
# count must fit in that.
MAX_SECONDS=40

usage() {
  cat <<USAGE
Usage: $0 [--binary PATH] [--window NAME] [--seconds N]
       [--max-growth N | --min-growth N] [--verbose]

Counts the app's live observation registrations with one window open: after
N seconds in front, after N more covered by another window, 5 s after
closing it and 10 s later, and prints how much each phase added.

  --binary PATH    the AgentBoard binary to run (default
                   app/.build/release/AgentBoard, from
                   scripts/build-app.sh --no-install)
  --window NAME    settings:<tab> (general, menuBar, notifications,
                   machines, advanced) or dashboard (default settings:machines)
  --seconds N      length of each open phase, 1 to $MAX_SECONDS (default 25)
  --max-growth N   fail if either open phase adds more than N, if closing
                   leaves more than were there, or if the closed window adds
                   any (default $DEFAULT_SETTINGS_MAX_GROWTH for a settings window; none for the dashboard,
                   which is then only reported)
  --min-growth N   fail only if both open phases add fewer than N: checks
                   that a build from before a fix reproduces the leak
  -v, --verbose    stream the full output (also: AGENTBOARD_VERBOSE=1)
  -h, --help       show this help

Needs Accessibility permission for the terminal. It takes the focus once and
shows a second menu bar icon for about a minute and a half; leave the
window alone meanwhile. The copy has a unique name (so a defaults domain of
its own), a temporary HOME and AGENTBOARD_HOME and no hotkey, all removed on
exit. Output is always written to $LOG, and the last run's heap summaries
sit next to it.
USAGE
}

die_usage() {
  echo "measure-window-leak: $*" >&2
  echo "see $0 --help" >&2
  exit 2
}

is_count() {
  [[ "$1" =~ ^[0-9]{1,6}$ ]]
}

VERBOSE=0
case "${AGENTBOARD_VERBOSE:-}" in
  ''|0) ;;
  *) VERBOSE=1 ;;
esac
BINARY="$ROOT_DIR/app/.build/release/AgentBoard"
WINDOW="settings:machines"
PHASE_SECONDS=25
MAX_GROWTH=""
MIN_GROWTH=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -v|--verbose) VERBOSE=1; shift ;;
    --binary) BINARY="${2:?--binary needs a path}"; shift 2 ;;
    --window) WINDOW="${2:?--window needs a name}"; shift 2 ;;
    --seconds) PHASE_SECONDS="${2:?--seconds needs a number}"; shift 2 ;;
    --max-growth) MAX_GROWTH="${2:?--max-growth needs a number}"; shift 2 ;;
    --min-growth) MIN_GROWTH="${2:?--min-growth needs a number}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) die_usage "unknown argument: $1" ;;
  esac
done
case "$WINDOW" in
  settings:general|settings:menuBar|settings:notifications|settings:machines|settings:advanced|dashboard) ;;
  *) die_usage "--window must be settings:<tab> or dashboard, not '$WINDOW'" ;;
esac
if ! is_count "$PHASE_SECONDS" || ((10#$PHASE_SECONDS < 1 || 10#$PHASE_SECONDS > MAX_SECONDS)); then
  die_usage "--seconds must be 1 to $MAX_SECONDS (the covering window lasts 60 s)"
fi
if [[ -n "$MAX_GROWTH" ]] && ! is_count "$MAX_GROWTH"; then die_usage "--max-growth must be a number"; fi
if [[ -n "$MIN_GROWTH" ]] && ! is_count "$MIN_GROWTH"; then die_usage "--min-growth must be a number"; fi
if [[ -n "$MAX_GROWTH" && -n "$MIN_GROWTH" ]]; then die_usage "pass --max-growth or --min-growth, not both"; fi
if [[ -z "$MAX_GROWTH" && -z "$MIN_GROWTH" && "$WINDOW" == settings:* ]]; then
  MAX_GROWTH="$DEFAULT_SETTINGS_MAX_GROWTH"
fi

mkdir -p "$WORK_DIR/bin" "$WORK_DIR/tools"
: >"$LOG"

log() {
  printf '%s\n' "$*" >>"$LOG"
  if [[ "$VERBOSE" == 1 ]]; then printf '%s\n' "$*"; fi
}

fail() {
  log "FAILED: $*"
  echo "measure-window-leak: $*" >&2
  echo "full log: $LOG" >&2
  exit 1
}

if [[ "$(uname -s)" != Darwin ]]; then fail "macOS only"; fi
if [[ ! -x "$BINARY" ]]; then fail "no app binary at $BINARY (run scripts/build-app.sh --no-install)"; fi
if ! command -v heap >/dev/null 2>&1; then fail "the heap tool is missing (install the Command Line Tools)"; fi
# Two runs would compete for the focus.
if pgrep -f "$WORK_DIR/bin/AgentBoardLeak" >/dev/null 2>&1; then
  fail "another measurement, or a copy it left behind, is running ($WORK_DIR/bin/AgentBoardLeak*)"
fi
if ! osascript -e 'tell application "System Events" to count windows of (first process whose frontmost is true)' >>"$LOG" 2>&1; then
  fail "System Events cannot read windows: give the terminal Accessibility permission"
fi

# The helper that covers the window (shared with capture-popover.sh).
TOOL="$WORK_DIR/tools/capture-tool"
if [[ ! -x "$TOOL" || "$SCRIPT_DIR/capture_tool.swift" -nt "$TOOL" ]]; then
  log "compiling $TOOL"
  swiftc -O "$SCRIPT_DIR/capture_tool.swift" -o "$TOOL" >>"$LOG" 2>&1 || fail "could not compile capture_tool.swift"
fi

# A unique executable name: a bundle-less binary's defaults domain is its name.
DOMAINS_BEFORE="$(defaults domains | tr ',' '\n' | sed 's/^ *//')"
NAME="AgentBoardLeak$$"
# Not a pipe into grep -q: it stops reading at the match, and under pipefail
# the writer's SIGPIPE would then turn that match into "no such domain".
while grep -qx "$NAME" <<<"$DOMAINS_BEFORE"; do NAME="AgentBoardLeak$$-$RANDOM"; done
APP="$WORK_DIR/bin/$NAME"
TEMP_ROOT=""
APP_PID=""
BACKDROP_PID=""

stop_pid() {
  local pid="$1" i
  [[ -n "$pid" ]] || return 0
  kill "$pid" 2>/dev/null || return 0
  for i in 1 2 3 4 5 6 7 8 9 10; do
    kill -0 "$pid" 2>/dev/null || return 0
    /bin/sleep 0.3
  done
  kill -9 "$pid" 2>/dev/null || true
}

cleanup() {
  stop_pid "$BACKDROP_PID"
  stop_pid "$APP_PID"
  # NAME was not a domain before this run.
  defaults delete "$NAME" >/dev/null 2>&1 || true
  rm -f "$HOME/Library/Preferences/$NAME.plist" "$APP"
  if [[ -n "$TEMP_ROOT" && -d "$TEMP_ROOT" ]]; then rm -rf "$TEMP_ROOT"; fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM

TEMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/agentboard-leak.XXXXXX")"
mkdir -p "$TEMP_ROOT/home" "$TEMP_ROOT/data"
# So Settings → Advanced shows its hook-errors.log row.
echo "sample line for measure-window-leak.sh" >"$TEMP_ROOT/data/hook-errors.log"
cp "$BINARY" "$APP"

require_app() {
  kill -0 "$APP_PID" 2>/dev/null || fail "the app copy exited early"
}

# Prints "x y w h" of the app copy's largest window, or nothing.
window_rect() {
  osascript - "$APP_PID" 2>>"$LOG" <<'APPLESCRIPT' || true
on run argv
  set best to ""
  set bestArea to 0
  tell application "System Events"
    set found to (every process whose unix id is ((item 1 of argv) as integer))
    if (count of found) is 0 then return ""
    repeat with w in windows of (item 1 of found)
      set {x, y} to position of w
      set {wide, high} to size of w
      if wide * high > bestArea then
        set bestArea to wide * high
        set best to "" & x & " " & y & " " & wide & " " & high
      end if
    end repeat
  end tell
  return best
end run
APPLESCRIPT
}

# From LaunchServices: System Events' `frontmost` is never true for an
# accessory app, even while it is the active one.
frontmost_pid() {
  { lsappinfo info -only pid "$(lsappinfo front)" 2>>"$LOG" || true; } \
    | sed -n 's/.*pid"* *= *\([0-9][0-9]*\).*/\1/p' | head -1
}

press_close() {
  osascript - "$APP_PID" >>"$LOG" 2>&1 <<'APPLESCRIPT'
on run argv
  tell application "System Events"
    tell (first process whose unix id is ((item 1 of argv) as integer))
      perform action "AXPress" of (first button of window 1 whose subrole is "AXCloseButton")
    end tell
  end tell
end run
APPLESCRIPT
}

# Sets COUNT to the live registrations: one observation tracking dictionary
# each. No such line counts as 0, except with the window just opened: every
# build has some then, so none means heap names them differently here and the
# run would measure nothing.
COUNT=0
count_trackings() {
  local phase="$1" out="$WORK_DIR/heap-$1.txt"
  require_app
  heap "$APP_PID" >"$out" 2>>"$LOG" || fail "heap could not read the app copy ($phase)"
  grep -q 'All zones' "$out" || fail "heap printed no summary ($phase): $out"
  COUNT="$(awk '/_DictionaryStorage<(Swift\.)?ObjectIdentifier, (Observation\.)?ObservationTracking\.Id>/ { n += $1 }
                END { print n + 0 }' "$out")"
  log "$(date '+%H:%M:%S') $phase: $COUNT"
  if [[ "$phase" == open && "$COUNT" == 0 ]]; then
    fail "heap lists no ObservationTracking.Id dictionaries for an open window, so nothing can be measured; this macOS may name them differently: $out"
  fi
}

log "binary $BINARY, window $WINDOW, $PHASE_SECONDS s per phase, copy $NAME"
env HOME="$TEMP_ROOT/home" AGENTBOARD_HOME="$TEMP_ROOT/data" \
  AGENTBOARD_FIXTURE_PATH="$ROOT_DIR/app/Fixtures/snapshot.json" \
  AGENTBOARD_NO_HOTKEY=1 AGENTBOARD_OPEN_AT_LAUNCH="$WINDOW" \
  "$APP" >>"$LOG" 2>&1 &
APP_PID=$!

rect=""
for _ in $(seq 1 40); do
  require_app
  rect="$(window_rect)"
  [[ -n "$rect" ]] && break
  /bin/sleep 0.25
done
[[ -n "$rect" ]] || fail "the $WINDOW window did not open (does the binary support AGENTBOARD_OPEN_AT_LAUNCH?)"
# Let the first layout and refreshes finish.
/bin/sleep 4

front="$(frontmost_pid)"
[[ "$front" == "$APP_PID" ]] || fail "the app copy is not the frontmost app (pid ${front:-unknown} is): leave the Mac alone during the run and try again"
count_trackings open; opened=$COUNT
/bin/sleep "$PHASE_SECONDS"
front="$(frontmost_pid)"
[[ "$front" == "$APP_PID" ]] || fail "the app copy lost the focus during the front phase (to pid ${front:-unknown}): leave the Mac alone during the run and try again"
count_trackings front; after_front=$COUNT

rect="$(window_rect)"
[[ -n "$rect" ]] || fail "the $WINDOW window is gone"
read -r x y w h <<<"$rect"
log "covering $rect"
: >"$TEMP_ROOT/backdrop.out"
"$TOOL" backdrop "$((x - 20))" "$((y - 20))" "$((w + 40))" "$((h + 40))" >"$TEMP_ROOT/backdrop.out" 2>>"$LOG" &
BACKDROP_PID=$!
for _ in $(seq 1 40); do
  grep -qx ready "$TEMP_ROOT/backdrop.out" && break
  /bin/sleep 0.25
done
cover="$("$TOOL" bounds "$BACKDROP_PID" 2>>"$LOG" || true)"
[[ -n "$cover" ]] || fail "the covering window did not come up"
read -r cx cy cw ch <<<"$cover"
if ((cx > x || cy > y || cx + cw < x + w || cy + ch < y + h)); then
  fail "the covering window ($cover) does not cover the whole window ($rect)"
fi
/bin/sleep "$PHASE_SECONDS"
count_trackings covered; after_covered=$COUNT
kill -0 "$BACKDROP_PID" 2>/dev/null || fail "the covering window went away during the covered phase"
stop_pid "$BACKDROP_PID"
BACKDROP_PID=""

press_close || fail "could not press the window's close button"
/bin/sleep 5
[[ -z "$(window_rect)" ]] || fail "the $WINDOW window is still open after pressing its close button"
count_trackings after-close; after_close=$COUNT
/bin/sleep 10
count_trackings closed; closed=$COUNT

front_growth=$((after_front - opened))
covered_growth=$((after_covered - after_front))
closed_growth=$((closed - after_close))
summary="$(printf '%s: front %+d, covered %+d, after close %d (was %d), closed %+d' \
  "$WINDOW" "$front_growth" "$covered_growth" "$after_close" "$after_covered" "$closed_growth")"

problems=()
if [[ -n "$MIN_GROWTH" ]]; then
  if ((front_growth < 10#$MIN_GROWTH && covered_growth < 10#$MIN_GROWTH)); then
    problems+=("neither open phase grew by $MIN_GROWTH")
  fi
elif [[ -n "$MAX_GROWTH" ]]; then
  if ((front_growth > 10#$MAX_GROWTH)); then problems+=("front grew by more than $MAX_GROWTH"); fi
  if ((covered_growth > 10#$MAX_GROWTH)); then problems+=("covered grew by more than $MAX_GROWTH"); fi
  if ((after_close > after_covered)); then problems+=("closing did not release"); fi
  if ((closed_growth > 0)); then problems+=("the closed window grew"); fi
fi
if ((${#problems[@]} > 0)); then
  reasons="$(printf '%s; ' "${problems[@]}")"
  fail "$summary: FAIL (${reasons%; })"
fi
verdict="PASS"
if [[ -z "$MIN_GROWTH" && -z "$MAX_GROWTH" ]]; then verdict="reported only"; fi
log "$summary: $verdict"
if [[ "$VERBOSE" == 0 ]]; then echo "$summary: $verdict"; fi
