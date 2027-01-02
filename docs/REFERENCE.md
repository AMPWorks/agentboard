# AgentBoard reference

A local-only macOS menu bar dashboard showing the state of every Claude Code and Codex CLI
session on this Mac: what needs you, what has output to review, what is running, and what
older work is still unconcluded.

There is no server, no account and no telemetry. What AgentBoard records stays in its data
directory on your Mac, except what goes to Macs you pair ([What is shared](#what-is-shared)), to
the model to title sessions, and to any provider commands you add
([Links & integrations](#links--integrations)).

This is the full reference, for maintainers, agents and anyone who wants every detail of how
AgentBoard behaves. [README.md](../README.md) is the overview for new users,
[DEVELOPMENT.md](DEVELOPMENT.md) covers the components and the tests, [SPEC.md](../SPEC.md) is
the original design contract, and [CLAUDE.md](../CLAUDE.md) is the guide for agents working on
the code. A behavior change updates this file, and README.md only when a new user would notice.

- Setup: [Install / uninstall](#install--uninstall)
- Internals: [Data](#data), [Backfill](#backfill), [Hooks](#hooks) ([Async hooks](#async-hooks)),
  [State](#state)
- Features: [Links & integrations](#links--integrations),
  [Updates (retained notes)](#updates-retained-notes), [Permission denials](#permission-denials),
  [Plan usage and context](#plan-usage-and-context), [Menu bar icon](#menu-bar-icon),
  [Notifications](#notifications), [Sounds](#sounds), [Search](#search), [Help](#help)
- Reference: [Configuration (config.json)](#configuration-configjson),
  [CLI reference](#cli-reference), [Diagnostics](#diagnostics)

## Install / uninstall

All setup is done by the scripts in `scripts/`; nothing here should be hand-edited.

```
scripts/install.sh [--no-hooks] [--no-app] [--dry-run] [--prefix DIR] [--enable-codex-hooks]
                   [--keep-build-cache]
scripts/uninstall.sh [--no-hooks] [--no-app] [--purge-data] [--dry-run] [--prefix DIR]
```

`install.sh` checks prerequisites (`python3` >= 3.11, and Xcode Command Line Tools / `swift`
unless `--no-app`), builds and installs the menu bar app via `scripts/build-app.sh`, installs
hooks for whichever of Claude Code / Codex are present on this machine, and imports the last 30
days of session history. It is idempotent — re-run it any time to pick up an upgrade, including
after installing Claude Code or Codex *for the first time*: both are detected via `~/.claude` /
`~/.codex` or `claude`/`codex` on `PATH`, so a tool that didn't exist yet at install time gets no
hooks until you re-run `install.sh`. Pass `--dry-run` first to see exactly what would change
(including a diff of `~/.claude/settings.json` and `~/.codex/hooks.json`) before it touches
anything.

Xcode Command Line Tools / `swift` are optional, not a hard requirement: if either is missing,
`install.sh` prints a warning, skips the app build and install step on its own (you don't need to
pass `--no-app` yourself), and still exits 0 — hooks and backfill are installed normally, you just
get no menu bar app. Install Xcode Command Line Tools and re-run `install.sh` later to add it.
Command Line Tools older than 16 are different: they are found, but can't build the app (it needs
Swift 6), so the install stops with an error at that step, before the hooks and the backfill. Update
them in Software Update, or pass `--no-app`.

Once everything has succeeded and the app is installed, `install.sh` removes SwiftPM's build cache
`app/.build` (about 800 MB) from the checkout, so the next build is a full one. Pass
`--keep-build-cache` when you install repeatedly while developing. The cache also stays with
`--no-app`, after any failure, and, with a `note:`, while another build is using it.

`install.sh` looks for an interpreter in this order: `AGENTBOARD_PYTHON3` (an explicit path, if
set), then `python3`, then `python3.14`, `python3.13`, `python3.12`, `python3.11` on `PATH`, taking
the first that is `>= 3.11` -- so a Mac whose bare `python3` is an older system or Homebrew
build still installs fine as long as a newer versioned one is present (`brew install
python@3.12`). Whichever it picks is the one install.sh (and `build-app.sh`) pin into
the installed/bundled `bin/agentboard` copies' shebang line, by absolute path. This matters
because `/usr/bin/env python3` — what the repo checkout itself uses — re-resolves `PATH` every
time it runs, so a hook launched by Claude/Codex, or the app launched at login, can land on
whatever `python3` is first on *that* process's `PATH` (commonly macOS's own `/usr/bin/python3`,
which is too old). Pinning the exact interpreter at install time avoids that; if a hook ever is
invoked under an interpreter older than 3.11 anyway, it fails soft — it logs to
`hook-errors.log` and exits 0 rather than crashing. The hook *command string* registered in
`settings.json`/`hooks.json` never changes because of this, so Codex users never need to re-trust
hooks over an interpreter change alone.

If AgentBoard's app is already running from the same location `install.sh` is about to install
to, `install.sh` quits it only after the new build succeeds (a failed build leaves the running
app alone) and relaunches the new one once installed. Every `AgentBoard` process on the machine
is checked (not just the first one `pgrep` happens to return) and matched by its actual running
executable path against the target bundle; only a match is sent `SIGTERM` directly (never
`osascript ... quit app "AgentBoard"`, which addresses by name and would just as happily quit a
copy running from somewhere else), with up to 5 seconds to exit before a `SIGKILL` fallback. An
app running from somewhere else (a different `--prefix`) is left untouched. `--prefix` itself is
normalized before any of this (made absolute, trailing slash stripped, symlinks resolved) so a
relative path, a trailing slash, or a symlinked ancestor all compare equal — `uninstall.sh --prefix
DIR` applies the exact same quit logic before removing the bundle.

Codex 0.124 and newer run hooks by default; only `hooks = false` under `[features]` in
`~/.codex/config.toml` turns them off. Older Codex needs `[features]` / `hooks = true` there
before it will act on `~/.codex/hooks.json` at all. `install.sh` never edits that file on its own
(it's your config, same as the rest of `config.toml`), but it reads it and runs `codex --version`
(2 s timeout) to decide what to say: nothing when the flag is `true` or Codex is 0.124 or newer; a
warning naming the line when `hooks = false` (or its deprecated alias `codex_hooks = false`) is
set, whatever the version; a warning with the exact snippet to add when Codex is older than 0.124
and the flag isn't set; and one softer line when the version can't be read. Pass
`--enable-codex-hooks` to have `install.sh` set it for you: on Codex 0.124 or newer with no
`hooks = false` it leaves the file alone and says so; with the deprecated `codex_hooks = false` it
refuses and asks you to delete that line (the Codex docs do not say which key wins when both are
set, and the patcher only ever adds lines); otherwise it backs up `config.toml` first,
then makes the smallest possible textual edit (add `hooks = true` under an existing `[features]`
section, or append a new one) — it never rewrites the file through a TOML parser/serializer, so
every other byte, including comments, is preserved. Either way, the first time hooks are registered (and on every later
`install.sh` re-run while they're still present) you'll see a reminder to run `/hooks` inside
Codex to trust them — Codex won't act on a hook it hasn't been told to trust, same as Claude Code.

**Layered Claude settings (claude-skills).** When `~/.claude/settings.base.json` exists and
`~/.claude/settings.json` is a real file (not a symlink), `settings.json` is generated by
claude-skills' `build-settings.py` from the base, every `~/.claude/settings.d/*.json` layer and
its repo file; an edit to `settings.json` alone shows up there as drift. On such a machine the
Claude hooks go in the `~/.claude/settings.d/60-agentboard.json` layer and `install-hooks`
rebuilds `settings.json` with the builder; a hand-made layer is adopted (entries rewritten in
place, nothing duplicated, other keys kept), and AgentBoard entries an earlier `--adopt` folded
into `settings.base.json` are moved out of it (after a backup). Re-running changes nothing: the
builder's `--check` runs first. Hooks written straight into `settings.json` by an older install
are drift of AgentBoard's own, so that rebuild uses `--force` (the builder backs the file up);
any other drift, or a refusal, stops with the builder's message and exit 1, the layer already
written: settle it with `build-settings.py --adopt` or `--force` and re-run. The builder is
found as `$AGENTBOARD_SETTINGS_BUILDER`, else the `builder.script` recorded in
`~/.claude/.settings.built.json` (when that record is for this `settings.json`), else
`~/.claude/build-settings.py`. With none, `install-hooks` writes the layer and also edits
`settings.json` directly so the hooks work at once, warning that the next claude-skills build
reports that edit as drift and that its `--force` is safe. After a rebuild it checks that every
event has exactly one AgentBoard hook with this command, else warns and exits 1 (a copy in
another layer or the claude-skills repo file). `uninstall-hooks` deletes the layer (or, when it
holds other hooks or keys, removes only AgentBoard's entries) whether or not the setup is
layered, then rebuilds and checks no AgentBoard hook is left; with no builder it strips
`settings.json` directly. `--dry-run` shows the layer's diff and the builder's would-be diff of
`settings.json`, built from a temp copy of `settings.d/`, and writes nothing.

**Codex users: re-trust AgentBoard's hooks after upgrading.** Codex records trust against each
hook's exact entry and skips a changed one until you trust it again. The upgrade that made the
mid-turn hooks async (see [Async hooks](#async-hooks) below) changes four existing entries in `~/.codex/hooks.json`
(`PreToolUse`, `PostToolUse`, `SubagentStart`, `SubagentStop`), and `install.sh` prints a warning
naming them. Run `/hooks` in Codex and trust them, or AgentBoard shows no Codex tool activity
until you do. Prompts, turn ends and permission prompts keep being recorded meanwhile, since
those hooks did not change. This happens once: later re-runs leave every entry byte-identical.

`uninstall.sh` removes whatever `install.sh` added, and documents what it restores versus leaves
in place:

- Only the hook entries it registered itself are removed from `settings.json`/`hooks.json` — any
  other hooks sharing the same event, including ones in the exact same matcher group, are left
  alone. If install-hooks' change was the *only* change ever made to the file (nothing else has
  touched it since), the file is restored byte-for-byte from the backup `install-hooks` made,
  rather than re-serialized — so hand formatting, key order, and any non-ASCII content come back
  exactly as they were. If `install.sh` was the one
  that created the file (there was none before), and removing AgentBoard's entries leaves nothing
  else in it, `uninstall.sh` deletes the file instead of leaving behind an empty `{"hooks": {}}`
  that never existed before; that bookkeeping lives in a small install manifest under
  `$AGENTBOARD_HOME`.
- The installed app, the `core` symlink, and its entire version store (`core.d/`) are removed
  (see the core copy layout below) — but only if `core` still points into a store `uninstall.sh`
  recognizes as its own; otherwise it refuses and leaves both alone (see below).
- `--enable-codex-hooks`' edit to an existing `~/.codex/config.toml` (`[features]` /
  `hooks = true`) is **not** reversed by `uninstall.sh` — only its own backup file
  (`config.toml.agentboard-bak-<timestamp>`) is left beside it. That flag is a Codex-wide config
  choice, not something `uninstall.sh` should silently undo; restore the backup yourself if you
  want it reverted. A `config.toml` that `--enable-codex-hooks` created (none existed before, so
  there is no backup) is deleted, but only while it still holds nothing but that setting.
- The data directory is left in place unless you pass `--purge-data`.
- Paired Macs' lines are removed from this Mac's `~/.ssh/authorized_keys`, and no other key is
  touched. Remote Login stays on if you turned it on for pairing. The other Macs are not told: each
  still lists this one until you click **Remove** next to it in Settings → Machines there, and
  shows its last-known sessions until then or for `peer_stale_days` (default 7).
- An app installed with `--prefix DIR` is found only when `uninstall.sh` gets the same `--prefix`.

Both scripts resolve all paths relative to the repository they live in — there's nothing to edit
for a different checkout location or a different Mac.

Hooks never run against this repo checkout directly. `install.sh` copies `core/` into a stable
location (default `~/.local/share/agentboard/core`, overridable via `AGENTBOARD_CORE_DIR`) and
that copy is what hooks, `install-hooks`, and `backfill` actually run from — so a code edit here
only takes effect once you re-run `scripts/install.sh`. The installed CLI is
`~/.local/share/agentboard/core/bin/agentboard`. It is not put on your `PATH`, so give the full
path wherever this file says to run `agentboard …` yourself. This is separate from `$AGENTBOARD_HOME`
(the data dir, see [Data](#data) below); the default avoids the space in "Application Support" because hook
commands run through a shell.

That installed `core` path is a **symlink**, not a plain directory. Every version it has ever
pointed at lives in one dedicated sibling directory, `core.d/` (i.e. `<INSTALLED_CORE_DIR>.d` —
`~/.local/share/agentboard/core.d` by default), never loose next to `core` itself: each version is
`core.d/<UTC timestamp>-<short id>/`, and `core.d/` itself carries a marker file
(`.agentboard-core-store`) identifying it as AgentBoard's own. Scoping versions to a store named
after the exact link they belong to, rather than a shared parent directory, is what lets two
installs coexist safely — a custom `AGENTBOARD_CORE_DIR` right next to the default one, or two
machines' worth of installs under a shared parent — since each install's versions can never be
confused with (or accidentally deleted by) another's.

Re-running `install.sh` stages a fresh version inside `core.d/`, then atomically repoints `core`
at it (`mv -fh`, which replaces the symlink itself without ever following it, so `core` is never
briefly missing or half-written), and only then prunes every other version out of `core.d/`. That
prune step (also run by an EXIT trap on any failure or signal) always re-reads where `core`
*currently* points before deleting anything, rather than trusting a value computed earlier in the
run — so even a `SIGTERM`/`SIGHUP` landing right as the swap completes can't make it delete the
version `core` now points at. A hook firing mid-upgrade — on a busy machine, or a re-run that
races a live session — always sees either the complete old version or the complete new one, never
a partial one; the hook *command string* registered in `settings.json`/`hooks.json` is unaffected
either way, since it always names the stable `core` symlink path, never a specific version
directory.

Before touching an existing `core`, `install.sh` checks what it already is: missing (a fresh
install), or a symlink into its own marked `core.d/` (an ordinary upgrade). Anything else — a real
directory (including a source checkout's own `core/`), a symlink `install.sh` doesn't recognize
(such as a developer's own symlink to a live checkout), or an unmarked or symlinked `core.d/` —
makes it refuse outright, printing why and changing nothing. `uninstall.sh` applies the identical
check before removing anything: it only ever removes `core` and `core.d/` together, and only when
`core` points into its own marked store.

Installs from before this versioning scheme (anything with a real directory, rather than a
symlink, at `core`) aren't migrated automatically — move the existing one aside once, e.g.:

```
mv ~/.local/share/agentboard/core ~/.local/share/agentboard/core.old
```

and re-run `install.sh` (or set `AGENTBOARD_CORE_DIR` to a new location instead).

### Building the app

`install.sh` builds the app only through `scripts/build-app.sh [--no-install] [--prefix DIR]
[--verbose]`, which runs `swift build -c release` in `app/`, assembles
`app/build/AgentBoard.app` (bundled `core/` CLI, the app icon `app/Resources/AppIcon.icns`,
`Info.plist`, ad-hoc signature) and, without `--no-install`, copies it to `--prefix` (default `~/Applications`). It is quiet: on success it
prints one line (`built app/build/AgentBoard.app`, or `built and installed <path>`); on failure,
the compiler's `error:` lines and `full log: app/build/build-app.log`. That log holds the step
lines and the full `swift build` output, and is kept only when the build fails or is interrupted.
`--verbose` or `AGENTBOARD_VERBOSE=1` (which `install.sh` passes through) prints everything as it
runs. The script removes its temp files and waits for another build in the same checkout (see
[Testing](DEVELOPMENT.md#testing)).

The app's version is `__version__` in `core/agentboard/__init__.py`, the only place it is written:
the script puts it in `CFBundleShortVersionString` and `CFBundleVersion`, and stops before the build
if that line is not a plain `"N.N.N"`. Since an install comes from a checkout, the version alone does
not say which code it has, so the `AgentBoardCommit` key holds the short commit, with `-dirty` when the
build may hold code that commit does not: a tracked file was modified, or `app/Sources` or `core` has
a new file that git neither tracks nor ignores. New files elsewhere do not count. The key is left out
when the folder is not itself the top of a git checkout, such as an unpacked source zip.

Before building, it checks that the default macOS SDK can expand SwiftUI's `@State` and
`@AppStorage` with this toolchain, by typechecking a five-line SwiftUI view. Newer SDKs declare
those as macros from a SwiftUIMacros compiler plugin, and a Command Line Tools release can ship
a default SDK that needs the plugin without shipping the plugin. When the check fails for that
reason, `build-app.sh` builds against the newest older `MacOSX*.sdk` in the same directory as
the default SDK that passes the same check, and prints one line:

```
note: the default macOS SDK (<version>) can't expand SwiftUI macros with this toolchain; building with MacOSX<older>.sdk (<older>). Set AGENTBOARD_SDKROOT=default to skip this check.
```

The check decides only by what it finds, never by the macOS or Swift version, so with full Xcode
selected, or a Command Line Tools release whose default SDK works, it passes and nothing changes.
If no older SDK works either, a `warning:` line says so and the build runs with the default SDK,
so the real compiler error shows; install Xcode, or point `AGENTBOARD_SDKROOT` at a working SDK.
If the check itself can't run (a timeout, no compiler, any other error), a `note:` line gives
the reason and the default SDK is used. `AGENTBOARD_SDKROOT=default` skips the check,
`AGENTBOARD_SDKROOT=<sdk dir>` builds with that SDK, and an `SDKROOT` already set in the
environment is used as is. The app's deployment target stays macOS 14 whichever SDK builds it.
If SwiftPM ever reports module-cache mismatches after the SDK changed,
`scripts/build-app.sh --clean` (the same as `rm -rf app/.build`) clears them. It removes that
directory, about 800 MB, and exits without building; the next build is a full one. It waits for a
build that is using the directory, or with `--no-wait` exits 1 instead.
`scripts/swift-test.sh` applies the same check to the app's tests (see
[Testing](DEVELOPMENT.md#testing)).

The app reads these environment variables at launch, for development only:

| Variable | Meaning |
| --- | --- |
| `AGENTBOARD_USE_FIXTURE=1` | Run on the bundled sample snapshot instead of the CLI. |
| `AGENTBOARD_FIXTURE_PATH` | Run on this snapshot JSON file instead of the CLI. |
| `AGENTBOARD_OPEN_AT_LAUNCH` | Open a window at launch: `settings`, `settings:<tab>` (`general`, `menuBar`, `notifications`, `machines` or `advanced`), `dashboard`, `dashboard:<session key>` to also select that session (the `key` in `snapshot --json`), or `about`. Any other value opens nothing. |
| `AGENTBOARD_NO_HOTKEY=1` | Don't register the ⌃⌥⌘A hotkey, so a second copy can run beside the installed app. |

## Data

Everything AgentBoard knows lives in one sqlite database:

```
~/Library/Application Support/AgentBoard/agentboard.db
```

Override the whole data directory with the `AGENTBOARD_HOME` environment variable (tests always
do this, pointed at a throwaway temp directory — nothing in this project ever touches the real
path above during a test run).

The schema (see `core/agentboard/db.py`) has these tables:

- `events` — an append-only log of every hook event ever received, per `(tool, session_id)`.
- `sessions` — one row per session: cwd, branch, title, prompts, last activity, liveness
  bookkeeping (pid, terminal info), a free-form `status_text`/`status_until` set via
  `agentboard status`, the model it last ran with its context size (`model`,
  `context_tokens`, `context_at`; see [Plan usage and context](#plan-usage-and-context) below), and the permission mode
  its newest parent hook event reported (`permission_mode`; see [Hooks](#hooks) below), and for
  Claude sessions how it was started (`entrypoint`: `cli`, `claude-desktop`, `sdk-cli`, ...; see
  [Claude desktop app sessions](#links--integrations) below).
- `triage` — the user's own done/snoozed/open decision for a session.
- `links` — PRs, tickets, or arbitrary URLs associated with a session, from whatever source
  reported them (see [Links](#links--integrations) below).
- `notes` — retained updates: the few things a session said that are worth keeping (see [Updates](#updates-retained-notes)
  below), deduplicated per session with a repeat count, kept until dismissed. `notes_meta`
  records which recorded events `notes --rebuild` has already replayed.

Migrations are tracked with `PRAGMA user_version`; `db.connect()` applies any pending ones.

**Retention.** The app runs `agentboard prune --auto` after its launch backfill and every 6 hours;
the CLI itself gates it to one real run a day (`notes_meta.last_prune_at`, epoch seconds), so a
second app instance or a manual run cannot double it up. Each run:

- deletes sessions idle longer than `prune_days` (default 90), with all their events, triage,
  links and notes, except a session that still has an open `needs_you` note, a PR awaiting you, an
  active snooze or a live process (for a Claude session, only while `~/.claude/sessions/<pid>.json`
  still names it, so a crashed session whose pid was reused still ages out); those are skipped and
  counted in the `cli.prune` log line;
- compacts: deletes tool-use and subagent events (`PreToolUse`, `PostToolUse`,
  `PostToolUseFailure`, `SubagentStart`, `SubagentStop`, `PreCompact`, `PostCompact`,
  `CwdChanged`, `ElicitationResult`, `PermissionDenied`) older than
  `compact_days` (default 7), from every session, live or ended. They are most of the table and
  are not read for state once the turn is over; `PermissionDenied` rows also back the dashboard's
  Denials list, so this compaction ends a denial's 7 days there, cleared or not. Prompts, `Stop`s,
  notifications and session start/end rows are kept;
- deletes dismissed notes older than `prune_days`;
- runs `VACUUM` when the free pages exceed 8 MB and a quarter of the file, at most once a week
  (`notes_meta.last_vacuum_at`).

`0` for either window means never. `agentboard prune --dry-run` prints what a run would delete.

Next to the database live `agentboard.log` and `agentboard.log.1`, the diagnostic log (see
[Diagnostics](#diagnostics) below), `hook-errors.log`, the hook's own failure log, and the `usage/` folder of
plan-usage files (see [Plan usage and context](#plan-usage-and-context) below).

## Backfill

`agentboard backfill [--days 30]` imports Claude Code transcripts
(`~/.claude/projects/*/*.jsonl`) and Codex rollouts (`~/.codex/sessions/*/*/*/rollout-*.jsonl`)
modified within the window. It streams files rather than loading them whole, and is idempotent:
re-running it never overwrites a field a live hook already set, only fills in ones that are
still `NULL` — except the title, which hooks never write: a newer Claude Code title replaces an
older one, a `/rename` (custom title) beats any generated one, and a first-prompt fallback never
replaces a real title. With `generated_session_names` on, a session name that matches a title the
session already had on the board (exactly, or as a prefix of 20 or more characters) is taken as
set by a hook, not by `/rename`: it counts as generated, and a title it had pinned is released.
While the hook's name repeats the board's own title, a newer title from Claude Code itself isn't
picked up; a retitle or `agentboard title` still changes it.

The open-todo count (`todos_open`) needs the whole transcript (task updates are deltas), so it is
scanned incrementally: each session stores the byte offset the scan reached and the task state at
that point, and the next run (the hook starts a single-session `backfill --session` after every
`Stop`) reads only what was appended since. A trailing line Claude Code is still writing is left
for the next run, and a transcript that shrank or was rewritten restarts the scan from the
beginning. Transcripts are parsed with no database transaction open; each session is then written
in its own short transaction, so hooks never wait on a long backfill.

The model and context size (see [Plan usage and context](#plan-usage-and-context)) are read from the same tail scan and follow
their own rule on hook and backfill rows alike: a parsed model replaces the stored one, a parsed
context size replaces it only when it was measured at least as recently, and neither is cleared
(the one exception is a `/compact` `SessionStart` without a size, which marks the size unknown).
A Codex rollout's tail scan also picks up the plan's rate limits from the newest `token_count`
event it parses, which the backfill keeps in `usage/codex.json` (the newest across all rollouts).

## Hooks

`agentboard hook --tool claude|codex` is registered for every lifecycle event in both tools. It
reads one JSON payload from stdin, records it, and **always exits 0 and prints nothing to
stdout** — Claude Code folds a hook's stdout into the model's context for `SessionStart` /
`UserPromptSubmit`, so any output there would leak into the conversation. Every exception is
caught and logged to `$AGENTBOARD_HOME/hook-errors.log` (capped at ~1 MB) instead of surfacing.

Claude Code events registered: `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`,
`PostToolUseFailure`, `PermissionRequest`, `Notification`, `Stop`, `StopFailure`, `SubagentStart`,
`SubagentStop`, `SessionEnd`, and these newer ones (an older Claude Code never fires them, so their
entries are inert there):

- `PreCompact` / `PostCompact` — compaction: activity mid-turn; after a finished turn (a `/compact`
  at an idle prompt) the turn is kept. Only `trigger` is stored, never the summary.
- `CwdChanged` — a `cd` or `EnterWorktree` in the main conversation: updates the session's
  directory and re-reads its branch at once; like compaction, it keeps a finished turn.
- `Elicitation` / `ElicitationResult` — an MCP server asks you something: `needs_you` with
  "<server>: <question>" until you answer (see [State](#state)). The link and your answer are never stored.
- `PermissionDenied` — auto mode's classifier blocked a tool call: recorded (tool name, reason,
  MCP server) as activity, since Claude carries on; repeated blocks come back as a
  `PermissionRequest`. Listed in the dashboard's Denials row and the session detail (see
  [Permission denials](#permission-denials)); never a state change or an update.
- `PostModelSwitch` — `/model`, an automatic fallback or the restore on resume: stores the new
  model and context size, and never changes the session's state.

Every parent event's `permission_mode` (`default`, `plan`, `acceptEdits`, `auto`, `dontAsk`,
`bypassPermissions`) is stored on the session (`sessions.permission_mode`) and shown as a small tag
on the row while the session is live and not done; a subagent's is ignored. Codex payloads are not
known to carry it. A mode change at an idle prompt (Shift+Tab) fires no hook, so the tag is as of
the last hook event and catches up with the session's next one.

Deliberately **not** registered, so nobody adds them by hand later:

- `WorktreeCreate` / `WorktreeRemove` — a registered `WorktreeCreate` hook *replaces* Claude Code's
  own `git worktree` step and must print the new worktree's path; AgentBoard's hook prints nothing,
  so registering it would break `claude --worktree`, `EnterWorktree` and worktree-isolated
  subagents (and a no-op `WorktreeRemove` would leave worktrees on disk). `CwdChanged` already
  covers the move into a worktree.
- `TaskCreated` / `TaskCompleted` — one synchronous hook per task, for a delta the transcript
  re-parse at every `Stop` already recomputes.
- `TeammateIdle`, `MessageDisplay`, `PostToolBatch`, `PreModelSwitch` — agent teams only, output
  held until the hook returns, once per parallel tool batch, and redundant with `PostModelSwitch`.

It targets well under 50 ms per call. The only things that ever shell out are:

- `git -C <cwd> branch --show-current`, and only when the branch can't be read straight from
  the repository's `HEAD` file (which is how it is normally read: one git call costs most of the
  50 ms budget). The branch is re-read on `SessionStart` / `UserPromptSubmit` and on the parent
  `Stop` / `SessionEnd` (so a branch created mid-turn is seen once the session goes idle or
  exits), on a parent `CwdChanged` (a `cd` or `EnterWorktree` moved the session; the branch is
  then stored as read, so a move out of every repository clears it), or whenever a session's
  branch is still unknown. Outside a repository that last case costs one git process per event
  until the session is back inside one.
- A short, targeted `ps` walk (at most 5 hops) to find the actual `claude`/`codex` process above
  the hook's immediate parent, recorded once per session the same way the branch is.

### Async hooks

The high-frequency mid-turn events are registered with `"async": true`, so a hook that stalls
(for example on a busy sqlite write lock) never holds up the tool call that fired it:

- Claude Code: `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `SubagentStart`,
  `SubagentStop` (about 87% of all hook calls).
- Codex: `PreToolUse`, `PostToolUse`, `SubagentStart`, `SubagentStop` (Codex has no
  `PostToolUseFailure`).

The hook never returns a decision, so no event has to be synchronous for its result. The rest
stay synchronous anyway: `UserPromptSubmit`, `Stop`, `StopFailure`, `Interrupt` and `SessionEnd`
are turn boundaries that several queries order by event id, so their hooks must commit in
firing order; `UserPromptSubmit` and `SessionStart` also find the session's process and
terminal; `claude -p` and Codex cancel background hooks at teardown, which would lose a `Stop` or
`SessionEnd`; and `PermissionRequest`, `Notification`, `Elicitation` and the other newer events
are rare. The sets live in `hook.ASYNC_EVENTS`.

Claude Code does not kill an async hook at its `timeout` (Codex does, on background hooks too),
so the hook bounds itself: sqlite waits at most 5 s for the lock, `git` 1 s, and the `ps` walk at
most 5 hops of 1 s each. A stalled async hook finishes late and still records its event.

Async hooks can commit out of order, so each event's `ts` is the hook process's start time,
stamped by `bin/agentboard` before any import. An async event that commits after a settled
state (a finished turn, a needs-you state or an ended session) stamped later than its own start
is still stored in `events` but does not change the session's state, its times, its todo count
or its background-task count. One exception: a stale `SubagentStop` stamped less than
`STALE_JITTER_SECS` (1 s) before the settled state still lowers the background-task count. A
background subagent that finishes a few ms after the parent `Stop` listed it can be stamped
before that `Stop`, and skipping it would leave the finished row on "waiting on 1 background
task" until the next `Stop`. The cost is that a stalled `SubagentStop` that really fired up to
1 s before the `Stop` (so the `Stop` no longer counted it) lowers the count of another subagent
still running, and the row can read as finished while that one runs. A stale `SubagentStop`
more than 1 s early that lands on a settled state other than a parent `Stop` (a mid-turn
permission request, say) leaves the count one too high until the next `Stop`, which rewrites
it. No event moves
`last_event_at` or `updated_at` backwards. A
parent async `PreToolUse` stamped less than a second after a needs-you state (a permission
request, a question, a plan approval, an MCP elicitation) also keeps the row in Needs you: it is
the same tool call, whose permission prompt can be stamped first. For Codex this assumes that,
like Claude Code, Codex fires a tool's `PreToolUse` before its `PermissionRequest`. The Codex
hooks docs don't say so (they only list `PreToolUse` first), and it is untested against a real
Codex. If Codex fires `PreToolUse` after the user approves instead, an approval given within a
second of the prompt leaves the row in Needs you while the tool runs, until its `PostToolUse`.

Known limitation (not changed by async hooks): in a batch of parallel tool calls where one call
needs permission and the others don't, the others' `PostToolUse` events land after the
`PermissionRequest` and flip the row to Running until Claude Code's `permission_prompt`
notification about 6 s later.

Install/remove the hooks with:

```
agentboard install-hooks [--claude] [--codex] [--dry-run]
agentboard uninstall-hooks [--claude] [--codex] [--dry-run]
agentboard enable-codex-hooks [--dry-run]
```

Both `install-hooks`/`uninstall-hooks` back up the target file first
(`<file>.agentboard-bak-<timestamp>`; on a claude-skills layered setup the Claude target is
`~/.claude/settings.d/60-agentboard.json` and `settings.json` is rebuilt, see
[Install / uninstall](#install--uninstall)), append (or remove) one hook group per event, and are
idempotent — re-running detects the existing AgentBoard entry and leaves everything else (other
hooks, other settings keys, their ordering) untouched. An existing AgentBoard entry whose
command, `timeout` or `async` differs is rewritten in place, in whatever group it sits; when that
happens to Codex entries, `install-hooks` warns that Codex must re-trust them in `/hooks`
("would update" under `--dry-run`). If a target file isn't valid JSON,
install/uninstall prints an error naming that file, skips just that tool, and still processes the
other tool and the backfill step — the overall run exits non-zero at the end so the problem isn't
silently missed. `enable-codex-hooks` is the opt-in that sets Codex's `[features]` / `hooks = true`
in `~/.codex/config.toml` (see [Install / uninstall](#install--uninstall) above); it's normally invoked via
`install.sh --enable-codex-hooks` rather than directly. It is needed only for Codex older than
0.124, or to override an explicit `hooks = false`: when `codex --version` reports 0.124 or newer
and the flag isn't `false`, it prints that hooks are on by default and changes nothing (with or
without `--dry-run`).

## State

`agentboard snapshot [--json] [--all]` is the one thing the Swift app (and anything else) needs
to poll. It never touches the network and runs in well under 500 ms even with a few thousand
sessions. Each session is assigned exactly one `state`. The first of these that applies wins, so
`done`, `running`, `review` and `unconcluded` each come up more than once:

1. You marked it done: `done`.
2. A snooze that has not run out: `snoozed`.
3. It is blocked on you: `needs_you`.
4. It is in the middle of a turn: `running`, or `interrupted` once its process died or went quiet
   (`unconcluded` when that was over 24 hours ago).
5. A PR it opened awaits you: `review`.
6. You reopened it after it had ended: `unconcluded`.
7. Its PRs are merged or closed, or a link reported `DONE`: `done`.
8. It has ended: `done` after a clean exit with no todos left open, else `unconcluded`.
9. Its last turn left background tasks running: `running`.
10. An open update, or a finished turn that makes it your turn, under 24 hours old: `review`. A
    loop session idling between ticks is `running` instead of "your turn".
11. Anything else: `unconcluded`.

(see `core/agentboard/reconcile.py` and [SPEC.md](../SPEC.md) for the exact rules — permission requests and
failures mean `needs_you`, and so does an open `needs_you` note no newer prompt has answered (see
[Updates](#updates-retained-notes) below); live activity means `running`; a dead process or stale activity means
`interrupted`; anything not finished and not waiting on you is `unconcluded`).

A turn that failed on an API error (Claude Code's `StopFailure`) is `needs_you` with "<error>:
<first line of the message>", e.g. "rate_limit: API Error: Rate limit reached", and adds an
`error` note under Updates (repeats bump its count). The app shows `waiting_reason` in plain words
(display only; the JSON is unchanged): "Turn failed (rate limit): …" for a failure, "Needs
permission: Bash" for a bare tool name on a `needs_you` session, and a sentence for a raw
notification type such as `permission_prompt`. A glyph leads the line by kind
(`SessionDisplay.reasonKind`, from the same raw prefixes): a lock for a permission prompt, a
question bubble for a question, plan approval, link or input request, a warning triangle for a
failed turn; an MCP server's "<server>: <question>" gets none, since the snapshot cannot tell it
from other text. A usage-limit pause that needs you
(`quota_auto_resume_stale`: the limit reset while the Mac slept and the wait needs Enter;
`quota_auto_resume_disabled`: auto-resume is off) is `needs_you` too; an auto-resume
(`quota_auto_resume_fired`) or any new activity makes the session `running` again. An MCP server
asking you something (Claude Code's `Elicitation`, a form or a browser link) is `needs_you` with
"<server>: <first line of its question>" while the dialog is open; your answer
(`ElicitationResult`, whatever you chose) or the tool call finishing makes it `running` again.
The elicitation's link and your answer's content are never stored.

**Review always says what to do.** A session is `review` only with a concrete reason in
`waiting_reason`, which the row shows as its second line:

- "PR #N awaits your review" — the session opened a PR that nobody but automation has reviewed or
  commented on yet (see [Links](#links--integrations) below; "PR #N open, no response yet" when you and the session share
  one GitHub account). This holds even after the session exits, until you respond or it merges.
- the headline of an open `update` note newer than your last prompt, under a day old;
- "Your turn: <first line of its last message>" — an attended session stopped (or "Interrupted:
  your turn"), within 24 h of the end of that turn.

A loop session (its last prompt starts with a `note_unattended_prefixes` entry, or is one of the
crons its last Stop listed in `session_crons`) idling between ticks is not waiting on you: it is
`running` with "Loop idle between ticks" while its process is alive. A session whose last Stop
listed background tasks still in flight (Claude Code's `background_tasks`: subagents, shells,
monitors, ...) is `running` with "Waiting on N background task(s): <types>" (in the app, an
hourglass "N tasks" tag on the row's repo line instead of a reason line) until they finish,
then "Your turn". A background agent finishing after the turn, a compaction (including a
`/compact` typed at an idle prompt), a `cd` at an idle prompt, a local-only command typed at an
idle prompt (`/compact`, `/model`, a bare `/plan`, ...), a model switch (at any time) and a
resume of a live session never change a session's state; the finished turn keeps its time.
That includes a turn that ended in an API error: switching models with `/model` after a
`StopFailure` leaves the row in Needs you with the error, since nothing has been retried yet;
the next real prompt clears it.

Claude Code also writes `~/.claude/sessions/<pid>.json` with a `busy`/`idle` status; AgentBoard
reads it for every live Claude session as a tie-breaker when it is newer than the last hook
event: `idle` turns a stale activity event (a lost `Stop`) or a bare `SessionStart` into a
finished turn, and `busy` makes a finished or unknown one `running`; neither applies once the
process is gone. Other statuses (e.g. `shell`) carry no signal.
By default the snapshot excludes sessions marked `interactive: false` (non-interactive `claude -p`
/ SDK runs, Codex `exec` runs) and `done` sessions older than 7 days; `--all` includes everything.

Each session in the snapshot also carries four turn fields, which the app's turn-finish
notifications read (see [Notifications](#notifications)):

- `turn_finished_at`: the time of the session's newest `Stop` while nothing has happened since
  (no newer prompt, not ended, no background tasks still listed by that Stop or the session),
  else null. An idle reminder, a compaction or a background agent finishing never changes it,
  so one finished turn keeps one value.
- `turn_prompt_kind`: what started the latest turn: `human`, `loop`, `cron`, `injected` (a task
  notification or another agent's message), or null for rows recorded before prompt kinds.
- `background_tasks`: how many background tasks the last `Stop` listed (null when unknown).
- `turn_ends_background_wait`: true when the latest turn was injected right after a `Stop` that
  listed background tasks, i.e. the turn that reports a background task's result back.

Each session also carries `permission_mode`: the permission mode Claude Code reported on the
session's newest parent hook event (`default`, `plan`, `acceptEdits`, `auto`, `dontAsk`,
`bypassPermissions`, or a newer value as-is), null for Codex and for sessions no hook has
touched since the upgrade. The app shows it as a small icon under the row's tool badge (none for `default`, and
none once the session has ended or is done; the detail view's Permissions row still shows it).

`agentboard paths --json` reports the resolved data/db/core directories (`{"home": ..., "db":
..., "core": ...}`), honoring `AGENTBOARD_HOME` exactly the way the rest of the CLI does. The app
calls this once at launch so its directory watcher watches the same place the CLI actually
reads/writes, falling back to `AGENTBOARD_HOME`, then the same default above, only if the call
fails. A directory event triggers a refresh only when the database, its `-wal` file or
`config.json` changed since the last one that did (inode, size or modification time; an empty
file counts as missing): every `snapshot` run creates and deletes the WAL-mode database's
`-wal`/`-shm` files, so without that check each refresh would set off the next.

Mark a session's own triage state directly:

```
agentboard mark <tool> <session_id> done|open|snooze [--hours N] [--note TEXT] [--machine ID]
```

`done` and `snooze` also dismiss the session's open `needs_you` updates (see
[Updates](#updates-retained-notes)); `open` brings none back.
A new prompt in a session that was marked `done` reopens it automatically; a prompt Claude Code
injected itself (a finished background task, another agent's message; see [Updates](#updates-retained-notes)) does not,
and neither does a local-only command (`/model`, `/compact`, a bare `/plan` or `exit`, ...), which
starts no turn. A local-only command is not new work for the "pr merged" rule below either.

A session can also reach `done` on its own, surfaced as `auto_done: true` with a `done_reason` in
the snapshot; `done_reason: "manual"` and `auto_done: false` means a human marked it done:

- **"clean exit"** — you exited it (`/exit`, logout; for Codex, any end after a finished turn).
  An exited session goes out of sight (Show hidden / the dashboard's Done still list it) unless
  it opened a PR that awaits you (it stays in Review), has an open `needs_you` note, or left
  todos open (`unconcluded`, "N todos left open"). A PR that was already on the branch before
  the session started never keeps it around. Any other end (`/clear`, `/resume`) is
  `unconcluded`, "Ended (<reason>)".
- **"pr merged"** — every PR recorded for the session's *current* feature branch is merged or
  closed and you haven't prompted it since. A merged PR on an older branch, or on
  main/master/develop, never hides a session that moved on.
- **"link done"** — any link reports `DONE`.

`agentboard mark <tool> <id> open` after an exit rejects these for that session ("Reopened")
until it genuinely resumes (a new prompt clears the exit marker and makes it live again).

## Links & integrations

AgentBoard has no built-in knowledge of any specific ticket system, team, or host — it's meant
to work unmodified on anyone's Mac. Everything environment-specific comes in through one of
these generic mechanisms, all handled in `core/agentboard/links.py`:

1. **`agentboard link` / `agentboard status`** — any script or skill reports a link, or sets a
   free-form current-activity label, for the session it's running in:

   ```
   agentboard link --kind pr|ticket|url --ref REF [--url URL] [--state OPEN|MERGED|CLOSED|DONE] [--title T] [--branch B] [--session TOOL:ID]
   agentboard status --text "phase/label" [--ttl MIN] [--session TOOL:ID]
   agentboard status --model MODEL_ID [--context-tokens N] [--session TOOL:ID]
   agentboard title --text "what this session is doing" [--session TOOL:ID]
   ```

   A PR reported this way counts as the session's own work (see below). `--branch` records the
   PR's head branch (default: the session's current branch); a link keeps its branch when the
   session later moves on. A status text is shown as the row's title while it lasts, with the
   session's own title under it; on a Needs you row the title leads and the status text is under
   it (`SessionDisplay.primaryTitle`), so a status set while the session worked never stands in
   red for what it needs now. `--model` (any model id) and `--context-tokens` (the session's
   context size now) fill the row's model · context tag for an agent AgentBoard cannot read
   itself; give any of `--text`, `--model` and `--context-tokens`, and a context size never
   replaces a newer measurement (see [Plan usage and context](#plan-usage-and-context)). `agentboard title` names the session until the work moves on
   far enough for a generated retitle; a title you set yourself in Claude Code (`/rename`) is
   never replaced. A hook that sets Claude Code's session name looks just like `/rename`; if you
   run one that also passes its names to `agentboard title`, set `generated_session_names` to
   `true` in config.json so they don't pin the title. The catch: a `/rename` to a name the session
   already had on the board doesn't pin it either, so pick a new one.

   If `--session` is omitted, the session is resolved in order: a session-identifying
   environment variable the calling tool set (`CLAUDE_CODE_SESSION_ID`, `CODEX_SESSION_ID` /
   `CODEX_THREAD_ID`), then the caller's ancestor process tree matched against a recorded
   session pid, then the most recently active session whose cwd matches `$PWD`. If none of that
   resolves, the command prints a warning to stderr and still exits 0 — a missing or confused
   AgentBoard should never break the caller.

2. **Drop directory** — for tools that can't exec the CLI, drop a file in
   `$AGENTBOARD_HOME/inbox/*.json` shaped like
   `{"session": "tool:id" | null, "cwd": "...", "links": [...], "status": "...", "model": "...",
   "context_tokens": 51200, "context_at": "ISO 8601"}` (every field optional; `context_at`
   defaults to when the file is read, and a time later than that is clamped to it). It cannot set the
   session's title; only `agentboard title` does. It's ingested (using the same session resolution) and
   deleted the next time `agentboard snapshot` runs.

3. **Provider commands** — list external integrations in `$AGENTBOARD_HOME/config.json`:

   ```json
   {"providers": [{"name": "...", "command": ["..."]}]}
   ```

   `agentboard refresh-links` runs every provider on each run (30s timeout each), passing every session
   not marked done as JSON on stdin (`session`, `cwd`, `branch`, `title` and `first_prompt` each, so
   a provider sees titles, folders, branches and first prompts), and reads back
   `[{"session": "tool:id", "links": [...]}]` from stdout. This is how a
   team-specific integration plugs in without any code in AgentBoard itself; see
   `examples/providers/` for a fully generic example (reads git trailers).

4. **Plan usage files** — any agent or tool keeps `$AGENTBOARD_HOME/usage/<source>.json` with its
   plan-usage windows; each source gets its own line in the popover footer. The shape is in [Plan
   usage and context](#plan-usage-and-context) below.

5. **Built-in generic detectors**, both optional and silently skipped if unavailable:
   - A GitHub PR for the session's current branch, via `gh pr list` — only if `gh` is installed,
     and only during `refresh-links`, never `snapshot`. (Besides `refresh-links`, only peer sync
     uses the network: `peer-sync`, `peer-open`, and `focus`, `resume` and `mark` on a paired Mac's
     session.)
     Results are cached in the `links` table with the PR's head branch, creation and merge/close
     times; an
     `OPEN` PR is re-checked after 15 minutes, `MERGED`/`CLOSED` never again, and a branch change
     looks again. Every other `OPEN` PR link a session has (one it reported from `main`, say) is
     re-checked by URL with `gh pr view` on the same schedule.
   - Ticket references matched against the branch name and first prompt, using
     `"ticket_patterns": [{"regex": "...", "url": "https://.../{ref}"}]` in `config.json`.
     **Empty by default** — nothing is matched until you configure a pattern.

A link with `state: DONE`, or every PR on the session's current feature branch `MERGED`/`CLOSED`
with no prompt since, marks the session `done` automatically (see [State](#state) above).

**Owned PRs and "awaits you".** A PR is the session's own when the session reported it
(`agentboard link`, an inbox drop, a provider) or `gh` found it on the session's branch created
during the session; a PR inherited from the branch is shown but never keeps the session on the
board. An owned, open PR **awaits you** until someone other than automation reviews or comments
on it. `refresh-links` reads the PR's reviews and conversation comments and ignores GitHub bot
accounts, the PR's author, and any login listed in `config.json`:

```json
{"automation_logins": ["my-reviewer-bot", "my-author-bot"]}
```

`automation_logins` is empty by default; it is how a setup that runs extra accounts (a separate
reviewer bot, an author bot) declares them, and any integration may add to it. When the PR's
author *is* the logged-in account (you and the session share one account), that account's
reviews and comments count once they come while the session isn't mid-turn, and the reason reads
"PR #N open, no response yet". When the logged-in account is not the PR's author (you are the
default `gh` login and sessions open PRs with a separate token), your reviews and comments count
like anyone else's.

**PR buttons.** Popover and dashboard rows show one small button per PR that is not merged or closed (`#N`, green open,
gray while its state is unknown, outlined when it awaits you) that opens it in the browser without
focusing the terminal. They are the repo line's last item (`SessionRowLayout.repoTags`), after the
tmux, background-task and model tags, so they sit at the same place on every row. Merged and closed PRs get no button by default; **Settings → General →
Show closed and merged PRs** (`showClosedAndMergedPRs`, off by default) adds them, purple merged
and red closed. Past three shown PRs a "+N" (counting only shown PRs) opens the detail view, whose
Links section lists every link with its state either way. The setting is display-only: the
right-click menu and search still include every PR, and session states do not change.

**Titles that follow the work.** Claude Code names a session once, so a long-lived session keeps
its opening summary. `refresh-links` retitles a session once it has 5 new prompts since its last
retitle (or changed branch) by running the local `claude` CLI with Haiku on a short summary of
its recent prompts and replies, at most 5 sessions per run and once an hour per session. Tune or
turn it off in `config.json`:

```json
{"retitle_command": ["claude", "-p", "--model", "haiku", "--tools", "", "--strict-mcp-config",
                     "--no-session-persistence", "Name this session..."],
 "retitle_min_prompts": 5, "retitle_max_per_run": 5}
```

`"retitle_command": null` disables it; any command that reads the context on stdin and prints
a title works. The command runs with `AGENTBOARD_HOOK_SKIP=1`, so its own Claude session never
shows up on the board. The context it reads is copied from other sessions, so keep it
tool-free: the default passes `--tools ""` and `--strict-mcp-config` so the model cannot read
files or call anything while naming a session.

Terminal focus/resume support iTerm2 (`ITERM_SESSION_ID`) and Apple Terminal
(`TERM_SESSION_ID`); for anything else, `agentboard focus`/`resume` just activates the app by
`TERM_PROGRAM`.

**Sessions inside tmux.** The hook records the tmux server socket and pane from `$TMUX` and
`$TMUX_PANE` (environment only, no extra shell-out), and an event from a plain terminal clears
them again. Inside tmux the inherited iTerm/Terminal ids belong to whatever started the tmux
server, so `agentboard focus` ignores them and goes through tmux instead: it looks up the pane's
current tmux session (`display-message`; a gone pane or dead server fails with
`outcome=tmux_pane_gone`), selects its window and pane, then brings forward an iTerm2 or Terminal
tab that has a client attached to that tmux session (it asks the terminal to bring that window
forward but, unlike the plain iTerm2/Terminal path, doesn't verify that it reached the screen or
switched desktops). Those probes only look at apps that are
already running and never launch or activate one on a miss. With no attached client found, it
opens a **new** iTerm window running `tmux -S <socket> attach-session -t '$<id>'` (a shared
attach, never `-d`), or a Terminal window when iTerm isn't installed. tmux is found on `PATH`,
then at `/opt/homebrew/bin/tmux` and `/usr/local/bin/tmux`. Rows of a live tmux session show a
`tmux · <name>` tag (the name comes from one bounded `tmux list-panes -a` call per tmux server
per snapshot, so a rename shows up on the next poll), the detail view has a tmux row, and
dashboard search matches the tmux session name. An Automation refusal (-1743) from a probe or
the attach exits 4 `needs_automation`, as for plain iTerm2/Terminal sessions. Resume is unchanged.

**Claude desktop app sessions.** The Claude desktop app runs Claude Code itself, so its sessions
fire the same hooks and show up on the board. The hook records `$CLAUDE_CODE_ENTRYPOINT` (Claude
sessions only, environment only; `cli` in a terminal, `claude-desktop` from the desktop app), and
backfill fills it from the transcript's newest `entrypoint` when the hook never wrote one; the snapshot
reports it as `entrypoint` plus a `desktop` flag. A desktop row shows a desktop-window icon in its
fixed icon column; clicking the icon, the row's Focus action, double-click or Return opens the
session in the desktop app. Such a row is always focusable, alive or not, because the desktop app
owns the conversation; it never goes to a terminal, even if the session inherited the
`TERM_PROGRAM` of the shell that launched the app. `agentboard focus` looks the session up, at
click time only, in the desktop app's own session store
(`~/Library/Application Support/Claude/claude-code-sessions/<org>/<account>/local_<id>.json`,
matched by its `cliSessionId`) and runs `open "claude://code/continue?session=local_<id>"`; with
no match (or an archived session, or a failed `open`) it just brings the app forward with
`open -b com.anthropic.claudefordesktop`. The store and the link are internal to the desktop app
and may change between versions, so the lookup is read-only and bounded (newest files first, at
most 300 files and 2 seconds) and every failure falls back to plain activation; nothing touches
the network and `snapshot` never reads the store. Resume is hidden for desktop rows (resuming in a
terminal would fork the conversation away from the app); **Copy Resume Command** stays. Only the
Claude desktop app is recognised; other hosts' entrypoints are recorded but get no icon.

**Focus across desktops (Spaces).** For iTerm2 and Apple Terminal, `agentboard focus` finds the
session's tab, activates the terminal, waits until it is frontmost, and only then brings that
exact window forward (by its window id) and selects the tab; a minimized window is restored. The
CLI then checks, with the public CoreGraphics window list, that the window really came on screen
within 1.5 s. Nothing new is needed beyond the Automation permission focus already used: no
Accessibility, no Screen Recording (window titles are never read), no private APIs.

What has been verified: iTerm2 on one display, with System Settings → Desktop & Dock → "When
switching to an application, switch to a Space with open windows" on. There this order reached a
window on another desktop, a minimized window and a fullscreen window's Space. Apple Terminal, a
second display and that setting turned off are expected to behave the same but have not been
verified. Either way the check keeps focus honest: when macOS stays on the current desktop, focus
reports `space_not_reached` (exit 5) and the app's banner offers **Open Desktop & Dock Settings**.
A missing Automation permission is `needs_automation` (exit 4, with **Open Automation
Settings**). When the tab is gone, the terminal still comes forward but focus exits 1 and the
dashboard opens with "Couldn't find this session's tab". iTerm2 hotkey windows float over every
desktop and are not checked. Known limit: with Stage Manager on, a window in the side strip may
count as off screen.

## Updates (retained notes)

Sessions that run unattended print a final message every turn, and most of it is noise ("Quiet
tick, nothing changed."). The few messages a human actually has to read (a request for you, a
PR opened or merged, CI red, a plan ready, a repair, an API outage) are kept as **notes**: a
durable, cross-session list shown as **Updates** in the popover and the session detail, until you
dismiss them.

The hook classifies each parent (non-subagent) `Stop` message with generic prose rules in
`core/agentboard/notes.py`: a line starting with a marker (`USER_ACTION:` by default) is a
`needs_you` note in any turn; in an *unattended* turn (its latest parent, non-subagent prompt
starts with one of the configured prefixes, `# Autonomous loop` by default, or is one of the
session's scheduled crons) a transient failure
(`API Error`, `Request timed out`, ...) is an `error` note, idle and progress one-liners are
dropped, and a milestone (an `owner/repo#N` or `PR #N`, merged, approved, CI red/green, pushed,
opened, deployed, blocked, a URL, ...) or any message of 300+ characters is an `update` note.

Loop sessions mostly restate what is waiting, so these count as quiet (dropped, however long):

- a message that starts with idle wording: "Quiet", "Idle", "Nothing changed", "Nothing else
  changed", "Nothing new", "No change(s)", "Unchanged", "Still ..." ("Still quiet", "Still
  waiting"), "Holding", "Standing by", "Awaiting", ...;
- a message whose lead sentence only restates what waits on you ("Two things are still waiting
  on you:", "Both items are still waiting on you", "PR #5 still needs your `/ack-tested`", "PR #5
  is still blocked on your review", "The plan is still waiting for your approval"), unless that
  sentence also reports an event (merged, opened, deployed, filed, ...) or carries a link.

Either kind is still an `update` when it reports a hard event anywhere in the message (merged,
opened, filed, failed, CI red: "Nothing changed on the plan, but CI went red on PR #5"; not when
negated or pending, "PR #5 has not merged yet", "no tests failed", "None of the checks failed",
"needs to be merged", nor adjectival, "the merged PR", "PR #5 (merged yesterday)", "merged-upstream"
(while "I merged PR #7" counts), nor as
background in a since/until/once/if/unless clause, "the queue is empty since the logging work
merged"), or
news (a repair, a bug, a fix, something found or wrong, a heads-up) in 160+ characters. Softer events behind a quiet lead ("Nothing changed: PR #5 is
approved and deployed") restate a known state and stay quiet. A progress note on work another
agent is still doing ("still building", "still working", "holds the lock", "takes no action", "no
new work", "nothing new this tick", ...) is dropped too when it is under 400 characters and carries
no link, even without idle wording. A PR or issue reference makes a
milestone only the first time the session's notes (open or dismissed) mention that reference: "The
builder is still fixing PR #4's findings" is kept once, not every tick, while an event about it
("PR #4 merged", "opened", "deployed", "CI went red", "filed", "is now blocked") is kept every
time. A status ("ready for review", "in Pending") counts unless its own clause names only
references already seen ("Tick: PR #4 is in hand; the plan is ready for your review" is kept);
ordinals such as "step #2" are not references. A
repeat of an open note (same session, same kind, same first 200 characters once timestamps, clock
times, durations and tick counts are ignored; errors compare their first line only) bumps its count
(shown as "seen N times") instead of adding a row; a repeat of a dismissed note starts a new one.

**Injected prompts are not replies.** Claude Code starts some turns itself: a background task
finishing (`<task-notification>`), a message from another agent (`<agent-message ...>`) or
another session (`<cross-session-message ...>`). The hook records each parent prompt's kind
(`human`, `loop`, `cron` or `injected`, by `prompt_injected_prefixes`). An injected prompt still
makes the session `running` (Claude works on it), but it is not you answering: it does not reopen
a session you marked done, release an open `needs_you` note, turn a loop session into an attended
one (the turn keeps the kind of the prompt before it), count toward retitling, or replace the
session's first/last prompt. The knobs live in `config.json`, and those are the only ones:

```json
{"note_markers": ["USER_ACTION:"], "note_unattended_prefixes": ["# Autonomous loop"],
 "prompt_injected_prefixes": ["<task-notification>", "<agent-message", "<cross-session-message"]}
```

After changing `note_unattended_prefixes` or `prompt_injected_prefixes`, run `agentboard notes
--rebuild --reset` so the recorded prompts are re-classified and the notes replayed under the new
lists.

Anything can also add a note directly:

```
agentboard note --kind needs_you|update|error --text T [--session TOOL:ID]
agentboard notes [--session TOOL:ID] [--kind K ...] [--all] [--json]
agentboard notes --dismiss ID [ID ...] | --dismiss-all [--session TOOL:ID] [--kind K ...]
agentboard notes --rebuild [--days N] [--reset]
```

`--dismiss-all` dismisses every open note, listed in the app or not; `--session` narrows it to one
session and `--kind needs_you|update|error` (one or more) to those kinds, so
`notes --dismiss-all --session claude:ID --kind update error` clears a loop session's updates but
keeps its requests. `--kind` also filters a listing. Each item `notes --json` lists carries
`text` and the same `headline` as the snapshot's notes (its first marker line, else its first
line; see [Updates](#updates-retained-notes)), so an agent need not re-derive it.

`note` resolves the session exactly like `agentboard link` and, like it, warns and exits 0 when
it cannot. Inbox drop files and provider rows take the same shape in an optional `"notes"` key,
`[{"kind": "update", "text": "..."}]`; an entry with another kind or an empty text is skipped.

`notes --rebuild` replays the `Stop` messages already in the `events` table from before the notes
table existed (`install.sh` runs it after its backfill step), and a second run imports nothing.
Each rebuild first classifies any recorded prompt that has no kind yet; `--reset` re-classifies
all of them with the current prefix lists (keeping a prompt the hook recorded as a cron tick).
`--rebuild --days N` imports only the last N days, but still marks the older events as replayed, so
a later plain `--rebuild` skips them; only `--reset` revisits them. `--rebuild --reset` re-applies
changed rules: it drops the open notes it made itself (never dismissed ones, never ones added by
`note`, the inbox or a provider) and replays every recorded `Stop`, without reopening anything you
dismissed. Transcript backfill does not record per-turn `Stop` events, so notes start with what the
hook has recorded. `agentboard prune` drops dismissed notes older than its `prune_days` window (never,
when it is `0`), along with every note of a pruned session.

**An open `needs_you` note puts its session in `needs_you`** (red icon, notification, Needs you
section, the note's marker line as the waiting reason) until a newer prompt arrives in that
session or you dismiss the note. Manual done and snooze still win, and a permission prompt's own
reason wins over the note's.

**An open `needs_you` note clears by itself** (it is dismissed, exactly as if you clicked its x)
when you answer in its session or close the session out:

- a parent `UserPromptSubmit` whose prompt kind is `human` (or unclassified) dismisses the
  session's open `needs_you` notes the hook or a rebuild recorded (`source` `stop` or `backfill`).
  A loop tick, a cron firing, an injected prompt (`<task-notification>`, another agent's message),
  a subagent's prompt and a local-only command (`/model`, `/clear`, ...) leave them open;
- `agentboard mark TOOL ID done` and `mark ... snooze` (the app's **Mark done** and **Snooze**)
  dismiss the same notes; marking the session open again does not bring them back.

Focusing a session from AgentBoard does not clear anything. Notes from `agentboard note`, the
inbox or a provider are left alone (they would come back on the next refresh). A request the next
turn repeats after a clear is a new open note, so the session is red again; a repeat while the note
is still open raises its count. `notes --rebuild` applies the same rules while it replays, so a
`--reset` rebuild does not reopen an answered request.

In the popover, updates sit behind the **Updates** button next to the search field, so the
popover opens on the sessions. The button shows whenever any note is open, with the count the
current query keeps (uncapped, `UpdatesFeed.total`, in a neutral color: a request that needs you
already turns its session red and flashes the icon); one click shows the Updates panel above Needs
you, and the button or the panel's **Hide** closes it. Settings → Menu bar → Popover → **Updates panel**
picks when it shows: **Hidden until clicked** (default; `updatesPanelMode` `hiddenUntilClicked`)
closes it again every time the popover opens, **Remember last state** (`rememberLast`) keeps it
open or closed across opens and restarts (stored under `updatesPanelLastShown`), and **Always
shown** (`alwaysShown`) shows it with no button, split in two
(`UpdatesFeed.partitionForAlwaysShown`): `needs_you` rows and error rows (a grouped row with an
error among its notes included) sit above the sections with no compact limit, and the rest follow
the last section with the compact limit and their own **Show all N**, so an hours-old info note
never sits above a session that needs you. Each part has its own header ("Urgent updates" and
"Other updates" while both have rows, else "Updates") at the session headers' fixed caption size
rather than the Updates text size, no card, and a **Clear these** button that dismisses only its
own rows (a part alone keeps **Clear all** / **Clear matching**). **Updates text size** (`updatesFontSize`:
`small`, `default`, `large`; rows get more padding as the text grows) and **Updates listed before
Show all** (`updatesCompactLimit`: 3, 5 or 10, default 3) shape the panel. While the panel is closed
the popover lists no updates at all. The button turns red (`SessionColor.needsYou`) while any
session has an open `needs_you` note, counted with no query (`PopoverUpdatesSettings.openNeedsYouCount`, tinted by
`PopoverUpdatesSettings.buttonTint`, red even while the panel is open),
so a query kept from an earlier open never turns it grey, and its tooltip says how many need you;
the session's own row still shows Needs you while the note holds it there. While a query is set
and the panel is closed, a line under the search field says how many updates match, with **Show**
to open the panel; an open panel whose query keeps no update says so instead of disappearing.

The panel has a count and a clear button: each row shows the
kind (red bubble for needs you, red triangle for an error), the project followed by the session's
title (else its branch, so two notes of one project tell apart), one line of the message (its first marker line, `USER_ACTION:` by default, when it
has one; otherwise its first line: the snapshot's `headline`), "seen N times" for a repeated note and the time; a click opens the dashboard on the owning session, scrolled to that note's full text
and outlined (the session's context menu still has Focus), the chevron expands the full text in
place, and (x) dismisses it. The section is compact so it never pushes the sessions out of view: it lists
every `needs_you` note, but at most 3 other rows (`updatesCompactLimit`), with **Show all N** to expand it in place and
**Show fewer** to collapse it again. A session with two or more open update/error notes (a loop
session, in practice) gets one row: its newest note's text and time and `×N notes`, the session's
open update/error count; its chevron lists the notes (each with its own x), and its (x) dismisses
all of that session's open update/error notes (`notes --dismiss-all --session TOOL:ID --kind update
error`), never its `needs_you` notes, which always keep rows of their own. With an empty search,
**Clear all** runs `notes --dismiss-all`: every open note, including ones past the 20-per-session
list and on sessions the popover does not show. With a search, the button reads **Clear matching**
and dismisses every note the query keeps: all open notes of each session it matches on the
session's own fields, plus the notes it matches by their own text elsewhere. Its tooltip says
which. The session detail and the dashboard are not grouped or capped. The popover query filters it note by note: a note shows when the query
matches its own text or its session's fields (never a sibling note's text; a session's waiting
reason and last assistant message can repeat its newest note, so a term from them keeps all of its
notes). When a query hides an open `needs_you` note on a session in Review, Snoozed or Done, the
notice under the search field counts it in red ("1 update needs you"), whether the Updates panel is
open or closed, and the dashboard sidebar
warns the same way; a hidden session in Needs you or Interrupted is counted once, as a session. A
session row shows a small badge with its number of open updates. Clicking it (popover or dashboard
row) selects the session in the dashboard and scrolls its detail to its newest open `needs_you`
note, else its newest note, outlined; from the popover it also opens the dashboard and closes the
popover, and it never focuses the terminal. The session detail lists them in
full with a Dismiss button each, and the dashboard sidebar shows the total the filters keep,
counted note by note like the popover's Updates header. Totals count all open notes
(`notes_count`), not only the listed ones; the snapshot lists the newest 20 per session plus any
older open `needs_you` note (a request is never capped out), so a header shows "Updates (20 of 25)"
when some are not listed. Each listed note carries `text` (the full message) and `headline`: its
first line starting with a marker (`note_markers`, `USER_ACTION:` by default; leading markdown and
emphasis removed), else its first non-empty line. The app shows `headline` on collapsed rows and
falls back to the first line of `text` when an older CLI omits it.

After an upgrade that changes these rules, `agentboard notes --rebuild --reset` re-applies them to
the recorded history: it drops the open notes it made and replays every `Stop` through the new
rules, so earlier loop noise disappears, and it never reopens a dismissed note.

## Permission denials

Each `PermissionDenied` hook event (auto mode's classifier blocked a tool call) stays in `events`
with its tool name, its reason (Claude Code's wording, usually a category such as
`[Irreversible Local Destruction]`, capped at 4000 characters) and, for an MCP tool, its server.
The tool's input is never stored. A denial never changes a session's state and never makes an
update.

The snapshot gives each session `denials`, its newest 20 open (not cleared) denials, each
`{"id", "ts", "tool_name", "reason", "mcp_server", "subagent"}` with the reason cut to 300
characters, and `denials_count`, the uncapped open count; `counts.denials` sums `denials_count` over
the sessions the snapshot emits, so hidden sessions' denials count only with `--all`. One query on
a partial index (`idx_events_denials`) reads them; the snapshot stays network-free.

```
agentboard denials [--session TOOL:ID] [--all] [--json]
agentboard denials --dismiss ID [ID ...] | --dismiss-all [--session TOOL:ID]
```

The listing is newest first (`--all` includes cleared ones, with their `dismissed_at`). Clearing
sets `events.dismissed_at` on open `PermissionDenied` rows only (an id of another event changes
nothing) and touches no session, note or triage row. A cleared denial keeps its row until
compaction removes it with the other tool-use events after `compact_days` (7 by default), so a
denial is reviewable for 7 days whether cleared or not; raise `compact_days` to keep them longer.

In the dashboard, the sidebar's **Denials** row (below Done) counts the open denials the tool and
project pickers and the search keep; selecting it replaces the session list with them, newest
first: the session's project and title, the tool (`mcp__srv__x` with server `srv` reads
`srv › x`), the reason without its brackets, a **subagent** tag and the time. A click shows the
session in the detail column, double-click or Return focuses it, right-click gives its context
menu. Each row's x clears it; the header's **Clear all** runs `denials --dismiss-all` (every open
denial, hidden sessions included), and with a search or a picker set it reads **Clear matching**
and clears every denial of each session the filters match on its own fields plus the listed
denials matched by their own text. The session detail lists the session's denials with **Dismiss
All** (`denials --dismiss-all --session TOOL:ID`). Denials never reach the popover, the menu bar
icon or notifications, but a new one can play an optional sound (see [Sounds](#sounds)).

## Plan usage and context

**Plan usage.** The popover footer (above its buttons) and the dashboard sidebar (under the color
key) show one line per usage source that has numbers, led by the source's name and "usage"
(`UsageLine.heading`; a label that already says usage is kept as is), such as
`Claude usage · 5h 57% · 7d 70% · resets in 1h 55m` or `Codex usage · 5h 12% · 7d 31%`: the used percentage
of each limit window, in the source's order, and when the soonest one resets. A line turns orange
at 80% and red at 95% on any window. Hover it for each window's reset time, the file the numbers
came from and how old they are; once they are over an hour old the line says so
(`Claude usage as of 3h ago · ...`), because a source is only as fresh as its last report on this Mac
(use on another app or machine is missing until then). A window whose reset time has passed is
left out until newer numbers arrive; a spend window with dollars shows as `spend limit $314 of
$500`. Nothing about a plan, a billing model or a window name is built in: windows are labelled
from the data. **Settings → General → Show plan usage** (on by default) hides the lines.

Sources, all local files that every `snapshot` reads again (it never touches the network):

- **Claude Code's cache** `~/.claude/rate-limits.json`. It is undocumented (the same data the
  status line receives as `rate_limits`, which Claude Code has only on plans with usage limits,
  or behind a gateway that sets a spend limit), so it is read as a best-effort cache: every field
  validated, windows labelled from its keys by rule (`five_hour` → `5h`, `seven_day_opus` →
  `7d opus`, `spend_limit` → `spend limit`).
- **Codex.** When a Codex turn ends (and at the launch backfill), AgentBoard reads the
  `rate_limits` of the rollout's newest `token_count` event (the plan's primary and secondary
  windows, labelled from their length: `5h`, `7d`) and keeps them in
  `$AGENTBOARD_HOME/usage/codex.json`, never replacing newer numbers.
- **Any other agent or tool** keeps `$AGENTBOARD_HOME/usage/<source>.json` (the file name is the
  source's name) and replaces it whenever its numbers change, atomically (write a temporary file
  in the same folder, then rename it):

  ```json
  {"label": "My agent", "updated_at": "2026-10-26T12:00:00Z",
   "windows": [{"label": "5h", "used_percentage": 57, "resets_at": "2026-10-26T15:00:00Z"},
               {"label": "monthly", "used_percentage": 63, "used_usd": 314, "limit_usd": 500,
                "period": "monthly"}]}
  ```

  Only `windows` is required (each with a `label` and a numeric `used_percentage`); `label`
  defaults to the file name, `updated_at` (ISO 8601 or epoch seconds) to the file's modification
  time, and `resets_at` takes either form too.

Claude's cache is listed first, then the files by name, at most 8 sources of 8 windows each. Two
sources with the same name keep the one updated most recently, and a source not updated for 7
days is hidden. When there is no source at all, which is the normal case with an API key,
Bedrock or Vertex, most gateways, or no Claude, there is no line, no banner and no log line above
debug; a malformed file is skipped the same way.

**Model and context.** Each session row shows a small tag such as `Opus 5.5 · 308k` or
`gpt-5-codex · 45k` at the right end of the row, after any PR buttons: the model it last ran and its current context size in
tokens (what its latest request sent, cached tokens included). Any model id works: a Claude id is
shortened by rule (`claude-opus-5-5` → `Opus 5.5`; Bedrock and Vertex wrappers such as
`us.anthropic.` and `-v1:0` or `@20250805` are dropped), any other id is shown as it is, and an id
that runs long is cut in the middle. A session whose agent reported only a size shows
`Context 51k`. The
tooltip and the dashboard detail's **Model** and **Context** rows give the full id, the exact
count and how old it is. The context window's size is not known, so there is no percentage. Where
the values come from:

- `SessionStart` hooks send the model (Claude Code omits it after `/clear` and on recovery) and,
  on a resume or fork (Claude Code 2.1.251 and later), the context size. A `/compact` that sends
  no size drops the old one, so the tag shows only the model until the next reply.
- `PostModelSwitch` hooks (Claude Code 2.1.251 and later) send the new model and the context size
  the next request will carry the moment you switch (`/model`, an automatic fallback,
  `opusplan`), so the tag changes at once.
- After every `Stop` (and at the launch backfill) the transcript's newest real reply refreshes both,
  so a `/model` switch or the post-compact size shows up by the next turn's end. Subagent lines and
  synthetic API-error lines are skipped.
- Codex: every Codex hook event names the model, so a `/model` switch shows at once; the
  rollout's newest `turn_context` gives the model too and its newest `token_count` event the
  context size (`last_token_usage.input_tokens`, which already includes cached input).
- Any other agent: `agentboard status --model ID --context-tokens N`, or `model`,
  `context_tokens` and `context_at` in an inbox drop file (see [Links & integrations](#links--integrations)).

The freshest measurement wins, so a resumed session's context from its `SessionStart` stays until
a newer reply replaces it, and a re-parse that finds nothing never clears a stored value.

## Menu bar icon

The menu bar icon takes the color of the most urgent session, so you can tell whether an agent
is waiting on you without opening the popover. One color for the whole board, first match wins:

| Board contains (first match)                | Icon                                   |
|---------------------------------------------|----------------------------------------|
| any `needs_you`                             | red, flashing until you have seen it   |
| any `interrupted`                           | orange                                 |
| any `review` whose process is still alive   | teal                                   |
| any `running`                               | green                                  |
| only `unconcluded` / closed `review`        | amber                                  |
| nothing, or only `done` / `snoozed`         | the plain monochrome (template) glyph  |

These are the same colors as the row dots and the dashboard legend. Two counts follow the glyph:
`needs_you` + `interrupted`, then `review` in a smaller, dimmer number. Each is left out when it is
0. Glyph and counts are drawn as one image (`MenuBarIconRenderer.labelImage`), because macOS shows
only one image and one plain title of a `MenuBarExtra` label.

**Other Macs** (peer sync). Settings → Machines → **Other Macs in the menu bar icon** picks how
sessions on paired Macs reach the icon:

| Setting | Glyph, counts and flash | Corner badge |
|---|---|---|
| *Separate marker* (default) | this Mac only | a small diamond at the top-trailing corner, in the color of the most urgent live session on another Mac that needs you (red) or was interrupted (orange); none otherwise |
| *Merged with this Mac* | every Mac, as if the remote sessions were local | none |
| *Not shown* | this Mac only | none |

The diamond is the same shape as a remote row's state marker. With coloring off it is drawn in
the menu bar's own color, so it still says "something on another Mac". A gap is cut into the
glyph around it, so it reads on the translucent menu bar. When a remote session newly needs you
the badge pulses for three cycles at the flash's 1 Hz and then holds; the glyph does not flash
for it. Under Reduce motion the badge just appears. It needs **Flash when a session needs you**
and **Notify for sessions on other machines** to pulse, and an offline Mac's sessions never show
it. The tooltip and the icon's spoken description name the other Macs' share, for example
"AgentBoard: 3 need you (1 on mini), 1 to review".

Flashing: when a session *enters* `needs_you` the glyph alternates at 1 Hz between solid red and
a dimmed red outline. It stops when you open the popover, when the dashboard window becomes key,
or when the session leaves `needs_you`; the icon then stays solid red while anything still needs
you. Acknowledgement is per session, so a second session (or the same one needing you again
later) flashes again. Sessions already waiting when AgentBoard launches flash once. With
System Settings → Accessibility → Display → Reduce motion on, the icon does not flash; it shows
a static red glyph with an exclamation badge until you have seen it.

Settings → Menu bar → Menu bar icon:

- **Color the menu bar icon by session state** (default on). Off restores the monochrome icon.
- **Flash when a session needs you** (default on).
- **Stop flashing**: *When I open AgentBoard* (default), *After 30 seconds* / *After 2 minutes*
  (also stops on its own after that long), or *Never (until handled)*, which ignores opening
  AgentBoard and stops only when every flashing session has left `needs_you`.

The glyph's colors are resolved for the system's light/dark setting, not AgentBoard's own
Appearance setting. The counts take the menu bar's own appearance, which can differ from both: over
a dark wallpaper the bar stays dark in Light mode. The icon reacts within the 15 s background poll when
nothing is open (usually sooner, via the data directory watcher).

## Notifications

Settings → Notifications → Notifications has two toggles, both off by default. macOS asks for permission the
first time you turn one on. The banners are silent: the sound for each event comes from
Settings → Notifications → Sounds (see [Sounds](#sounds)), which plays whether or not notifications are on, so one
event never sounds twice.

- **Notify when a session needs you** (`notifyOnNeedsYou`): one notification when a session
  newly enters `needs_you`, with the waiting reason as its text.
- **Notify when a session finishes a turn** (`notifyOnTurnFinished`): one notification when an
  attended, interactive session finishes its turn and lands in Review, titled with the project
  (the session title as subtitle) and showing the first line of the reply.

A finished turn is the snapshot's `turn_finished_at` (see [State](#state)): the session's newest `Stop`
with no newer prompt, not ended, and no background tasks listed. Each turn notifies at most once,
however long the session sits idle afterwards or flickers between Running and Review. These
never notify: a loop session idling between ticks (it is Running), a turn whose `Stop` still
lists background tasks (the injected turn that reports them back notifies instead), a turn
started by another agent's message, sessions already in Review when AgentBoard launches (or
older sessions a backfill or **Show hidden** brings in), and the session selected in the
dashboard while the dashboard window is key. A turn that ends in `needs_you` (a needs_you update)
is left to the needs-you toggle: the turn toggle stays silent for it, also when the update later
resolves into Review. Turning the toggle on never replays old turns.

A newer turn of the same session replaces its delivered notification instead of stacking, and
your next prompt in that session removes it, as does the session ending (quitting it, or
`SessionEnd`); this cleanup still runs after you turn the toggle off. Notifications are grouped per session in
Notification Center. Clicking either kind brings the session's terminal tab to the front (iTerm2
and Terminal, via `agentboard focus`), switching to the desktop its window is on. For a session
inside tmux it brings forward the window attached to its tmux session, or opens a new iTerm window
attached to it, without checking that the window reached the screen. When the session
has no focusable terminal, or the jump fails (the tab was closed, macOS stayed on this desktop, a
missing permission), the dashboard opens with it selected and the reason in its banner. A click on an earlier notification while AgentBoard is not running
launches it and does the same once the first snapshot loads.

## Sounds

Settings → Notifications → Sounds gives four events a sound each. AgentBoard plays it itself, so it plays with the
notification toggles off and without notification permission; the notification banners are
silent. Each row has a picker (for needs you and turn finished, **Follow notification toggle**
first; then **None**, **System default**, every sound in
`/System/Library/Sounds`, and **Choose file…** for an `.aiff`, `.wav`, `.mp3` or `.m4a` anywhere
on disk, shown by its file name) and a preview button. Cancelling Choose file… keeps the previous
sound. A chosen file that has since moved shows as "(missing)", plays nothing and logs one notice
(OSLog, category `sounds`).

**System default** is the system beep (`NSSound.beep()`): the alert sound chosen in System
Settings → Sound, at the alert volume. System sounds and chosen files play through `NSSound` at
the main output volume. Focus / Do Not Disturb does not silence any of them: that is deliberate,
since the point is to be heard (a notification's own sound used to be silenced by Focus).

| Event | Key | Default (unset) | Plays when |
|---|---|---|---|
| Needs you | `soundNeedsYou` | `default` while `notifyOnNeedsYou` is on, else `none` | a session newly enters `needs_you` (the same moment the icon starts flashing) |
| Turn finished | `soundTurnFinished` | `default` while `notifyOnTurnFinished` is on, else `none` | an attended session finishes its turn (exactly when the turn notification would post, toggle on or off) |
| Permission denied | `soundDenied` | `none` | a session records a new permission denial (its newest open denial id rises) |
| Interrupted or awaiting review | `soundReviewReady` | `none` | an attended session enters `interrupted`, or enters Review because a PR it opened awaits you or it raised an update note |

Each value is one string: `none`, `default`, `system:<name>` (a system sound, without its
extension) or `file:<absolute path>`; anything else reads as `none`. A missing or empty value
means the user has not picked one, and the default applies: for needs you and turn finished it
follows the matching notification toggle, so a user who had that banner keeps hearing its sound
and an install with the toggle off stays silent. The Settings picker shows the unset state as its
own entry, **Follow notification toggle (System default)** or **(None)** as the toggle stands,
updated live; choosing it stores the empty value again. Every other entry stores a concrete value,
so picking **None** or **System default** pins it even when it matches what the toggle gives
today. Any explicit pick, `none` included, wins over the toggle. Permission denied and
interrupted or awaiting review have no toggle and no Follow entry; unset, they show **None**.

Never: anything at launch (the first snapshot plays nothing, including sessions already waiting),
an older session a backfill or **Show hidden** brings in (unless its denial or state change is
newer than the launch), the session selected in the dashboard while the dashboard window is key,
or a session reappearing after it was hidden. Dismissing denials never plays. Interrupted or
awaiting review never plays for a plain finished turn (that is Turn finished), for a session that
also finished its turn or newly needs you in the same snapshot when that event has a sound that
will play (with that event set to None, or to a file or system sound that is missing, the review
sound plays instead), for non-interactive sessions or
loop and cron turns, or again while the same turn and reason stay (a session flickering between
Running and Review is silent). Several sessions qualifying in one snapshot play one sound per
event, and two events set to the same sound in one snapshot play it once. A sound plays once:
there is no repeat. A newer sound for the same event stops one still playing. The CLI is not
involved; the choices are app settings in the `io.github.agentboard` defaults domain.

## Popover size

The popover is as wide as the room from the menu bar icon to the right edge of the screen (less
8 pt), at least 320 pt, and its session list is 388 pt tall. Drag the grip in its bottom-right
corner to change both: the list stays between 240 pt and the room below the menu bar (the screen's
visible height less the search bar, footer and an 8 pt margin), and the width between 320 pt and
the room to the right edge. The left edge stays at the icon; when the icon is too close to the right
edge for 320 pt, the popover moves left just enough to stay on screen. Double-click the grip, or
Settings → Menu bar → Popover size → **Reset size**, for the default height and the full width. Session rows wrap
a long title, status, branch or waiting reason onto more lines instead of truncating it.

The stored height is a cap, not a floor: with **Fit height to active sessions** off the list is
`min(stored height, content + 8 pt)`, clamped to 240 pt and the screen
(`PopoverSizing.fittedHeight`), so a board with no session or a row or two shrinks to its content
instead of standing mostly blank. The content is measured over everything the list renders (every
section header and row, the empty-board note, both Updates parts), not only the active sections
auto-expand fits. Until that measurement arrives (the first frame of an open) the list shows the
stored height, so a full board never opens short and jumps taller. A grip drag still stores its height; the list grows to it once the content fills
it.

The app stores the size in its defaults (`io.github.agentboard`): `popoverHeight` (list height
in points, default 388), `popoverWidth` (points; 0 until the grip is dragged sideways) and
`popoverAutoWidth` (default true; dragging the width sets it false, the Settings toggle **Use the
full width to the screen edge** sets it back; turning the toggle off keeps the width last dragged
to, or stores the current full width when there is none). A stored size larger than the current
screen allows is shrunk for display only, so it returns on the larger display: a sideways-only
drag leaves the stored height alone, and a VoiceOver adjust step stores a new size only when it
actually changes the shown one. With **Fit height to active
sessions** (`popoverAutoExpand`, default false) the list is as tall as the Needs you, Review and
Running sections (plus the Updates panel when shown; with the panel **Always shown**, only its upper
part of needs_you and error updates, since the other updates come after every section and fitting
them would fit the whole board), within the same bounds; while a query is set, everything it shows. Unconcluded, Snoozed and Done never count, and
changes under 4 pt are ignored. In that mode the grip changes only the width.

MenuBarExtra sizes its panel to the content only when it opens, so the app sets the panel's frame
itself on every open and whenever the content's size changes or the panel is moved or resized by
anything else, keeping the top edge where the panel opened. The left edge comes from the menu bar
icon's status item window: AppKit keeps several of those per status item, most of them on no
screen, so the app takes the icon-sized one on the menu bar of the screen macOS reports it on
(preferring the popover's display; a window on no screen never counts) and remembers its position.
One anchor per open sizes the content and places the panel, so the width and the left edge always
agree; every placement reads it again for the screen the panel is on, so a panel macOS opens on
another display is placed at that display's icon. The popover's own frame is never used as the
icon's position: when no status item window can be read the app uses the last icon position it saw
while a screen with that display's frame still exists (a Dock or menu bar change keeps it, with
the screen's room re-read), and with none (right after launch, or after the display was unplugged,
rearranged or changed resolution) it leaves the panel where macOS put it. Each open logs one
`popover.open` line and each frame the app sets one `popover.place` line (see
[Diagnostics](#diagnostics)).

## Popover background

The popover is a MenuBarExtra panel whose system material is translucent, so in dark appearance a
white window behind it would show through and dim secondary text (path lines, the usage footer,
an offline Mac's faded rows). The app draws its own layer behind the popover's content
(`PopoverBackdrop`): in dark appearance a #1E1E1E layer at 90% opacity, which keeps white text at
the secondary-text opacity above 4.5:1 contrast even over a pure white window; in light
appearance nothing, so the system material looks as before. With **Reduce transparency** or
**Increase contrast** on (System Settings → Accessibility → Display) the layer is fully opaque in
both appearances (the window background color in light). Both follow the settings live, as does
the in-app Appearance setting. The same layer sits behind the Dashboard and Help sidebars; their
content panes and Settings are opaque window backgrounds already.

## Popover list hold

The app polls the snapshot every 3 s while the popover is open, and the directory watcher and
every action refresh it too, so without a hold rows would re-sort (each section is ordered by
`updated_at`), appear and vanish while the owner reads them, and a click could land on the row
that just slid under the pointer. **Held list:** while the popover is open and the pointer is
inside its window, or one of its menus (a row's context menu, the gear menu) is tracking, the
list is built from the sessions it showed when the hold began (`PopoverHold`, a pure value type in
`app/Sources/AgentBoard/Support/PopoverHold.swift`). Everything above the footer derives from
them: the sections and their header counts, the machine sub-headers, the summary line, the filter notice, the Updates
panel and the Updates button's count and tint. Row content is held too, since a title wrapping or
a reason line appearing changes a row's height. Relative times still tick. The footer (usage line,
pending control), the status banner, the menu bar icon, notifications, sounds and the dashboard
read the live snapshot.

Pointer tracking is `.onHover` on the popover's root view plus a recheck of `NSEvent.mouseLocation`
against the popover window's frame when the window is first known, on open, when it becomes key
and before every snapshot change is shown, so a popover that opens under a still pointer holds
before its first poll. A popover opened from the menu bar icon takes its opening refresh live, as
the pointer is on the icon. The newest snapshot applies when the pointer leaves the window, the
popover closes (the next open starts live), the filter text changes (the matching set is rebuilt
from the newest snapshot, so typing never waits), or the owner clicks the footer's pending
control.

While held, the footer's button row (where Refresh is, so nothing above moves) shows what
**Update list** would change: e.g. `3 changes · Update list`, or `1 needs you · Update list` in
the Needs you colour when a pending change is a session newly in Needs you or Interrupted or a
new `needs_you` update. It counts, over the sessions the query keeps and the popover can list,
sessions new in the snapshot, held sessions in another section now, held sessions no longer in
it, and new open updates. **Refresh** still reloads the store; while held it moves no rows.

Clicks are bound to identity, never to a list position: a click on a held row (and its hover
buttons and context menu, and an Updates row's context menu) looks up the session with the same
`key` in the newest snapshot at click time and acts on that value, so "focus or open the
dashboard" follows the session's present state. Keys include the Mac, so two Macs' sessions with
the same `session_id` never stand in for each other. A held row whose session moved to another
section, or left the snapshot, stays in its slot with the text the owner saw, dimmed (0.55
opacity), with a tooltip and accessibility value saying what it is now (`Now in Needs you`, `No
longer on the board`). A row whose session left opens the dashboard on its key; its Mark done and
Snooze are disabled, leaving Copy Resume Command and Show in Dashboard.

The owner's own actions apply to the held list for that session only: after mark done, snooze,
reopen, focus or resume succeeds, `SnapshotStore.lastOwnAction` publishes its session key and the
held entry takes the live value (or leaves); after a note dismissal (one update's x, a session's
Dismiss All, a grouped row's x, Clear all / Clear matching) it publishes the dismissals instead,
and only the held notes those name and that are no longer open drop out: the session's state,
section and other notes stay as held, and notes closed meanwhile by anything else stay pending.
When the hold begins on a snapshot change (the pointer was inside but no hover event arrived), it
keeps the list shown before that snapshot and counts the change as pending. A session counts once
in the needs-you figure however many of its changes need the owner. Nothing else pending rides
along. A dismissal never reaches an update the held list has not shown: while new updates are
pending, the Updates panel's Clear all / Clear matching reads **Clear these** and dismisses only
the listed rows, and a grouped row whose session gained an update dismisses only the notes it
lists (a held session that left the board still drops the note its x dismissed). There is no
Settings toggle. The trade-off: a held list can be as stale as one pointer visit, which the footer
control says.

## Search

Both the menu bar popover and the dashboard have a search field, and both read a query the same
way:

- Words are separated by spaces, and a session must match **every** word (`retry codex`).
- Double quotes keep a phrase together: `"menu bar"`.
- Matching ignores case and accents and matches anywhere in a field, so `#4` also finds `#42`.
- A plain word searches the title, the first and last prompts, the last assistant message, the
  project, working directory and branch, the tool (plus the entrypoint, and `desktop` for a Claude
  desktop app session), the state (`needs_you` or `Needs you`), the
  waiting reason and status text, every link's kind, ref, title and state, the triage note, and
  the session id, the name of the Mac a remote session runs on, and the text of the session's open
  updates (notes). It does not search link
  URLs; use `pr:` or `link:` for those.
- A `field:value` word narrows the match to one place. The value can be quoted
  (`branch:"feat x"`, `state:"needs you"`).

| Qualifier            | Searches                                             |
|----------------------|------------------------------------------------------|
| `repo:` / `project:` | project name and working directory                   |
| `path:`              | working directory                                    |
| `branch:`            | git branch                                           |
| `tool:`              | `claude` or `codex`; entrypoint (`cli`, `claude-desktop`) or `desktop` |
| `state:`             | state, raw (`needs_you`) or as shown (`Needs you`)   |
| `pr:`                | links of kind `pr`: ref, title and URL               |
| `link:`              | any link: kind, label, ref, title, URL and state     |
| `machine:`           | the paired Mac a remote session runs on, by name     |

Spaces after the colon are ignored, so `branch: main` is the same as `branch:main` and
`state: "needs you"` the same as `state:"needs you"`. An unknown qualifier (`foo:bar`, or
`foo: bar` as two words) or one with nothing after it (`branch:` at the end of the query, or
followed by a known qualifier such as `branch: tool:codex`) is searched as plain text, colon
included. An unknown `foo:bar` or a quoted value is not a qualifier, so it still becomes the
value: `branch: foo:bar` searches branches for `foo:bar`, and `branch: "tool:codex"` for
`tool:codex`.

**Popover.** The field at the top takes the cursor when the popover opens, so you can type right
away; ⌘F focuses it again, the (x) button clears it, and Escape clears a non-empty query (with
an empty field Escape behaves as before). The query is kept when the popover closes, until you
clear it or quit AgentBoard, and it is selected when the popover reopens so typing replaces it.
While a query is set:

- the Needs you, Review, Running and Unconcluded sections show only matching sessions, with a
  count in each header, and Unconcluded opens if it has matches;
- matching Snoozed and Done sessions appear in their own sections at the bottom;
- a line under the field says how many sessions the query hides, in red when one of them needs
  you or was interrupted.

The menu bar icon, its color and the flash always reflect every session, whatever the query.

**Dashboard.** The search box in the toolbar filters the session list together with the state
sidebar and the tool and project pickers. The sidebar badges, including **All**, count the
sessions left after the pickers and the query, so they always match the list. When the filters
hide a session that needs you or was interrupted, a red line under the sidebar says how many,
with a **Clear** button that resets the search and both pickers and selects **All**. In the
**Denials** view a plain word also matches each denial's tool, reason and MCP server (a field
word still reads its session); the session list and the state badges never match denial text,
so a query that only hits a denial lists that denial without listing its session. A session
selected from elsewhere (a popover row, a row's update badge or "+N" button, a notification)
keeps the filters when the list already shows it; otherwise they are cleared so it is listed,
unless the snapshot no longer has the session at all (clearing could not reveal it).

## Help

The app has a built-in guide: open the gear menu (at the right of the popover footer, or in the
dashboard toolbar) and choose **AgentBoard Help**. It covers sessions and their states, the
popover, Updates, search, the dashboard, PR links and integrations, every Settings control, every
`config.json` key, the CLI, troubleshooting, and data and privacy, with a search field that finds
topics by their contents. The ? buttons next to each Settings section header (see [Settings window](#settings-window)) and next to the
popover's Updates header and search field open the matching topic. The same gear menu opens
**Settings…**, **About AgentBoard** and **Open Log** and holds **Quit AgentBoard**, and every control
in the app has a tooltip saying what it does.

**About AgentBoard** shows the app icon, the version with the commit it was built from (`Version 1.0.0 (abc1234)`;
see [Building the app](#building-the-app)), the author, the copyright and the licence, with links to
the licence, the repository and its issues. A bare binary run from `app/.build` says `Development build`
and shows the menu bar glyph instead of the icon.
`agentboard --version` prints the version (without the commit), author, copyright and licence.

The guide mirrors this reference (`app/Sources/AgentBoard/Help/HelpContent.swift`); tests check that
every `config.json` key, Settings key and CLI subcommand and option appears in it.

### Settings window

Settings has five tabs: **General** (Appearance; Launch at login, Show plan usage, Show closed and
merged PRs), **Menu bar** (Menu bar icon, Popover, Popover size), **Notifications** (the two
notification toggles and Sounds), **Machines** and **Advanced** (CLI & Data, Diagnostics). It
reopens on the tab that was open last (Settings key `settingsLastTab`, a tab's raw value: `general`,
`menuBar`, `notifications`, `machines` or `advanced`; missing or unknown means General), and opens
with nothing focused. The search field finds a setting by its label, its tooltip, its section or tab
name, or its defaults key, with the Help window's matching (every whitespace-separated word must
appear, ignoring case and accents). The tabs and the search field (with its magnifying glass) share
the top bar, as in System Settings. While the field has a query, a popup list hangs under it over
the selected tab: one row per matching setting in tab order, each with its `Tab → Section` path
(its tooltip is the row's tooltip), or "No settings match". The first row is selected; the arrow
keys and the pointer move the selection (the pointer only once it moves, so a row scrolled under a
resting pointer does not take it; only a keyboard move scrolls the list), and Return or a click
goes to it: the query clears, the setting's tab opens, its row scrolls into view and stays
highlighted for about 3 s (without the fade under Reduce motion). Escape, Tab out of the field, a
click outside the popup (the pane or the top bar's empty part) or a click on a tab clears the
query and closes the popup. ⌘F focuses the field.

Every searchable control is an item in `SettingsCatalog`
(`app/Sources/AgentBoard/Support/SettingsCatalog.swift`), the single source of its label and
tooltip; `SettingsNavigator` holds the tab, the query and the highlighted row, and `SettingsWindowController.show(using:tab:item:)` can
open Settings on a tab or a setting. `core/tests/test_settings_catalog.py` checks that every
Settings control takes its text from the catalog (or is marked `// not-searchable: <reason>`) and
that every catalog item is on screen.

## Machines (peer sync)

Each Mac that runs AgentBoard can show the sessions of your other Macs next to its own, marked
with the Mac they run on, updated within a couple of seconds. There is no server: each Mac pulls
the others' boards over ssh, which macOS ships with (Remote Login). Everything is set up in
**Settings → Machines**.

### Setup

Each Mac needs OpenSSH 10 or later to sync, and OpenSSH 10.6 or later for post-quantum keys
(`ssh -V` prints the version). OpenSSH is part of macOS, so a macOS update is what raises it:
OpenSSH 10 comes with macOS 26 and newer, while the app itself runs on macOS 14.

1. On each Mac, turn on **Remote Login** (System Settings → General → Sharing). Settings →
   Machines shows whether it is on and has a button that opens that pane. Who may log in can stay
   "Only these users" with just you.
2. On Mac A, click **Copy pairing code**. On Mac B, click **Add machine…**, paste the code, check
   that the name and the fingerprint (six groups of four characters) match what Mac A shows,
   and click **Add**. **Allow … to open sessions on this Mac** is on by default and amounts to
   shell access as you: turn it off before **Add** if Mac A should only see the board and mark
   sessions.
3. Do the same the other way round (copy B's code, add it on A). Each Mac pulls the other's board
   with a key the other one has to know, so nothing syncs in either direction until both codes are
   added. If macOS asks to let AgentBoard use the local network, allow it.

To unpair, click **Remove** next to that Mac in Settings → Machines, on both Macs.

A pairing code holds only public data: the Mac's AgentBoard id and name, your login name, the
address other Macs reach it at, AgentBoard's own public keys, and the Mac's ssh host keys (the post-quantum ones too, once the
Mac has them; the code is then longer, and only an AgentBoard that knows post-quantum keys
reads it). It is not secret, but it must arrive unaltered (a swapped
code would let someone else's key in), which is why both sides show the fingerprint: 96 bits of
a SHA-256 over every field of the code, so no part of it (host and login name included) can
change unnoticed.

**The address in the code** is the one shown under **This Mac** as "Address others use to reach
this Mac" (`peer_address` in config.json). Each Mac advertises one address, so the Macs need no
shared network: a VPN name or address reaches them from anywhere. Left on **Automatic**, it is
the first of: a name or address reported by a VPN's own CLI when one is installed and connected
(MagicDNS name, then its IPv4 address), an IPv4 address in 100.64.0.0/10 on a tunnel (`utun`)
interface, then the `.local` name (`<LocalHostName>.local`, which resolves on the same network
only), else `localhost`. Detection runs `scutil`, `ifconfig` and the VPN CLI's status command
(local calls, a second or two each at most) on every listing while Settings is open, even with an
address chosen (the **Choose…** menu needs the candidates), and, in Automatic mode only, at most
once a minute in each paired Mac's sync stream; never for the board.
**Choose…** lists Automatic and every detected address: VPN names and addresses, other tunnel
addresses, the `.local` name and this network's own IPv4 addresses (**This network only**:
they change with DHCP, so they are never picked automatically). Typing an address and pressing
Return sets it; IPv6 addresses are accepted when typed. While Automatic is on, turning a VPN on
or off changes the code and its fingerprint; choosing an address pins both.

Changing the address does not change Macs already paired: each keeps the address it saved.
While a paired Mac can still reach this one, it learns the new address from the sync (an
additive `advertised_address` field in the export, validated on receipt) and shows "<Mac> now
advertises <address>" with **Use new address** and **Dismiss**. Nothing switches on its own:
**Use new address** saves it as that Mac's **Address**, the pinned host key still has to match,
and **Dismiss** hides that address until it changes again (`dismissed_address` in that peer's
entry). Once the old address no longer works, that Mac can't learn the new one: change it
under the paired Mac's **Address**, or paste the new code again.

**Add machine…** shows the code's address in an editable **Address** field before you add it,
and, when that Mac is already paired at another address, both. Each paired Mac's **Address**
field takes a name or address that resolves on its own (DNS, mDNS, `/etc/hosts` or a VPN's
resolver): AgentBoard runs ssh with `-F none`, so a `Host` alias from `~/.ssh/config` is not
used. Pasting a code whose key is already paired under another id (the
same Mac after its AgentBoard id was lost) replaces that entry, so one key never carries two
entries with different switches.

Three or more Macs pair two at a time. Each Mac sends only its own sessions, never ones it
received, so nothing is relayed through a middle Mac.

### What is shared

The sending Mac decides (**Share with other machines**, `peer_share` in config.json):

| Level | What the other Macs receive |
|-------|-----------------------------|
| **Everything** (`full`, default) | everything the board shows for a session: title, project, folder, branch, first and last prompt, last reply, updates, denials, links, model, context |
| **Titles only** (`titles`) | state, times, tool, title (the project when the title is just the first prompt), project, branch, links, update and denial counts; no prompt, reply, update or denial text, no folder |
| **State only** (`state`) | state, times, tool, and the project name as the title |

Plan usage is never shared. Each Mac's own config, database and notes stay on it.

The level limits what is sent, not what can be opened: a Mac that may open sessions here has shell
access and can read everything, whatever the level. To hide prompts from it, turn **Allow opening
sessions on this Mac** off for it too.

### How sessions are identified

Each install has a random machine id (`machine.json`) and a name (the computer name, editable
under **This Mac**). That name is the one the other Macs show for it: each sync line carries it,
so a rename reaches them with their next line. Each paired Mac's row in Settings → Machines has a
**Name shown here** field that renames that Mac on this board only (an alias, stored as `alias`
on its `peers` entry; sync never changes it, pairing again keeps it, and an empty field goes back
to the Mac's own name). The board, the popover's sub-headers, the name capsule, chips, Settings,
Updates rows, messages about that Mac and the `machine:` filter all use the alias when one is
set, else the name the Mac sends, else the name saved at pairing. Machines are told apart by id,
never by name. The host name is never the identity, since it changes with the network. A
remote session keeps its `tool` and `session_id` and gets the key
`<tool>:<session_id>@<machine_id>`, so the same session id on two Macs is two rows.
On the board a remote row's state marker is a diamond instead of the round dot, in the same
state color (an outlined diamond while that Mac is offline: its last-known state), with its Mac's
name on the repo line and the Mac's chip under the tool badge. The chip is a rounded square with
the Mac's initial; two Macs that share an initial get two letters (`Mi`, `Mo`), or the initial
and a digit in id order (`M1`, `M2`) when those collide too. The chip is dashed while the Mac is
offline, and the same chip marks that Mac's Updates rows, the detail header (beside the state)
and its entry in Settings → Machines. The dashboard's color key adds the shape key
(● this Mac, ◆ another Mac, ◇ offline) while the board has remote rows.

### Grouped by machine in the popover

While the board holds a session from another Mac, each popover section (Needs you, Review,
Running, Unconcluded, and Snoozed and Done behind a query) is split by machine: this Mac's
sessions first, under `<name> (local) · n` (`This Mac (local) · n` until this Mac has a name),
then each other Mac's under `<name> · n`, or `<name> · offline · n` with a dashed chip when every
session of it there is stale. Other Macs come in name order (ignoring case, numbers by value:
"Mac 2" before "Mac 10"), ties by machine id, the same in every section, so a Mac going to sleep
or a session finishing never reorders the groups; two Macs with one name get a sub-header each.
Inside a group rows stay newest first. Every non-empty section gets a sub-header for each Mac it
holds, a section with only this Mac's sessions too, so no row needs "no header means local".
The section headers, the summary line and the filter notice keep their totals across machines.
Grouped rows leave out the Mac's name capsule on the repo line (the sub-header names it) and
keep the chip under the tool badge. Sub-headers are not pinned while scrolling.

Whether to group is decided on the unfiltered list, so the layout does not flip while a filter is
typed: a filter that leaves only this Mac's rows still shows them under its sub-header. A board
with no session from another Mac (a single Mac, peers with nothing listed, or **Show sessions
from other machines** off) shows no sub-headers. **Settings → Machines → Group the popover by
machine** (key `groupPopoverByMachine`, on by default) turns it off for one list per section,
newest first, with the Mac's name on other Macs' rows. The dashboard is not grouped.

### When a Mac is offline or asleep

Its last-known sessions stay on the board, dimmed, with "offline; as of …" in the machine
tooltip. After 45 seconds without an update (each Mac sends one at least every 15 seconds) a Mac
counts as offline. Offline sessions never colour the menu bar icon, flash, notify or play a
sound, and are left out of the counts. When the Mac comes back its rows go live again without a
burst of notifications: only a real change after that (a session that newly needs you) alerts.
A Mac not reached for `peer_stale_days` (default 7) drops off the board. Clicking an offline row
says "<Mac> is offline" in the banner; marking it done fails the same way, and nothing is
queued.

### Opening a remote session

A click on a remote row (or **Attach on …** / **Resume on …** / **Screen Share to …** in the
detail view and the context menu) depends on the session:

- **Live, inside tmux**: a new local iTerm window (Terminal without iTerm) runs
  `agentboard peer-open`, which opens ssh to the other Mac; its gate selects the session's tmux
  window and pane and attaches to it (a shared attach: whoever is attached there stays).
- **Ended**: the same, resuming the session on the other Mac (`claude --resume` / `codex
  resume` in its folder). A live session is never resumed, since that would fork it.
- **Live, served by Claude Code Remote Control** (and shared at **Everything**), in this order:
  1. a Screen Sharing connection with that Mac is open (see below), in either direction: the
     other Mac brings the session forward and nothing else opens. When this Mac is the viewer,
     Screen Sharing comes to the front first; when that Mac is viewing this one (AgentBoard used
     from inside a Screen Sharing window from it), its own screen shows the session. If that
     Mac can't bring it forward, the next step runs instead;
  2. the Claude desktop app is installed: the session opens there, through
     `claude://claude.ai/code/session_…` (the app does not claim `https://claude.ai` links, so
     the https URL would only reach the browser). The app drops the link when it is signed out
     or its deep links are turned off by policy;
  3. otherwise the session's Remote Control link (`https://claude.ai/code/session_…`) opens in
     the browser, as before.

  The link is read from the other Mac's `~/.claude/sessions` registry (`bridgeSessionId`); a
  session without a valid one is treated like the next case. Opening it goes through claude.ai
  with your account, like Remote Control itself; nothing of AgentBoard's does. The menu item is
  **Open in Claude App** when the app is installed, else **Open in Remote Control**; the context
  menu adds **Open Remote Control in Browser** and **Open Screen Sharing to …** for the
  alternatives.
- **Live, anywhere else** (a plain terminal tab, the Claude desktop app): AgentBoard asks the
  other Mac to bring the session's tab forward (best effort; macOS may refuse AppleScript from
  an ssh login). When that worked and a Screen Sharing connection with that Mac is already
  open, Screen Sharing comes forward (this Mac is viewing it) or nothing opens (that Mac is
  viewing this one, for example AgentBoard used from inside a Screen Sharing window); otherwise
  Screen Sharing (`vnc://`) opens to it as before. Screen Sharing must be on there. The context
  menu's **Open Screen Sharing to …** always opens it (`focus --via screen`).

**Detecting an open Screen Sharing connection** happens only on a click, never in `snapshot`:
one local `nettop` call (about 0.1 s, bounded at 2 s, no admin rights; it sees the system's
Screen Sharing server too) looks for an Established TCP connection with port 5900 on one end
and, on the other, an address the paired host resolves to (`dscacheutil`, bounded at 2 s; no
lookup when the host is an IP address, such as a VPN address). Remote port 5900 means this Mac
is viewing that Mac; local port 5900 means that Mac is viewing this one. It reads as "no
connection", so the click behaves as before, when Screen Sharing was opened through a different
address than the paired host resolves to (a `.local` name while paired by VPN address, say),
for relayed or tunnelled VNC, on a port other than 5900, or when the name doesn't resolve in
time. A third Mac viewing this one is ignored. No process name is matched, so another VNC
client's connection to that Mac (or another logged-in user's Screen Sharing) also counts as
this Mac viewing it; Screen Sharing is then brought forward with no window to show. Any open
connection with that Mac counts, even an idle window left open on it: then a click on a Remote
Control row brings the session forward over there, and **Open Remote Control in Browser** opens
it here.

When this Mac is the viewer, Screen Sharing is brought forward before the ssh call to the other
Mac, so the switch shows at once and the session comes forward inside it a moment later. The
ssh call is most of a click's time: a new connection each time (connection sharing is off on
purpose), so over a VPN with a round trip around 0.1 s the handshake alone can take 2 s.

Each click on a tmux row opens another window. **Mark Done**, **Reopen** and **Snooze** work on
remote rows; dismissing a remote session's updates or denials happens on its own Mac.

Opening is a per-Mac switch on the serving side: **Allow opening sessions on this Mac** (on by
default for a new Mac) under each paired Mac. Adding a code for a Mac that is already paired
(the same id, or the same key under another id) replaces that entry: the Add sheet names the Mac
it replaces, and the new entry keeps its host and its switch (the sheet's toggle starts at the
current value; `peers add` keeps it unless `--allow-open` is given). Being attached to a tmux session is shell access as you, the same
as any ssh key you authorize; off, that Mac can only read the board and mark sessions.

### Security model

- Transport: ssh to macOS's own sshd. Traffic is encrypted, and both ends are authenticated:
  the client pins the peer's host key (`peer-keys/known_hosts`, under the alias
  `agentboard-<machine_id>`, `StrictHostKeyChecking=yes`), and the server accepts only the
  dedicated key AgentBoard generated for this purpose (`peer-keys/id_mldsa44_ed25519`, or
  `peer-keys/id_ed25519` before the switch below; used for nothing else, never your own keys or
  agent). ssh runs with `-F none`, so nothing from
  `~/.ssh/config` (an `IdentityFile`, `ProxyCommand`, `KnownHostsCommand`) applies, and agent
  and X11 forwarding are off.
- Every connection AgentBoard makes uses the hybrid post-quantum key exchange
  `mlkem768x25519-sha256` and no other, so recorded traffic can't be read later with a quantum
  computer. A Mac that can't do it gets an error, never a weaker exchange. The connecting side
  decides this: an older AgentBoard on another Mac that connects *to* this one with a classical
  exchange is still accepted.
- Keys are `ssh-mldsa44-ed25519` (ML-DSA-44 and Ed25519 in one key, both of which must hold) once
  both Macs have them, and Ed25519 until then. Which one counts is decided by the Mac that checks
  it: the serving Mac authorizes only the post-quantum login key once it has been seen to work,
  and the connecting Mac pins only the post-quantum host key once a connection has verified it.
  From then on the Ed25519 key is refused, whatever the other Mac offers. While a new key is
  pending, both are accepted. The one way back is on this Mac itself: when its own ssh no longer
  has the key type (an older macOS), or its sshd settings leave the type out of
  `PubkeyAcceptedAlgorithms`, it could not use the confirmed key, so it accepts or pins that Mac's
  Ed25519 key again instead of locking it out. The row in Settings says so, each change is logged
  once (`agentboard logs --grep pq_ed25519_again` names the Mac, the key and the check that said
  no), and the post-quantum key takes over again as soon as it can be used. A check that gives no
  answer, or a config.json that can't be read, changes nothing.
- Each paired Mac's key is one line in `~/.ssh/authorized_keys`, marked
  `agentboard-peer:<machine_id>` at its end:
  `restrict[,pty],command="<agentboard> peer-gate <id>[ pq]" <key>`. The `pq` word is on the line
  of a post-quantum key and tells the gate which key logged in; during a switch there are two
  lines. `restrict` turns off
  port, agent and X11 forwarding; `pty` is there only while opening is allowed (turning
  opening off adds `no-pty` to a line that has lost its `restrict`). The forced
  command means that key can run nothing but the gate.
- The gate (`agentboard peer-gate`) accepts only `serve`, `mark`, `attach`, `resume` and
  `focus`, checks every argument against a strict pattern and against this Mac's database,
  and never hands text from the other Mac to a shell. Every refusal is logged
  (`agentboard logs --grep gate_refused`).
- Everything received is validated before it is cached: a size cap per update (8 MB), at most
  500 sessions, and a whitelist of fields with type and length checks. The sending Mac keeps
  within both caps (live and needs-you sessions first, then the newest); an update that is
  still refused leaves that Mac's sessions to go stale and Settings shows why.
- `snapshot` never touches the network: it reads the cached files only. The network is used by
  `refresh-links`, `peer-sync` (the app runs it while a Mac is paired), `peer-open`, and the remote
  branch of `focus`, `resume` and `mark`.
- **Remove** (or `uninstall.sh`) deletes the peer from config.json, its pinned host key, its
  cache, and its `authorized_keys` line, and nothing else in that file (a symlinked
  `authorized_keys` is written through, the link kept; edits hold a lock on `~/.ssh`). A
  stream that is already open ends at the gate's next check (it rereads config.json on every
  change), and turning "allow opening" off reaches the other Mac with the next update. Turning it
  off is written to config.json, which the gate reads, whatever the checks of this Mac's OpenSSH
  say; if the terminal can't then be withdrawn on the key line, the command reports that and
  opening is off all the same. An open
  `attach` or `resume` runs as the gate's child, not in its place: the gate checks config.json
  every second, and once before starting, and ends it once the Mac is removed, opening is off,
  or the Mac is paired again with new keys (a rotated key ends what the old one opened; the
  switch to post-quantum keys does not). The
  child leads a session of its own on a pty of its own, which the gate relays to the ssh
  terminal, so whatever process groups the interactive shell's job control gives the commands
  it runs, they stay findable. Ending sends SIGHUP, then SIGTERM, then SIGKILL to every process
  of that session and every descendant (one that called `setsid` while its parent lived
  included), until none is left, so a process that ignores SIGHUP (`nohup`) or sits in its own
  process group goes too. The same happens to what is left when the window closes. A resumed
  session suspended with Ctrl+Z (no job-control shell above it) is continued at once instead of
  freezing the window.
- A stated limit: the gate's check runs in the gate process itself, under the same login as the
  session it supervises. A paired Mac that stops the gate from inside its own open session
  (`kill -STOP` on the gate, as the same user) is never rechecked, so turning "allow opening"
  off or removing that Mac then leaves that one session usable until it is closed. This needs
  a Mac that already has a shell here and prepares for it; the design accepts it, since
  "allow opening" means shell access as you (see above).
- ssh never falls back to your own keys: the receiving side refuses to start ssh when
  AgentBoard's key or pinned `known_hosts` is missing (the status says to pair again), and the
  paths are passed quoted, so the data directory's space ("Application Support") is fine.
- Text from another Mac is shown with its links kept only when they are http(s); a received
  string with a broken surrogate is repaired before it is cached.

- **What the automatic switch can't promise.** It trusts the Ed25519 keys it replaces: the new keys
  arrive over a connection that those keys protect. Someone who already held a paired Mac's
  Ed25519 keys, or could forge them at the moment of the switch, could have supplied the new
  ones. So the switch protects against later attacks, not against a compromise that already
  happened. To not rely on it, compare the fingerprints the two Macs show in Settings → Machines,
  or remove the Mac and pair again with codes.

### Switching to post-quantum keys

Update macOS (to one whose OpenSSH is 10.6 or later) and AgentBoard on both Macs and leave them
syncing. Nothing needs to be pasted:

1. Each Mac makes its own `ssh-mldsa44-ed25519` login key (`peer-keys/id_mldsa44_ed25519`) and
   sends its public half and its ssh host key's over the connection the other Mac already has
   open to it. Only that connection is a source of keys; nothing a Mac sends in a command is. A
   login key that another line of `~/.ssh/authorized_keys` already holds (your own, say) is
   refused, since AgentBoard's line for it would take that line's logins over.
2. The other Mac stores them as *pending* and accepts the old and the new key side by side.
3. A login with the new key proves the login key, and one trial connection that accepts only the
   new host key proves the host key. A failed trial is no outage: sync goes on with the old pin
   and tries again every 15 minutes.
4. The proven key's Ed25519 counterpart is dropped from `authorized_keys` or `known_hosts`.

Each half is independent, and each direction too, so a Mac can stay half-switched. After an update
it can take about 15 minutes to begin, since a stream opened before it is reopened after that
time. A Mac that can't use the new keys yet keeps syncing with Ed25519 and switches by itself
once it can.

A Mac never replaces a stored post-quantum key by itself. When a Mac's keys really were replaced,
or to not use the automatic switch at all, use the manual route: copy each Mac's new pairing code
and add it on the other.

**Windows already open** keep running on the old key until you close them. When a switch leaves
some, AgentBoard posts one notification per Mac naming them (whatever the session notification
settings are; macOS may ask for permission first), and that Mac's row in Settings → Machines lists
them until they are closed. Close them, or close and open them again. Closing a resumed session
ends what is running in it, so let it finish first. AgentBoard never closes one itself, but
removing the Mac or turning off **Allow opening sessions on this Mac** still ends them at once.

**What the row of a paired Mac says:**

| Text | Meaning |
|------|---------|
| "Post-quantum keys. Switched automatically on …" / "Paired with a code on …" | Done: only the post-quantum keys are accepted and pinned here. |
| "Switching to post-quantum keys: waiting for … to connect with its new key." | Its login key is stored; the next connection it makes confirms it. Check that the other Mac is syncing with this one. |
| "Switching to post-quantum keys: checking …'s new host key." | The trial connection has not succeeded yet; the reason for the last failure follows. |
| "… logs in here with a post-quantum key; its host key is still Ed25519" / "…'s host key is post-quantum; it still logs in here with an Ed25519 key" | One half is done and the other Mac has not sent the other key. Its own Settings say what is missing. |
| "…'s new key works, but its old Ed25519 key is still accepted here." | The old line is still there; AgentBoard tries again every 15 minutes. `agentboard logs --grep pq` says why when it stays (an unwritable `authorized_keys`, say). |
| "… has post-quantum keys, but this Mac's OpenSSH can't use them yet" | Update macOS on this Mac. |
| "… has post-quantum keys, but this Mac's ssh server settings don't accept them" | `PubkeyAcceptedAlgorithms` in this Mac's sshd configuration leaves out `ssh-mldsa44-ed25519`. An own setting may; so does macOS's `crypto/fips.conf`. |
| "… sent a different post-quantum key than the one stored here." | If you replaced that Mac's keys, add its new pairing code here. If you did not, find out why before you do. |
| "… sent a post-quantum key that is already in use" | Another paired Mac, this Mac, or a line of `~/.ssh/authorized_keys` that is not that Mac's already has it (`agentboard logs --grep pq_key_refused` shows its fingerprint, and `found_in=authorized_keys` for the last case). Remove the Mac that wrongly holds the key, or that line if you no longer need it. If an AgentBoard data folder was copied between Macs, give the copy new keys first (see Troubleshooting). |
| "Ed25519 keys (not post-quantum)" | This Mac has received no post-quantum key from it: its macOS or AgentBoard is older, or **Show sessions from other machines** is off here. That stops syncing, so this Mac then neither receives nor switches keys; turn it on, or pair again with a code. |

The fingerprints under this Mac's code and on each paired Mac's row are the ones `ssh-keygen -l`
prints; both Macs show the same one for the same key.

**The ssh host key** belongs to macOS, not to AgentBoard. When `/etc/ssh` has no
`ssh_host_mldsa44_ed25519_key`, Settings says so; `sudo ssh-keygen -A` makes the missing ones. To
replace one, also one in the older experimental format, run
`sudo rm -f /etc/ssh/ssh_host_mldsa44_ed25519_key*` first. After replacing one that was already in
use, add this Mac's new code on the other Macs. A host key that sshd does not offer (own `HostKey`
lines in `sshd_config` that leave it out) is not sent.

**Going back** to an older AgentBoard after the switch needs pairing again on that Mac: its gate
doesn't know the `pq` word, and it doesn't read the new keys.

### Files

In the data directory: `machine.json` (this Mac's id and name), `peer-keys/` (AgentBoard's key
pairs and the generated `known_hosts`, all 0600), `peers/<machine_id>.json` (each peer's last
update and connection state), `peers.stamp` (rewritten after each update so the app refreshes)
and `peer-sync.lock`. Outside it: the marked lines in `~/.ssh/authorized_keys`, and the `peers`,
`peer_address`, `peer_share` and `peer_stale_days` keys in config.json.

### Troubleshooting

The status under each paired Mac says what went wrong:

| Status | Fix |
|--------|-----|
| "Remote Login is off there" | Turn on Remote Login on that Mac. |
| "this Mac is not authorized there" | Add this Mac's pairing code on that Mac. |
| "its address can't be found; change the address" / "not reachable at this address" | The row says what to fix and has **Edit address**. A `.local` name only works on the same network: on the other Mac pick an address under **This Mac** that works from anywhere (a VPN or DNS name, or an IP address), then enter it in this Mac's **Address** field for it, or paste that Mac's new pairing code. |
| "its ssh host key does not match the pinned one" | The other Mac's ssh host key changed (a reinstall): remove it and pair again. |
| "its ssh no longer offers the pinned host key type" | The other Mac lost its post-quantum host key, or its sshd no longer offers it. Run `sudo ssh-keygen -A` there, then add its new pairing code here. |
| "its ssh can't do post-quantum key exchange" | The other Mac's OpenSSH is older than 10: update macOS there. The same shows when its sshd was switched to macOS's `crypto/fips.conf` or has its own `KexAlgorithms` without `mlkem768x25519-sha256`. |
| "this Mac's ssh can't do post-quantum key exchange" | Update macOS on this Mac. |
| "incompatible AgentBoard version" | Update AgentBoard on both Macs. |
| Add machine says "the pairing code is too long" or "from an incompatible AgentBoard version" | The code has post-quantum keys and this AgentBoard is too old to read it: update AgentBoard here. |
| Add machine says the code "comes from another Mac that has this Mac's AgentBoard identity" | That Mac's AgentBoard data folder was copied from this one (Migration Assistant, a restored backup), so both have the same machine id and key. On that Mac, quit AgentBoard, move `machine.json` and the `peer-keys` folder from `~/Library/Application Support/AgentBoard` to the Trash, open AgentBoard again and copy its new pairing code. |
| offline | It is asleep, off, or out of reach; its rows come back on their own. |
| "not reachable" on the same network, other apps reach it | On macOS 15 or later the first sync to a Mac on the LAN asks for Local Network access for AgentBoard; a denied prompt looks like this. Allow AgentBoard in System Settings → Privacy & Security → Local Network. |

`agentboard logs --grep peer` shows the sync's own lines on both sides. A peer's clock running
more than a minute off shows in its status. Remote Login's "Allow full disk access for remote
users" is not expected to be needed, since the gate reads only AgentBoard's data directory,
`~/.claude`, `~/.codex` and the tmux socket (not yet verified on every macOS version): if a Mac
shows online but its sessions never appear, or a click can't attach, turn that option on there.

## Configuration (config.json)

Everything the CLI can be told lives in one optional JSON object, `config.json` in the data
directory (`~/Library/Application Support/AgentBoard/config.json`, or
`$AGENTBOARD_HOME/config.json`; `agentboard paths` prints the directory). The file may
already be there, since pairing a Mac or changing anything about sharing in Settings → Machines
writes to it: add your keys to it rather than replacing it. Every key is optional, and a missing
or unreadable file means every default.
It is read fresh by each command, so an edit applies on the next snapshot, hook event or
`refresh-links`. The app's own settings (Settings window) are separate and live in its macOS
defaults (`io.github.agentboard`). Every key core reads is registered in
`core/agentboard/config_keys.py`:

| Key | Type | Default | What it does |
|-----|------|---------|--------------|
| `providers` | list of objects | none | External integrations `refresh-links` runs: `name` labels one in the log, `command` is the argv to run (see [Links & integrations](#links--integrations)). |
| `ticket_patterns` | list of objects | none | Ticket references matched against each session's branch and first prompt: `regex` is a regular expression, `url` a link with `{ref}` where the match goes. |
| `automation_logins` | list of strings | none | GitHub logins (a reviewer bot, an author bot) whose reviews and comments are not a response from you when deciding whether a PR awaits your review. |
| `note_markers` | list of strings | `["USER_ACTION:"]` | A final-message line starting with one of these becomes a `needs_you` note; `[]` turns marker detection off. |
| `note_unattended_prefixes` | list of strings | `["# Autonomous loop"]` | A turn whose prompt starts with one of these is unattended (loop) work. |
| `prompt_injected_prefixes` | list of strings | `["<task-notification>", "<agent-message", "<cross-session-message"]` | A prompt starting with one of these was injected by Claude Code (a finished background task, another agent's or session's message): it counts as activity but never as you replying. |
| `retitle_command` | argv list, string, or `null` | the local `claude` CLI with Haiku | Reads a session's recent context on stdin and prints a new title; `null` turns retitling off. |
| `retitle_min_prompts` | integer >= 1 | `5` | New prompts since the last retitle before a session is retitled again. |
| `retitle_max_per_run` | integer >= 0 | `5` | At most this many sessions retitled per `refresh-links`; `0` turns it off. |
| `generated_session_names` | boolean | `false` | `true`: a Claude Code session name that matches a title the session already had on the board (a hook can set the name) counts as generated, not as your own `/rename`, so retitling goes on. |
| `prune_days` | integer >= 0 | `90` | `prune` deletes sessions idle this many days (never one with an open `needs_you` note, a PR awaiting you, an active snooze or a live process) and dismissed notes older than this; `0` never deletes. |
| `compact_days` | integer >= 0 | `7` | `prune` deletes tool-use and subagent events, and permission denials, older than this many days; `0` never compacts. |
| `log_level` | `debug`/`info`/`warn`/`error` | `info` | The diagnostic log's level; `AGENTBOARD_LOG_LEVEL` wins over it. |
| `peers` | list of objects | none | Your other Macs this board syncs with, written by Settings → Machines when you add a pairing code: `id` (the peer's machine id), `name`, `host` and `user` (where ssh reaches it), `allow_open` (whether it may open sessions on this Mac), `public_key` and `host_key` (its AgentBoard key and pinned ssh host key), `fingerprint` (its pairing code's fingerprint when it was added, shown in Settings), `dismissed_address` (an address it advertised that you dismissed), `alias` (the name this Mac shows for it, set under Settings → Machines or `peers set --alias`; sync never changes it), `pq_public_key` and `pq_host_key` (its post-quantum keys), each with its state: `pq_key_pending`/`pq_host_pending` (stored, not yet seen to work), `pq_key_source`/`pq_host_source` (`code` or `sync`) and `pq_key_at`/`pq_host_at` (when it took effect). config.json edits hold a lock on the data directory, so two changes at once both land. See [Machines (peer sync)](#machines-peer-sync). |
| `peer_address` | string | automatic | The address other Macs reach this one at, put in its pairing code and sent to paired Macs: a VPN or DNS name, an IP address or the `.local` name. Absent (or not a valid host name or address), it is chosen automatically; see [Machines (peer sync)](#machines-peer-sync). Set by Settings → Machines or `peers set-self --address`/`--auto-address`. |
| `peer_share` | `full`/`titles`/`state` | `full` | How much of this Mac's sessions its peers receive: everything, titles without prompt, message, note or cwd text, or state and project name only. |
| `peer_stale_days` | integer >= 0 | `7` | A peer's last-known sessions stay on the board, dimmed, this many days after it was last reached. |

```json
{
  "providers": [{"name": "trailers", "command": ["/path/to/provider"]}],
  "ticket_patterns": [{"regex": "[A-Z][A-Z0-9]+-\\d+", "url": "https://tickets.example.com/browse/{ref}"}],
  "automation_logins": ["my-reviewer-bot"],
  "note_markers": ["USER_ACTION:"],
  "note_unattended_prefixes": ["# Autonomous loop"],
  "prompt_injected_prefixes": ["<task-notification>", "<agent-message", "<cross-session-message"],
  "retitle_min_prompts": 5,
  "retitle_max_per_run": 5,
  "generated_session_names": false,
  "prune_days": 90,
  "compact_days": 7,
  "log_level": "info"
}
```

## CLI reference

The installed CLI is `~/.local/share/agentboard/core/bin/agentboard`, which is not on your `PATH`:

```
agentboard --version                    (version, author, copyright and licence)
agentboard hook --tool claude|codex
agentboard snapshot [--json] [--all]
agentboard paths [--json]
agentboard mark <tool> <session_id> done|open|snooze [--hours N] [--note TEXT] [--machine ID]
agentboard link --kind pr|ticket|url --ref REF [--url URL] [--state ...] [--title T] [--branch B] [--session TOOL:ID]
agentboard status [--text TEXT] [--ttl MIN] [--model ID] [--context-tokens N] [--session TOOL:ID]
agentboard title --text TEXT [--session TOOL:ID]
agentboard note --kind needs_you|update|error --text T [--session TOOL:ID]
agentboard notes [--session TOOL:ID] [--kind K ...] [--all] [--json]
agentboard notes --dismiss ID [ID ...] | --dismiss-all [--session TOOL:ID] [--kind K ...]
agentboard notes --rebuild [--days N] [--reset] [--json]
agentboard denials [--session TOOL:ID] [--all] [--json]
agentboard denials --dismiss ID [ID ...] | --dismiss-all [--session TOOL:ID]
agentboard backfill [--days 30] [--session TOOL:ID --transcript PATH]
agentboard refresh-links
agentboard install-hooks [--claude] [--codex] [--dry-run]
agentboard uninstall-hooks [--claude] [--codex] [--dry-run]
agentboard enable-codex-hooks [--dry-run]
agentboard focus <tool> <session_id> [--machine ID [--via screen|browser]]
agentboard resume <tool> <session_id> [--print] [--machine ID]
agentboard map-codex --session ID --cwd DIR [--at TIME]
agentboard prune [--days N] [--compact-days N] [--dry-run] [--auto] [--vacuum]
agentboard logs [--since 1h|ISO-8601] [--grep TEXT] [--lines N] [--app]
agentboard peers list [--json]
agentboard peers add --code CODE [--host H] [--name N] [--allow-open on|off] [--dry-run]
agentboard peers remove --id ID | --all [--dry-run]
agentboard peers set --id ID [--host H] [--name N] [--allow-open on|off] [--dismiss-address A] [--alias A | --clear-alias]
agentboard peers set-self [--name N] [--share full|titles|state] [--address A | --auto-address]
agentboard peer-sync [--once]
agentboard peer-gate <peer_id> [pq]     (forced command; reads SSH_ORIGINAL_COMMAND; pq: the login used a post-quantum key)
agentboard peer-open --machine ID --verb attach|resume <tool> <session_id>
```

`peers`, `peer-sync`, `peer-gate` and `peer-open` are the [Machines (peer sync)](#machines-peer-sync)
commands; Settings → Machines runs `peers` for you. `--machine ID` on `focus`, `resume` and `mark`
acts on a session of a paired Mac: `focus` opens a new local terminal window running `peer-open`
(attached to the session's tmux pane on that Mac, or resuming an ended session there), and for a
live session outside tmux follows the order under [Opening a remote session](#opening-a-remote-session):
an already open Screen Sharing connection with that Mac, then the Claude desktop app
(`claude://claude.ai/code/session_…`) for a Remote Control session, then the browser, then Screen
Sharing (`vnc://`). `--via screen` always opens Screen Sharing (`vnc://`) and `--via browser` the
Remote Control link in the browser; `--via` is ignored for tmux and ended sessions and without
`--machine`. `mark` is one ssh call. All three exit
6 when the peer is offline or not paired. `peers list --json` reports this Mac's `address`
(`{address, source: config|auto, kind}`), `address_automatic` (what Automatic picks now) and
`address_candidates` (each `{address, kind: vpn|local|lan, label, via}`) beside the legacy `host`
(the same address), and each peer's `error_kind` (`address`, `unreachable`, `host_key`, `kex`,
`auth`, `remote_login`, `refused` or null) and `suggested_address`. Its `pq` is this Mac's own
post-quantum state: `capable` (null when it couldn't be checked), `key`, `host_key` (`ok`,
`missing`, `experimental`, `invalid`, `not_served` or `unknown`), `key_fingerprint` and
`host_key_fingerprint`. Each peer has `auth` (`pq`, `ed25519` or `mixed`: what this Mac accepts and
pins for it), `pq` (`key` and `host_key`, each with `state` (`none`, `pending`, `active`,
`cleanup`, `unusable` or `unknown`), `source`, `at` and `fingerprint`, the host key also
`trial_error`; `offered`, `conflict` and `refused` from its last update), `pair_again` (only a new
code can go on from there) and `old_windows` (also in the snapshot: windows open here on that Mac
that still use an old key, each `{verb, tool, session_id, pid, started}`). `peers add --dry-run`
adds the code's `auth` and `current_host` (the address an already-paired Mac is reached at, else null). `peers set-self
--address A` sets the advertised address (refused unless it is a host name or IP address starting
with a letter or digit), `--auto-address` goes back to Automatic; `peers set --dismiss-address A`
stops suggesting an address a paired Mac advertises. `peers set --alias A` shows a paired Mac
under the name `A` on this Mac only (1 to 64 printable characters, else refused; pass it as
`--alias=A` when it starts with `-`), `--clear-alias` goes back to its own name; `--name N` only
sets the fallback name shown until that Mac's first sync tells its own (renaming is `--alias`).
`peers add --name N` with a name other than the code's sets it as the alias. A name set with
`set --name` before this release is replaced by the Mac's own name after its first sync; set it
again with `--alias`.
Each entry of `peers list --json`'s and the snapshot's `peers` carries `name` (what the board
shows), `own_name` (the name the Mac gives itself: the one its last sync line carried, else the
one saved at pairing) and `alias` (null when unset).

`hook`, `map-codex` and `backfill --session` are what the hooks run; you never need to call them
yourself. `prune` is the retention sweep described under [Data](#data): `--days` and `--compact-days`
override `prune_days` and `compact_days`, and `0` means never (until this release `--days 0`
deleted every session; it now deletes none). `--auto` runs only when the last auto run was 24 hours
ago or more and may vacuum on its own; `--vacuum` always vacuums afterwards; `--dry-run` prints the
counts and changes nothing (with `--auto` it ignores the daily gate, so it previews the next real
run). `install-hooks --bin-path` only previews a different hook path for `install.sh
--dry-run`; run without it, `install-hooks` registers the stable `core/bin/agentboard` (the
`core` symlink, or `$AGENTBOARD_CORE_DIR`), never the `core.d/<version>` copy it runs from. On a
claude-skills layered setup the Claude hooks go in `~/.claude/settings.d/60-agentboard.json` (see
[Layered Claude settings](#install--uninstall)); `AGENTBOARD_SETTINGS_BUILDER` names the
`build-settings.py` to rebuild with.

`focus` exits 0 when the session's window is on screen (or that can't be checked), 1 for any other
failure (tab not found, timeout, no terminal), 4 when it may not control the terminal
(`needs_automation`) and 5 when macOS stayed on this desktop (`space_not_reached`); see
[Focus across desktops](#links--integrations) and [Diagnostics](#diagnostics).

## Diagnostics

Everything AgentBoard does is recorded in one plain-text log, so a misbehaving click or a
skipped hook can be explained after the fact:

```
~/Library/Application Support/AgentBoard/agentboard.log      ($AGENTBOARD_HOME/agentboard.log)
```

One line per event, `key=value` pairs, UTC timestamps, greppable and `tail -f` friendly:

```
2026-10-17T05:40:12.123Z INFO cli.focus key=claude:abc123 term=iTerm.app tty=ttys016 iterm_id=w0t1p0:9F2C... osa_rc=0 osa_out="found:tty 4711" osa_err="" window_id=4711 space_before=other onscreen_after=true onscreen_ms=312 strategy=iterm_script outcome=matched_tty ms=780
```

**What is logged.** Every CLI subcommand (`cli.start` at debug, `cli.end cmd= exit= ms=` at info,
`cli.error` with the exception on a crash); every error the CLI prints to stderr; each focus
attempt (below); resume (the terminal command and how it was opened), mark (the triage written;
notes are redacted), refresh-links (each provider's name, exit code, row count and duration,
each `gh pr list` outcome, inbox files dropped), backfill (per-file parse failures and a summary),
prune, map-codex, and what install-hooks / uninstall-hooks / enable-codex-hooks changed or left
alone. Hooks log one `hook.event` line per event at debug (tool, event, session, pid, tty, daemon,
subagent) and an info `hook.drop` line only when an event is really dropped (no `session_id`,
empty or unparseable payload). `hook-errors.log` is unchanged and still records hook failures.

**In the app.** A one-line banner under the popover's search field and at the top of the
dashboard's session list appears only when something is wrong: **Snapshot failed: …** (the CLI or
the database is unreadable; the last good snapshot stays on screen), **Waiting on the CLI for N s**
(a snapshot has been running for over 30 seconds), **No snapshot yet; the CLI is not answering**
(nothing has come back within 45 seconds of launch) or **<action> failed: …** (a mark, focus,
dismiss or prune that did not work; it clears after 15 seconds or with its x; a prune that fails
at launch, usually because `install.sh`'s own backfill still holds the database, is only logged
and retried once a minute later, and the banner shows only if the retry fails too). Its **Open log**
button reveals `agentboard.log`. It never changes the menu bar icon. Settings → Advanced → Diagnostics adds a
`hook-errors.log` row (size, last write, **Reveal**) when that file is not empty.

**Levels.** `debug`, `info` (the default), `warn`, `error`. Set the level with the
`AGENTBOARD_LOG_LEVEL` environment variable, or `"log_level": "debug"` in
`$AGENTBOARD_HOME/config.json` (the variable wins). Because the app runs `snapshot` every 3 to
15 seconds, `snapshot` and `paths` log at debug; at the default level they add a line only when
they fail or take longer than a second. The same goes for the children hooks spawn once per
assistant turn (`backfill --session`, `map-codex`): a routine success is debug, while a failure,
a slow run, an unexpected backfill result or an unmapped Codex session is info. Free text passed with `--note`, `--text` or `--title` is
logged as `<redacted:N chars>`.

**Rotation.** Growth is bounded: before a write would push `agentboard.log` past 2 MB it is
renamed over `agentboard.log.1`, replacing it. There is never a `.2`, so the log never takes more
than about 4 MB however long AgentBoard runs. (When several processes write at the moment of a
rotation, a writer that loses the race appends to the file being rotated, so `.1` can exceed
2 MB by a few lines.) Rotation normally takes an advisory `flock`; if `AGENTBOARD_HOME` is on a
filesystem that does not support one (some network or SMB volumes), it rotates without the lock,
so the cap still holds and the only cost is a rare race that can overwrite `.1` early.
`uninstall.sh --purge-data` removes both files.

**Reading it back.** `agentboard logs` prints the last 200 lines of `agentboard.log.1` followed by
`agentboard.log`. `--since 10m` (or `30s`, `2h`, `1d`, or an ISO-8601 time) limits the window,
`--grep TEXT` keeps lines containing TEXT, `--lines N` changes the tail length. `--app` also
merges the app's own OSLog lines (subsystem `io.github.agentboard`) from `log show` for the same
window, sorted by time, so a row click can be followed from the app's CLI invocation to the
AppleScript result.

**The app.** Every CLI call the app makes is logged to the macOS unified log (category `cli`):
redacted arguments, exit code, duration and the tail of stderr. Actions log at `notice`, failures
at `error`, and the background `snapshot`/`paths` polling at `debug`. macOS only keeps `debug`
lines while something is streaming them (`log stream --level debug --predicate 'subsystem ==
"io.github.agentboard"'`), so Settings → Advanced → Diagnostics → **Verbose logging** promotes the polling
to `notice` and passes `AGENTBOARD_LOG_LEVEL=debug` to every CLI call: one switch turns on both
sides. **Open log** in the same section reveals `agentboard.log` in Finder.

**Debugging where the popover opened.** The app logs its popover placement at `notice` (category
`popover`), so the lines are kept without Verbose logging. Open the popover, then run
`agentboard logs --app --since 5m --grep popover`. Each open writes one `popover.open` line, once
the panel for that open is up and before that open's first `popover.place` line: the anchor's
`source` (`statusItem`, `remembered` or `none`), `anchorX`, the screen's `visible` frame, every
status item window looked at (`candidates=N [frame@screen; ...]`, `none` for a window on no
screen), the content size, the panel's current `frame` and the `target` frame. Every frame the app
sets writes one `popover.place` line with the `reason` (`open`, `key`, `content`, `resize`,
`move`, `screen`), the same anchor fields, `from` and `to`, and `undid=true` when the panel was no
longer where the app last put it. A move or resize that undid the app's frame is corrected up to
six times in a row (each within a second of the last); the seventh logs `popover.place gave-up`
and the app leaves moves and resizes alone until they stop for a second. Content size changes are
still applied after that. Rects read `x,y wxh` in screen points, y up.

**Debugging a click that focused the wrong tab or stayed on this desktop.** Click the row, then
run `agentboard logs --grep cli.focus --lines 5`. Each click writes a `cli.focus.begin` line (the
recorded term, tty and iTerm id) before any AppleScript runs, then one `cli.focus` line whose
`outcome` says what happened; a `begin` with no matching `cli.focus` line means the process
died mid-attempt. A failure (any non-zero exit) is logged at warn, and its `msg=` is exactly the
text the CLI printed to stderr and the app shows in its banner.

After a match, the line also says where the window was and whether it arrived:

- `window_id`: the matched window's id (the CGWindowID), or `hotkey` for an iTerm2 hotkey window,
  which is not checked.
- `app_pid`: the terminal app's process ids, read with `ps`. A window counts only when one of
  them owns it, so a window id that names another app's window is never judged.
- `space_before`: `current` (already on screen), `other` (another desktop, a fullscreen Space, or
  hidden), `minimized`, or `unknown` (the window list could not be read in time, or the window
  isn't the terminal app's).
- `onscreen_after`: `true` once the window was on screen, `false` if it still was not after
  1.5 s, `-` when that could not be told (no `app_pid`, a window the app doesn't own, or a window
  list that didn't answer within its 1 s bound), which never counts as a failure. `onscreen_ms`
  is how long it took.
- `swoosh` (only on `space_not_reached`): the Desktop & Dock "switch to a Space with open
  windows" setting, `on`, `off` or `unknown`.
- `reselect_skipped=1` (only when it happened): between finding the tab and selecting it, the
  tab was closed or moved, so the script skipped selecting it rather than pick a neighbour. The
  window still came forward, but the tab shown may not be the session's.

Outcomes:

- `matched_uuid`: iTerm found the session by its recorded unique id. A wrong tab here means the
  recorded `iterm_id` is stale.
- `matched_tty`: no session had that id, so the first session on the recorded `tty` was chosen. A
  tty reused by a newer tab is the usual cause of a wrong tab.
- `matched_unknown`: the focus script exited 0 but did not say how it matched (an older iTerm
  script's bare `found`, or an Apple Terminal answer the CLI did not recognise; see `osa_out`).
- `activated_only`: nothing matched; the terminal app was only brought to the front. For iTerm2
  and Apple Terminal this exits 1 ("Couldn't find this session's tab"); for other terminals,
  where `open -a` is the whole strategy, it exits 0. `osa_out`/`osa_err` show what the
  AppleScript said.
- `activate_failed`: the `open -a` fallback itself exited non-zero (see `open_rc`); exits 1 for
  iTerm2, 0 for other terminals.
- `not_found`: the Apple Terminal focus script failed outright (non-zero `osa_rc`, see
  `osa_err`); exits 1. A failing iTerm script falls back to `open -a` instead, so it ends in
  `activated_only`, `activate_failed` or `needs_automation`.
- `needs_automation`: the script was refused with error -1743, so AgentBoard (or the terminal you
  ran `agentboard focus` from) may not control the terminal; allow it in System Settings →
  Privacy & Security → Automation. Exits 4. For iTerm2 the app is still brought forward. A tmux
  session's client probe or attach script refused the same way also ends here (nothing is
  brought forward).
- `space_not_reached`: the tab was found and selected, but its window did not come on screen, so
  macOS stayed on this desktop. Exits 5. With `swoosh=off`, turn on the Desktop & Dock setting
  above; otherwise open the window from Mission Control.
- `timeout`: an AppleScript or `open -a` call did not finish within 10 seconds (often a pending
  Automation permission prompt) and was killed; `focus` exits 1. `resume`
  does the same and logs `outcome=timeout`.
- `no_terminal` / `unsupported_terminal`: the session has no recorded terminal, or one AgentBoard
  cannot drive.
- `tmux_client_focused`: the session runs inside tmux, and an iTerm2 or Terminal tab whose tty is
  an attached tmux client (`client_tty`) was brought to the front. Unlike the iTerm2/Terminal
  paths, there is no on-screen check, so it never reports `space_not_reached`.
- `tmux_attached_new_window` / `tmux_attached_terminal`: no attached client was found in a
  running iTerm2 or Terminal, so a new iTerm window (Terminal when iTerm isn't installed, see
  `iterm_installed`) was opened running `tmux attach-session` to the session.
- `desktop_session`: a Claude desktop app session's `claude://code/continue` link was handed to
  `open` and accepted (`strategy=open_url`). The link was dispatched; whether the app honoured it
  is not checked: with its deep links turned off, or for an id it no longer knows, the app only
  comes forward (or lands on its Code home) and `open` still exits 0. `desktop_lookup` says how
  the store lookup went (`found`, `not_found`, `archived`, `no_store`, `scan_limit`, `bad_id`,
  `error`) and `desktop_id` is the app's `local_<id>`.
- `desktop_app_only`: a desktop session the store did not name (or whose link failed to open) was
  handled by bringing the Claude desktop app forward (`strategy=open_b`); exits 0.
  `desktop_app_missing`: that `open -b` failed too (the app is not installed); exits 1.
- `tmux_pane_gone`: the recorded tmux pane or its server no longer exists; nothing opens and
  `focus` exits 1. `tmux_missing` means no tmux binary was found, and `tmux_attach_failed` that
  the attach AppleScript exited non-zero (exit 1; an Automation refusal is `needs_automation`).

For more detail turn on Verbose logging (or set `AGENTBOARD_LOG_LEVEL=debug`): each strategy is
then logged as a `cli.focus.try` line.
