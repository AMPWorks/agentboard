#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_DIR="$ROOT_DIR/app"
CORE_DIR="$ROOT_DIR/core"
BUILD_DIR="$APP_DIR/build"
APP_BUNDLE="$BUILD_DIR/AgentBoard.app"
PREFIX="$HOME/Applications"
BUNDLE_ID="io.github.agentboard"

# See install.sh's identical export for why.
export PYTHONDONTWRITEBYTECODE=1

NO_INSTALL=0
CLEAN=0
NO_WAIT=0
PREFIX_SET=0
# Quiet by default: step lines and tool output go to $BUILD_LOG only, and
# the terminal gets the SDK note (if any) plus one summary line, or the
# failing lines plus the log path. --verbose / AGENTBOARD_VERBOSE=1 shows
# everything as it runs. The log stays only when its path was printed or the
# run was interrupted.
VERBOSE=0
case "${AGENTBOARD_VERBOSE:-}" in
  ''|0) ;;
  *) VERBOSE=1 ;;
esac
BUILD_LOG="$BUILD_DIR/build-app.log"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-install)
      NO_INSTALL=1
      shift
      ;;
    --verbose)
      VERBOSE=1
      shift
      ;;
    --clean)
      CLEAN=1
      shift
      ;;
    --no-wait)
      NO_WAIT=1
      shift
      ;;
    --prefix)
      if [[ $# -lt 2 ]]; then
        echo "error: --prefix requires a directory argument" >&2
        exit 1
      fi
      PREFIX="$2"
      PREFIX_SET=1
      shift 2
      ;;
    *)
      echo "Unknown argument: $1" >&2
      echo "Usage: $0 [--no-install] [--prefix DIR] [--verbose]" >&2
      echo "       $0 --clean [--no-wait]   (remove app/.build and exit; the next build is a full one)" >&2
      exit 1
      ;;
  esac
done
INSTALL_DIR="$PREFIX"

RUN_LOG="$BUILD_LOG"

# -- Run helpers: one run's temp files, processes, lock and log --------------
# This section, down to its end marker, is identical in build-app.sh and
# swift-test.sh. Duplicated rather than shared so each works standalone; the
# tests compare the two. Each caller sets RUN_LOG first.
RUN_TMP_BASE=""      # where this run's private TMPDIR lives, once it may exist
USER_TEMP=""         # the per-user temp folder, once swift has been started
LINK_DIRS_BEFORE=""  # its TemporaryDirectory.* folders at that moment
LOG_STARTED=0        # 1 once RUN_LOG is this run's own
KEEP_LOG=0           # 1 once its path was printed, or the run was interrupted

# Runs a function or command in the background and returns its status.
# Polls until the command has ended, so that a signal trap runs within one
# sleep: bash 3.2 can miss a signal that arrives while `wait` starts, and
# would act on it only when that `wait` ends. Each sleep is a job as well:
# during a foreground one, bash 3.2 can lose a Ctrl-C altogether.
# The process group of its own keeps Ctrl-C away from the command: the trap
# must find the process tree whole to be able to stop it (see stop_run).
# fd 3 carries the command's stderr past the fork, where bash itself may
# print "child setpgid ... Operation not permitted", which means nothing.
run_waiting() {
  local rc=0 pid
  set -m
  { { set +m; "$@" 2>&3 3>&-; } </dev/null & } 3>&2 2>/dev/null
  set +m
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    /bin/sleep 0.2 </dev/null >/dev/null 2>&1 &
    wait "$!" || true
  done
  wait "$pid" || rc=$?
  return "$rc"
}

# Prints those of the pids in $1 that are alive, and all their descendants.
process_tree() {
  ps -axo pid=,ppid= | awk -v roots="$1" '
    BEGIN { n = split(roots, r, " "); for (i = 1; i <= n; i++) want[r[i]] = 1 }
    { parent[$1] = $2 }
    END {
      do {
        more = 0
        for (p in parent) if (!(p in want) && (parent[p] in want)) { want[p] = 1; more = 1 }
      } while (more)
      for (p in want) if (p in parent || NR == 0) print p
    }'
}

# Stops whatever this run still has going. Signalling swift alone is not
# enough: on SIGINT and SIGTERM alike SwiftPM exits and leaves its compilers,
# each in a process group of its own, running (seen with Swift 6.4). So
# freeze the tree until it no longer grows, then end all of it. What is left
# after 3-4 s (SECONDS counts whole ones) is killed, by the clock: on a loaded
# Mac each round takes longer. The time to give up counts from the first KILL,
# so that however long a round stalls, KILL is sent and has time to work.
stop_run() {
  local roots pids="" more p i start killed="" nl=$'\n'
  roots="$(jobs -p)"
  roots="${roots//$nl/ }"
  [[ -n "$roots" ]] || return 0
  for i in 1 2 3 4 5 6 7 8 9 10; do
    more=""
    for p in $(process_tree "$roots $pids"); do
      case " $pids " in *" $p "*) ;; *) more="$more $p" ;; esac
    done
    [[ -n "$more" ]] || break
    kill -STOP $more
    pids="$pids$more"
  done
  [[ -n "$pids" ]] || return 0
  kill -TERM $pids
  kill -CONT $pids
  start=$SECONDS
  while :; do
    more=""
    for p in $pids; do
      if kill -0 "$p"; then more="$more $p"; fi
    done
    [[ -n "$more" ]] || break
    if [[ -n "$killed" ]] && (( SECONDS - killed >= 5 )); then break; fi
    if (( SECONDS - start >= 4 )); then
      kill -KILL $more
      killed="${killed:-$SECONDS}"
    fi
    /bin/sleep 0.1
  done
  if [[ -z "$more" ]]; then wait; fi
}

