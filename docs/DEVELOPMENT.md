# Developing AgentBoard

For contributors: how the repository is laid out and how to run the tests. What AgentBoard does,
in full detail, is in [REFERENCE.md](REFERENCE.md); [README.md](../README.md) is the overview for
users.

- [Components](#components)
- [Testing](#testing)
- [Development log and agent guide](#development-log-and-agent-guide)

## Components

```
agentboard/
  core/                     Python 3 (stdlib only, >=3.11) — this is what most of
                             docs/REFERENCE.md documents.
    agentboard/             the package: db, hook, reconcile, backfill, links, cli
    bin/agentboard          executable CLI entry point
    tests/                  unittest suite — python3 -m unittest discover core/tests
  app/                      SwiftUI menu bar app (macOS 14+), built by scripts/build-app.sh
  scripts/                  install.sh, uninstall.sh, build-app.sh, swift-test.sh,
                             capture-popover.sh and capture-dashboard.sh
                             (+ capture_scenarios.py, capture_tool.swift),
                             measure-window-leak.sh
```

## Testing

```
python3 -m unittest discover core/tests
```

The suite needs Python `>= 3.11` too; if your `python3` is older, name one explicitly
(`python3.12 -m unittest discover core/tests`) -- under an old interpreter the test package
refuses to import with a message saying so, rather than failing every test the same way.

Every test runs behind a temporary `AGENTBOARD_HOME` and `HOME` (see `core/tests/helpers.py`) —
none of them ever read or write the real `~/Library/Application Support/AgentBoard`,
`~/.claude/settings.json`, or `~/.codex/hooks.json`. Tests that run `core/bin/agentboard` or the
scripts as a subprocess also put a `python3` stub on `PATH` that execs the suite's own
interpreter, so the shim's `#!/usr/bin/env python3` can't drift to a different one.

A run leaves no `agentboard-test-*` folder in `$TMPDIR`. `AgentBoardTestCase` gives each test a
folder named `agentboard-test-<pid>-<random>` and deletes it last; a delete that fails fails the
test.

- **No detached children.** The hook starts children that outlive it (`hook._spawn_detached`), and
  one started by a test would recreate the test's `AGENTBOARD_HOME` after the delete. So
  `AgentBoardTestCase` replaces that function: the argv goes to `self.detached_spawns` and nothing
  starts, unless the test mocks `subprocess.Popen` itself. The replacement doesn't reach a hook run
  as a subprocess: give such a test a payload that starts no child (no `Stop`/`SessionEnd` with a
  `transcript_path`, no daemon-origin Codex `SessionStart`/`UserPromptSubmit`).
- **The at-exit report.** When the run ends, a folder that exists again after its delete is printed
  as `agentboard-test folder came back: <path> (<test id>)`, removed, and the run exits 1 even if
  every test passed: that test left something running.
- **The sweep.** The first test of a run removes what interrupted runs left
  (`core/tests/tmp_sweep.py`): `agentboard-test-*` folders whose process is gone, any older than a
  day, and those without a pid in their name (the old naming) after an hour. Another run in
  progress keeps its folders.

`core/tests/test_copyright_headers.py` checks that every tracked `.py`, `.sh` and `.swift` file,
and every script with a `#!` line, carries the `SPDX-FileCopyrightText` and
`SPDX-License-Identifier` lines named in `.copyright.toml` within its first 30 lines, and that
every file matching its `annotate` globs (images, `.jsonl`) is listed in `REUSE.toml` (re-run
`copyright-audit.py apply` after adding one). Set
`AGENTBOARD_COPYRIGHT_AUDIT` to the path of the owner's `copyright-audit.py` to also run its full
`check` (stale headers, the managed `REUSE.toml` block, uncovered files); without it that test is
skipped. CI (`.github/workflows/reuse.yml`) runs `reuse lint` on every pull request and push to
`main`; it checks that every file has copyright and licence information, not the owner string.

The app has a Swift Testing target (`app/Tests/AgentBoardTests`; Swift Testing because the
Command Line Tools ship no XCTest). Run it with:

```
scripts/swift-test.sh                       # quiet: one summary line, or the failures + log path
scripts/swift-test.sh --verbose             # stream everything (or AGENTBOARD_VERBOSE=1)
scripts/swift-test.sh -- --filter HelpTests # anything after -- goes to swift test
```

The script runs `swift test` in `app/` and adds only what this toolchain needs, deciding by what
is on disk:

- **Testing.framework.** With only the Command Line Tools, SwiftPM leaves their
  Testing.framework off the search paths and plain `swift test` silently runs zero tests. When
  `$(xcode-select -p)/Library/Developer/Frameworks/Testing.framework` exists, the script passes
  that directory with `-Xswiftc -F` and `-Xlinker -rpath`. With Xcode selected the directory
  doesn't exist and nothing is added.
- **The TestingMacros plugin.** Some Command Line Tools releases keep it in
  `usr/lib/swift/host/plugins/testing/`, which the compiler doesn't search. When the plugin is
  there and not directly in `host/plugins/`, the script adds `-Xswiftc -plugin-path` for it,
  derived from the location of `xcrun --find swiftc`.
- **The macOS SDK.** The same SwiftUI-macro check as `build-app.sh` (see
  [Building the app](REFERENCE.md#building-the-app)): when the default SDK can't expand
  `@State`/`@AppStorage` with this toolchain, it builds against the newest older SDK that can,
  and prints one `note:` line on stderr.

A run that passes but executes no Swift Testing test counts as a failure, so a missing framework
(or a `--filter` that matches nothing) can't pass silently; only `-- --list-tests` (or `-l`)
skips that check. The full output of a run that fails or is interrupted stays in
`app/build/swift-test.log` (gitignored); a run that passes deletes it.

`scripts/swift-test.sh` and `scripts/build-app.sh` clean up after themselves, also when they fail or
are interrupted:

- Each run gets a private `TMPDIR` (`agentboard-swift.<pid>.*`) and deletes it at the end. After a
  `kill -9` a later run deletes it, in whichever checkout, once the build that was using it has
  ended: `swift` inherits a lock on the folder.
- The compiler's macro expansions and the link step ignore `TMPDIR` and write to the per-user temp
  folder (`getconf DARWIN_USER_TEMP_DIR`). The scripts delete AgentBoard's own files in
  `swift-generated-sources` there, and the empty `TemporaryDirectory.*` folder the link step leaves.
  Nothing in that folder's name says whose it is, so it stays while any other Swift build is
  running (`--verbose` says so), and so do those of a build whose script was killed with `kill -9`.
- App tests make temp files in `TestTemp.directory`, never in `FileManager`'s
  `temporaryDirectory` or `NSTemporaryDirectory()`, which ignore `TMPDIR` too.
- An interrupted script stops the whole build itself: SwiftPM leaves its compilers running when
  it gets a signal. A run waiting for the lock on `app/` (below) leaves nothing behind either, even
  after a `kill -9`.

Both scripts lock `app/`, so a second run in the same checkout prints a line and waits. SwiftPM's
own lock is a file in `$TMPDIR` and can't do that between private ones. A bare `swift build` or
`swift test` in `app/` takes no part in the lock and cleans nothing up.

What stays is the app in `app/build/`, a failed run's log, and SwiftPM's build directory
`app/.build`, which both scripts share and which grows to about 800 MB, because without it every
build is a full one (about a minute). `scripts/install.sh` removes it after installing the app, unless it gets
`--keep-build-cache`. Finish work that ends without an install with `scripts/swift-test.sh --clean`
(or `build-app.sh --clean`): it removes the directory and exits without building or testing, and
can't be combined with the build or test options. The capture and leak scripts below run the binary
in `app/.build`, so after an install they need `scripts/build-app.sh --no-install` first.

Without the script, on a Command Line Tools-only machine, the equivalent is:

```
cd app
F=/Library/Developer/CommandLineTools/Library/Developer/Frameworks
swift test -Xswiftc -F -Xswiftc $F -Xlinker -rpath -Xlinker $F
```

plus `-Xswiftc -plugin-path -Xswiftc /Library/Developer/CommandLineTools/usr/lib/swift/host/plugins/testing`
where the plugin sits in that subdirectory, and `SDKROOT=<an older SDK>` where the default SDK
can't expand SwiftUI macros.

### Continuous integration

`.github/workflows/tests.yml` runs both suites on every pull request and every push to `main`, in two
parallel jobs on GitHub's `macos-26` runners:

- `python` builds the app with `scripts/build-app.sh --no-install`, then runs the Python suite on
  Python 3.11, the oldest supported. The build comes first because some tests build the app
  under a time limit, which a cold build on a runner could exceed.
- `swift` runs `scripts/swift-test.sh`.

Both use the runner image's default Xcode. GitHub has no macOS 14 runner, so CI does not cover the
oldest macOS the app supports. When a job fails, its last step prints the full log of a failed app
build or Swift run, since the scripts themselves show only the errors.

A pull request from a fork runs its own code, so the workflow has a read-only token and no secrets, and
must stay on GitHub's runners and on `pull_request`, never `pull_request_target`. Actions are pinned
to a commit.

### Test isolation: UserDefaults

App tests take their defaults from `TestDefaults().defaults`
(`app/Tests/AgentBoardTests/TestDefaults.swift`), an in-memory `MemoryDefaults` that never
reaches a plist, the app's own domain or the global domain. Never use
`UserDefaults(suiteName:)` or `UserDefaults.standard` in a test: a real suite leaves a plist in
`~/Library/Preferences` on every run, even after `removePersistentDomain`.
`core/tests/test_app_test_defaults.py` fails on either in `app/Tests`, and on a test call to an
app API whose defaults parameter defaults to `.standard` that omits that argument or passes
`.standard`; `scripts/swift-test.sh` fails a run that adds an `agentboard.tests.*`, `agentboard-tests-*`, `PopoverSizingTests*` or
`agentboard.render.*` file there.

Test runs before this fix left such plists behind. To remove them once:

```
rm -f ~/Library/Preferences/agentboard.tests.appearance.*.plist \
  ~/Library/Preferences/PopoverSizingTests-*.plist \
  ~/Library/Preferences/agentboard.render.*.plist \
  ~/Library/Preferences/agentboard-tests-*.plist
killall cfprefsd
```

`killall cfprefsd` makes the preferences daemon drop its cached copies; it restarts on its own.

`app/Fixtures/` holds snapshots for running the app without the CLI:
`AGENTBOARD_FIXTURE_PATH=app/Fixtures/snapshot-needs-you.json app/.build/release/AgentBoard`
(one session needing you), `snapshot-quiet.json` (only done/snoozed), or `snapshot.json` (a bit of
everything; also what `AGENTBOARD_USE_FIXTURE=1` loads from the app bundle).

### Capturing the popover in many states

`scripts/capture-popover.sh` screenshots the popover once per scenario: empty, 1 to 40 sessions,
many needing you, all running, Done sessions behind a query, the Updates panel at each text size,
default, tall and auto-expand heights, full width, long titles and branches at 460 and 320 points,
every permission mode, the "Snapshot failed" banner, and `bright-backdrop` (a mixed board with
long paths, an offline Mac's faded rows and the usage footer over a plain white window), and
paired Macs: `machines` (grouped by machine, the default), `machines-flat` (the same board with
`groupPopoverByMachine` off), `machines-filtered` (the query `machine:mini`) and `machines-narrow`
(320 points, where the long Mac name's sub-header truncates), and `readme-machines` (a smaller
board for the README, with this Mac's, a live Mac's and an offline Mac's rows in view), each in
light and dark. It builds the
fixtures with `scripts/capture_scenarios.py` from `app/Fixtures/snapshot.json` (time-shifted to
now, so only fixture projects appear), runs the bare binary under a unique name with an empty
`AGENTBOARD_HOME`, sets each scenario's Settings in that binary's own defaults domain (light or
dark through the app's Appearance setting, never System Settings), clicks its menu bar icon and
captures just the panel window. It removes the defaults domain and data directory when done.

`scenarios.tsv` has five tab-separated columns: name, fixture, defaults, backdrop (`none`, or
`white` for a white window behind the panel; never empty, since the shell's tab-splitting read
collapses empty middle fields) and query (last). For a `white` scenario the script starts
`capture-tool backdrop X Y W H` (a borderless white window above normal windows and below the
panel, placed on the open panel's rect plus a margin, and gone after 60 s even if the run is
killed hard) after the click, then captures the panel's screen rect from `capture-tool bounds PID` with
`screencapture -R`, since a window-only capture (`-l`) leaves out what shows through.
`capture-tool luminance FILE` prints a PNG's mean relative luminance (0 to 1), a number to
compare a before/after pair by: over white, a dark popover should stay well under 0.15. On macOS
27 the system's MenuBarAgent hosts every status item, so the script finds the icon there by the
capture binary's name (and in the app's own menu bar 2 on older releases), and the click hovers
first so a menu bar that hides itself is shown.

```
scripts/build-app.sh --no-install
scripts/capture-popover.sh                     # PNGs in app/build/usability/shots/
scripts/capture-popover.sh --only 'long-text'  # a subset; --list prints the names
scripts/capture-popover.sh --binary OLD --out DIR   # e.g. a build of main, for before/after
```

It needs Screen Recording and Accessibility permission for the terminal, moves the pointer for
the click (and puts it back), and refuses to run while another AgentBoard is running. Quiet by
default (`--verbose` or `AGENTBOARD_VERBOSE=1` streams the log, `app/build/usability/capture-popover.log`).

### Capturing the dashboard

`scripts/capture-dashboard.sh` screenshots the dashboard window for the README, in light and dark:

```
scripts/build-app.sh --no-install
scripts/capture-dashboard.sh                    # PNGs in app/build/dashboard/shots/
scripts/capture-dashboard.sh --out docs/images  # replace the README's
scripts/capture-dashboard.sh --keep-full        # also the full-size captures, in app/build/dashboard/
```

The board is `readme_dashboard` in `scripts/capture_scenarios.py` (its `--dashboard` flag): the
sample's sessions, time-shifted to now, with one in Needs you on a live Mac mini and one in Review
on an offline Studio, so both kinds of remote row are in view. It is not a popover scenario, so
`capture-popover.sh` never shoots it. The script opens the window at launch with the session to
show selected (`AGENTBOARD_OPEN_AT_LAUNCH=dashboard:<session key>`), sizes it to 1100x720 points
and captures just that window at 2x, then scales it to 1600 px.

Unlike `capture-popover.sh` it clicks nothing, so it may run beside the installed AgentBoard. The
copy it runs has a unique name (so its own defaults domain, where light or dark is set through the
app's Appearance setting, never System Settings), a temporary `AGENTBOARD_HOME` and
`AGENTBOARD_NO_HOTKEY=1`; all of it is removed on exit. It needs Screen Recording and Accessibility
permission for the terminal and a Retina display, and takes the focus for a few seconds per
capture; it fails, leaving the old images alone, if the copy loses the focus or a capture comes out
blank or at the wrong size. Output goes to `app/build/dashboard/capture-dashboard.log`.

### Measuring whether an open window leaks

SwiftUI adds an observation registration on some re-renders of a window and keeps it until the
content leaves the view tree, so a window that re-renders while idle grows for as long as it is
open. `scripts/measure-window-leak.sh` runs the bare binary on `app/Fixtures/snapshot.json` with
one window open and counts those registrations with `heap`: when the window has settled, after
`--seconds` in front, after as long again covered by a white window (`capture-tool backdrop`), 5 s
after its close button is pressed, and 10 s later.

```
scripts/build-app.sh --no-install
scripts/measure-window-leak.sh                              # Settings → Machines
scripts/measure-window-leak.sh --window settings:advanced   # another tab
scripts/measure-window-leak.sh --window dashboard           # reported only, no limit
scripts/measure-window-leak.sh --binary OLD --min-growth 20 # a build from before a fix must grow
```

It prints one line, `settings:machines: front +A, covered +B, after close C (was D), closed +E`,
and PASS or FAIL. `--max-growth N` fails a run where either open phase adds more than N, closing
leaves more than were there, or the closed window adds any; a Settings window has a default limit.
`--min-growth N` instead fails only when both open phases add fewer than N, to prove that an old
build reproduces the leak: 20 is the calibrated value at the default 25 s, well under what the
leaking Settings window gained per phase. That build must already know the launch variables.
A run whose first count finds no registrations at all fails in every mode: an open window always
has some, so `heap` must be naming them differently.

It may run beside the installed AgentBoard: the copy has a unique name (so its own defaults
domain), a temporary `HOME` and `AGENTBOARD_HOME`, `AGENTBOARD_NO_HOTKEY=1` and
`AGENTBOARD_OPEN_AT_LAUNCH=<window>` ([launch variables](REFERENCE.md#building-the-app)), and
the script only signals, inspects or closes processes it started. It needs Accessibility
permission for the terminal, shows a second menu bar icon and takes the focus once, for about a
minute and a half; the run fails if the copy loses the focus during the front phase. The fixture
has no paired Macs in Settings → Machines, so paired-Mac heartbeats are covered by
`MachinesModelTests`, not by this script. Output goes to
`app/build/leak/measure-window-leak.log`, with each count's `heap` summary next to it.

### Regenerating the screenshots

The README's images live in `docs/images/`: `<name>-light.png` and `<name>-dark.png` for
`popover`, `machines`, `dashboard`, `session-row`, `settings` and `menu-bar-icon`. Each light/dark pair has
the same pixel size, the long side is at most 1600 px, and each file stays under 1 MB (aim for
400 KB). The README shows each pair with a `<picture>` element, the dark file as a
`prefers-color-scheme: dark` source and the light one as the fallback `<img>`, whose `width` is
half the pixel width so it stays sharp on Retina screens. `core/tests/test_docs_links.py` checks
that every image is referenced, is a PNG of at most 1 MB and has its twin.

Capture them from the fixture, never from a real board, so no real project, path, account or
token can appear:

1. Build the app (`scripts/build-app.sh --no-install`) and quit the installed AgentBoard (gear
   menu → Quit AgentBoard): both would register the ⌃⌥⌘A hotkey and show a menu bar icon.
2. The fixture's timestamps are fixed, so rows would read "2w ago". Write a copy shifted to now:

   ```
   python3.12 -I -c '
   import datetime as dt, json, re, sys, pathlib
   src, out = map(pathlib.Path, sys.argv[1:3]); text = src.read_text()
   p = lambda s: dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S")
   delta = dt.datetime.now(dt.UTC).replace(tzinfo=None, microsecond=0) - p(json.loads(text)["generated_at"][:19])
   out.write_text(re.sub(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z",
       lambda m: (p(m.group(1)) + delta).strftime("%Y-%m-%dT%H:%M:%S") + (m.group(2) or "") + "Z", text))
   ' app/Fixtures/snapshot.json "$TMPDIR/snapshot-now.json"
   ```

Scripts take most of them, with none of the steps below:

- `popover` and `machines`: `scripts/capture-popover.sh --only '^readme-popover'` (the panel without
  its shadow, at the README's width, with closed and merged PRs shown) and `--only '^readme-machines'`.
- `dashboard`: `scripts/capture-dashboard.sh --out docs/images`.
- `session-row`: the selected row, cropped from the full-size captures that
  `scripts/capture-dashboard.sh --keep-full` leaves in `app/build/dashboard/`
  (`sips --cropOffset 1058 394 -c 132 592 dashboard-light-full.png --out session-row-light.png`).

The steps below cover `settings` and `menu-bar-icon`.

3. Note the defaults domains (`defaults domains | tr ',' '\n' | sed 's/^ //' | sort`), then launch
   the bare binary against an empty data directory:
   `AGENTBOARD_HOME=$(mktemp -d) AGENTBOARD_FIXTURE_PATH="$TMPDIR/snapshot-now.json" app/.build/release/AgentBoard`.
   It has no bundle id, so its settings go to a defaults domain of its own, and fixture mode posts
   no notifications and runs no actions.
4. In its Settings leave General → Appearance on **System**, check that the Advanced → CLI & Data
   fields are empty, and go back to the General tab.
5. Take two passes, one with the Mac set to the **Light** appearance (System Settings, Appearance)
   and one set to **Dark**. In each, capture the Settings window (on its General tab, search field
   empty) with ⌘⇧4, then Space, then a click on the window, and the menu bar icon by the status
   item's own rect, so nothing needs cropping and both passes give the same size:

   ```
   eval "$(sed -n '/^icon_rect() {/,/^}/p' scripts/capture-popover.sh)"
   NAME=AgentBoard        # the running binary's file name
   screencapture -x -R "$(icon_rect | tr -d ' ')" menu-bar-icon-dark.png
   ```

   The icon should be red with a white 5 (`needs_you` + `interrupted`) and a smaller gray 3
   (`review`). Over a dark wallpaper the menu bar stays dark in Light too, and then so
   do the numbers' colors.
6. Downscale the Settings captures with `sips -Z 1600` or less, and name the files
   `<name>-light.png` / `<name>-dark.png`.
7. Look at every image, and OCR it (Vision's `VNRecognizeTextRequest`): every project, branch and
   title must come from the fixture (widget-service, billing-api, ...), with no other menu bar
   item, clock, window title, avatar or wallpaper.
8. Quit the fixture app, delete only the new defaults domain it created (never
   `io.github.agentboard` or any domain that existed before), remove the temporary data
   directory, restore your appearance setting and relaunch AgentBoard
   (`open ~/Applications/AgentBoard.app`).

### Changing the app icon

`app/Resources/AppIcon.icns` is a committed file that `build-app.sh` only copies. To change the
look, edit `scripts/make-app-icon.swift`, run `swift scripts/make-app-icon.swift` and commit both.
The script leaves out the 1x images for 16 and 32 pt: with them, macOS 27 shows a shrunken icon on a
gray plate at those sizes on a non-Retina display, though a Retina one looks fine. Without them it
scales a larger image down cleanly. Check the built app's icon as Finder shows it
(`NSWorkspace.shared.icon(forFile:)`), at 16 and 32 pt too, not only the drawing. Don't draw it with
SF Symbols: Apple's licence does not allow them in app icons. Another macOS version may encode the
same picture differently, so no test compares the file with the script's output.

## Development log and agent guide

- [`LOG.md`](../LOG.md) is the development log: a timestamped narrative of the decisions,
  milestones and trade-offs behind AgentBoard, oldest first. Every task appends its entry in
  the same PR as the work.
- [`CLAUDE.md`](../CLAUDE.md) is the guide for agents (and people) changing the code: commands,
  test isolation rules, architecture and conventions.
- [`REFERENCE.md`](REFERENCE.md) documents behavior: hooks, state rules, the snapshot fields,
  `config.json`, the CLI and diagnostics. A behavior change updates it.
