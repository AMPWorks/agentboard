# Development Log — AgentBoard

A timestamped narrative of how AgentBoard was designed and built. Forward chronological: oldest
at the top, newest appended at the bottom. Each entry captures substantive decisions, milestones,
trade-offs and discoveries. Routine implementation activity (file moves, typos, dependency
bumps) is out of scope; git carries that history.

Entries use ISO 8601 date-time headers to the second in UTC,
`## YYYY-MM-DD HH:MM:SS UTC — Subject`; several entries a day are allowed, each with its own
subject. Keep entries to a few
tight paragraphs of plain technical prose: state the decision, the rationale and the trade-off.
Keep entries generic: no logins, hosts, machine paths, session ids or figures measured on one
user's data. Each task appends its entry in the same PR as the work it describes. The entries before the
README restructure were reconstructed from the commits and pull requests they name.

---

## 2026-10-15 20:21:29 UTC — Initial design: hooks record, the CLI derives, the app displays

AgentBoard landed as one squashed import (`491c1f1`, PR #1): a stdlib-only Python CLI in
`core/`, a SwiftUI menu bar app with a dashboard window in `app/`, and `install.sh`,
`uninstall.sh` and `build-app.sh` in `scripts/`. SPEC.md is the design contract. Claude Code and
Codex run `agentboard hook` on every lifecycle event; the hook appends the event, upserts the
session, prints nothing to stdout (Claude Code folds `SessionStart` and `UserPromptSubmit` output
into the model's context), always exits 0 and logs failures to `hook-errors.log`, with a target
of under 50 ms. `agentboard snapshot` derives exactly one state per session in a fixed priority
order: `done`, `snoozed`, `needs_you`, `interrupted`, `review`, `running`, `unconcluded`.

The app never opens the database; it shells out to the CLI for everything, so the CLI is the one
place state is computed. Integrations are generic only (`agentboard link` and `status`, an inbox
folder, provider commands from `config.json`, `gh` PR detection), and everything specific to the
original developer's machine was replaced with generic values before the import. `snapshot`
never touches the network.

A clean-environment install on a Mac whose bare `python3` is 3.9 shaped the scripts: they pick
the first Python 3.11 or newer (`AGENTBOARD_PYTHON3`, `python3`, then `python3.14` down to
`python3.11`) instead of failing, and the package refuses to import under an older interpreter
with one clear message. The same pass made malformed inbox and provider data a skip rather than
a crash, made the Swift snapshot model default missing fields instead of rejecting the whole
snapshot, and made the app's CLI runner drain both pipes so JSON is never truncated.

## 2026-10-17 03:53:09 UTC — The menu bar icon takes the most urgent session's color

The menu bar glyph now shows the color of the most urgent session (`df63270`, PR #2): red for
`needs_you`, orange for `interrupted`, teal for a live `review`, green for `running`, amber for
closed or unconcluded work, otherwise the plain template icon. A session that newly needs you
flashes the icon at 1 Hz until it is acknowledged, per session, by opening the popover, focusing
the dashboard or a timeout policy; with Reduce motion on, a static exclamation badge replaces the
flash. Notifications and the flash read the same "newly needs you" diff, so they always agree.

SwiftUI hands a `MenuBarExtra` label to the status item as a template image, which drops the
color, so the glyph is rendered with `ImageRenderer` into a non-template `NSImage`. The colors are
resolved against the system light/dark setting rather than the app's own Appearance override,
because the menu bar ignores that override.

Discovery: with only the Command Line Tools installed, SwiftPM passes their frameworks directory
to the generated test runner as `-I` instead of `-F`, so plain `swift test` builds, runs zero
tests and exits 0. Target-level flags do not reach the runner, so the `-Xswiftc -F` and
`-Xlinker -rpath` flags go on the command line. The app's tests use Swift Testing, since the
Command Line Tools ship no XCTest.

## 2026-10-21 00:22:16 UTC — A capped diagnostic log

Until this change (`5e41bff`, PR #3) the only persistent log was `hook-errors.log`, and a session
click that focused the wrong terminal tab left no trace. `diag.py` now writes one `key=value`
line per event to `agentboard.log` and never raises. Every CLI subcommand logs its start, end and
errors, and each focus attempt logs a `cli.focus.begin` line before any AppleScript runs (so a
hang is visible) and an `outcome` afterwards. Free text passed with `--note`, `--text` or
`--title` is redacted, and argparse abbreviations are disabled so `--not` cannot slip past the
redaction as `--note`. Focus exit codes stay unchanged on purpose: the `open -a` fallback still
returns 0, and only the log tells it apart from a real match.

The log's disk use had to stay bounded. The file rotates before a write would push it past 2 MB,
replacing `agentboard.log.1`; there is never a `.2`, so the two files together hold about 4 MB at
most. Several processes write at once, so rotation takes a non-blocking `flock` and renames only
if the path still names the writer's inode, which keeps two racing rotations from overwriting a
good `.1` with a nearly empty file. The trade-off: a writer that loses the race appends to the
file being rotated, so `.1` can run a few lines over the cap. Where `flock` is unsupported,
rotation goes ahead without the lock. `snapshot` and `paths`, which the app polls, log at debug,
and the hook imports `diag` lazily to keep its fast path cheap.

## 2026-10-21 03:20:58 UTC — One search grammar for the popover and the dashboard

The popover gets a filter field and the dashboard search covers every text field in the snapshot
(`97303cf`, PR #4). Both use one matcher, `SessionSearch`, so a query means the same thing in
each: whitespace-separated terms must all match, double quotes keep a phrase together, matching
ignores case and diacritics, and qualifiers (`repo:`, `path:`, `branch:`, `tool:`, `state:`,
`pr:`, `link:`) narrow a term. An unknown qualifier stays plain text, and plain terms do not
search link URLs. The menu bar icon and the flash still read every session, whatever the query,
and the dashboard's sidebar badges count what the filters keep so the badges and the list agree.

Escape and ⌘F are handled by one local key monitor scoped to the popover's window instead of
`.onKeyPress`, because the text field's editor sees Escape before SwiftUI does.

## 2026-10-21 18:09:39 UTC — Retained notes and the Updates feed

Sessions that run unattended scroll their important messages away under the next tick
(`1fbd44f`, PR #5). AgentBoard now keeps the ones worth reading as durable notes, shown as
Updates in the popover and the session detail until dismissed. Migration 5 adds a `notes` table
whose partial unique index covers only open notes, so only open notes deduplicate; a repeat
bumps a count instead of adding a row, and a note's fingerprint ignores timestamps, clock times
and tick counts. The classifier rules were ported unchanged from an earlier terminal-only
prototype rather than rewritten.

A marker line (`USER_ACTION:` by default, configurable as `note_markers`) makes a `needs_you`
note in any turn; `update` and `error` notes come only from unattended turns, judged from the
newest parent prompt against `note_unattended_prefixes`. An open `needs_you` note raises its
session to `needs_you` until a newer parent prompt releases it or it is dismissed. The hook
classifies each parent `Stop` inside the same transaction under a savepoint, so a classifier
failure rolls back only the note and never drops the event, and it imports the classifier lazily
to stay under its 50 ms budget. The corpus fixture that pins the rules is anonymized text in the
format loop sessions print, not a copy of real data.

## 2026-10-22 21:00:53 UTC — Quieting loop noise in Updates

On real data the Updates feed was mostly loop noise ("Nothing changed this tick", status lines
restating what was waiting) and pushed every session out of the popover, and Clear all dismissed
only the notes the popover listed (`62750bd`, PR #6). Idle wording and waiting restatements are
now quiet. The rule matches the lead sentence rather than only a line that ends in the phrase,
because real messages are often one paragraph.

A PR or issue reference the session already mentioned is no longer a milestone by itself, while
hard events (merged, opened, filed, failed, CI red) still count every time. The old milestone list
was split so that only "ready for review", "blocked" and "in Pending" are status words; without
the split, a loop restating that a PR is ready for review would have been kept on every tick.
Seen references are checked only against the same session's notes, and a rebuild uses only the
notes that came before each replayed event, so a later dismissed note cannot make an earlier
first mention look like a repeat.

The popover's Updates section lists every `needs_you` note but at most 3 other rows, and a
session with several update or error notes gets one grouped row. With an empty search, Clear all
now dismisses every open note; with a search it becomes Clear matching. The snapshot always lists
an older open `needs_you` note beyond the 20-per-session cap, so a request can never fall off the
list behind a loop's updates.

## 2026-10-24 07:08:06 UTC — Session lifecycle: clean exits, owned PRs, actionable Review

This change (`a4d86f8`, PR #7) makes a session's state and row mean something you can act on.
Links now record a PR's head branch, close time, reporter, creation time and first human response
(migration 6). A merged or closed PR retires a session only while the session is still on that
PR's branch and nothing was prompted after the merge, and nothing on main, master or develop ever
counts, so a merged PR on an old branch cannot hide a session that moved on. A clean exit goes to
`done` unless the session's own PR awaits you, a `needs_you` note is open or todos are left open.

A PR is the session's own if the session reported it, or if `gh` found it on the session's branch
created during the session; only an owned, open, unanswered PR keeps a session in Review.
Responses ignore bots, the PR's author and any login in the optional `automation_logins` key,
and the active `gh` login is excluded only as the PR's author, so a user who reviews PRs that
sessions open under a separate token clears them by reviewing. `snapshot` cannot ask `gh` who is
logged in, so a `links.self_authored` column records the one-account case for its wording. Every
Review row now carries a reason: an awaiting PR, an update note's headline, or "Your turn".

Reading the branch: one `git branch --show-current` call costs most of the hook's 50 ms budget,
so the hook reads the branch from the repository's `HEAD` file (following a worktree's `gitdir:`
file) and runs git only when that fails. Titles follow the work: `refresh-links` retitles a
session after 5 new prompts or a branch change by running the local `claude` CLI with Haiku.
The retitle runs with `AGENTBOARD_HOOK_SKIP=1` and `--no-session-persistence` so its own session
never shows up on the board, and since its stdin is untrusted text from other sessions, the
default command also passes `--tools ""` and `--strict-mcp-config`.

## 2026-10-24 07:10:01 UTC — An in-app help guide, kept in step by tests

The app gains a gear menu (Settings, AgentBoard Help, the log, Quit), a Help window with 12
searchable topics written as Swift data in `HelpContent.swift`, contextual ? buttons, and a
tooltip on every control (`4633640`, PR #8). It was stacked on the lifecycle PR so the guide could
document its states and config keys.

The guide is kept honest by tests rather than by review. `config_keys.py` registers every
`config.json` key core reads, and `test_help_coverage.py` scans core with `ast` for config
lookups (with a floor of the keys known today and a check for stale entries), then requires every
key in the guide and in the README's configuration table (now in the reference), every CLI
subcommand and long option
in the guide, and every UserDefaults key in `SettingsKeys.all` or marked `// not-a-setting:`.
`test_app_tooltips.py` is a heuristic lint that flags a control without `.help(`, with a
`// no-tooltip: <reason>` escape hatch.

## 2026-10-24 19:22:51 UTC — State accuracy and an incremental backfill

The first of two PRs from the 2026-10-24 review (`49c9d20`, PR #9). A finished turn now
survives background subagents, compaction and other kept events, and keeps its `last_event_at`.
A parent `Stop` records the background tasks still in flight and the session's crons, so a live
session waiting on background work reads Running, "Waiting on N background task(s)", and a cron
tick reads as unattended. Claude Code's `~/.claude/sessions/<pid>.json` status breaks the ties
the hooks leave open (`idle` reads as a finished turn, `busy` as running); an entry whose pid
differs from the session's known pid is ignored, because a file left by a crashed earlier process
says nothing about the current one.

Migration 7 adds `prompt_kind`. Injected prompts (task notifications, other agents' and
sessions' messages, configurable as `prompt_injected_prefixes`) still count as activity but no
longer reopen a done session, release a `needs_you` note, make a loop turn attended or count
toward retitling. The migration marks recorded prompts with a case-sensitive `GLOB` rather than
`LIKE`, so it marks the same rows as Python's `str.startswith`. `StopFailure` now reads the
documented error fields and records an `error` note.

The per-`Stop` todo scan resumes from a stored byte offset instead of re-reading the whole
transcript, and backfill parses transcripts with no transaction open, then writes each session
in its own short transaction, so hooks are never starved by a long backfill.

## 2026-10-24 19:23:36 UTC — Retention, an error banner and a version-aware Codex hooks flag

The second PR from the review (`926b889`, PR #10). `prune --auto` runs from the app after its
launch backfill and every 6 hours, gated by the CLI to one real run a day. It deletes sessions
idle longer than `prune_days` (default 90) but never one with an open `needs_you` note, a PR
awaiting you, an active snooze or a live process, and it compacts tool-use and subagent events
older than `compact_days` (default 7), since nothing reads them once the turn is over. `0` now
means never for both windows, a deliberate behavior change: `--days 0` used to delete every
session.

The popover and dashboard show a one-line banner only when something is wrong: the snapshot
failed, the CLI has been busy for over 30 seconds, or an action failed. Staleness counts only a
refresh that is actually in flight, so sleep and wake never trip it, and the banner never feeds
the menu bar icon.

Codex 0.124 and newer run hooks by default, so the install reminder reads `codex --version` (2 s
timeout) and warns only on `hooks = false`, an older Codex or an unknown version.
`enable-codex-hooks` changes nothing on a new Codex, and it refuses while the deprecated
`codex_hooks = false` is set, since the Codex docs do not say which key wins when both are set
and the patcher only ever adds lines. The tests that depend on
these messages put a `codex` stub on `PATH`, so they do not depend on the machine's Codex.

## 2026-10-27 03:31:12 UTC — Turn-finish notifications with click-to-focus

An opt-in setting, off by default, posts a notification when an attended session finishes its
turn (`32d73c0`, PR #11). The snapshot gains `turn_finished_at`, `turn_prompt_kind`,
`background_tasks` and `turn_ends_background_wait`, computed without reading `last_event`, so one
finished turn is one stable value that an idle reminder or a registry flap cannot change. A pure
`TurnFinishDetector`, primed on launch, considers each turn once; loop and cron turns stay
silent, and a `Stop` that listed background work stays silent until the turn that reports it
back. A turn that ends in `needs_you` notifies only through the needs-you toggle.

Replying in the session, or ending it, removes its delivered notification, and a newer turn
replaces it instead of stacking. Clicking either kind of notification focuses the session's
terminal and falls back to the dashboard with the session selected; a click that launches the app
is held until the first snapshot loads. One deliberate deviation from the plan: a running row that
already carries a finished time (a registry flap) waits to settle before its turn is recorded,
because recording it at once would silence the notification when the flap is the first thing
seen.

## 2026-10-27 04:50:13 UTC — Plan usage, model and context for any agent

Plan usage is a list of sources, not one built-in (`2daf70b`, PR #12): Claude Code's local
`rate-limits.json` cache, Codex's rate limits read from its session files, and a
`usage/<source>.json` file any tool can keep. Windows are labelled from the data, so nothing about
a plan, a billing model or a window name is built in; nothing is shown when no source exists, and
stale or already-reset numbers drop out. Claude Code's cache is undocumented, so it is read as a
best-effort cache with every field validated. `snapshot` still never touches the network.

Each session carries its model and context size (migration 8), from hooks, transcripts, Codex
rollouts, `agentboard status --model/--context-tokens` or inbox drops. The freshest measurement
wins, compared as parsed datetimes because the sources stamp at microsecond and millisecond
precision, and a value is never cleared except by a compaction that reports no size. The Codex
parser was grounded in the Codex source, which shows that `input_tokens` already includes cached
input. The context window's size is not known, so the row tag shows tokens, not a percentage.
Malformed usage or inbox files and absurd times or sizes are ignored instead of failing a
snapshot.

## 2026-10-29 04:04:41 UTC — The newer Claude Code hook events, and why some stay unregistered

Claude Code had started firing events AgentBoard did not listen to (`3457ed4`, PR #13). It now
registers `PreCompact`, `PostCompact`, `CwdChanged`, `Elicitation`, `ElicitationResult`,
`PermissionDenied` and `PostModelSwitch`. A `/compact`, a `cd` or another local-only command at an
idle prompt keeps a finished turn; a parent `CwdChanged` re-reads the branch at once; an MCP
elicitation is `needs_you` with the server's name, and its link and answer are never stored;
`PermissionDenied` is recorded as activity; `PostModelSwitch` updates the model without changing
state. Migration 9 stores each parent event's `permission_mode`, shown as a small tag on live rows.

Some events are deliberately not registered, and the reference names them so nobody adds them by
hand later. A registered `WorktreeCreate` hook replaces Claude Code's own `git worktree` step and
must print the new worktree's path; AgentBoard's hook prints nothing, so registering it would
break `claude --worktree`, `EnterWorktree` and worktree-isolated subagents, and `CwdChanged`
already covers the move. `TaskCreated` and `TaskCompleted` would cost one synchronous hook per
task for a delta the transcript re-parse at every `Stop` already recomputes.

## 2026-10-29 06:24:41 UTC — Closed and merged PRs hidden from session rows by default

Session rows kept a PR button for every PR whatever its state, so long-lived sessions showed
buttons for PRs merged days before (`164c71f`, PR #15). Rows now show only PRs that are not merged
or closed, a PR awaiting your review is never hidden, and the filter runs before the cap of three
so the "+N" counts only what would be shown. Settings → General → Show closed and merged PRs
brings them back. The change is display-only: the detail view, the context menu and search still
list every link, and session states are computed in core and do not change. Two days earlier a
direct fix (`9d1ebb3`) had made the buttons read `#N` even when a link's ref includes the repo.

## 2026-10-29 06:25:26 UTC — Async status-only hooks and stale-event handling

Every Claude Code event ran `agentboard hook` synchronously with a 5 s timeout, so a hook stalled
on the sqlite lock could hold up a tool call for up to 5 s (`a383084`, PR #16). The high-frequency
mid-turn events now run async: `PreToolUse`, `PostToolUse`, `PostToolUseFailure`,
`SubagentStart` and `SubagentStop` for Claude Code, and the four of those Codex has. The rest stay
synchronous: turn boundaries are ordered by event id, so their hooks must commit in firing order;
`claude -p` and Codex cancel background hooks at teardown, which would lose a `Stop` or
`SessionEnd`; and `UserPromptSubmit` stays synchronous by decision.

Async hooks can commit out of order, so the shim stamps each event with its process start time
before any import. An async event that commits after a newer settled state is still recorded but
cannot change the session's state, times or counts. Two narrow exceptions trade precision for
responsiveness: a stale `SubagentStop` within 1 s of the settled state still lowers the
background-task count, and a parent `PreToolUse` within 1 s after a needs-you state keeps the row
in Needs you, since it is the same tool call. The latter assumes Codex fires `PreToolUse` before
its permission request, which is untested against a real Codex. `install-hooks` rewrites existing
entries in place with byte-identical commands and warns that Codex needs the changed hooks trusted
again in `/hooks`.

## 2026-10-29 08:15:08 UTC — README for new users, the reference in docs/, and this log

The README had grown into a 1,154-line maintainer reference that opened with 150 lines of
installer internals. It is now a short page for someone who has just found the repository: what
AgentBoard does, light and dark screenshots taken from the fixture snapshot, a quick start,
install and uninstall, the Settings window and the common `config.json` keys, a feature tour,
privacy and troubleshooting. Nothing was deleted. The old text moved verbatim to
`docs/REFERENCE.md`, which keeps every section for maintainers and machine readers, and the
components and testing sections moved to `docs/DEVELOPMENT.md`.

The move was split into reviewable commits: a pure rename, a reorder that leaves the multiset of
lines unchanged, and a small set of edits (the title, an intro, anchor links in place of "see
below" references, and two promoted headings). The squash merge records README.md as rewritten,
but `git blame -C` still traces the reference's lines to the old README. Every README section
links to its reference anchor, and a new test checks every relative link, anchor and image in the
docs, and that each screenshot is a PNG of at most 1 MB with its light/dark twin. Another test
requires every CLI subcommand and option in the reference's CLI section.

This log starts here, backfilled from the commits and pull requests on main, and from now on each
task appends its entry before opening its PR.

## 2026-10-30 21:31:51 UTC — The build and test scripts probe the toolchain instead of trusting it

A macOS upgrade brought a Command Line Tools release whose default SDK declares SwiftUI's
`@State` and `@AppStorage` as macros from a SwiftUIMacros compiler plugin that the same release
does not ship, so `swift build` failed for every SwiftUI view. The same release also moved the
TestingMacros plugin into a `host/plugins/testing/` subdirectory the compiler does not search.
The SDK fallback probes instead of matching versions: `build-app.sh` typechecks a five-line
SwiftUI view against the default SDK, and only when that fails with the SwiftUIMacros error does
it pick the newest older `MacOSX*.sdk` beside the default that passes the same probe, exporting
`SDKROOT` and printing one note. A version table would have needed an update for every toolchain
release and would have kept firing after a fixed one shipped; the probe makes itself a no-op once
Xcode is selected or the plugin appears. Discovery stays in the default SDK's own directory, so
an Xcode build never borrows a Command Line Tools SDK.

Any other probe outcome (a timeout, no compiler, a module-cache or sandbox error) counts as
inconclusive and keeps the default SDK with one note, so an unrelated failure can never pass for
a missing plugin and silently switch SDKs. The probe is bounded by a bash 3.2 watchdog, since
`timeout(1)` is missing on older macOS, and uses only the builtin `kill`. `AGENTBOARD_SDKROOT`
skips the check or forces an SDK, and a preset `SDKROOT` wins. The cost is one typecheck per
build, about ten seconds on a cold module cache and a fraction of a second warm.

A new `scripts/swift-test.sh` replaces the hand-typed `swift test` flags. It carries
byte-identical copies of the two SDK helpers (each script stays standalone, and a test keeps the
copies equal) and adds the Testing framework and plugin flags only when their directories exist
where plain `swift test` does not look. It also fails a run that executes zero tests, the silent
pass the framework flags exist to prevent. Both scripts now follow the quiet-runner rule: one
summary line, or the failing lines plus a log path under `app/build/`, with `--verbose` for
everything. That shortens `install.sh`'s build step to a line or two, and `AGENTBOARD_VERBOSE=1`
brings the full output back. Stub-toolchain tests cover a working default SDK, a full Xcode
layout and the fallback layout; only the last was exercised on real hardware.

## 2026-10-31 01:35:24 UTC — Focus follows the window to its desktop, and says when it can't

"Jump to the session" could leave the user on the current desktop (Space) while the terminal
window holding the session sat on another one. The focus AppleScripts selected the tab, session
and window, then activated the app. Run from inside the terminal's own process tree that order
switches desktops, which made the bug look intermittent; run from another process (the app, a
notification click) it brings the app forward and leaves the window where it is. The script still
answered `found`, so the CLI exited 0 and the log recorded a match for a jump that never happened.
A pre-implementation experiment compared the candidate approaches. Activating first, waiting until
the app is frontmost and only then selecting the window reached a window on another desktop, a
minimized window and a fullscreen window, with no new permission (tried with iTerm2 on one display,
with the Desktop & Dock "switch to a Space with open windows" setting on; Apple Terminal, a second
display and the setting off are expected to behave the same but were not tried). Accessibility-based raising, the
minimize-and-restore trick and private window-server calls were therefore not built.

Both scripts now remember the matched window by its id and address it as `window id N` after
activation: the window list is ordered front to back, so a positional reference silently points at
another window once activation reorders it, which could also focus the wrong tab. Tabs and sessions
are still addressed by position, so each select first checks that the position still holds the
matched session and is skipped if a tab was closed or moved meanwhile. The reply carries
the window id, and a new `spaces.py` reads the public CoreGraphics window list (window numbers,
owner pids, layers, bounds; no titles, so no Screen Recording permission) to tell where the window
was before (`space_before`) and whether it came on screen within 1.5 s (`onscreen_after`). A probe
that can't tell is "unknown" and never a failure. The "before" read runs on a thread alongside the
script, so a click doesn't wait for a cold CoreGraphics load up front, and every read is
time-bounded, so a slow or wedged window server gives "unknown" instead of a hang. A window counts
only when the list says the terminal app's own process (found with `ps`) owns it: the window id
from Apple Terminal's scripting was never checked against the CoreGraphics one, and a collision
with another app's window must not decide the outcome. A window still off screen becomes
`space_not_reached` (exit 5), and only then is the Dock's "switch to a Space with open windows"
default read, to pick the advice. A refused Apple event (-1743) is `needs_automation` (exit 4)
instead of a silent `open -a` fallback, and a missed tab now exits 1 even though the terminal still
comes forward. Every failure prints one stderr line that is also the `msg=` of its single warn-level
`cli.focus` line.

In the app, a focus failure's stderr becomes the banner text (without "Exited N:"), exit codes 4
and 5 add a button that opens the matching System Settings pane, and every focus entry point (row
click, double-click, menu item, action bar, notification) opens the dashboard on the session when
the jump fails, since the popover has closed and the terminal may be in front by then. Tests use
injected window probes, `defaults` runners and clocks; a guard in the shared test base refuses any
unmocked probe, and only a read-only smoke test lists real windows.

## 2026-10-31 04:48:34 UTC — Permission denials in the dashboard

The hook had been recording every `PermissionDenied` event (auto mode's classifier blocked a tool
call) as activity, deliberately with no state change and no update, so nothing showed them. The
dashboard now has a **Denials** sidebar row below Done that replaces the session list with the open
denials, newest first, and the session detail lists a session's own. Clearing is per row, per
session or for everything the filters keep, like Updates.

The data travels the way notes do: each snapshot session carries its newest 20 open denials and an
uncapped `denials_count`, and `counts.denials` sums them over the emitted sessions; a new
`agentboard denials` subcommand lists and clears them. A separate `denials --json` poll was the
alternative, but it would need its own refresh timing, error banner and fixture path, while the
app's search and badges already run over the one polled snapshot. The cost is one query per poll,
kept off a full scan of `events` by a partial index on `PermissionDenied` rows; the query writes
the event name as a literal because whether SQLite matches a partial index against a bound value
depends on its version. Only the tool name, the reason (Claude Code's own category wording) and
the MCP server are shown; the reason comes from the hook-capped `text` column, never from the
uncapped copy in `extra`. The tool's input is still never stored.

Clearing adds `events.dismissed_at` (one new migration, with a partial index on the
`PermissionDenied` rows) instead of deleting the row or adding a table.
The state's event-derived inputs never filter on that column and no row disappears, so clearing
cannot move a session's state; a test pins the session row byte for byte across one and all
clears. Retention stays with the existing `compact_days` compaction, which already listed
`PermissionDenied`: a denial is reviewable for 7 days whether cleared or not, and the compaction
comment and docs no longer claim nothing reads those rows after the turn.

In the Denials view a plain search word also matches a denial's tool, reason and MCP server, but
denial text is kept out of the session's own search haystack: otherwise a word from a reason would
list the session under All and move the state badges, which count sessions, not denials. The
Denials badge therefore counts from the picker-filtered sessions with the query applied denial by
denial, rather than from the query-filtered session list the state badges use.

## 2026-11-01 20:41:38 UTC — Configurable sounds for events that need attention

Settings gained a Sounds section: needs you, turn finished, a new permission denial, and a session
interrupted or awaiting review each get a sound (none, the macOS alert sound, a system sound read
from the system sounds folder, or an audio file the user picks). The app plays them through
`NSSound`, independent of the notification toggles and of notification permission, so a missed or
disabled banner can still be heard. Each choice is one lossless string in UserDefaults (`none`,
`default`, `system:<name>`, `file:<path>`); the CLI, the snapshot and config.json are unchanged.

Notification banners are now posted silent and the sound setting is the single control, so one
event never sounds twice. Until the user picks a sound, needs you and turn finished play the macOS
alert sound only while their notification toggle is on, and nothing while it is off: a fixed
alert-sound default would have kept what banner users heard but started dinging on every turn for
the many installs that had those toggles off (their default) and never heard anything. The rule
lives in one place (`AttentionEvent.choice`), so the player, the detector and the Settings picker
agree. The picker shows the unset state as its own "Follow notification toggle" entry naming what
the toggle gives now, rather than showing the effective value: otherwise picking None or System
default when it already matched the toggle was no selection change, nothing was stored, and a later
toggle change silently overrode the pick. Any explicit pick, None included, wins. The two new
events default to silence. System default plays as the system beep, which honors the alert volume
and the user's alert sound without reading an undocumented preference; system sounds and files
play at the output volume. App-played sounds are deliberately not silenced by Focus, unlike a
notification's own sound, since the point is to be heard. Needs you and turn
finished reuse the stateful diffs that already drive the flash and the notifications, computed once
per snapshot and shared, so the sound, banner and flash never disagree. A new pure
`SoundEventDetector` adds the other two: a denial plays when a session's newest open denial id rises
(a per-session high-water mark that survives a session disappearing, so dismissing or unhiding
never replays), and a review plays only for a PR awaiting the user or an update note, once per
distinct turn and reason, never for a plain finished turn, and not alongside a turn-finished or
needs-you event for the same session when that event has a sound (the detector takes which events
currently sound, so a review whose covering event is set to None, or to a file or system sound
that no longer resolves, still plays). Nothing plays for the first snapshot after launch, for older
sessions a backfill brings in, or for the session the user is looking at in the dashboard; a burst
of sessions is one sound per event.

Playback goes through a small backend protocol so the tests drive the player with a fake and an
in-memory defaults suite; the player holds each sound until it finishes, stops a still-playing
sound of the same event before the next, and logs an unloadable file once per path. Volume control,
repeats and per-session sounds were left out.

## 2026-11-02 07:28:31 UTC — Sessions inside tmux focus through tmux

A session started inside tmux reported `TERM_PROGRAM=tmux`, which no focus strategy could drive,
so its row was not clickable. The hook now records the tmux server socket and pane from `$TMUX`
and `$TMUX_PANE` (one new migration). That is environment only, keeping the hook's no-new-shell-out
rule, and an event from a plain terminal clears both again. Inside tmux the inherited
iTerm/Terminal ids belong to whatever started the tmux server, so `focus` ignores them: it looks
the pane up at click time, selects its window and pane, brings forward an iTerm2 or Terminal tab
whose tty is an attached client, and otherwise opens a new iTerm window (Terminal without iTerm)
running a shared `tmux attach-session`. The session is targeted by its `$N` id rather than its
name, which tmux would parse as target syntax and which can change. The client probes look only at
apps already running and never activate one on a miss, so a click cannot launch Terminal as a side
effect; an Automation refusal on a probe or the attach exits 4 like the other paths. Unlike them,
the tmux path does not verify that the window reached the screen.

Rows show a `tmux · <name>` tag, the detail view a tmux row, and search matches the name. The
environment carries only a session index, not a name, and the hook cannot shell out, so the
snapshot resolves names live with one `tmux list-panes -a` per socket, only for alive tmux rows
and bounded at half the slow-snapshot threshold. Storing the name at focus or refresh time was the
alternative, but it would be blank until first use and stale after a rename.

## 2026-11-07 00:58:29 UTC — Popover updates move behind a one-click Updates button

The Updates feed sat above Needs you on every popover open and pushed the sessions down, although
the session list is what most opens are for. It now sits behind an **Updates N** button in the
search row: one click shows the panel (a tinted card with **Hide**), and by default it closes again
on the next open. The count is the uncapped total the query keeps, in a neutral color, and the
button never auto-opens: a request that needs the user already turns its session red and flashes
the icon, so a second red signal would only duplicate it. The button stays visible while any update
is open, query or not, so the search row does not shift while typing; a closed panel with matching
updates gets an "N updates match · Show" line under the search field instead.

Checking that premise found three cases where an open `needs_you` note outlives its session's red
state (`compute_state` checks manual done and snooze first, and a newer prompt releases the
state while the note stays open). Hiding those behind the button would hide a request, so while
the panel is closed such rows stay above the sessions as "Update that needs you", read from the
unfiltered feed because the popover query survives closing and a leftover filter must not hide a
request. The filter notice's "N updates need you" counts only while the panel is open, since
closed those notes are pinned on screen. Whether a reply,
done or snooze should also retire the note is filed as a follow-up idea.

Settings gains a Popover section: when the panel shows (hidden until clicked, remember last
state, always shown, the last being the previous layout with no button), its text size (explicit
point sizes, since macOS ignores Dynamic Type for text styles; Default matches the old caption
styles and row padding follows the size instead of a separate density setting) and how many rows
it lists before Show all (3, 5 or 10). The remembered open state is UI state, not a Settings
control, so it carries a `not-a-setting` marker instead of a `SettingsKeys.all` entry. The
README popover screenshots were rendered from the fixture offscreen (an `NSHostingView` cached to
a bitmap) rather than captured from the menu bar, so the pass never touched the system appearance
or the screen.

## 2026-11-07 05:05:45 UTC — Claude desktop app sessions open in the desktop app

The Claude desktop app runs Claude Code itself, so its sessions fire the same hooks and appeared
on the board as ordinary rows that could not be focused: there is no terminal. Claude Code
exports `$CLAUDE_CODE_ENTRYPOINT` to its hooks (`cli` in a terminal, `claude-desktop` from the
desktop app), and its transcripts carry the same value as `entrypoint`. The hook now stores it on
the session (one new migration; Claude sessions only, environment only, skipped for a daemon
pid, and a later event without it never blanks it), backfill fills it from the transcript when
the hook never did, and the snapshot adds `entrypoint` and a `desktop` flag. Reading the
transcript in the hook was the alternative, rejected because the synchronous hook must not read
files it does not need.

Opening the exact session relies on two desktop-app internals: its per-session record under
`~/Library/Application Support/Claude/claude-code-sessions/`, which maps the Claude Code session
id to the app's own `local_<id>`, and its `claude://code/continue?session=local_<id>` link, which
only accepts that id. Both may change between desktop versions, so `focus` resolves the id at
click time only (never in `snapshot`), read-only and bounded by file count, bytes and time, and
every miss falls back to `open -b` on the app's bundle id. The desktop branch runs before the
tmux and terminal branches, since a desktop session can inherit the `TERM_PROGRAM` of whatever
launched the app. A desktop row is always focusable, alive or not, because the app owns the
conversation. Resume is hidden for these rows, since a terminal resume would fork the
conversation away from the app; Copy Resume Command stays.

The row icon sits under the tool badge in the badge's fixed 18-point column rather than in a new
column, so rows without it keep their width and the icon lines up from row to row. Only the
Claude desktop app is recognised; other entrypoints are recorded but get no icon.

Review round: backfill now stores the transcript's newest `entrypoint`, as the hook keeps the
latest, so a desktop session resumed in a terminal reads as `cli` (interactivity still follows the
first one, as before). Search finds these rows by `desktop` or their entrypoint, plain or under
`tool:`, since the icon advertises the concept. The popover icon takes the row click's code path,
and the focus log names the app's id `desktop_id` so it no longer repeats the
`desktop_session` outcome name.

## 2026-11-07 21:42:02 UTC — Cheap note dates and a watcher that ignores its own refreshes

With the popover open the app could sit at full CPU. Two things compounded. `ISO8601DateParsing`
built two `ISO8601DateFormatter` objects on every call, and the Updates feed's sort comparator
parsed both notes' dates on every comparison, so one feed build on a busy board blocked the main
thread for a long time. PR #22 made the popover build that feed twice per body evaluation (the
panel rows and the pinned needs-you rows) even with the panel hidden. And the body was
re-evaluated every refresh, which ran back to back: each `agentboard snapshot` opens the
WAL-mode database, creating and deleting `-wal`/`-shm` in the watched data directory, so the
watcher fired and started the next refresh half a second later, forever.

Dates now parse with `Date.ISO8601FormatStyle` (Sendable, about a microsecond per parse, and
about a hundred times faster than even a shared `ISO8601DateFormatter`); the feed sorts on dates
computed once per note, ties still going to the higher note id. The popover builds the feed only
while the panel is shown, and the pinned rows come from the needs-you notes alone: a needs-you
note is always its own row, so these are the feed's needs-you rows in feed order without sorting
every open note. The watcher stamps the database, its `-wal` and `config.json` (inode, size,
modification time) and passes on a directory event only when a stamp moved, so a read no longer
looks like a write; a missed change is still caught by the regular poll. An empty file stamps as
missing, because a reader's `-wal` exists, empty, for as long as its `snapshot` runs, and a stamp
taken mid-run would otherwise start one more refresh.

## 2026-11-07 20:26:43 UTC — A resizable popover that defaults to the full width

The popover was a fixed 380 by 388 point scroll area. It now spans from the menu bar icon to the
screen's right edge by default (at least 320 points), and a grip in its bottom-right corner
resizes width and list height together. Four app settings hold the size: `popoverHeight`,
`popoverWidth` (0 until dragged), `popoverAutoWidth` (on; a sideways drag turns it off) and
`popoverAutoExpand` (off), which fits the height to the Needs you, Review and Running sections,
the collapsed Unconcluded header and the Updates panel when shown, or to everything shown while
a query is set. All the arithmetic is in `PopoverSizing`, pure and tested. A stored size larger
than the current screen allows is clamped for display only, so it returns on the larger display.
The left edge stays at the icon and only moves left when even 320 points would cross the right
edge.

The design assumed SwiftUI would resize the MenuBarExtra panel when the content's size changed.
A spike on the fixture app showed it does so only when the panel opens; afterwards it re-centers
the larger or smaller content inside the old frame, clipping it under the menu bar. So
`PopoverWindowPlacer` takes the content size from `onGeometryChange` and sets the panel's frame
itself, top-left anchored at the top the panel opened with and the icon's x (read from the
status item's window), in whole points so the window never rounds the frame and triggers another
pass. The drag follows `NSEvent.mouseLocation` in screen coordinates instead of the gesture's
translation, so the panel moving under the pointer never feeds back into the drag.

Popover rows now wrap a long title, status, branch or waiting reason instead of truncating it;
dashboard rows keep one line. With Fit height on, the grip stays and changes only the width,
since it is the only way to set a width by hand. Auto-expand applies changes immediately and
ignores ones under 4 points rather than animating the panel frame through SwiftUI. Reset size
(Settings and a double-click on the grip) clears height and width but not Fit height, a mode
rather than a size. The README screenshots are left for the popover usability review that
follows this task.

Review fixes kept "clamped for display only" true on every write path: a sideways-only drag no
longer stores the shown (clamped) height, and a VoiceOver adjust step stores a size only when it
actually moves, so neither replaces a larger size saved on another display. Turning **Use the full
width** off in Settings now freezes a width (the last dragged one, else the current full width)
instead of doing nothing until a drag. The placer re-places the panel on a screen change and
removes its observers when released; closing the popover mid-drag drops the drag state. The
Updates rows were checked at 320 points with Large text: the project name truncates, the count and
time stay whole, so they keep one line.

A full-CPU report against this branch turned out to reproduce on `main` (expensive note-date
parsing in the Updates feed plus a data-directory watcher that refired on every refresh; fixed in
its own PR). Reviewing the sizing for a feedback loop found none, but the placer now records a
content size only when it changes and gets the frame to set from `PopoverSizing.frameToApply`,
which returns nil once the panel has it, so a didResize can never start another resize; a test
checks that fixed point, including a frame reported back a quarter point off.

## 2026-11-09 03:42:50 UTC — Popover usability review: fixed row columns, counts up front, plain reasons

The popover was reviewed from screenshots rather than by eye. `scripts/capture-popover.sh` runs
the bare app binary on fixtures that `scripts/capture_scenarios.py` builds from the sample
snapshot (empty, 1 to 40 sessions, many needing you, all running, Done behind a query, the Updates
panel at each text size, default, tall, auto-expand and narrow sizes, long text, every permission
mode, a malformed snapshot), each in light and dark through the app's own Appearance setting. It
clicks the status item with a synthetic event, sets the search query through Accessibility rather
than keystrokes (the panel's app is never frontmost, so typing could reach another app), and
captures only the panel window. A bundle-less binary's defaults domain is its executable name, so
each run copies the binary under a unique name and deletes exactly that domain afterwards; the
`AgentBoard` domain a bare build would share is never touched. Screen Recording and
Accessibility permission are required, which is why this is a developer script and not a test.

Four rounds of reviewer subagents scored the shots against a rubric (urgency in two seconds,
labels, density, contrast, discoverability, light/dark parity, misleading content, wrapping) plus
the user's row criteria. The row now has one order (`SessionRowLayout`): the title line with its
tags and time, then always project · branch, then a status-led row's own title, then the reason.
The permission mode moved from a free-floating text tag to an icon in the fixed column under the
tool badge. Light mode got darker text variants of the state colors, since system green and orange
fall to about 2:1 on the light popover; dots, the menu bar icon and capsule fills keep the system
colors. Every section header carries its count, and a summary line under the search field counts
each section and scrolls to it, because at the default height a board of 15 sessions showed no
sign that Running existed; the list's bottom also fades while more is below.

Reasons are shown in plain words in the app only (`SessionDisplay.reasonText`; the snapshot is
unchanged): a bare tool name on a Needs you row is "Needs permission: Bash", raw notification
types become sentences, a failed turn reads "Turn failed (rate limit): …", and an Interrupted row,
which the CLI gives no reason, says to resume it. The MCP "<server>: <question>" form is left as
is, since the app cannot tell it from other text without a reason-kind field. The status banner
wraps instead of truncating mid-word, names an undecodable snapshot, and the list stops claiming
"No sessions yet" while the snapshot fails. Deferred findings (density, the Always-shown Updates
panel's ordering, footer affordances, the dashboard's narrow list column) went to Task Ideas.

Review follow-up: a one-word needs_you note headline ("Blocked") looks like a tool name, so the
permission rewrite skips any reason that is a line of one of the session's open needs_you notes.
The plain-words tables are hand-copied from values the hook stores, so
`core/tests/test_session_display_reasons.py` now fails when the hook gains a notification type or
tool reason the app has no words for; the light text colors' 4.5:1 contrast and the fixture
generator each got a test, and the capture script refuses a leftover capture copy and an `--only`
that matches nothing.

## 2026-11-09 06:50:39 UTC — The row update badge opens the session's updates

The usability review gave session rows a speech bubble with the open-update count, but it was a
plain label, so the obvious click did nothing (or, in the popover, jumped to the terminal). It is
now a button that reuses the popover update rows' path: `requestSelection(key, note:)` sets the
pending note and the session detail scrolls to it and outlines it. From the popover it also opens
the dashboard and closes the popover, sharing one function with the "+N" PR button; in a
dashboard row it only changes the selection. A SwiftUI button inside the popover row's tap
gesture takes the click, so the row never focuses the terminal as well.

The badge targets one note rather than the Updates header: the first needs_you note in list
order, else the first note (`SessionNoteTarget.badgeTarget`). The snapshot already lists notes
newest first, with any older needs_you note appended past the newest 20, so the helper never
re-sorts. Opening on the header alone was considered, but it would leave a request for the user
unmarked among loop updates. A target that is no longer listed falls back to the header through
the existing `NoteFocus.scrollTarget`.

A badge click in a filtered dashboard used to wipe the search, because every pending selection
cleared the filters. The dashboard now clears them only when the requested session is not in the
list it shows (`PendingSelection.clearsFilters`; the Denials view lists no sessions, so it still
switches back to All). This also stops the "+N" button and a popover click on a listed session
from clearing the search.

Review follow-up: a requested key the snapshot no longer has (the session left it, or is hidden
while Show hidden is off) now leaves the filters alone, since clearing them could not reveal it,
and a dashboard row's badge tooltip says it shows the updates in the session's detail rather than
opening the dashboard the user is already in.

## 2026-11-09 07:18:50 UTC — Update rows lead with the request line

A needs_you update exists because the session's final message has a marker line (`USER_ACTION:`
by default), but the popover's collapsed rows showed the message's first line, which is usually a
summary, so the row hid the actual ask. Each note in the snapshot now carries `headline`, computed
by the same `notes.headline` that already picks a needs_you session's `waiting_reason`: the first
marker line, else the first line. Doing it in the core keeps `note_markers` in one place; the app
never sees the marker list. The update rows, the pinned "Update that needs you" rows and the lines
inside an expanded group show `headline`; the expanded row, the dashboard and search still use the
full text.

The field is additive. The app decodes it leniently and falls back to the note's first line when a
CLI omits it, sends an empty one or sends something that is not a string, and it strips bold
markers from it the way it does for the first line, because the core's plain first line keeps an
inner `**`. Clearing a needs_you note when the session's next message drops the marker was left
out: it would look the same as a dismissal and would change the documented "stays until you
dismiss it" behavior, so it went to Task Ideas.

Review round: `agentboard notes --json` items now carry the same `headline`, so the two JSON
surfaces agree and an agent need not re-derive it with its own marker list. `notes.headline` now
also drops the trailing emphasis a marker line closes (`*...*`, `_..._`, backticks), only when the
line opened with it, so inline code at the end of a request survives; this cleans
`waiting_reason` too. The fixture's second needs_you note now carries its headline, so the sample
app shows the ask on every row; the older-CLI fallback stays covered by the decoding tests.

## 2026-11-10 06:59:22 UTC — Hover buttons get a reserved slot, so rows never reflow

A session row added its hover buttons (copy and mark done in the popover, up to five actions in
the dashboard) to its `HStack` only while the mouse was over it, so the buttons took width from
the text column: a popover title re-wrapped and the time, update badge and PR buttons moved, and a
dashboard title truncated differently. Every row now reserves a fixed-width trailing slot
(`HoverSlot`) and hovering changes only the buttons' opacity, hit-testing, enabled state and
accessibility. Hidden, the buttons are disabled so keyboard navigation never focuses an invisible
one, and a click on the empty slot falls through to the row's own tap as before. The overlay and
context-menu-only alternatives were rejected in favor of this.

The reserved width and the drawn width come from the same numbers in `SessionRowLayout`: each
button is framed at `hoverIconWidth` (18pt, since the widest glyph draws at 17pt) by
`hoverIconHeight` (18pt, since `doc.on.doc` draws 18pt tall; at the old literal 16 its top and
bottom fell outside the clickable shape) with `hoverIconSpacing` between them. Each
`HoverButton` carries its `systemImage`, which the row draws and the glyph-fit test measures, so a
renamed symbol cannot slip past the test. The dashboard's button list moved into
`SessionRowLayout.hoverButtons` so its slot is sized for every case of `HoverButton`, whatever the
session shows; a new button widens every row instead of overflowing. The trade-off is width: the
popover text column always loses what hovering used to take (about 48pt with the gap), and a
dashboard row about 114pt, which makes the narrow dashboard list column's truncation worse.

## 2026-11-12 00:07:43 UTC — Popover anchor: never the panel's own frame, placed on every open

The popover was seen opening about 990 pt wide with its right edge near the menu bar icon and its
left edge far to the left, when it should start at the icon and run to the screen's right edge.
Two faults combined. The icon was found as the first app window whose class name contains
`StatusBarWindow`, but AppKit keeps several `NSStatusBarWindow`s per status item: on a test Mac,
one icon-sized window on the menu bar and six more at y -33 on no screen. When one of those came
first, the lookup failed and the placer fell back to the popover's own frame as the "icon", so a
panel that MenuBarExtra had put at a wrong x kept that x and sized itself from it. And nothing
placed the panel on a reopen: placement ran on a content size change, a resize or the panel
becoming key, but not after a same-size move, so MenuBarExtra's own positioning on reopen stood.

Anchor selection is now the pure `PopoverSizing.resolveAnchor`: of the status item windows (the
popover's excluded), only icon-sized ones on their screen's menu bar count, the one on the
popover's display wins, and with none the last icon position read is used (`remembered`); with
nothing known the panel is left where SwiftUI put it rather than anchored to itself (the user's
choice over anchoring at the click point). The placer owns that one anchor per open; the view
reads it for the width and `place` uses it for the origin, so the two can no longer come from
separate reads. Every placement (the deferred one on open, becoming key, a move, a resize, a
content size change, a screen change) re-reads the anchor for the panel's current screen first, so
a panel MenuBarExtra opens on another display is anchored there whatever order AppKit sends
didMove and didChangeScreen in. A status item window keeps only the screen AppKit reports: the
copies all report `isVisible`, so visibility cannot tell them apart, and on a display arranged
below the main one a copy at 0,-33 sits exactly where an icon would, so giving a screenless window
a screen from its frame would let one win. A remembered position keeps its screen's full frame and
is dropped once no current screen has that frame (unplugged, rearranged, new resolution); its
visible frame is re-read from that screen, since a Dock or menu bar auto-hide change alters the
visible frame without moving the icon's display. Fighting another placer is the pure
`PopoverSizing.placeDecision`: only moves and resizes that undid the app's frame count, six in a
row (each within a second of the last) are corrected and the seventh gives up until they stop,
while content size changes, opens and screen changes always place, so giving up never leaves the
panel at a stale size. Each open logs a `popover.open` line (from the first placement with that
open's panel up, before its first `popover.place` line, not from `onAppear`, where the window is
still the last open's) and each frame change a `popover.place` line at `notice`, with every
candidate window's frame and screen, so the next report can be read from
`agentboard logs --app --grep popover`. The thresholds (160 x 60 pt for "icon-sized") are generous
guesses: a status item with a long text label would not count and the panel would keep its
remembered or SwiftUI position, which the log would show.
## 2026-11-12 00:21:44 UTC — Needs-you updates clear on an answer and stop pinning to the popover

With the Updates panel closed, the popover used to pin every needs_you update whose session was
no longer red (done, snoozed or answered) above the sessions, so a request was never hidden behind
the button. In practice the strip stayed on screen long after the request was handled, because a
needs_you note only cleared by dismissal. Both halves changed. The strip is gone: the Updates
button turns red while any session has an open needs_you note, counted with no query so a kept
search never turns it grey, and the filter notice now counts a query-hidden needs_you note whether
the panel is open or closed. The session's own row still shows Needs you while the note holds it
there.

The note now clears by itself. A parent prompt classified human (or left unclassified) dismisses
the session's open needs_you notes that came from its own Stop messages, inside the hook's
transaction under a savepoint like the note writer, so a failure never drops the event. A loop
tick, a cron firing, an injected prompt, a subagent's prompt and a local-only command do not count
as an answer. `agentboard mark done|snooze` (the app's buttons) does the same; marking the session
open again brings nothing back. Notes from `agentboard note`, the inbox or a provider are left
alone, since a provider would re-record them on its next refresh and the note would flap. Focusing
a session from AgentBoard deliberately clears nothing: looking is not answering. Clearing reuses
dismissal rather than a new resolved state, so the dashboard and the Updates list drop the note
exactly as if its x were clicked.

`notes --rebuild` replays both rules so a `--reset` rebuild agrees with the hook: a human prompt
dismisses the session's open notes last seen before it, by event id, and a session whose triage is
done or snoozed has the notes last seen at or before the mark dismissed. Only the current triage
row exists, so a mark that was later undone cannot be replayed; the notes it dismissed at the time
stay dismissed anyway, because a reset never deletes dismissed notes. Running the reset once after
installing clears needs_you notes answered before this change.

Review follow-up: the done/snooze replay runs on every rebuild, outside the event window and
whatever `--days` says, because it is what clears notes left open on sessions marked before this
change; it is idempotent. Note timestamps and the mark's time are compared as parsed instants,
not ISO strings, since a fraction-less or millisecond value would otherwise mis-order within a
second. A note without an event id is placed against a prompt by its `last_ts`, so the replay
agrees with the hook, which clears every open one. The hook calls the same prompt predicate the
replay uses, and the Updates button's red/accent/grey choice is one tested helper
(`PopoverUpdatesSettings.buttonTint`).

## 2026-11-12 06:56:22 UTC — Popover and dashboard polish: density, Updates order, rows, footer

One UI pass over the findings the popover usability review deferred, plus two app nits; no new
settings or config keys. **Density**: with auto-expand off the stored list height is now a cap,
not a floor. `PopoverSizing.fittedHeight` shows `min(stored, content + padding)` clamped to the
minimum and the screen, measured over everything the list renders (auto-expand's measurement
covers only the active sections, which would cut an expanded Unconcluded group or the empty-board
note). A grip drag still stores its height and the list grows back to it as content arrives; the
trade-off is that dragging taller than the content snaps back on release. Before the first
measurement the list shows the stored height, so only a short board resizes after opening and a
full one never opens at the minimum and jumps. A Running row's
"Waiting on N background tasks" reason became an hourglass "N tasks" tag on the repo line, on every
row rather than only on crowded boards, so those rows lose a line.

**Updates in Always-shown mode**: the whole panel sat above Needs you, so an hours-old info note
outranked a waiting session and, at Large text, pushed it below the fold. The panel now splits:
needs_you and error rows (a grouped row with an error included) stay above the sections, all
listed; the rest follow the last section with the compact limit. Each part has its own header at
the session headers' fixed size and clears only its own rows, so clearing old info never dismisses
a request. Auto-expand fits only the upper part: the lower one follows every section, so fitting
it would fit the whole board. Capping the panel by text size was rejected: it would still rank info above sessions.
An update row adds the session's title (else branch) after the project, and a repeat count reads
"seen N times" instead of a bare "×N" beside a group's "×N notes".

**Rows**: the PR buttons are now the repo line's last item, so an optional model or tmux tag no
longer moves them (reserving the tag's width cannot work, since its width varies by row anyway). The
reason line leads with a kind glyph (lock, question bubble, warning) from
`SessionDisplay.reasonKind`; an MCP elicitation stays glyph-less because telling it apart needs an
additive snapshot field, left out to keep this pass app-only. A Needs you row now leads with its
title and shows the status text under it: the snapshot carries no time the status was set, so a
stale one cannot be detected, and the reason line already says what the session needs. Light-mode
closed text moved from 0x8F5F00 to an olive 0x766300 (hue about 50°, against Interrupted's 26°)
because darkened orange and amber both read as brown at 4.5:1; a test now keeps the two hues 20°
apart.

**Elsewhere**: the footer's Open Dashboard and Refresh get the summary buttons' hover capsule, and
plan-usage lines lead with "<source> usage". The dashboard list column opens at 440 pt (up from 340)
and can grow to 720 pt; the reserved hover slot had left about 173 pt of text at the old width.
Settings no longer opens with a focus ring on the first help button: with keyboard navigation on,
AppKit made it the initial key view. `defaultFocus` would only move the ring to another control, so
the view clears the first responder on appear and on the window's first key change. Sound choices
are resolved only for an event that fired, not for all four on every snapshot.

## 2026-11-13 05:55:01 UTC — Local-only slash commands are not new work

A local-only command typed at an idle prompt (`/model`, `/compact`, `/clear`, a bare `/plan` or
`exit`) starts no model turn, and the hook already kept the finished turn's state for it. Three
readers still counted it as the user returning: the triage reopen turned a session marked done
back to open, `links.last_parent_prompt_at`/`_times` (and `newest_parent_prompts`) treated it as
new work for the "pr merged" rule, as a turn start for `turn_finished_at` and as a release for
`needs_you` notes, and `mid_turn_checker` read the time after it as mid-turn. The reopen now skips
`hook.is_local_only_prompt`, and the links readers share one `PROMPT_HAS_TEXT_SQL` filter, since
the hook stores exactly these prompts with NULL text. So an idle `/compact` now leaves
`turn_finished_at` at the Stop's time, matching the state that already said "Your turn".

That made `clean_prompt_text` and `is_local_only_prompt` have to agree: the cleaner dropped
`/plan <args>` (which enters plan mode and submits its args, so it starts a turn) and would have
hidden that turn from the new filter. Now `clean_prompt_text` returns None exactly when
`is_local_only_prompt` is true, through one shared command parser, and stores `/plan fix it`.
Events recorded before this change keep NULL text for `/plan <args>` turns and read as local-only;
that is rare and corrects itself at the session's next prompt, so there is no migration. Codex
prompts reach the hook as plain text, so only a bare `exit`/`quit` is local-only there.

## 2026-11-13 06:05:13 UTC — App tests keep UserDefaults in memory

Two app test suites made a real `UserDefaults(suiteName:)` per run and removed it with
`removePersistentDomain` in a `defer`, which still leaves an empty plist in
`~/Library/Preferences` each time. They now use the in-memory `MemoryDefaults` the sound tests
already had, moved to a shared `TestDefaults.swift` with the typed `set` overloads overridden
too: Swift resolves `set(true, forKey:)` and `set(700.0, forKey:)` to the typed methods, so
overriding only `set(_: Any?, forKey:)` would let literal writes reach the real suite.

Two guards keep it that way. A text scan in `core/tests` fails on `UserDefaults(suiteName:)`,
`UserDefaults.standard` or a persistent-domain call anywhere in `app/Tests`, without needing
Swift. It also finds every app API whose defaults parameter defaults to `.standard` and flags a
test call that omits that argument or passes `.standard`, since either reaches the test runner's
real domain. `swift-test.sh` lists the matching `~/Library/Preferences` names before and after
the run and fails a run that added one, naming the files on one line (a failing run names them
too, so leaks show up while iterating on red tests); it only reads the directory. Removing the plists earlier runs left is a one-off command in docs/DEVELOPMENT.md
rather than a feature, since it touches the user's preferences directory.

## 2026-11-26 06:05:25 UTC — Peer sync: other Macs' sessions on the board, over ssh

A board can now show the sessions of the user's other Macs. The transport is ssh to macOS's own
sshd (Remote Login): it ships with the OS, encrypts, authenticates both ends (a pinned host key
under `HostKeyAlias=agentboard-<machine_id>` and a dedicated ed25519 key), needs no daemon of
ours on the serving side, and the same channel carries click-to-open. An own TLS listener, a
Network.framework peer in the app, file sync and a mesh product were weighed and left out: more
code on a trust boundary, a server that only runs while the app does, data leaving the user's
machines, or a product the user must install. Each Mac pulls; there is no central server.

What travels is each origin's derived snapshot entries, not its event rows: state depends on
things only the origin has (pids, the `~/.claude/sessions` registry, transcript mtimes), so
replayed events would make every remote session look dead. A paired Mac's key sits in
`authorized_keys` behind `restrict[,pty],command="<shim> peer-gate <id>"`; the gate accepts a
fixed verb list (`serve`, `mark`, `attach`, `resume`, `focus`) and checks every argument against
its own database. `serve` streams one JSON line per change (checked each second) plus a
heartbeat every 15 s; `peer-sync`, which the app supervises, validates each line at the trust
boundary (size and count caps, a field whitelist with type checks) and writes
`peers/<machine_id>.json` plus `peers.stamp` for the app's non-recursive watcher. `snapshot`
merges those files and still never touches the network.

Remote keys are `<tool>:<session_id>@<machine_id>`, and update rows now carry the session key
because note ids are per database. A Mac silent for 45 s is offline: its rows stay, dimmed, out of
the counts, and never alert; stale to live is not an entry, and a newly paired Mac's first
export only seeds the alert baselines. The sender filters what leaves it (`peer_share`: full,
titles, state). A click attaches a local terminal over ssh to the session's tmux pane, resumes an
ended session on its Mac (never a live one, which would fork it), opens its Claude Code Remote
Control link when the registry names one (`bridgeSessionId`), or falls back to Screen Sharing.
Pairing is two pasted codes holding only public data, both sides showing a fingerprint; core
became config.json's first writer, refusing a malformed file rather than overwriting it.

Review follow-ups: `serve` rereads the peer on every rebuild, because sshd keeps an open
connection after its `authorized_keys` line is removed, so Remove ends the stream and the
allow-open switch reaches the next line. The sender keeps within the receiver's caps (urgent
sessions, then the newest) instead of letting one oversized board stop every update, and a
refused update is reported in Settings while the cached rows go stale. Remote alert timing takes
the peer's measured clock skew off `updated_at`, since `last_seen_at` is on this Mac's clock.
A remote row's state marker is a diamond instead of the round dot, in the same state color, so
whose session it is reads from the marker itself and not only from the machine icon beside it;
the state color still means exactly one thing, and the shape carries the origin.

Security review: ssh runs with `-F none`, because `IdentitiesOnly` still tries an `IdentityFile`
from `~/.ssh/config`, and a personal key would log in past the forced command whenever the other
Mac does not accept AgentBoard's own. Every pattern is anchored with `\A`/`\Z`: `$` also matches
before a trailing newline, which let a crafted code split its `authorized_keys` line and leave an
unmarked key behind after Remove. An open `attach` or `resume` now runs as the gate's child in its
own process group, and the gate ends it when the Mac is removed or opening is turned off (sshd
never ends a live session when its key line goes). The fingerprint is 96 bits over every field of
the code; `authorized_keys` is written through a symlink under a lock; received strings lose lone
surrogates (one would make the whole snapshot undecodable for the app) and session ids must start
alphanumeric; remote note and assistant text keeps only http(s) links.

Second security pass: the pinned `known_hosts` path went to ssh unquoted, and ssh splits an
option value at whitespace, so on a default install (the data directory is under "Application
Support") every call failed host-key verification, and the relative half of the split path
could be planted. Paths now go as `Name="path"` with `%` doubled, a test home with a space runs
every peer test, and a test checks the effective options with `ssh -G` and logs in through a
throwaway loopback sshd. ssh also skips a missing `IdentityFile` and falls back to the user's
default keys, so the receiving side now refuses to start ssh without AgentBoard's key and pinned
hosts. The receiver keeps only the newest waiting line (each is a whole export) and paces
rejections too, and a reaped connection's handler stops writing, so a backlog never shows old
states as live. Ending an open session escalates to SIGTERM and SIGKILL until the process group
is empty, a re-pair with new keys ends what the old key opened, and config.json edits take a
lock. A peer that stops its own gate (SIGSTOP, same user) is not rechecked; that limit is
documented rather than closed, since such a peer already has a shell.

Third pass: sshd uses the first `authorized_keys` line that matches a key, so two paired ids
sharing one key (a Mac that lost its AgentBoard id and was paired again) left the older line's
switches in force; adding a code whose key is already paired now replaces that entry and drops
every other marked line with the key. A failed add takes its line back out (or restores the
previous one on a re-pair). `-F none` also stopped `SendEnv LANG LC_*`, so the remote attach runs
`tmux -u`, and remote resume runs an interactive login shell so a PATH set in `~/.zshrc` finds
`claude`. Removing every peer no longer creates `~/.ssh`, a never-reached Mac reads "Not
connected yet", and a data path with a backslash or `${` is refused before ssh rewrites it.

Fourth pass: the interactive shell's job control puts a command it does not exec in a process
group of its own, outside the one the gate ended, so a resumed process could outlive "allow
opening" off. The gate now runs attach and resume as the leader of a session of its own on a
pty of its own, relayed to the ssh terminal, and ends every process of that session and every
descendant (tracked across the HUP, TERM, KILL steps, so one whose parent went first is not
lost), also when the window closes. A child stopped with Ctrl+Z is continued instead of
freezing the window. A code with this Mac's id but another Mac's host key is named as a copied
data folder (Migration Assistant, a restored backup), with the manual fix; resetting the
identity from Settings is a follow-up. A re-pair keeps the replaced entry's host and "allow
opening" switch, and the Add sheet names the Mac it replaces. The running sync no longer writes
the cache of a Mac removed just before its reload, and the sshd test gives the session the temp
home so the developer's startup files never run.

## 2026-11-26 16:27:19 UTC — Local and remote state apart in the menu bar icon and on rows

Review asked for the menu bar icon to say whether a state comes from this Mac or another one.
A split glyph (upper-left this Mac, lower-right the others) was considered and left out: the
stack glyph's lower layers are about two pixels tall, the cue is colour-in-position only, and it
disappears when colouring is off. Instead the glyph, its counts and its flash describe this Mac
only, and a small diamond, the same shape as a remote row's marker, sits at the glyph's
top-trailing corner in the colour of the most urgent live remote session that needs you or was
interrupted. A gap is cut around it with a destination-out blend, so it reads on the
translucent menu bar without a fixed outline colour, and with colouring off the glyph and badge
render as one template image. The bottom-trailing corner stays with the Reduce motion alert
badge, so both can show.

A remote entry no longer flashes the glyph by default: the badge pulses three cycles at the
flash's 1 Hz and then holds (under Reduce motion it just appears), and notifications and sounds
are unchanged. A new Machines setting, "Other Macs in the menu bar icon", keeps the previous
behaviour as *Merged with this Mac* and offers *Not shown*; *Separate marker* is the default.
The tooltip and the image's spoken description now name the other Macs' share ("3 need you (1
on mini)").

On rows, an offline Mac's sessions get the diamond's outline (outline already means "not
active" in the app), and the spoken label and tooltip say "last known ... offline". The generic
computer icon under the tool badge became a chip with the Mac's initial, two letters or the
initial and a digit on a collision, derived in machine-id order so a Mac keeps its label; the
same chip marks the Updates rows, the detail header and Settings → Machines, so two remote Macs
read apart without the name capsule. The dashboard legend shows the shape key side by side.

## 2026-11-27 03:13:00 UTC — Popover rows never widen the list past the popover

The paired-Mac name tag that #35 put on remote rows' repo line was `fixedSize`. On a row that
also showed the model tag and the full three PR buttons, the repo line's minimum width came out
wider than the text column. The list's `VStack` then took that row's width, and the vertical
`ScrollView` centred the oversized content, so every row lost its state marker and section
headers on the left and its hover buttons on the right, not just the wide row. The name tag now
shows whole or not at all (`ViewThatFits` falling back to nothing), because a truncating tag
could shrink to a bare "…" capsule that read as a glitch. It takes layout priority 1, like the
model tag, so a long wrapping branch name can't take its room first. Dropping it costs little: the machine
chip in the icon column still identifies the Mac and carries the full name in its tooltip. The
capture script's `machines` scenario now has a row with that shape (long machine name, model tag,
three PRs).

As a safety net, the scroll content is also framed at the popover's width with leading alignment.
A row whose fixed-size tags still can't fit now runs off the trailing edge on its own, and the
rest of the list stays aligned. The cost is that such a row hides its trailing tags instead of
the whole list shifting.

## 2026-11-27 03:09:00 UTC — Each Mac advertises one address it chooses

Pairing codes carried the Bonjour `.local` name, so two Macs on different networks paired and
then failed with "host name can't be found"; the per-peer host field could fix it, but nothing
pointed there. Each Mac now advertises one address, chosen under Settings → Machines and stored
as the optional `peer_address` config key; absent, it is picked automatically. That address goes
in the code's existing `host` field, so the code format, its fingerprint rule and every existing
pairing are unchanged, and an older build parses new codes.

Detection is generic and optional: a table of VPN CLI probes (one entry today, each a bounded
local status call to its daemon), an `ifconfig` scan for IPv4 on tunnel interfaces (any VPN, no
CLI knowledge) and `en*` interfaces (offered as "this network only", never automatic, since DHCP
moves them), and the `.local` name. Automatic prefers a VPN CLI's name or address, then a tunnel
address in 100.64.0.0/10, then `.local`; the owner chose VPN-first knowing a Mac whose peers are
outside the VPN then needs `.local` picked by hand. Detection runs only from `peers list`,
`set-self` and the export, never `snapshot`.

An address change reaches Macs already paired only as a suggestion: the export carries an
additive, validated `advertised_address`, and the receiver shows "Use new address" / "Dismiss"
instead of switching, since the saved host is part of what the owner approved and the pinned
host key and forced command stay the trust boundary. It cannot help once the old address is
unreachable, which the UI says. ssh failures now carry an `error_kind`, so a row whose address
is the problem says what to change and offers Edit address, and the Add machine sheet shows the
code's address in an editable field. A typed IPv6 address is bracketed in the Screen Sharing URL.

## 2026-11-27 04:07:56 UTC — Remote clicks reuse an open Screen Sharing link and the Claude desktop app

A click on another Mac's row opened more than it needed to. A Remote Control session went to the
browser, because the Claude desktop app has no associated-domains entitlement and so never
receives `https://claude.ai/code/…`; and a Screen Sharing row always ran `open vnc://…`, which
popped a login sheet when the owner was already looking at that Mac, or was using this Mac from
inside a Screen Sharing window from it. `focus --machine` now checks for a live Screen Sharing
connection with the peer first: when there is one and the peer's ssh `focus` succeeded, Screen
Sharing is brought forward (this Mac viewing) or nothing opens (the peer viewing, for example
AgentBoard on one Mac used from inside a Screen Sharing window from the other), for both row
kinds. An earlier round sent a Remote Control row on to the desktop app when the peer was the
viewer, since an idle window left open there can't be told from someone using it; in use that
opened the desktop app on the shared Mac instead of switching back, so the owner's review
reversed it, and the browser menu item covers the idle case. Otherwise a Remote Control session opens in the desktop app through
`claude://claude.ai/code/session_…` (the app's own URL handler resolves that path), falling back
to the browser when `open -b` says the app isn't installed; a Screen Sharing row opens `vnc://`
as before.

The connection check is local and bounded: one `nettop` call, which unlike `netstat` and `lsof`
sees the root-owned Screen Sharing server's sockets without privileges, matched against the
addresses the paired host resolves to and port 5900 on exactly one end. No process name is
matched. It runs only in the `--machine` branch of `focus`, never in `snapshot`, and misses
connections made through another address than the paired one, relayed VNC and other ports,
which then behave as before. The app's titles depend only on whether the desktop app is
installed (a cached Launch Services lookup), not on the per-click connection check; the
tooltips say Screen Sharing wins when open. Instead of a setting, the context menu adds **Open
Screen Sharing to …** (`--via screen`) and **Open Remote Control in Browser** (`--via browser`)
for when the automatic choice is wrong, such as a desktop app that is signed out.

The click's lag is mostly the ssh call: connection sharing is off on purpose
(`ControlMaster=no`), so each click pays a full handshake, several round trips over a VPN,
while `nettop`, the resolver lookup and `open` are each well under a tenth of a second. The
connection check now runs before the ssh call, so an open Screen Sharing window comes forward
at once and the session follows inside it when the peer answers. The remaining wait, in both
directions, would go with ssh connection reuse: peer-sync already keeps one ssh child per peer,
which could be the multiplexing master that click-time calls join. That reverses the deliberate
`ControlMaster=no`/`ControlPath=none` hardening and adds a control socket under the data
directory (path length limit, uninstall cleanup), so it is left for a separate change.

## 2026-11-27 03:41:43 UTC — Settings in five tabs, with a search that jumps to the control

The Settings window had grown into one grouped form of ten sections, taller than most screens
once a few Macs were paired. It is now five tabs (General, Menu bar, Notifications, Machines,
Advanced) with the section names unchanged, so each ? button and help heading keeps its name.
There is no Integrations tab: integrations live in config.json, not in the app. Settings reopens
on the tab that was open last (a new Settings key, `settingsLastTab`); no new "open Settings at X"
entry point was added, but `SettingsWindowController.show(using:tab:item:)` can open one.

Search shows a results list instead of filtering the live controls in place. The controls sit in
different tabs and several rows are dynamic (per-peer rows, the conditional fixture path, the
hook-errors.log row), so hiding non-matching rows would leave half-empty sections and need every
row wrapped. A list grouped by tab, each row with its `Tab → Section` path and tooltip, that
switches tabs, scrolls to the row and highlights it briefly, answers "where is that setting" with
one pure, testable matcher (the Help window's: every word must match, ignoring case and accents).

One catalog, `SettingsCatalog`, is the single source of each control's label and tooltip, so the
search text and what the window shows cannot drift; a text lint checks that every Settings control
reads its text from the catalog (or says why not) and that every catalog item is on screen. Each
pane's form reports its full height so the window fits the selected tab, and an outer scroll view
takes over near the screen's height, which only the Machines tab with several Macs reaches.

## 2026-11-27 05:08:50 UTC — Settings search moves into the top bar, as a popup like System Settings

After trying the tabbed window, the owner asked for the search to work like System Settings: a
search field with a magnifying glass beside the tabs, a popup list of matches, and a pick that
opens the right tab with the setting selected. On macOS 27 the Settings scene draws a TabView's
tabs in the window toolbar, where a view in the window's content cannot sit beside them, so the
TabView gave way to a top bar the window draws itself: toolbar-style tab buttons (symbol over
title, the selected one tinted) on the left and the search field on the right, above the selected
pane. The window is wider (580 pt) so both fit.

The matches are a popup over the selected pane, hanging from the field, not a list that replaces
the tabs: the pane stays in view, and the popup is drawn inside the window (an overlay, not a
popover window) so the text field keeps keyboard focus while the arrow keys move the selection.
A click outside the popup clears the query; the popup is no taller than the pane under it and
scrolls past that. The selection lives in `SettingsNavigator` (first match on each new query,
arrows stop at the ends, Return reveals it), so it is unit-tested without a window. The revealed
row now stays highlighted for about 3 s, long enough to read as selected.

Hover and the arrow keys share one selection, and a keyboard move scrolls the popup, so a long
list could feed itself: a scroll slides a new row under a resting pointer, which would select it.
The navigator therefore ignores hover until the pointer has moved since the last keyboard change
(an arrow key or a new query), and a selection the pointer made does not scroll. A click on the
top bar's empty part, and Tab out of the field, close the popup too.

## 2026-11-27 07:40:40 UTC — A dark backdrop layer keeps the popover readable over a bright window

The popover is a MenuBarExtra panel with the system's translucent material and no background of
its own, so in dark appearance a white window behind it showed through and washed out every dim
style: secondary and tertiary text, the faded rows of an offline Mac, capsule fills. Rather than
recolour those (about a hundred call sites), one modifier at the popover's root draws a #1E1E1E
layer at 90% opacity behind the content in dark appearance. A pure function
(`PopoverBackdrop.opacity`) picks the opacity from the appearance and the Reduce transparency and
Increase contrast settings, either of which makes the layer fully opaque in both appearances;
light appearance otherwise keeps the system material untouched. A unit test pins the constants by
WCAG contrast: white text at the secondary opacity over the layer on a pure white backdrop must
reach 4.5:1 (about 4.9:1 at 90%; 85% would miss). The plain `.background` reached the panel's
edges and rounded corners, so the panel's own effect view is left alone. The trade-off is that a
dark popover loses most of its vibrancy; a hint of what is behind remains. The owner chose to put
the same layer behind the Dashboard and Help sidebars.

The capture harness gained a `bright-backdrop` scenario: a white window under the panel, a
screen-rect capture (a window-only capture leaves out what shows through) and a mean-luminance
verb to compare a before/after pair. Over white, the dark popover's mean luminance fell from about
0.28 on main to about 0.04. On macOS 27 status items moved into the system's MenuBarAgent process,
which had broken the harness's icon lookup, so it now looks there by process name, and the click
hovers before pressing so a menu bar that hides itself is shown first.

## 2026-11-27 08:14:39 UTC — The popover list holds still while the pointer is over it

The popover's list was rebuilt from every snapshot publish (the 3 s poll while it is open, the
directory watcher, each action's refresh), and each section re-sorts by `updated_at`, so a row
could slide away just before a click and the owner opened the wrong session. Clicks were never
index-bound (each row closes over its own `Session`), so the misclick was the row moving, and the
fix stops the movement: while the popover is open and the pointer is inside it or one of its menus
is open, the list is built from the sessions it showed when the hold began (`PopoverHold`, pure and
unit-tested as snapshot in, displayed list out). Everything above the footer is held, including
row content and the Updates panel, because any change in height there shifts every row below.

What changed meanwhile is marked in place rather than applied: a row whose session moved or left
is dimmed with a tooltip saying what it is now, and the footer's button row (chosen because
anything above the list would push it down) offers `N changes · Update list`, red when something
newly needs the owner. The pointer leaving, the popover closing, typing in the filter, or that
control show the newest list. A click resolves the session by key in the newest snapshot, so it
acts on the session the owner saw, as it is now; a session that left opens the dashboard and its
state-changing actions are disabled. The owner's own actions (mark done, snooze, dismissals) apply
to their row alone through a store event, so nothing unrelated rides along.

The menu bar icon, notifications, sounds and the dashboard still read the live snapshot; only the
open list is held. No Settings toggle: the hold only acts under the pointer and Update list is one
click. Trade-off: a held list can be one pointer visit stale, which the footer says.

Review rounds: the own-action event carries what was done (one session, or the note dismissals),
so one update's x drops only that note and a mark done leaves other sessions' notes; a hold begun
on a snapshot change keeps the list shown before it; and while new updates are pending, Clear all
becomes "Clear these" and a grouped row's x narrows to its listed notes, so nothing is dismissed
unseen.

## 2026-11-28 02:59:38 UTC — The popover groups sessions by machine; Macs can be renamed here

With paired Macs the popover mixed this Mac's rows with the others' by time, marked only by a
small chip and a name capsule that drops out of tight rows. Each section is now split by
machine: this Mac first under `<name> (local) · n`, then each other Mac under its chip and
`<name> · n` (`· offline ·` when all its rows there are stale), by name then id in every section.
Online-first or recency order was rejected: a Mac sleeping or a session finishing would reorder
groups, the movement the list hold prevents. Section totals stay; grouped rows keep the chip and
drop the capsule. A colour or badge per Mac was rejected: colour means state, shape means
remote, a hue per Mac does not scale or survive colour blindness, and a text header also reads in
VoiceOver.

Grouping is a pure step in `PopoverSections.make`, so the hold, Update list and the filter are
unchanged. It turns on only when the unfiltered list holds a remote session, so one Mac looks as
before (pixel-identical capture) and typing never flips the layout. A toggle (Machines → Group
the popover by machine, default on) keeps the flat list, since grouping gives up strict time
order. The dashboard keeps its capsule and `machine:` search; sub-headers are not pinned, as the
measured `VStack` that auto-expand reads would need to become lazy.

The 320-point capture showed a row with a model tag and three PRs squeezing its repo text to a
letter per line (on main it vanished): the repo line now drops the capsule, then moves the tags
under the text once it would get under 72 points.

A paired Mac's name was fixed at pairing; sync ignored the name it sends. The board now shows a
local alias when set (Settings → Machines per Mac, `peers set --alias`, `alias` on the peer
entry, kept when re-pairing, never touched by sync), else the name the Mac sends, else the paired
name; `peers[]` gains additive `own_name` and `alias`. Macs stay told apart by id. `add --name`
unlike the code's sets the alias; an older `set --name` is not migrated (the config can't tell
it from the code's) and gives way to the synced name; `--alias` sets it again.

## 2026-12-12 16:51:04 UTC — Closed windows no longer re-render, which leaked memory in SwiftUI

A long-running app grew to gigabytes. A heap summary showed nearly all of it was Observation
tracking state (`ObservationTracking` id and entry dictionaries, `Set<AnyKeyPath>`, closure
contexts) that was never released. Allocation stacks traced it to SwiftUI's
`RevealInteractionBridge.observeTapState()`, which installs a `withObservationTracking` on each
`NSHostingView` preferences change. Attaching lldb showed that every leaking hosting view was in a
window that was not visible: the closed dashboard, Settings, and the hidden `MenuBarExtra` panel.
SwiftUI keeps those windows and their views alive after they close. Their views keep observing
`SnapshotStore` and re-render on every poll, and a registration made in a hidden window never
fires, so it is never removed. Visible windows and the menu bar label do not leak. The leak only
starts once a window has been opened and closed, which is why a fresh launch looked clean.

The app cannot change SwiftUI, so it stops rendering into hidden windows. `ShownWindowContent`
wraps the popover, dashboard and Settings content and keeps it in the tree only while the window
is shown. It follows SwiftUI's appear and disappear, plus AppKit's occlusion, miniaturize and
close notifications for an `orderOut` SwiftUI does not report (the hotkey's toggle). While a
window is hidden, a clear placeholder at the content's last size keeps the `.contentSize`
dashboard and the popover panel at their frame. The trade-off is that per-open view state is
rebuilt on each open. The popover already reset most of it in `onAppear`, and the selection,
query and Settings tab live outside the views. The Help window does not observe the store and is
left as is. Moving the menu bar icon to a hand-made `NSStatusItem` was considered and dropped:
the label is always visible, and it never leaked.

Review follow-up: the store tracks visible surfaces as a set (`VisibleSurfaces`), not a count, so
a disappear reported twice for the dashboard (its window closing and its content leaving the tree)
cannot drop the store to the slow poll while the popover is open. The reader also reads its
window once just after attaching, for a window that comes up hidden with no notification after
(the dashboard restored minimized at launch). That read can land before a first open is ordered
front, so it hides the content only when the window is minimized and otherwise reports nothing,
which rules out a blank first frame without anyone having to watch for one. A window that is covered or on another Space still
counts as shown; whether it leaks there is a post-merge check.

## 2026-12-16 05:43:28 UTC — Claude hooks go in a settings layer on a layered claude-skills setup

claude-skills can generate `~/.claude/settings.json` from a machine-local `settings.base.json`,
every `settings.d/*.json` layer in name order and its repo file (`bin/build-settings.py`). There,
an edit to `settings.json` alone is drift: the builder stops on it, and its `--force` drops it.
`install-hooks` only ever edited `settings.json`, so AgentBoard's hooks showed as drift, and a
hand-made layer survived `uninstall-hooks`, restoring hooks that pointed at a deleted binary on
the next build. Now a layered machine (a base beside a `settings.json` that is not a symlink, the
same test claude-skills' installer uses) gets the Claude hooks in
`settings.d/60-agentboard.json`, merged with the same code that merges `settings.json` (a
hand-made layer is adopted in place), and `settings.json` is rebuilt. Codex and non-layered
machines are unchanged.

The builder is found without a companion change in claude-skills: an override variable, then
the script path the builder records in `.settings.built.json` (only when that record is for this
`settings.json`), then a fixed `~/.claude/build-settings.py`. `--check` runs before any build so
a reinstall writes nothing. Drift is forced only when the live file and the last build differ in
nothing but AgentBoard's own entries (an install from before the layer); any other drift is the
owner's to settle, and install exits 1 with the builder's message, the layer already in place.
AgentBoard entries folded into the base by an earlier `--adopt` are moved out, since the builder
keys hooks by command and an older path would fire twice. With no builder found, install also
edits `settings.json` directly so the hooks work without claude-skills, warning that the next
build reports that edit as drift and that `--force` is safe. Uninstall removes the layer whether
or not the setup is layered, so a later switch to layers cannot restore dead hooks. Dry runs
build against a temp copy of `settings.d/` with the builder's own `--dry-run`.

`install-hooks` run by hand without `--bin-path` also registered the versioned
`core.d/<version>/bin/../bin/agentboard` path: the shim puts its resolved directory on
`sys.path`, so `cli.__file__` sits under the version dir, which the next install prunes.
`_bin_path()` now prefers the stable `core/bin/agentboard` when it is the same shim, then the
`core` symlink beside a `core.d` store, and only then the `__file__` path with `bin/..`
collapsed; it still never resolves the path it returns. The layered tests run against a stub
builder; an opt-in test runs the same round trip against the real one to keep the stub honest.

## 2026-12-16 07:15:08 UTC — A session name set by a hook can count as generated

A hook can set Claude Code's session name (`sessionTitle`), and the transcript records it exactly
like a `/rename`: the same `custom-title` record, with nothing to tell them apart. AgentBoard took
it as the user's own title and never retitled that session again. With the new
`generated_session_names` config key (default off), a name the session already had on the board
counts as generated, and a session it had pinned is released.

Each session remembers its last 20 titles (`sessions.generated_titles`, migration 13): the
retitler's, those given to `agentboard title`, and the one each replaced. Comparing with the
current title alone would fail, because a new name reaches the board a prompt before it reaches
the transcript, and a backfill in between sees the previous one. A marker file was rejected since
it would tie AgentBoard to one hook. A name refused on a user-titled session is remembered too, so
one lost push doesn't pin a session for good. Hooks shorten names and Claude Code cuts them at 200
characters, so a prefix of 20 or more characters also matches.

The trade-off: with the key on, a `/rename` to a name the session already had doesn't pin it.
Titles are remembered even with the key off, so turning it on also works for sessions already open.

## 2026-12-16 09:26:37 UTC — Peer sync goes post-quantum: one key exchange, and keys that switch by themselves

Every ssh call between paired Macs now names exactly one key exchange, `mlkem768x25519-sha256`.
OpenSSH's default order prefers it already, but a default is a preference: a server without it
would quietly get a classical exchange, and recorded traffic is what a later quantum computer
reads. The pin turns that into an error of its own kind (`kex`). Naming it needed
`LogLevel=INFO`: at `ERROR`, ssh exits 255 and prints nothing when negotiation fails. `INFO` also
lets the server's banner through, so an unrecognised error is now its last line only. Terminal
windows keep `ERROR`. The accepting side is not pinned, since sshd's settings are the Mac's.

Login and host keys move to `ssh-mldsa44-ed25519`. Whether a Mac can use the type is asked by its
exact name in `ssh -Q key`, because the earlier experimental type differs only in its suffix, and
a probe that gives no answer changes no trust. The side that accepts a key enforces its type: once
a new key is confirmed, the old one is gone from `authorized_keys` or `known_hosts`, so nothing
the other Mac offers brings it back. The exception is on the accepting Mac: when its own ssh or
sshd settings say no to the type, it goes back to the Ed25519 key and logs `pq_ed25519_again` once
per change. Keeping a key it can't use would only lock the other Mac out.

Macs already paired switch on their own. Each sends its new public keys in the sync stream the
other already pulls; the receiver stores them as pending and drops the Ed25519 key only after
proof: a login through the line whose forced command carries the word `pq`, and a trial
connection that accepts only the new host key. A stored post-quantum key is never replaced except
by a pairing code, and a login key that some other `authorized_keys` line holds is refused: sshd uses
the first line that matches, so the paired Mac's line would take over the owner's own logins. The
stated limit is that the switch trusts the Ed25519 keys being replaced, so it
guards against later attacks and not against a compromise that already happened. Requiring every
pair to exchange codes again would avoid that; the fingerprints in Settings and the manual route
are there for who wants it. Open windows are left running, and a notice names the ones still on
the old key, because ending a resumed session would end its work.

Measured with OpenSSH 10.6 before building: the final key type's public blob is 1371 bytes; a
stock macOS sshd accepts it and serves such a host key, though macOS had not made one; unknown key
types ahead of a good line are skipped in both files; two pinned host keys under one alias verify
independently; and an `ssh-keyscan` cut short can be told from a complete one that lacks the key.

Turning "allow opening" off asks none of these checks. It writes config.json, which the gate reads,
and then only takes the `pty` option off the existing lines (a line edited to have no `restrict` gets
`no-pty`, since sshd allows a terminal by default); a change that removes access must not
wait for a probe.

## 2026-12-16 08:42:40 UTC — Relicensed under Apache-2.0, with SPDX headers and a REUSE check

AgentBoard moves from MIT to Apache-2.0 with a NOTICE, and every copyright statement now names
the legal owner, AMP Works, LLC, rather than a trade name. Copies obtained under MIT stay under
MIT. `.copyright.toml` holds the owner string, year and licence id; an external audit tool reads
it to stamp and check headers, and is never vendored here. Every code file, the extensionless
shebang scripts included, starts with two SPDX lines (after the shebang, and after
`// swift-tools-version` in `Package.swift`, which SwiftPM needs first). Files that cannot carry
a header (images, the JSONL fixture, Markdown, JSON, NOTICE) are covered by `REUSE.toml`, whose
managed block the tool regenerates. The header commit holds only generated output, so a branch
that conflicts with it drops it and re-runs the tool rather than resolving line 1 of every file.

`test_copyright_headers` enforces the owner string and licence id locally with the standard
library alone, matching the config's exclude globs the way the tool does; it runs the tool's own
check only when an environment variable points at it, so no machine path lives in the repo. The
repository's first GitHub workflow runs `reuse lint` on pull requests and pushes to `main`, with
both actions pinned to commit SHAs and read-only permissions; it proves coverage, not ownership.
The app bundle's copyright string now names the owner and licence, and `build-app.sh` copies
LICENSE and NOTICE into its Resources.

## 2026-12-19 00:52:45 UTC — Headers for the files that missed the rollout

Four code files (the peer-key model and its tests, the old-windows plan and the peer-windows
module) came in on the post-quantum peer-sync branch, which was cut before the Apache-2.0 header
rollout and merged just ahead of it. The header commit never saw them, so `main` held four
headerless files and both the local header test and the REUSE check failed there. The audit tool
stamped them with the same two SPDX lines as every other file; nothing else changed.

No new guard is added: the REUSE workflow now runs on every pull request, and
`test_copyright_headers` runs in the suite on Python 3.11+ (it skips itself on older
interpreters), so a branch that predates the rollout is caught before it merges rather than
after.

## 2026-12-23 05:57:02 UTC — An open Settings window no longer re-renders while idle

A Settings window left open on Machines for a long time grew the app steadily. The cause is the
SwiftUI observation registrations of the 2026-12-12 entry, building up in an open window: the pane
polls `peers list` every 5 s and assigned the result to `@Published` properties whether or not it
had changed, and every Settings view observed `SnapshotStore`, whose refresh publishes several
values each time. So the window re-rendered on every poll with nothing new to show.

The Machines state now lives in its own `MachinesModel`, and no Settings view observes the store;
they hold it for actions only. A plain equality check before publishing would not be enough,
because an online Mac's last-seen time, session count and clock skew move with every heartbeat.
The model compares a key of what the pane shows instead: the list without those fields, plus each
Mac's status text and the line naming its windows that use an old key (whose titles come from the
board). It compares with the key stored at the last publish, so an offline Mac's "last seen" text
still advances. A wrong clock is shown to 10 s, since each heartbeat measures it slightly
differently. The Diagnostics rows on Advanced are read when the pane appears or a window becomes
key, not on every render. The `App` struct holds the store and the attention controller in `@State`
rather than `@StateObject`, since observing them there rebuilt every window's content on each
publish. Removing a covered window's content, as is done for hidden ones, was rejected: it would
drop half-typed names and addresses and close the Add Machine sheet whenever another app came to
the front. Typing in Settings and a changing status text still add registrations, which closing
the window releases.

Two corrections to the 2026-12-12 entry. The registrations are not kept forever: they are
released when the content leaves the view tree, so closing the window frees them. And a visible
window does accumulate them: `scripts/measure-window-leak.sh`, added here to count them in a copy
of the app, showed the old Settings window gaining them at the same rate in front and covered, and
the new one gaining none in either. The dashboard gained none on the unchanging sample fixture;
one whose sessions keep changing was not measured.

Discovery: a bare binary has no `LSUIElement`, so macOS treats it as background-only and never
activates it. The new development-only `AGENTBOARD_OPEN_AT_LAUNCH` makes it an accessory app
first. System Events never reports an accessory app as `frontmost`, even while it is active, so
the script asks LaunchServices (`lsappinfo front`).

## 2026-12-25 21:12:37 UTC — The README covers paired Macs: setup, what is shared, what access they get

The README described peer sync in one Features paragraph, and its privacy section still said
that everything recorded stays on the Mac and that only `refresh-links` uses the network. Both are
untrue once a Mac is paired. It now says plainly what pairing does by default: every paired Mac
receives the full board data, prompts and last replies included, until **Share with other
machines** is lowered, and **Allow opening sessions on this Mac** starts on, which amounts to
shell access. The defaults themselves did not change; the point is that a reader learns them
before pairing rather than from the reference. Setup became a section of its own, so the nav, the
requirements and the privacy text can link to it, and the lines pairing adds to
`~/.ssh/authorized_keys` are listed under Install and Uninstall.

The section's picture is a capture scenario of its own, `readme-machines`. The sample fixture has
remote rows, but below the fold, and moving them up would have changed a fixture that other tests
and captures use. The existing `machines` scenario is a layout stress case (a long Mac name, a row
crowded with pull requests) that needs scrolling. The dashboard image still predates remote rows:
it has no script, and its remote rows would sit low in the list.

Three models then reviewed the whole README against the code. Beyond the new text, they found
older claims that had drifted: the state table's order was not the real precedence, the
`agentboard` commands it offered are not on the `PATH`, and OpenSSH 10 needs macOS 26 rather than
the app's minimum of macOS 14. The menu bar shows one number, not two: a small probe confirmed
that a `MenuBarExtra` label draws only its first `Text`, so the dimmer Review count that
`MenuBarLabel` builds never appears next to an urgent one. The README describes what is on screen;
fixing the label is left as separate work. Settings and Features were cut to what a new user needs.

## 2026-12-26 00:14:40 UTC — Test runs clean up after themselves

Core test runs left `agentboard-test-*` folders in `$TMPDIR`. The delete in `tearDown` worked; the
folder came back. Five hook tests simulated a daemon-origin Codex session without mocking `Popen`,
so the hook started a real detached `map-codex` child, which outlived the test and recreated
`AGENTBOARD_HOME` when it opened the database. The hook's two detached spawns now go through
`hook._spawn_detached`, and `AgentBoardTestCase` replaces it for every test. The replacement
records instead of failing the test, because the hook swallows any exception from a spawn, and it
passes through when the test mocks `Popen` itself, which keeps the existing spawn tests unchanged.

A folder that comes back is reported at exit, not in `tearDown`, since a child takes longer to
start than the delete takes. Python ignores exceptions and `sys.exit()` in an atexit callback when
it sets the exit status, so the handler ends with `os._exit(1)` to fail the run. Folders left by an
interrupted run are swept by the next one. Their name carries the pid of the run that made them,
because several runs can share one `$TMPDIR` and an age rule short enough to be useful would delete
the folders of a run in progress.

`build-app.sh` and `swift-test.sh` gained `--clean`, which removes SwiftPM's `app/.build` and
exits. It builds nothing and refuses to be combined with build or test options: its purpose is
reclaiming the space, and a "clean, then build" reading would fill it again.

## 2026-12-25 23:55:43 UTC — The menu bar shows both counts again, and the dashboard screenshot has a script

The menu bar label was a glyph and two `Text` views, but macOS turns a `MenuBarExtra` label into a
status button with one image and one plain title, so the second number, the Review count, was
never drawn. Joining the texts shows both but loses the styling that tells them apart. The label is now one
drawn image: the glyph, the urgent count in the menu bar font, and a smaller, dimmer Review count.
Its numbers take their colors while the menu bar draws the image, so they follow the bar and not
the system setting: the two differ over a dark wallpaper, where the bar stays dark in Light mode.
With coloring off the image is a template, where only alpha survives, so the Review count is
dimmed by alpha there. A hand-built `NSStatusItem` could have had a styled title, but would have
replaced `MenuBarExtra` and the popover placement built on it. On the real menu bar only a dark bar
was seen; the colors on a light one are covered by a test that draws the image under
`vibrantLight`.

`scripts/capture-dashboard.sh` retakes the README's dashboard images, which predated sessions from
other Macs and had to be taken by hand after switching the Mac's appearance. It sets light or dark
in the captured copy's own settings and needs no click, so unlike `capture-popover.sh` it runs
beside the installed app; that is why it is a script of its own. Selecting a row through
Accessibility did not work, so `AGENTBOARD_OPEN_AT_LAUNCH` also takes `dashboard:<session key>`. The
board is a separate fixture, since the sample's remote rows sit low in the list and other tests and
captures rely on it. The README's session row, now cropped from the same capture, shows a
narrower dashboard row than the older image did.

A capture copy gets a defaults domain of its own that cleanup deletes, so each script first checks
that the name is new. That check piped the domain list into `grep -q`, which under `pipefail`
reports a name near the top of a long list as absent: grep stops reading at the match and the
writer dies of SIGPIPE. All three scripts with such a check now read the list from a variable.

REFERENCE and the in-app Help still had the errors the README review had found, and Help had one
nobody had listed: it too gave a list of states as the order in which the rules are checked. The
rules do not reduce to one order of states (Done, Running, Review and Unconcluded each come up more
than once), so both now follow `compute_state` rule by rule.

## 2026-12-26 03:56:09 UTC — Swift builds and app test runs leave no files behind

A private `TMPDIR` per run looked like the whole fix for what `swift-test.sh` and `build-app.sh`
left behind, but it covers only SwiftPM's own folders and lock files. The compiler writes macro
expansions, thousands of files per full build, to the per-user temp folder whatever `TMPDIR` says,
and SwiftPM starts the link step without `TMPDIR`, so that step's folder lands there too. The
macro files carry the module name and are deleted by it. The link folder has no owner in its name:
it goes only when it is new since the run started, empty, and no Swift build is running. The price
is an empty folder left now and then beside another project's build, which is better than
breaking that build. An idle Xcode keeps a build service and a type checker running, so those two
don't count as a build.

The private `TMPDIR` had a side effect: SwiftPM's lock on `app/.build` is a file in `$TMPDIR`, so
two runs no longer saw each other. The scripts now take a `flock` on the `app/` directory itself.
That leaves no lock file to clean up, the kernel drops it when a run dies, and `swift` inherits it,
so a build that outlives its killed script still counts. It also covers the log and the built app.
The private folder carries a lock of the same kind, because the one on `app/` says nothing about a
killed script's build in another worktree, whose folder the next run here would otherwise delete.

Interrupting a build needed more than a trap. SwiftPM was believed to cancel its compilers on
SIGINT; measured, it exits on SIGINT and SIGTERM alike and leaves them running, each in a process
group of its own, writing new files after the cleanup. The scripts therefore run `swift` outside
the terminal's process group, freeze its process tree when a signal arrives, and end all of it.
Interrupted app tests left folders of their own as well, because Foundation's temp folder ignores
`TMPDIR`; the tests now use `TestTemp.directory`.

Logs stay only after a failure or an interrupt. `app/.build` still outlives a run, since each
build without it is a full one, but it is only useful while someone is working: `install.sh`
removes it after a successful app install, with `--keep-build-cache` to opt out.

## 2026-12-26 07:34:55 UTC — Preparing 1.0.0: an About window and one version number

The app claimed version 1.0 in a literal in `build-app.sh` while the CLI package said 0.1.0, and
nothing showed either. `__version__` in `core/agentboard/__init__.py` is now the only place the
version is written. The build script reads that line as text, because importing the package needs a
new enough Python, and stops before the build when it can't: a wrong version in a finished bundle
would go unnoticed. Installs come from a checkout, so many builds share a version; an
`AgentBoardCommit` key says which commit one came from. It is left out unless the folder is itself the
top of a checkout, since a source zip unpacked inside another repo would otherwise name that repo's
commit. It ends in `-dirty` for a modified tracked file, and for a new one under `app/Sources` or
`core`, because the build ships those before they are ever added to git.

The gear menu opens **About AgentBoard**: version and commit, author, copyright, licence, repository
and issues. It is a window of its own, not the standard macOS About panel, which leads with the app
icon AgentBoard does not have. `agentboard --version` prints the version, author, copyright and
licence, and `test_about` keeps the window, the CLI, the bundle, the README, NOTICE and
`.copyright.toml` in step. The window opens with the focus on its button: with keyboard navigation
on, SwiftUI otherwise draws a focus ring around the licence link, and `defaultFocus` did not move
it.

The repo gained the files an outside user looks for: a changelog for users (this log is for
developers), a short contributing guide (contributions come in under Apache-2.0, with no separate
agreement) and a security policy that points to GitHub's private reporting, since pairing hands
another Mac ssh access. README and Help now describe the layered hook install by its files instead
of by the name of a private repo. Releases are source only: a downloadable app would need a
Developer ID and notarization to open without warnings.

## 2026-12-27 05:53:41 UTC — A run waiting for the build lock polls for it

A test run stopped with SIGTERM while it waited for the lock on `app/` sometimes left its output
open, and a test then timed out. The wait was a `perl` process blocked in `flock`, in a process
group of its own and with the script's stdout and stderr, so whatever ended the script without
stopping that process left it queued behind the build. `kill -9` does that every time and is now a
test. What let a SIGTERM do it was never found: neither that timeout nor the one in the test of a
`swift` that ignores SIGTERM could be reproduced, and signals placed around the fork all worked. The
second is probably plain slowness: the stop counted rounds rather than seconds. It now goes by the
clock, and gives up only some seconds after it has sent SIGKILL, so a round that stalls on a loaded
Mac cannot skip that step.

The scripts now try the lock without blocking, between sleeps of half a second, so nothing outlives
a killed run by more than one sleep. A long wait makes thousands of attempts, so once the lock was
seen busy, one that fails for another reason doesn't end the wait: only ten in a row, about five
seconds, make the run go on without the lock, with a note. `run_waiting`, which runs the SDK check
and `swift`, polls for its command's end as well, because bash 3.2 can hold back a signal that
arrives while `wait` starts. With the sleeps in the foreground, stress runs lost one Ctrl-C in 2000
in `run_waiting` on bash 3.2, and the script ran on to its end; bash 5.3 lost none. Each sleep is
therefore a background job that the shell waits for, and no signal was lost after that. The `perl`
attempt itself stays in the foreground: it takes milliseconds, and no loss was seen there. bash 3.2
is not fully reliable even so: in one of 12000 SIGTERM runs it crashed after its trap had started,
for a reason not found.

The price is up to half a second before a waiting run starts, up to 0.2 s per polled command and a
few short processes a second. Waiting runs no longer queue in the kernel, so with several waiting
the next is whichever tries first. The job is also started with stderr on `/dev/null` until the
command itself runs, because bash now and then printed a harmless "child setpgid" error there.

## 2026-12-27 06:23:22 UTC — Both test suites run in GitHub Actions

Only the licence check ran in CI, so a pull request showed nothing about the tests. `tests.yml` now
runs the Python suite and the Swift tests on every pull request and every push to `main`, as two
parallel jobs so that one failing does not hide the other. Both use GitHub's hosted `macos-26`
runners, named rather than `macos-latest` so the image changes only when we change it. A fork's pull
request runs its own code, which rules out a self-hosted Mac, `pull_request_target` and secrets. The
Python job uses 3.11, the oldest supported version, and builds the app first: that checks the release
build and leaves a warm build for the tests that build it under a time limit.

Two tests assumed a developer's Mac. The iTerm script compiles only against the terms in the
installed app, so that test now skips where iTerm is missing. The other found a real defect: the
runner's `bash` is macOS's own 3.2, which returns 1 for a missing command where newer ones return 127,
and the build lock read that 1 as "another build has it". The lock fix is a separate change. The
image's ssh has no post-quantum key type, so the tests that use one skip there and still need a
newer Mac.

## 2026-12-27 06:40:22 UTC — An app icon, drawn by a script and committed as a file

The bundle had no icon, so Finder, notifications and System Settings showed the generic one. The icon
is now three board rows on a dark rounded square, each a status dot (needs you, review, running) and a
bar. `scripts/make-app-icon.swift` draws it and the resulting `AppIcon.icns` is committed;
`build-app.sh` copies it and names it in Info.plist, and a missing file stops the build. A plain `.icns`
was chosen over an asset catalog because compiling a catalog needs `actool`, which comes only with full
Xcode, and the build has to work with the Command Line Tools. The cost is no separate dark or tinted
variants. The menu bar glyph could not be reused: it is an SF Symbol, which Apple's licence does not
allow in app icons.

The file leaves out two of the usual ten images, 16 and 32 pt at 1x. On macOS 27, Finder's version of
an icon that has them shows a shrunken copy on a gray plate at those sizes on a non-Retina display,
whichever size or encoding the image had; without them the system scales a larger image down cleanly. The
cost is that those two sizes are not drawn pixel by pixel.

The About window shows the icon in place of the glyph. It decides by the Info.plist key, not by
`NSApp.applicationIconImage`, which is a generic icon rather than nil when there is no bundle, so the
bare binary keeps the glyph.