# The EXIT trap. Keeps the exit status and never fails the run.
clean_up_run() {
  local rc=$? dir
  set +e
  trap '' INT TERM HUP
  stop_run 2>/dev/null
  clear_user_temp
  if [[ -n "$RUN_TMP_BASE" ]]; then
    for dir in "$RUN_TMP_BASE"/agentboard-swift."$$".*; do
      if [[ -d "$dir" && ! -L "$dir" && -O "$dir" ]]; then rm -rf -- "$dir"; fi
    done
  fi
  if [[ "$LOG_STARTED" -eq 1 && "$KEEP_LOG" -eq 0 ]]; then rm -f -- "$RUN_LOG"; fi
  exit "$rc"
}

# Tries once to take an exclusive flock on the open directory at fd $1.
# Returns 3 when another process has it, and anything else but 0 when it
# can't tell (not 1 for "busy": bash 3.2 may return that when perl is missing).
lock_fd() {
  /usr/bin/perl -e 'use Fcntl q(:flock); open(my $dir, q(<&=), $ARGV[0]) or exit 2;
    exit 0 if flock($dir, LOCK_EX | LOCK_NB);
    exit($!{EWOULDBLOCK} ? 3 : 2);' "$1" 2>/dev/null
}

# Takes the lock on app/ that only one build, test run or --clean may hold.
# It replaces SwiftPM's own, a file in $TMPDIR that runs with a private
# TMPDIR don't share, and also covers app/build. The lock is on the
# directory itself, so it leaves no file, and the kernel drops it when the
# last process holding fd 9 ends: swift inherits it, so a build that
# outlives a killed script still counts. With "nowait", returns 1 when the
# lock is busy. Otherwise it polls: a process blocked on the lock would
# outlive a killed script, holding its output and its place in the queue.
# See run_waiting for why the sleep is a job. Once the lock was seen busy, one
# attempt that can't tell (perl killed, or not started on a loaded Mac) must
# not start a second build: only 10 in a row, about 5 s, end the wait.
lock_app_dir() {
  local rc=0 failed=0
  if { exec 9<"$APP_DIR"; } 2>/dev/null; then
    lock_fd 9 || rc=$?
  else
    rc=2
  fi
  if [[ "$rc" -eq 3 ]]; then
    if [[ "${1:-}" == "nowait" ]]; then return 1; fi
    echo "waiting for another build or test run in app/ to finish" >&2
    while [[ "$rc" -ne 0 && "$failed" -lt 10 ]]; do
      /bin/sleep 0.5 </dev/null >/dev/null 2>&1 &
      wait "$!" || true
      rc=0
      lock_fd 9 || rc=$?
      if [[ "$rc" -eq 3 ]]; then failed=0; else failed=$((failed + 1)); fi
    done
  fi
  if [[ "$rc" -ne 0 ]]; then
    echo "note: could not lock app/; don't run another build or test run at the same time" >&2
  fi
  return 0
}

# Gives the run a private TMPDIR, removed by clean_up_run, and removes those
# of runs that were killed before they could. The name carries the pid, and
# fd 8 a lock on the folder that swift inherits: a killed run's build, maybe
# in another checkout, still uses its folder, which stays until it has ended.
make_run_tmpdir() {
  local base="${TMPDIR:-/tmp}" dir pid i
  RUN_TMP_BASE="$(cd -- "$base" 2>/dev/null && pwd)" || RUN_TMP_BASE=""
  if [[ -n "$RUN_TMP_BASE" ]]; then
    for dir in "$RUN_TMP_BASE"/agentboard-swift.*.*; do
      [[ -d "$dir" && ! -L "$dir" && -O "$dir" ]] || continue
      pid="${dir##*/agentboard-swift.}"
      pid="${pid%%.*}"
      case "$pid" in ''|*[!0-9]*|"$$") continue ;; esac
      if kill -0 "$pid" 2>/dev/null; then continue; fi
      # Several tries: a build that has just ended, which lock_app_dir may have
      # waited for, can drop its lock on app/ a moment before this one.
      for i in 1 2 3 4 5; do
        ( exec 8<"$dir" && lock_fd 8 && rm -rf -- "$dir" ) 2>/dev/null && break
        /bin/sleep 0.1
      done
    done
    dir="$(mktemp -d "$RUN_TMP_BASE/agentboard-swift.$$.XXXXXX" 2>/dev/null)" || dir=""
  fi
  if [[ -z "$RUN_TMP_BASE" || -z "$dir" ]]; then
    echo "error: could not create a temporary directory in $base" >&2
    exit 1
  fi
  if { exec 8<"$dir"; } 2>/dev/null; then lock_fd 8 || true; fi
  export TMPDIR="$dir"
}

