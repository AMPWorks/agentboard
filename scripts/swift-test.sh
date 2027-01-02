#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

# Runs the app's Swift Testing suite (`swift test` in app/) with whatever
# flags this toolchain needs, quietly: one summary line on success; on
# failure the failing lines plus the path to the full log.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_DIR="$ROOT_DIR/app"
LOG_DIR="$APP_DIR/build"
TEST_LOG="$LOG_DIR/swift-test.log"

usage() {
  cat <<USAGE
Usage: $0 [--verbose] [-- <extra swift test args>]
       $0 --clean

Runs \`swift test\` in app/. Adds -Xswiftc -F/-Xlinker -rpath for the
Command Line Tools' Testing.framework and -plugin-path for their
TestingMacros plugin, each only when this toolchain has them where plain
\`swift test\` doesn't look, and builds against an older installed macOS SDK
when the default one can't expand SwiftUI macros with this toolchain.

  -v, --verbose   stream the full output (also: AGENTBOARD_VERBOSE=1)
  --clean         remove app/.build (shared with build-app.sh) and exit without
                  running tests; the next build is a full one
  -h, --help      show this help
  -- ARGS         passed to swift test as-is (e.g. -- --filter HelpTests)

A run that executes no Swift Testing test fails, whether Testing.framework
wasn't found or a --filter/--skip matched nothing. Only -- --list-tests
(or -l) skips that check; its output is printed as is.

A run that fails or is interrupted leaves its output in
$TEST_LOG; one that passes leaves no
log and no temp files. Runs in the same checkout wait for each other.

A run that leaves a new UserDefaults plist in ~/Library/Preferences
(agentboard.tests.*, agentboard-tests-*, PopoverSizingTests*, agentboard.render.*)
fails, naming the files (a failing run names them too): app tests must use
TestDefaults (in memory).

Env vars:
  AGENTBOARD_SDKROOT    default|<sdk dir>: skip the SwiftUI-macro SDK check, or force an SDK
  AGENTBOARD_VERBOSE    1: stream the full output
USAGE
}

VERBOSE=0
case "${AGENTBOARD_VERBOSE:-}" in
  ''|0) ;;
  *) VERBOSE=1 ;;
esac
CLEAN=0
extra=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    -v|--verbose)
      VERBOSE=1
      shift
      ;;
    --clean)
      CLEAN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    --)
      shift
      extra=("$@")
      break
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

RUN_LOG="$TEST_LOG"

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

# Identical in effect to build-app.sh's --clean -- see its comment.
if [[ "$CLEAN" -eq 1 ]]; then
  if [[ "${#extra[@]}" -gt 0 ]]; then
    echo "error: --clean only removes app/.build; run it without -- ARGS" >&2
    exit 1
  fi
  lock_app_dir
  if [[ -e "$APP_DIR/.build" || -L "$APP_DIR/.build" ]]; then
    rm -rf -- "$APP_DIR/.build"
    echo "removed app/.build"
  else
    echo "app/.build: nothing to remove"
  fi
  exit 0
fi

# Prints, sorted, the names of the files in ~/Library/Preferences that an
# app test run must never create: the UserDefaults suites tests once made
# with UserDefaults(suiteName:). Only reads the directory.
test_prefs_files() {
  local dir="$HOME/Library/Preferences"
  [[ -d "$dir" ]] || return 0
  ls -1 "$dir" 2>/dev/null \
    | grep -E '^(agentboard[.-]tests|PopoverSizingTests|agentboard\.render)' \
    | LC_ALL=C sort || true
}

# Identical to build-app.sh's _swiftui_macro_probe -- see its comment.
# Duplicated rather than shared so this script keeps working standalone.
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

# Identical to build-app.sh's pick_fallback_sdkroot -- see its comment.
# Duplicated rather than shared so this script keeps working standalone.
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

# Prints the extra `swift test` arguments this toolchain needs, one per
# line, deciding only by what exists on disk:
# - the Command Line Tools keep Testing.framework in their own
#   Library/Developer/Frameworks, which SwiftPM leaves off the search paths
#   (plain `swift test` then builds, runs zero tests and exits 0). With
#   Xcode selected that directory doesn't exist and nothing is added.
# - some toolchains keep the TestingMacros plugin in host/plugins/testing/
#   rather than host/plugins/, where the compiler looks by default. The
#   path is derived from the compiler's own location, so it is right for
#   the Command Line Tools, Xcode or a swift.org toolchain alike.
swift_test_flags() {
  local dev fw swiftc plugins
  dev="$(xcode-select -p 2>/dev/null)" || dev=""
  if [[ -n "$dev" && -d "$dev/Library/Developer/Frameworks/Testing.framework" ]]; then
    fw="$dev/Library/Developer/Frameworks"
    printf '%s\n' -Xswiftc -F -Xswiftc "$fw" -Xlinker -rpath -Xlinker "$fw"
  fi
  swiftc="$(xcrun --find swiftc 2>/dev/null)" || swiftc=""
  if [[ -n "$swiftc" ]]; then
    plugins="$(cd -P -- "$(dirname "$swiftc")/../lib/swift/host/plugins" 2>/dev/null && pwd -P)" || plugins=""
    if [[ -n "$plugins" && -f "$plugins/testing/libTestingMacros.dylib" && ! -f "$plugins/libTestingMacros.dylib" ]]; then
      printf '%s\n' -Xswiftc -plugin-path -Xswiftc "$plugins/testing"
    fi
  fi
  return 0
}

if ! command -v swift >/dev/null 2>&1; then
  echo "error: swift not found. Install Xcode or the Swift toolchain (e.g. Xcode Command Line Tools) and try again." >&2
  exit 1
fi

lock_app_dir
make_run_tmpdir

run_waiting pick_sdkroot >"$TMPDIR/sdkroot" || exit 1
SDK_CHOICE="$(cat "$TMPDIR/sdkroot")"
if [[ -n "$SDK_CHOICE" ]]; then
  export SDKROOT="$SDK_CHOICE"
fi

flags=()
while IFS= read -r line; do
  flags+=("$line")
done < <(swift_test_flags)

# --list-tests (-l) prints the list as its result, so it is never
# summarized or held to the zero-tests guard.
LISTING=0
for arg in ${extra[@]+"${extra[@]}"}; do
  if [[ "$arg" == "--list-tests" || "$arg" == "-l" ]]; then
    LISTING=1
  fi
done

PREFS_BEFORE="$(test_prefs_files)"
mkdir -p "$LOG_DIR"
LOG_STARTED=1
: >"$TEST_LOG"
STREAM=0
if [[ "$VERBOSE" -eq 1 || "$LISTING" -eq 1 ]]; then STREAM=1; fi
RC=0
run_swift "$STREAM" test ${flags[@]+"${flags[@]}"} ${extra[@]+"${extra[@]}"} || RC=$?

# Swift Testing may print ✔/✘ or private-use symbol glyphs and colors its
# output: strip the escapes and never match on the leading glyph.
ESC="$(printf '\033')"
plain_log() {
  sed "s/${ESC}\[[0-9;]*m//g" "$TEST_LOG"
}

# Checked after every run (pass or fail) except a listing, so leaks are
# reported while iterating on red tests too.
LEFT=""
if [[ "$LISTING" -ne 1 ]]; then
  LEFT="$(LC_ALL=C comm -13 <(printf '%s\n' "$PREFS_BEFORE") <(test_prefs_files) | grep -v '^$' | tr '\n' ' ')" || LEFT=""
fi
LEAK_MSG="error: the tests left UserDefaults files in ~/Library/Preferences (use TestDefaults, see docs/DEVELOPMENT.md): ${LEFT% }"

if [[ "$RC" -ne 0 ]]; then
  if [[ "$VERBOSE" -ne 1 && "$LISTING" -ne 1 ]]; then
    EXCERPT="$(plain_log | grep -E "error:|recorded an issue|failed after|Test .* failed" \
      | grep -v '^[[:space:]]*|' | awk '!seen[$0]++' | head -n 40)" || EXCERPT=""
    if [[ -z "$EXCERPT" ]]; then
      EXCERPT="$(plain_log | tail -n 40)"
    fi
    printf '%s\n' "$EXCERPT" >&2
  fi
  [[ -z "$LEFT" ]] || echo "$LEAK_MSG" >&2
  KEEP_LOG=1
  echo "full log: $TEST_LOG" >&2
  exit "$RC"
fi

if [[ "$LISTING" -eq 1 ]]; then
  exit 0
fi

if ! plain_log | grep -Eq "Test run with [1-9][0-9]* tests?"; then
  KEEP_LOG=1
  echo "error: swift test ran no Swift Testing tests (Testing.framework not found, or a --filter/--skip matched nothing?); full log: $TEST_LOG" >&2
  exit 1
fi

if [[ -n "$LEFT" ]]; then
  echo "$LEAK_MSG" >&2
  KEEP_LOG=1
  echo "full log: $TEST_LOG" >&2
  exit 1
fi

if [[ "$VERBOSE" -ne 1 ]]; then
  plain_log | grep -E "Test run with [0-9]+ tests? .*passed" | tail -n 1 || true
fi