# pick_fallback_sdkroot without the lock's fd: its watchdog may outlive the
# run by a second.
pick_sdkroot() {
  exec 9<&-
  pick_fallback_sdkroot
}

swift_in_app() {
  cd "$APP_DIR" || exit 1
  exec swift "$@"
}

# Runs swift in app/ with its output appended to RUN_LOG, and on the terminal
# too when $1 is 1. Returns swift's status.
run_swift() {
  local stream="$1" rc=0 user_temp tee_pid
  shift
  user_temp="$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null)" || user_temp=""
  user_temp="${user_temp%/}"
  if [[ -n "$user_temp" && -d "$user_temp" ]] && LINK_DIRS_BEFORE="$(link_dirs "$user_temp")"; then
    USER_TEMP="$user_temp"
  fi
  if [[ "$stream" -eq 1 ]]; then
    # A named pipe, not `| tee`: swift must stay a job of this shell.
    mkfifo "$TMPDIR/output"
    tee -a "$RUN_LOG" <"$TMPDIR/output" 8<&- 9<&- &
    tee_pid=$!
    run_waiting swift_in_app "$@" >"$TMPDIR/output" 2>&1 || rc=$?
    wait "$tee_pid" || true
  else
    run_waiting swift_in_app "$@" >>"$RUN_LOG" 2>&1 || rc=$?
  fi
  return "$rc"
}

# The folders SwiftPM and the Swift driver make for one step, in $1.
link_dirs() {
  /usr/bin/find "$1/" -maxdepth 1 -type d -name 'TemporaryDirectory.*' 2>/dev/null
}

# True while this user has a Swift build going (or ps can't tell). Tools an
# idle editor keeps don't count: swift-plugin-server, sourcekit-lsp and
# SourceKitService aren't listed, Xcode's build service only counts with
# children, and SKAgent's type checker not at all.
swift_build_running() {
  ps -axo uid=,pid=,ppid=,comm= 2>/dev/null | awk -v uid="$UID" '
    {
      pid = $2; user[pid] = $1; parent[pid] = $3; children[$3] = 1
      sub(/^ *[0-9]+ +[0-9]+ +[0-9]+ +/, "")
      sub(/.*\//, "")
      name[pid] = $0
    }
    END {
      if (NR == 0) exit 0
      for (pid in name) {
        if (user[pid] != uid) continue
        if (name[pid] ~ /^(SWB|XCB)BuildService$/ && (pid in children)) exit 0
        if (name[pid] == "swift-frontend" && name[parent[pid]] == "com.apple.dt.SKAgent") continue
        if (name[pid] ~ /^(swift-(build|run|test|package|sdk|driver|frontend)|swiftc|xcodebuild)$/) exit 0
      }
      exit 1
    }'
}

# Removes what the run left in the per-user temp folder, which the compiler
# and the link step use whatever TMPDIR says: AgentBoard's own macro
# expansions, and the link step's folder. Only the folder's age and content
# tell whose it is, so it goes only when it is new since swift started, holds
# nothing but an empty .keep-directory, and no Swift build is running.
clear_user_temp() {
  local dir keep new="" nl=$'\n'
  [[ -n "$USER_TEMP" ]] || return 0
  /usr/bin/find "$USER_TEMP/swift-generated-sources" -maxdepth 1 -type f \
    \( -name '@__swiftmacro_*10AgentBoard*.swift' -o -name '@__swiftmacro_*15AgentBoardTests*.swift' \) \
    -delete 2>/dev/null
  while IFS= read -r dir; do
    keep="$dir/.keep-directory"
    case "$nl$LINK_DIRS_BEFORE$nl" in *"$nl$dir$nl"*) continue ;; esac
    [[ -d "$dir" && ! -L "$dir" && -O "$dir" ]] || continue
    [[ -f "$keep" && ! -L "$keep" && ! -s "$keep" ]] || continue
    [[ "$(ls -A "$dir" 2>/dev/null)" == ".keep-directory" ]] || continue
    new="$new$dir$nl"
  done < <(link_dirs "$USER_TEMP")
  [[ -n "$new" ]] || return 0
  if swift_build_running; then
    if [[ "$VERBOSE" -eq 1 ]]; then
      echo "note: another Swift build is running; left ${new//$nl/ }" >&2
    fi
    return 0
  fi
  while IFS= read -r dir; do
    if [[ -n "$dir" ]]; then rm -f -- "$dir/.keep-directory" && rmdir "$dir"; fi
  done <<<"$new" 2>/dev/null
  return 0
}
# -- End of the run helpers --------------------------------------------------

trap clean_up_run EXIT
trap 'KEEP_LOG=1; exit 130' INT
trap 'KEEP_LOG=1; exit 143' TERM HUP

# --clean removes SwiftPM's build directory, which swift-test.sh shares, and
# builds nothing. Alone only: with a build option it could be taken for "a
# clean build". --no-wait (for install.sh) gives up when a build has the lock.
if [[ "$NO_WAIT" -eq 1 && "$CLEAN" -eq 0 ]]; then
  echo "error: --no-wait only goes with --clean" >&2
  exit 1
fi
if [[ "$CLEAN" -eq 1 ]]; then
  if [[ "$NO_INSTALL" -eq 1 || "$PREFIX_SET" -eq 1 ]]; then
    echo "error: --clean only removes app/.build; run it without --no-install/--prefix" >&2
    exit 1
  fi
  if [[ "$NO_WAIT" -eq 1 ]]; then
    lock_app_dir nowait || { echo "another build or test run is using app/.build" >&2; exit 1; }
  else
    lock_app_dir
  fi
  if [[ -e "$APP_DIR/.build" || -L "$APP_DIR/.build" ]]; then
    rm -rf -- "$APP_DIR/.build"
    echo "removed app/.build"
  else
    echo "app/.build: nothing to remove"
  fi
  exit 0
fi

# Identical to install.sh's _bundle_identifier_matches -- see its
# comment. Duplicated rather than shared so this script keeps working
# standalone.
_bundle_identifier_matches() {
  local bundle="$1" id
  id="$(defaults read "$bundle/Contents/Info" CFBundleIdentifier 2>/dev/null)" || return 1
  [[ "$id" == "$BUNDLE_ID" ]]
}

# Identical to install.sh's _app_bundle_refusal_reason -- see its
# comment. Duplicated rather than shared so this script keeps working
# standalone.
_app_bundle_refusal_reason() {
  local bundle="$1"
  if [[ -L "$bundle" ]]; then
    echo "$bundle exists and is a symlink, not a plain directory AgentBoard installed; refusing to touch it"
  elif [[ -e "$bundle" ]]; then
    if [[ -d "$bundle" ]]; then
      if ! _bundle_identifier_matches "$bundle"; then
        echo "$bundle exists and doesn't look like AgentBoard (CFBundleIdentifier isn't $BUNDLE_ID); refusing to touch it"
      fi
    else
      echo "$bundle exists and is a file, not a directory AgentBoard installed; refusing to touch it"
    fi
  fi
}

# Identical to swift-test.sh's _swiftui_macro_probe. Duplicated rather
# than shared so this script keeps working standalone.
#
# Typechecks a tiny SwiftUI view that uses @State and @AppStorage against
# SDK $1 (empty: the toolchain default), the same way `swift build` picks
# its SDK (SDKROOT). Some SDKs declare those property wrappers as macros
# from a SwiftUIMacros plugin that a given toolchain may not ship (seen
# with a Command Line Tools release whose default SDK is newer than its
# plugins). Returns 0 when the SDK works, 1 when it fails for that reason,
# and 2 when the check itself was inconclusive (timeout, no compiler, any
# other error), printing the reason on stdout -- so a broken module cache
# or a sandbox denial never passes for "this SDK lacks the plugin".
# Bounded by AGENTBOARD_SDK_PROBE_TIMEOUT whole seconds (default 60) with a
# bash 3.2 watchdog: /usr/bin/timeout doesn't exist on older macOS. Only
# the builtin kill is used, never a kill/pkill looked up on PATH.
_swiftui_macro_probe() {
  local sdk="$1" limit="${AGENTBOARD_SDK_PROBE_TIMEOUT:-60}" dir pid wpid rc=0 reason
  # The watchdog counts whole seconds: anything but a positive integer
  # without leading zeros (bash reads 08 as octal) means the default.
  case "$limit" in ''|*[!0-9]*|0*) limit=60 ;; esac
  dir="$(mktemp -d "${TMPDIR:-/tmp}/agentboard-sdk-probe.XXXXXX" 2>/dev/null)" || dir=""
  if [[ -z "$dir" || ! -d "$dir" ]]; then
    echo "could not create a temporary directory"
    return 2
  fi
  # No line may start with "}": the tests extract this function with sed.
  cat > "$dir/probe.swift" <<'SWIFT'
import SwiftUI
struct AgentBoardSDKProbe: View {
    @State private var count = 0
    @AppStorage("k") private var flag = false
    var body: some View { Text("\(count) \(flag)") } }
SWIFT
  if [[ -n "$sdk" ]]; then
    SDKROOT="$sdk" xcrun swiftc -typecheck "$dir/probe.swift" >"$dir/out" 2>&1 </dev/null &
  else
    env -u SDKROOT xcrun swiftc -typecheck "$dir/probe.swift" >"$dir/out" 2>&1 </dev/null &
  fi
  pid=$!
  # The watchdog ticks once a second and leaves as soon as the probe is
  # gone, so a watchdog killed below orphans at most one `sleep 1`. It
  # writes the timeout marker before killing the probe, so the probe's
  # exit can't be seen before the marker exists. Its output must not reach
  # the caller: a sleep holding a $(...) pipe open would stall the caller.
  ( i=0; while [[ "$i" -lt "$limit" ]]; do sleep 1; kill -0 "$pid" 2>/dev/null || exit 0; i=$((i + 1)); done; : > "$dir/timedout"; kill "$pid" 2>/dev/null ) >/dev/null 2>&1 &
  wpid=$!
  wait "$pid" 2>/dev/null || rc=$?
  kill "$wpid" 2>/dev/null
  wait "$wpid" 2>/dev/null || true
  if [[ "$rc" -eq 0 ]]; then
    rc=0
  elif [[ -f "$dir/timedout" ]]; then
    echo "timed out after ${limit}s"
    rc=2
  elif grep -Eq "SwiftUIMacros|external macro implementation type" "$dir/out" 2>/dev/null; then
    rc=1
  else
    reason="$(grep -m1 "error:" "$dir/out" 2>/dev/null | sed -e 's/^[[:space:]]*//' | cut -c1-200)" || reason=""
    [[ -n "$reason" ]] || reason="swiftc exited with status $rc"
    printf '%s\n' "$reason"
    rc=2
  fi
  case "$dir" in
    */agentboard-sdk-probe.*) rm -rf -- "$dir" ;;
  esac
  return "$rc"
}

# Identical to swift-test.sh's pick_fallback_sdkroot. Duplicated rather
# than shared so this script keeps working standalone.
#
# Prints the SDK `swift` should build with (empty: the toolchain default,
# so the caller leaves SDKROOT alone) and at most one note/warning line on
# stderr. Decides only by probing what is installed, never by OS or Swift
# version: AGENTBOARD_SDKROOT=default skips the check, AGENTBOARD_SDKROOT=DIR
# forces an SDK, a preset SDKROOT is respected; otherwise, when the default
# SDK fails _swiftui_macro_probe, the newest older MacOSX*.sdk next to it
# that passes is chosen. Returns non-zero only for a bad AGENTBOARD_SDKROOT.
pick_fallback_sdkroot() {
  local choice="${AGENTBOARD_SDKROOT:-}" tab nl default_path default_real default_ver sdk_dir
  local rc reason cand real ver base maj min pat dmaj dmin dpat list="" seen path shown
  tab="$(printf '\t')"
  nl=$'\n'
  if [[ "$choice" == "default" ]]; then
    return 0
  fi
  if [[ -n "$choice" ]]; then
    if [[ -d "$choice" ]]; then
      (cd -P -- "$choice" && pwd -P) || return 1
      return 0
    fi
    echo "error: AGENTBOARD_SDKROOT=$choice is not an SDK directory" >&2
    return 1
  fi
  if [[ -n "${SDKROOT:-}" ]]; then
    return 0
  fi
  default_path="$(xcrun --sdk macosx --show-sdk-path 2>/dev/null)" || default_path=""
  if [[ -z "$default_path" || ! -d "$default_path" ]]; then
    return 0
  fi
  rc=0
  reason="$(_swiftui_macro_probe "")" || rc=$?
  if [[ "$rc" -eq 0 ]]; then
    return 0
  fi
  if [[ "$rc" -ne 1 ]]; then
    echo "note: could not check the macOS SDK for SwiftUI macro support ($reason); using the default" >&2
    return 0
  fi
  default_real="$(cd -P -- "$default_path" && pwd -P)" || default_real="$default_path"
  sdk_dir="$(cd -P -- "$(dirname "$default_path")" && pwd -P)" || sdk_dir="$(dirname "$default_path")"
  default_ver="$(xcrun --sdk "$default_path" --show-sdk-version 2>/dev/null)" || default_ver=""
  if [[ -z "$default_ver" ]]; then
    base="$(basename "$default_real")"
    default_ver="${base#MacOSX}"
    default_ver="${default_ver%.sdk}"
  fi
  IFS=. read -r dmaj dmin dpat _ <<EOF
$default_ver
EOF
  case "$dmaj" in ''|*[!0-9]*) dmaj="" ;; esac
  case "$dmin" in ''|*[!0-9]*) dmin=0 ;; esac
  case "$dpat" in ''|*[!0-9]*) dpat=0 ;; esac
  seen="$nl"
  if [[ -n "$dmaj" ]]; then
    for cand in "$sdk_dir"/MacOSX*.sdk; do
      [[ -d "$cand" ]] || continue
      real="$(cd -P -- "$cand" && pwd -P)" || continue
      [[ "$real" != "$default_real" ]] || continue
      case "$seen" in *"$nl$real$nl"*) continue ;; esac
      seen="$seen$real$nl"
      ver="$(xcrun --sdk "$real" --show-sdk-version 2>/dev/null)" || ver=""
      if [[ -z "$ver" ]]; then
        base="$(basename "$real")"
        ver="${base#MacOSX}"
        ver="${ver%.sdk}"
      fi
      maj="" min="" pat=""
      IFS=. read -r maj min pat _ <<EOF
$ver
EOF
      case "$maj" in ''|*[!0-9]*) continue ;; esac
      case "$min" in ''|*[!0-9]*) min=0 ;; esac
      case "$pat" in ''|*[!0-9]*) pat=0 ;; esac
      if (( maj < dmaj || (maj == dmaj && (min < dmin || (min == dmin && pat < dpat))) )); then
        list="$list$maj$tab$min$tab$pat$tab$real$nl"
      fi
    done
  fi
  if [[ -n "$list" ]]; then
    while IFS="$tab" read -r maj min pat path; do
      [[ -n "$path" ]] || continue
      rc=0
      _swiftui_macro_probe "$path" >/dev/null </dev/null || rc=$?
      if [[ "$rc" -eq 0 ]]; then
        shown="$maj.$min"
        [[ "$pat" == "0" ]] || shown="$shown.$pat"
        echo "note: the default macOS SDK ($default_ver) can't expand SwiftUI macros with this toolchain; building with $(basename "$path") ($shown). Set AGENTBOARD_SDKROOT=default to skip this check." >&2
        printf '%s\n' "$path"
        return 0
      fi
    done < <(printf '%s' "$list" | sort -t "$tab" -k1,1nr -k2,2nr -k3,3nr)
  fi
  echo "warning: the default macOS SDK ($default_ver) can't expand SwiftUI macros and no older SDK in $sdk_dir can either; the build will likely fail (install Xcode, or set AGENTBOARD_SDKROOT to a working SDK)" >&2
  return 0
}

if ! command -v swift >/dev/null 2>&1; then
  echo "error: swift not found. Install Xcode or the Swift toolchain (e.g. Xcode Command Line Tools) and try again." >&2
  exit 1
fi

lock_app_dir
make_run_tmpdir
mkdir -p "$BUILD_DIR"
LOG_STARTED=1
: > "$BUILD_LOG"

# A step line: on the terminal only with --verbose, always in the log.
say() {
  if [[ "$VERBOSE" -eq 1 ]]; then
    printf '%s\n' "$*" | tee -a "$BUILD_LOG"
  else
    printf '%s\n' "$*" >>"$BUILD_LOG"
  fi
}

# Runs one step with its output in the log (on the terminal with
# --verbose). A quiet failure prints the log's tail and its path.
run_step() {
  if [[ "$VERBOSE" -eq 1 ]]; then
    "$@"
    return
  fi
  if ! "$@" >>"$BUILD_LOG" 2>&1; then
    echo "error: $1 failed:" >&2
    tail -n 20 "$BUILD_LOG" >&2
    KEEP_LOG=1
    echo "full log: $BUILD_LOG" >&2
    exit 1
  fi
}

# Pick the SDK before anything else is printed, so the note (if any) comes
# first. A no-op on a toolchain whose default SDK builds SwiftUI macros.
run_waiting pick_sdkroot >"$TMPDIR/sdkroot" || exit 1
SDK_CHOICE="$(cat "$TMPDIR/sdkroot")"
if [[ -n "$SDK_CHOICE" ]]; then
  export SDKROOT="$SDK_CHOICE"
  say "==> using SDKROOT=$SDK_CHOICE"
fi

# The bundled CLI's interpreter: accepted from install.sh (which already
# validated it) via AGENTBOARD_PYTHON3, so both the installed core/ copy
# and this bundled one are pinned to the exact same binary. Resolved the
# same way install.sh does when run standalone (e.g. `build-app.sh
# --no-install` directly, without going through install.sh first).
# Identical to install.sh's find_python3 -- see its comment. Duplicated
# rather than shared so this script keeps working standalone.
find_python3() {
  local candidate resolved
  if [[ -n "${AGENTBOARD_PYTHON3:-}" ]]; then
    if "$AGENTBOARD_PYTHON3" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      "$AGENTBOARD_PYTHON3" -c 'import sys; print(sys.executable)'
    fi
    return 0
  fi
  for candidate in python3 python3.14 python3.13 python3.12 python3.11; do
    command -v "$candidate" >/dev/null 2>&1 || continue
    "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null || continue
    resolved="$("$candidate" -c 'import sys; print(sys.executable)')"
    if [[ -n "$resolved" ]]; then
      printf '%s\n' "$resolved"
      return 0
    fi
  done
  return 0
}

PYTHON3_BIN="$(find_python3)"
if [[ -z "$PYTHON3_BIN" ]]; then
  echo "error: no python3 >= 3.11 found (tried AGENTBOARD_PYTHON3, python3, python3.11-3.14 on PATH)" >&2
  exit 1
fi
BAKED_AGENTBOARD_HOME="${AGENTBOARD_BAKED_HOME:-}"

# Same shebang/AGENTBOARD_HOME pinning as install.sh's install_core_copy --
# see its comment for why. Duplicated rather than shared so this script
# keeps working standalone.
pin_core_bin() {
  local file="$1" interpreter="$2" baked_home="$3"
  "$interpreter" - "$file" "$interpreter" "$baked_home" <<'PYEOF'
import sys

file_path, interpreter_path, baked_home = sys.argv[1], sys.argv[2], sys.argv[3]
with open(file_path, "r", encoding="utf-8") as fh:
    lines = fh.readlines()
lines[0] = f"#!{interpreter_path}\n"
if baked_home:
    for i, line in enumerate(lines):
        if line.startswith("_BAKED_AGENTBOARD_HOME = "):
            lines[i] = f"_BAKED_AGENTBOARD_HOME = {baked_home!r}\n"
            break
with open(file_path, "w", encoding="utf-8") as fh:
    fh.writelines(lines)
PYEOF
}

# Prints __version__ from core/agentboard/__init__.py, read as text (importing
# the package needs a new enough Python). With no such file, as when core/ is
# missing (warned about below), prints 0.0.0; fails when the file has no
# readable version.
read_core_version() {
  local file="$CORE_DIR/agentboard/__init__.py" version
  if [[ ! -f "$file" ]]; then
    echo "0.0.0"
    return 0
  fi
  version="$(sed -n 's/^__version__ = "\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\)"$/\1/p' "$file")"
  [[ -n "$version" ]] || return 1
  printf '%s\n' "$version"
}

# Prints the short commit this checkout is at, with -dirty when a tracked file
# is modified, or a file git neither tracks nor ignores is in app/Sources or
# core, which the build would ship. Prints nothing when git can't tell or
# ROOT_DIR is not itself the top of a checkout (a source zip, perhaps inside
# another repo). Call it in $(...): it unsets variables that would point git at
# another repo.
read_checkout_commit() {
  local top commit changes untracked
  unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE
  top="$(git -C "$ROOT_DIR" rev-parse --show-toplevel 2>/dev/null)" || return 0
  top="$(cd -P -- "$top" 2>/dev/null && pwd -P)" || return 0
  [[ "$(cd -P -- "$ROOT_DIR" && pwd -P)" == "$top" ]] || return 0
  commit="$(git -C "$ROOT_DIR" rev-parse --short HEAD 2>/dev/null)" || return 0
  changes="$(git --no-optional-locks -C "$ROOT_DIR" status --porcelain --untracked-files=no 2>/dev/null)" || return 0
  untracked="$(git --no-optional-locks -C "$ROOT_DIR" status --porcelain --untracked-files=normal -- app/Sources core 2>/dev/null)" || return 0
  changes+="$untracked"
  printf '%s\n' "$commit${changes:+-dirty}"
}

if ! CORE_VERSION="$(read_core_version)"; then
  echo "error: no __version__ = \"N.N.N\" line in $CORE_DIR/agentboard/__init__.py" >&2
  exit 1
fi
CHECKOUT_COMMIT="$(read_checkout_commit)"
COMMIT_ENTRY=""
if [[ -n "$CHECKOUT_COMMIT" ]]; then
  COMMIT_ENTRY="
    <key>AgentBoardCommit</key>
    <string>$CHECKOUT_COMMIT</string>"
fi

say "==> swift build -c release"
BUILD_RC=0
run_swift "$VERBOSE" build -c release || BUILD_RC=$?
if [[ "$BUILD_RC" -ne 0 ]]; then
  if [[ "$VERBOSE" -ne 1 ]]; then
    # The compiler colors its diagnostics even into a file: strip the
    # escapes, keep the error lines (not the caret-diagram copies), dedupe.
    ESC="$(printf '\033')"
    EXCERPT="$(sed "s/${ESC}\[[0-9;]*m//g" "$BUILD_LOG" | grep "error:" | grep -v '^[[:space:]]*|' \
      | cut -c1-300 | awk '!seen[$0]++' | head -n 20)" || EXCERPT=""
    if [[ -z "$EXCERPT" ]]; then
      EXCERPT="$(tail -n 20 "$BUILD_LOG")"
    fi
    printf '%s\n' "$EXCERPT" >&2
  fi
  KEEP_LOG=1
  echo "full log: $BUILD_LOG" >&2
  exit "$BUILD_RC"
fi

BIN_PATH="$APP_DIR/.build/release/AgentBoard"
if [[ ! -x "$BIN_PATH" ]]; then
  echo "error: built executable not found at $BIN_PATH" >&2
  exit 1
fi

say "==> assembling $APP_BUNDLE"
rm -rf "$APP_BUNDLE"
mkdir -p "$APP_BUNDLE/Contents/MacOS"
mkdir -p "$APP_BUNDLE/Contents/Resources/Fixtures"

run_step cp "$BIN_PATH" "$APP_BUNDLE/Contents/MacOS/AgentBoard"
run_step cp "$APP_DIR/Fixtures/snapshot.json" "$APP_BUNDLE/Contents/Resources/Fixtures/snapshot.json"
run_step cp "$APP_DIR/Resources/AppIcon.icns" "$APP_BUNDLE/Contents/Resources/AppIcon.icns"
run_step cp "$ROOT_DIR/LICENSE" "$APP_BUNDLE/Contents/Resources/LICENSE"
if [[ -f "$ROOT_DIR/NOTICE" ]]; then
  run_step cp "$ROOT_DIR/NOTICE" "$APP_BUNDLE/Contents/Resources/NOTICE"
fi

if [[ -d "$CORE_DIR/bin" && -d "$CORE_DIR/agentboard" ]]; then
  say "==> bundling core/ CLI into Resources/core"
  mkdir -p "$APP_BUNDLE/Contents/Resources/core"
  run_step cp -R "$CORE_DIR/bin" "$APP_BUNDLE/Contents/Resources/core/bin"
  run_step cp -R "$CORE_DIR/agentboard" "$APP_BUNDLE/Contents/Resources/core/agentboard"
  run_step find "$APP_BUNDLE/Contents/Resources/core" -name "__pycache__" -type d -exec rm -rf {} +
  chmod +x "$APP_BUNDLE/Contents/Resources/core/bin/agentboard"
  run_step pin_core_bin "$APP_BUNDLE/Contents/Resources/core/bin/agentboard" "$PYTHON3_BIN" "$BAKED_AGENTBOARD_HOME"
else
  echo "warning: $CORE_DIR/bin or $CORE_DIR/agentboard not found; shipping without a bundled CLI (app will fall back to \$PATH or the agentboardPath setting)" >&2
fi

cat > "$APP_BUNDLE/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>AgentBoard</string>
    <key>CFBundleDisplayName</key>
    <string>AgentBoard</string>
    <key>CFBundleIdentifier</key>
    <string>$BUNDLE_ID</string>
    <key>CFBundleVersion</key>
    <string>$CORE_VERSION</string>
    <key>CFBundleShortVersionString</key>
    <string>$CORE_VERSION</string>$COMMIT_ENTRY
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleExecutable</key>
    <string>AgentBoard</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>LSMinimumSystemVersion</key>
    <string>14.0</string>
    <key>LSUIElement</key>
    <true/>
    <key>NSSupportsAutomaticTermination</key>
    <false/>
    <key>NSSupportsSuddenTermination</key>
    <false/>
    <key>NSAppleEventsUsageDescription</key>
    <string>AgentBoard's CLI uses AppleScript (osascript) to focus the iTerm2 or Terminal tab running a selected Claude Code or Codex session.</string>
    <key>NSHumanReadableCopyright</key>
    <string>Copyright 2026 AMP Works, LLC. Licensed under the Apache License, Version 2.0.</string>
</dict>
</plist>
PLIST

say "==> ad-hoc codesign"
run_step codesign --force --deep --sign - "$APP_BUNDLE"

if [[ "$NO_INSTALL" -eq 1 ]]; then
  say "==> built $APP_BUNDLE (--no-install, skipped install)"
  if [[ "$VERBOSE" -ne 1 ]]; then
    echo "built ${APP_BUNDLE#"$ROOT_DIR"/}"
  fi
  exit 0
fi

TARGET_BUNDLE="$INSTALL_DIR/AgentBoard.app"

# Same bundle-ID check and not-a-real-directory refusal install.sh and
# uninstall.sh apply before replacing an existing bundle -- never
# overwrite (or delete) a same-named bundle that isn't actually ours, or
# anything at that path that isn't a plain directory.
APP_REFUSAL="$(_app_bundle_refusal_reason "$TARGET_BUNDLE")"
if [[ -n "$APP_REFUSAL" ]]; then
  echo "error: $APP_REFUSAL" >&2
  exit 1
fi

say "==> installing to $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"
rm -rf "$TARGET_BUNDLE"
run_step cp -R "$APP_BUNDLE" "$TARGET_BUNDLE"
say "==> installed $TARGET_BUNDLE"
if [[ "$VERBOSE" -ne 1 ]]; then
  echo "built and installed $TARGET_BUNDLE"
fi
