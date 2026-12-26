// SPDX-FileCopyrightText: 2026 AMP Works, LLC
// SPDX-License-Identifier: Apache-2.0

import Foundation

/// The in-app guide, topic by topic. It mirrors docs/REFERENCE.md: when a behavior,
/// a Settings control, a config.json key (`core/agentboard/config_keys.py`)
/// or a CLI command changes, change both. Tests check that every config key,
/// every Settings key and every CLI subcommand and long option appears here.
///
/// Content stays generic: no accounts, hosts or paths of any one machine;
/// paths are written as `~/…` or via `agentboard paths`.
enum HelpContent {
    static let topics: [HelpTopic] = [
        gettingStarted, sessionStates, popover, updates, search, dashboard,
        links, settings, machines, config, cli, diagnostics, privacy,
    ]

    static func topic(_ id: HelpTopic.ID) -> HelpTopic? {
        topics.first { $0.id == id }
    }

    // MARK: - 1. Getting started

    static let gettingStarted = HelpTopic(
        id: .gettingStarted, title: "Getting started", symbol: "sparkles",
        blocks: [
            .paragraph("AgentBoard shows the state of every **Claude Code** and **Codex CLI** session on this Mac: what needs you, what has output to review, what is running, and what older work is still unconcluded. There is no server, no account and no telemetry; what AgentBoard records stays on your Mac except in the cases listed under **Data and privacy**."),
            .heading("How it works"),
            .bullets([
                "Hooks installed into Claude Code (`~/.claude/settings.json`) and Codex (`~/.codex/hooks.json`) run `agentboard hook` on every session event. The hook records the event in a local database and never prints anything into your conversation.",
                "The menu bar app asks the `agentboard` command line tool for a snapshot of every session every 3 seconds while the popover or dashboard is open, every 15 seconds otherwise, and right away when the data directory changes.",
                "At launch the app imports the last 30 days of transcripts (`agentboard backfill`), then refreshes PR links, ticket links and titles (`agentboard refresh-links`) every 10 minutes.",
                "Each session gets exactly one state (see **Session states**), which decides where it shows up and what color it has.",
            ]),
            .heading("The menu bar icon"),
            .paragraph("The icon takes the color of the most urgent session, so you can tell whether an agent is waiting on you without opening anything. First match wins:"),
            .keyValue([
                HelpRow(key: "Red, flashing", value: "A session needs you. It flashes until you have seen it, then stays solid red while anything still needs you."),
                HelpRow(key: "Orange", value: "A session was interrupted."),
                HelpRow(key: "Teal", value: "A session in Review whose process is still running."),
                HelpRow(key: "Green", value: "A session is running."),
                HelpRow(key: "Amber", value: "Only unconcluded sessions, or Review sessions whose process has exited."),
                HelpRow(key: "Monochrome", value: "Nothing worth coloring: no sessions, or only Done and Snoozed."),
            ]),
            .paragraph("The first number next to the icon counts sessions that need you or were interrupted; the second, smaller and dimmer, counts sessions in Review. Each is left out when it is 0. With **Reduce motion** on (System Settings → Accessibility → Display) the icon shows an exclamation badge instead of flashing. Settings → Menu bar → Menu bar icon turns coloring and flashing on or off."),
            .heading("Popover and dashboard"),
            .bullets([
                "**The popover** opens when you click the menu bar icon: a compact list of the sessions that matter now and a search field, with the Updates feed one click away behind the **Updates** button. Click a row to jump to its terminal.",
                "**The dashboard** is a full window with every session, filters by state, tool and project, and a detail pane for the selected session. Open it with **Open Dashboard** in the popover footer or the hotkey.",
            ]),
            .shortcut(keys: "⌃⌥⌘A", action: "Show or hide the dashboard from anywhere."),
            .paragraph("The gear button (in the popover footer and the dashboard toolbar) opens **Settings…**, this **AgentBoard Help**, **About AgentBoard** (the version you run, its author, copyright and licence, and links to the project), **Open Log** and **Quit AgentBoard**. Every button and control has a tooltip: hover over it to see what it does. The ? buttons next to section headers open the matching help topic."),
            .heading("Installing"),
            .paragraph("`scripts/install.sh` (from a checkout of AgentBoard) installs the command line tool, the hooks and the app, and imports recent history. Re-run it after an upgrade, or after installing Claude Code or Codex for the first time so the new tool gets hooks. Pass `--dry-run` to preview every change first. Building the app needs Xcode Command Line Tools 16 or newer: without any, you get the hooks only; with older ones the install stops early, so update them in Software Update first or pass `--no-app`. Codex 0.124 and newer run hooks by default; an older Codex also needs `hooks = true` under `[features]` in `~/.codex/config.toml` (`install.sh --enable-codex-hooks` adds it), and `hooks = false` there turns them off on any version. Either way, trust the new hooks with `/hooks` inside Codex. After an upgrade that changes AgentBoard's Codex hooks (`install.sh` warns when it does, as when the tool-use hooks became async), trust them again with `/hooks`: Codex skips a changed hook until you do, so AgentBoard shows no Codex tool activity meanwhile."),
        ])

    // MARK: - 2. Session states

    static let sessionStates = HelpTopic(
        id: .sessionStates, title: "Session states", symbol: "circle.grid.2x2",
        blocks: [
            .paragraph("Each session is in exactly one state. Your own choice wins: a session you marked done or snoozed is **Done** or **Snoozed**. After that the first that applies wins: **Needs you**; **Running** or **Interrupted** in the middle of a turn; **Review** for a PR that awaits you; **Unconcluded** once you reopened it after it had ended; **Done** when it finished on its own; **Unconcluded** when it ended another way; **Running** while background tasks go on; **Review** for an open update or when it is your turn; else **Unconcluded**. The row's dot, the title color and the dashboard sidebar all follow the state."),
            .keyValue([
                HelpRow(key: "Done (gray)", value: "You marked it done, or it finished on its own (see below). Out of sight in the popover unless you search; listed under Done in the dashboard. A new prompt in a session you marked done reopens it (a prompt Claude Code injects itself, such as a finished background task's notification, does not)."),
                HelpRow(key: "Snoozed (gray)", value: "Hidden for a while with **Snooze 1 Day** (or `agentboard mark … snooze --hours N`). It comes back on its own when the snooze runs out."),
                HelpRow(key: "Needs you (red)", value: "The session is blocked on you: a permission prompt, a question or input request (including an MCP server asking you something, shown as “<server>: <its question>” until you answer or cancel), a turn that failed (an API error, shown as “Turn failed (rate limit): API Error: Rate limit reached”, which also adds an error update), a usage-limit pause that needs Enter or has auto-resume off, or an open **needs_you** update that no newer prompt has answered. The reason (the tool asking, the message) is the row's last line."),
                HelpRow(key: "Interrupted (orange)", value: "It was working, but its process died or nothing happened for 30 minutes. After 24 hours it becomes Unconcluded."),
                HelpRow(key: "Review (teal while running, amber once exited)", value: "It has something for you to act on, and the row always says what (see **Review reasons**)."),
                HelpRow(key: "Running (green)", value: "It is working right now: recent activity and a live process (or, with no process known, an event in the last 10 minutes). A loop session idling between ticks is Running with “Loop idle between ticks”. A session whose last turn left background tasks running (subagents, shells, monitors) is Running with “Waiting on N background task(s): …” (an hourglass **N tasks** tag on its row) until they finish."),
                HelpRow(key: "Unconcluded (amber)", value: "Anything not finished and not waiting on you: ended another way (“Ended (clear)”), ended mid-turn, todos left open (“N todos left open”), reopened after an exit (“Reopened”), or a Review that is older than a day."),
            ]),
            .heading("Review reasons"),
            .paragraph("A session is in Review only with a concrete reason, shown as the row's last line:"),
            .bullets([
                "**PR #N awaits your review**: the session opened a PR that nobody but automation has reviewed or commented on yet. This holds even after the session exits, until you respond or the PR merges. When you and the session share one GitHub account it reads **PR #N open, no response yet**.",
                "**The headline of an open update**: an `update` note newer than your last prompt and under a day old (a loop session reporting a milestone).",
                "**Your turn: <first line of its last message>**: an attended session stopped and is waiting for your next prompt, within 24 hours of the end of that turn. An interrupted turn reads **Interrupted: your turn**.",
            ]),
            .paragraph("With **Notify when a session finishes a turn** on (Settings → Notifications), each finished turn that lands in Review posts one macOS notification; clicking it focuses that session's terminal. A turn that ends in Needs you notifies only through **Notify when a session needs you**."),
            .paragraph("A background agent finishing after a turn, and a compaction (including a `/compact` typed at an idle prompt) or resuming a live session, never change a session's state. For a live Claude session AgentBoard also reads Claude Code's own `~/.claude/sessions/<pid>.json` status when it is newer than the last hook event: **idle** turns a stale activity event into a finished turn, **busy** makes a finished one Running. Other statuses carry no signal."),
            .heading("Sessions that finish on their own"),
            .paragraph("A session can reach Done by itself. Its row then shows a small **auto-done** badge whose tooltip gives the reason:"),
            .keyValue([
                HelpRow(key: "clean exit", value: "You exited it (`/exit`, logout; for Codex, any end after a finished turn). An exited session goes out of sight unless it opened a PR that awaits you (it stays in Review), has an open needs_you update, or left todos open (Unconcluded). A PR that was already on the branch before the session started never keeps it around. Any other end (`/clear`, `/resume`) is Unconcluded, “Ended (<reason>)”."),
                HelpRow(key: "pr merged", value: "Every PR recorded for the session's current feature branch is merged or closed, and you have not prompted it since. A merged PR on an older branch, or on main, master or develop, never hides a session that moved on."),
                HelpRow(key: "link done", value: "A link reports the state `DONE` (from `agentboard link --state DONE`, an inbox file or a provider)."),
            ]),
            .paragraph("**Reopen** (or `agentboard mark <tool> <id> open`) on an exited session keeps it on the board as Unconcluded, “Reopened”, until it genuinely resumes."),
            .heading("Hidden sessions"),
            .paragraph("By default the board leaves out non-interactive runs (`claude -p`, SDK workers, `codex exec`) and Done sessions older than 7 days. **Show hidden** in the dashboard toolbar includes them (it passes `--all` to the snapshot)."),
        ])

    // MARK: - 3. The popover

    static let popover = HelpTopic(
        id: .popover, title: "The popover", symbol: "menubar.rectangle",
        blocks: [
            .paragraph("Click the menu bar icon to open the popover. From top to bottom: the search field with the **Updates** button, a summary line, the Updates panel when you open it (see Updates), the session sections, and the footer."),
            .heading("The summary line"),
            .paragraph("Under the search field, one count per section, such as **2 need you · 1 in review · 4 running · 3 unconcluded**, so you can tell what is going on even when a section is below the bottom of the popover. Click a count to scroll to its section (Unconcluded also expands). While you search, the line shows how many sessions the filter hides instead. When more sessions are below the visible part of the list, its bottom edge fades. A count's dot matches its rows: Review's is teal while one of its sessions is still running, else amber; Unconcluded's is gray. With only one section the line is left out; in a narrow popover it shows just the dots and counts."),
            .heading("The Updates button"),
            .paragraph("Next to the search field, **Updates N** shows how many open updates there are (while you search, how many match). Click it to show the Updates panel above the sessions; click it again, or **Hide** in the panel, to close it. It is hidden while there are no updates. By default the panel closes again each time the popover opens; Settings → Menu bar → Popover → **Updates panel** can remember how you left it or always show it (then there is no button). While any update needs you, the button is red, whatever you have typed in the search field."),
            .heading("Sections"),
            .paragraph("Each section header shows how many sessions it holds, for example **Needs you (2)**; the Needs you and Running headers are in their state color."),
            .keyValue([
                HelpRow(key: "Needs you", value: "Sessions that need you, and interrupted ones (with an orange **Interrupted** tag)."),
                HelpRow(key: "Review", value: "Sessions with something for you to act on."),
                HelpRow(key: "Running", value: "Sessions working right now."),
                HelpRow(key: "Unconcluded", value: "Collapsed by default; click its header to expand it. It opens by itself while a search has matches in it."),
                HelpRow(key: "Snoozed, Done", value: "Only while you search, at the bottom."),
            ]),
            .paragraph("Within a section the most recently updated session comes first."),
            .paragraph("With other Macs paired (see Machines) and a session from one of them on the board, each section is split by machine: this Mac's sessions first, under **<name> (local) · n**, then each other Mac's under its chip and **<name> · n** (**· offline ·** while that Mac is offline), Macs in name order, the most recent session first inside each. The section header keeps the total. Those rows leave the Mac's name off the repo line, since the sub-header says it. Settings → Machines → **Group the popover by machine** turns this off for one list per section, newest first."),
            .heading("Status banner"),
            .paragraph("A colored line under the search field (and at the top of the dashboard's session list) appears only when something is wrong. **Snapshot failed** (red) means the `agentboard` CLI or its database could not be read; the board keeps showing the last good snapshot until the next one succeeds. **Waiting on the CLI for N s** means a snapshot has been running for over 30 seconds; **No snapshot yet; the CLI is not answering** means nothing has come back since launch. **<action> failed** reports a click that did not work (mark, focus, dismiss) and goes away after 15 seconds or with its x; a failed focus that a setting fixes adds **Open Automation Settings** or **Open Desktop & Dock Settings**. **Open log** reveals `agentboard.log`, which has the details (**Copy error** copies the message instead while there is no log yet). A snapshot the app cannot decode says so and suggests reinstalling, since the app and the CLI may be different versions. Before the first snapshot arrives the list says **Loading sessions…**, or **No sessions to show until a snapshot succeeds** when it failed, never “No sessions yet” (which, after a good snapshot with no sessions, comes with a hint to start a session). The banner never changes the menu bar icon."),
            .heading("A session row"),
            .bullets([
                "The **dot** is the state color (hover for the color key); a session on another Mac has a **diamond** in the same color instead of the round dot (an outlined diamond while that Mac is offline), and the round **C** or **X** badge is the tool (Claude Code or Codex). Under the badge, in the same column on every row: the Claude Code **permission mode** icon when the mode is not the default (a clipboard for **plan**: proposes a plan and waits for approval before editing; a pencil for **accept edits**: file edits go through without asking; a wand for **auto mode**: a classifier approves or denies tool calls without asking; a crossed-out hand for **don't ask**: tools that are not allowed are denied instead of asking; a shield with an exclamation mark for **bypass**: nothing asks you; a plain shield for a newer mode), then, for a session started in the **Claude desktop app**, a small desktop-window icon you can click to open that session in the desktop app. The mode icon is as of the session's last hook event (a mode change at an idle prompt shows with its next event) and is hidden once the session has ended or is done; the detail view still lists the mode. Hover an icon for its meaning.",
                "The **first line** is what the session says it is doing right now (an `agentboard status` text) when it has one, else its title; on a **Needs you** row the title always leads and the status text moves under it, since it was set while the session worked and the reason line says what it needs now. Then small tags: **Interrupted**; a speech bubble with the number of open updates (red when one needs you), which you can click to open the dashboard on that session scrolled to its updates (the needs-you one, else the newest, outlined) without jumping to the terminal; **auto-done** when the session finished on its own; **exited** on a popover Review row whose process has exited (the dashboard leaves it to the dot and the detail pane). The permission mode icon for **bypass** is orange. Hover a tag for its meaning. The time on the right is when it last changed.",
                "The **second line** is always the **project · branch**, with on its right a **tmux · <name>** tag for a session running inside tmux (just **tmux** while its tmux session's name can't be read), an hourglass **N tasks** tag on a Running row whose last turn left background tasks running (hover for which), a small **model · context** tag such as `Opus 5.5 · 308k` or `gpt-5-codex · 45k` (the model the session last ran, shortened when the id has a known shape, and how many tokens its latest request sent; hover for the full model id and how old the count is), and last, at the row's right edge so they line up from row to row, one button per PR that is not merged or closed (`#N`: green open, gray while its state is unknown, outlined and bold when it awaits your review; merged PRs in purple and closed PRs in red appear only with Settings → General → **Show closed and merged PRs** on). A PR button opens the PR in the browser without touching the terminal; past three shown PRs a **+N** button opens the session in the dashboard.",
                "Next comes the session's own title when a status text leads the first line (on a Needs you row, the status text under the title).",
                "The **last line** is the waiting reason: what the session needs from you, or why it is in Review, in plain words: **Needs permission: Bash** for a permission prompt for that tool, **Asks you a question**, **Needs your input**, an MCP server's question as “<server>: <question>”, **Turn failed (rate limit): …** for a failed turn. A glyph leads it by kind: a **lock** for a permission prompt, a **question bubble** for a question, a plan to approve or input to give, a **warning triangle** for a failed turn (an MCP server's question has none, since it cannot be told from other text). A Review row whose process has exited (amber) also has an **exited** tag, and an Interrupted row reads **Stopped mid-turn: resume it to continue**. On Needs you, Interrupted and Review rows it is set a little bolder than a Running row's (“Loop idle between ticks”). A Running row's background tasks are the **N tasks** tag on the second line instead of a line of their own. Hover it for the raw value.",
            ]),
            .heading("Clicking a row"),
            .bullets([
                "**Click** a live session to bring its terminal tab to the front (iTerm2 and Apple Terminal; other terminals are just activated), switching to the desktop (Space) its window is on, a fullscreen window's Space, or restoring it when minimized (verified with iTerm2; expected, not yet verified, for Apple Terminal). For a session inside tmux, the click brings forward the iTerm2 or Terminal window attached to its tmux session (without checking that it reached the screen), or opens a new iTerm window attached to it. A Claude desktop app session (the desktop-window icon) opens in the desktop app on that session, whether or not its process is still running; if the app's own session list doesn't name it, the app is just brought forward. A session with no live terminal opens in the dashboard instead. When the jump doesn't happen (the tab was closed, macOS stayed on this desktop, a missing permission), the dashboard opens on the session with the reason in its banner.",
                "**Hover** to show quick buttons at the row's right edge: copy the resume command, and mark the session done. Every row keeps room for them, so the row never moves when they appear.",
                "The **update count** (speech bubble) and the PR buttons are buttons of their own: clicking one never focuses the terminal. The update count opens the dashboard on the session's updates.",
                "**Right-click** for every action: **Focus** (**Open in Claude App** for a desktop app session), **Resume** (once the process has exited; not offered for a desktop app session, whose conversation lives in the app), **Copy Resume Command**, **Mark Done** (or **Reopen** for a done session), **Snooze 1 Day**, and **Open** for each of its links.",
            ]),
            .heading("Held list"),
            .paragraph("While the pointer is over the popover (or one of its menus is open), the list holds still: no row moves, appears or vanishes under the pointer, and the section counts, the summary line and the Updates panel stay as they were. A row whose session changed meanwhile stays in its place, dimmed; hover it to see what it is now (for example **Now in Needs you** or **No longer on the board**). A click still acts on that same session as it is now, never on whatever row took its place; a session that left the board opens in the dashboard, and its menu offers only **Show in Dashboard** and **Copy Resume Command**. The footer then shows what is waiting, such as **3 changes · Update list** (red, as **1 needs you · Update list**, when a session or update newly needs you); click it to show the newest sessions. Moving the pointer out of the popover, closing it, or typing in the search field also shows the newest list. Marking a row done, snoozing it or dismissing an update applies to that row alone. The menu bar icon, notifications and sounds keep updating the whole time."),
            .heading("Footer"),
            .paragraph("**Open Dashboard** opens the full window, **Refresh** reloads the snapshot right away (both highlight on hover), and the gear menu holds **Settings…**, **AgentBoard Help**, **About AgentBoard**, **Open Log** and **Quit AgentBoard**."),
            .paragraph("Above the buttons, one **plan usage** line per source that has numbers, led by the source's name and “usage”, such as `Claude usage · 5h 57% · 7d 70% · resets in 1h 55m` or `Codex usage · 5h 12% · 7d 31%`: how much of each limit window is used and when the soonest resets. The window names come from the source. A line turns orange at 80% and red at 95%. Hover it for each window's reset time, where the numbers were read and how old they are; numbers over an hour old say so in the line (`Claude usage as of 3h ago`), because a source is only as fresh as its last report on this Mac. A window that has already reset is left out until newer numbers arrive. With no source (an API key, Bedrock or Vertex, most gateways) there is no line at all. Sources are explained under PRs, links and integrations. **Settings → General → Show plan usage** hides the lines."),
            .heading("Size"),
            .bullets([
                "Drag the **grip** in the bottom-right corner to make the popover taller, shorter, wider or narrower; AgentBoard remembers the size. Double-click the grip to go back to the default height and the full width.",
                "The height you set is the most the session list takes: with little to show (no session, one or two rows) the popover shrinks to its content, down to its minimum height, and grows back to your height as sessions arrive.",
                "By default the popover is as wide as the room from the menu bar icon to the right edge of the screen. Its left edge stays at the icon; it moves left only when the icon is too close to the right edge for the narrowest popover. Dragging the grip sideways keeps your width instead (Settings → Menu bar → Popover size → **Use the full width to the screen edge** turns full width back on).",
                "Settings → Menu bar → Popover size → **Fit height to active sessions** sizes the height to show every Needs you, Review and Running session; the grip then changes only the width.",
                "The popover never runs past the bottom or right edge of the screen: a size saved on a larger display is shrunk to fit, and comes back on that display. A long title or status line wraps onto more lines instead of being cut off.",
                "In dark appearance the popover (and the dashboard and Help sidebars) has a nearly opaque dark background, so a bright window behind it cannot wash out its gray text. In light appearance it keeps the standard see-through look. Turn on **Reduce transparency** or **Increase contrast** in System Settings → Accessibility → Display to make the background fully opaque in both.",
            ]),
            .heading("Keyboard"),
            .shortcut(keys: "Type", action: "The search field has the cursor when the popover opens, so you can type a filter right away."),
            .shortcut(keys: "⌘F", action: "Focus the search field again."),
            .shortcut(keys: "Escape", action: "Clear the search; with an empty search, close the popover."),
        ])

    // MARK: - 4. Updates

    static let updates = HelpTopic(
        id: .updates, title: "Updates", symbol: "text.bubble",
        blocks: [
            .paragraph("Sessions that run unattended print a final message every turn, and most of it is noise (“Quiet tick, nothing changed.”). The few messages you actually have to read are kept as **updates** (notes): a list across all sessions, shown as **Updates** in the popover and in each session's detail, until you dismiss them."),
            .heading("Kinds of update"),
            .keyValue([
                HelpRow(key: "Needs you (red bubble)", value: "A line starting with a marker (`USER_ACTION:` by default) in any turn. It puts its session in **Needs you** until a newer prompt arrives in that session or you dismiss it. The update itself clears when you reply in that session (a prompt you type; a loop tick, a cron or a task notification does not count), when you mark the session done or snooze it, or when you dismiss it. Opening the session from AgentBoard does not clear it. If a later turn asks again, a new update appears and the session is red again."),
                HelpRow(key: "Error (red triangle)", value: "A transient failure in an unattended turn: an API error, a timeout."),
                HelpRow(key: "Update (info)", value: "A milestone in an unattended turn: a PR or issue opened, merged, approved or deployed, CI red or green, something pushed or blocked, a link, or any message of 300 or more characters."),
            ]),
            .paragraph("A turn is **unattended** when its prompt starts with one of the configured prefixes (`# Autonomous loop` by default) or is one of the session's scheduled crons. Both the marker and the prefixes are set in config.json (`note_markers`, `note_unattended_prefixes`)."),
            .paragraph("Some turns are started by Claude Code itself: a background task finishing (`<task-notification>`), a message from another agent or session (`<agent-message …>`, `<cross-session-message …>`). Such an **injected** prompt keeps the session Running while Claude works on it, but it is not you replying: it does not reopen a session you marked done, release a needs_you update, make a loop session attended or count toward retitling. The prefixes are `prompt_injected_prefixes` in config.json; after changing them (or `note_unattended_prefixes`), run `~/.local/share/agentboard/core/bin/agentboard notes --rebuild --reset`."),
            .heading("What counts as quiet"),
            .bullets([
                "A message that starts with idle wording (“Quiet”, “Idle”, “Nothing changed”, “No changes”, “Still waiting”, “Standing by”, “Awaiting”) is dropped, however long it is.",
                "So is a message whose first sentence only restates what is waiting on you (“Two things are still waiting on you:”, “PR #5 is still blocked on your review”).",
                "Either kind is still kept when it reports a hard event anywhere: merged, opened, filed, failed or CI red (“…but CI went red on PR #5”). A negated or pending event (“PR #5 has not merged yet”, “no tests failed”), an adjectival one (“the merged PR”) or one in a since/until/once/if/unless clause (“idle since the logging work merged”) does not count. Softer words (approved, deployed, pushed) behind a quiet lead restate a known state and stay quiet.",
                "Either kind is also kept when it reports news (fixed, a bug or regression, something found, broke or wrong, a repair or correction, a heads-up) and is at least 160 characters long. A short quiet tick such as “Quiet. Fixed the flaky test.” is still dropped.",
                "A progress note on work another agent is still doing (“still building”, “still working”, “holds the lock”, “takes no action”, “no new work”, “nothing new this tick”) is dropped when it is under 400 characters and has no link, even without idle wording.",
                "A PR or issue reference counts as a milestone only the first time the session mentions it; an event about it (merged, opened, CI red) counts every time.",
                "A repeat of an open update (same session and kind, same text once times and counters are ignored) raises its count, shown as **seen N times**, instead of adding a row.",
            ]),
            .heading("In the popover"),
            .bullets([
                "Updates are one click away: the **Updates** button next to the search field (with the open count) shows the Updates panel above Needs you, and the button or **Hide** closes it. By default the panel closes each time the popover opens; Settings → Menu bar → Popover can remember its state or always show it, and sets its text size and how many rows it lists. Always shown, it is split: needs_you and error updates (**Urgent updates**) sit above the sessions, every one listed, and the rest (**Other updates**) come after the last section, compact, so an old info note never sits above a session that needs you; each part clears only its own rows.",
                "The panel has a count and a clear button. Each row shows the kind, the tool badge, the project, one line of the message (its first marker line, `USER_ACTION:` by default, when it has one; otherwise its first line), **seen N times** for a repeated update and the time; after the project comes the session's title (else its branch), so two updates from one project tell apart. The chevron shows the full message.",
                "While the panel is closed the popover shows no updates. The **Updates** button turns red while any session has a needs_you update, whatever the search query, and its tooltip says how many need you. While you search, a line under the search field says how many updates match, with **Show** to open the panel.",
                "**Click** a row to open the dashboard on its session, scrolled to that update's full text and outlined. The **chevron** expands the full text in place, and **(x)** dismisses it. Right-click for the session's actions.",
                "While the pointer is over the popover the panel is held with the rest of the list (see The popover → Held list): a new update waits for **Update list** in the footer, and a dismissed one goes at once. While new updates wait, **Clear all** (or **Clear matching**) reads **Clear these** and clears only the updates listed, so nothing is dismissed before you have seen it.",
                "The panel stays compact so it never pushes the sessions out of view: every needs_you update, and at most 3 other rows (5 or 10 with Settings → Menu bar → Popover). **Show all N** expands it in place and **Show fewer** collapses it again.",
                "A session with two or more open update and error notes (a loop session, in practice) gets one grouped row with **×N notes**. Its chevron lists them, each with its own x, and its (x) dismisses all of that session's update and error notes, never its needs_you ones.",
                "With an empty search the button reads **Clear all** and dismisses every open update, including ones not listed. While you search it reads **Clear matching** and dismisses only the updates the search keeps.",
            ]),
            .heading("In the dashboard"),
            .paragraph("The session detail lists every open update in full with a **Dismiss** button each, and **Dismiss All** when there is more than one. Clicking the update count (speech bubble) on a session row, in the popover or the dashboard list, selects that session and scrolls its detail to the update that needs you, else the newest one, outlined; a row the filters list keeps the search and sidebar filter. The dashboard sidebar shows how many open updates the filters keep. A session lists its newest 20 updates (plus any older needs_you one), so a header can read “Updates (20 of 25)”."),
            .heading("Adding and managing updates"),
            .paragraph("Any script can add one with `agentboard note --kind needs_you|update|error --text T`, list them with `agentboard notes`, and dismiss them with `agentboard notes --dismiss ID` or `--dismiss-all`. After an upgrade that changes the rules, `agentboard notes --rebuild --reset` re-applies them to the recorded history without reopening anything you dismissed."),
        ])

    // MARK: - 5. Search and filters

    static let search = HelpTopic(
        id: .search, title: "Search and filters", symbol: "magnifyingglass",
        blocks: [
            .paragraph("The popover and the dashboard each have a search field, and both read a query the same way."),
            .bullets([
                "Words are separated by spaces, and a session must match **every** word (`retry codex`).",
                "Double quotes keep a phrase together: `\"menu bar\"`.",
                "Matching ignores case and accents and matches anywhere in a field, so `#4` also finds `#42`.",
                "A plain word searches the title, the first and last prompts, the last assistant message, the project, directory and branch, the tool (plus the entrypoint, and `desktop` for a Claude desktop app session), the state (`needs_you` or `Needs you`), the waiting reason and status text, every link's kind, ref, title and state, the triage note, the session id, the name of the Mac a remote session runs on, and the text of the session's open updates. It does not search link URLs; use `pr:` or `link:` for those.",
                "A `field:value` word narrows the match to one place. The value can be quoted (`branch:\"feat x\"`, `state:\"needs you\"`).",
            ]),
            .keyValue([
                HelpRow(key: "`repo:` / `project:`", value: "Project name and working directory."),
                HelpRow(key: "`path:`", value: "Working directory."),
                HelpRow(key: "`branch:`", value: "Git branch."),
                HelpRow(key: "`tool:`", value: "`claude` or `codex`, or how a Claude session was started: `cli`, `claude-desktop`, or `desktop` for a desktop app session."),
                HelpRow(key: "`state:`", value: "State, raw (`needs_you`) or as shown (`Needs you`)."),
                HelpRow(key: "`pr:`", value: "Links of kind PR: ref, title and URL."),
                HelpRow(key: "`link:`", value: "Any link: kind, label, ref, title, URL and state."),
                HelpRow(key: "`machine:`", value: "The paired Mac a remote session runs on, by name (see Machines)."),
            ]),
            .paragraph("Spaces after the colon are ignored, so `branch: main` is the same as `branch:main`. An unknown qualifier (`foo:bar`) or one with nothing after it is searched as plain text, colon included."),
            .heading("In the popover"),
            .bullets([
                "The field takes the cursor when the popover opens; ⌘F focuses it again, the (x) button clears it, and Escape clears a non-empty query.",
                "The query is kept when the popover closes, until you clear it or quit AgentBoard, and it is selected when the popover reopens so typing replaces it.",
                "While a query is set, each section shows only matching sessions, matching Snoozed and Done sessions appear at the bottom, and the Updates feed keeps only matching updates.",
                "A line under the field says how many sessions the query hides, in red when one of them (or a hidden update) needs you.",
                "The menu bar icon, its color and the flash always reflect every session, whatever the query.",
            ]),
            .heading("In the dashboard"),
            .bullets([
                "The search box in the toolbar filters the session list together with the state sidebar and the **Tool** (All Tools, Claude, Codex) and **Project** pickers.",
                "The sidebar badges, including **All**, count the sessions left after the pickers and the query, so they always match the list.",
                "When the filters hide a session or update that needs you, a red line under the sidebar says how many, with a **Clear** button that resets the search and both pickers and selects **All**.",
                "In the **Denials** view a plain word also matches each permission denial's tool, reason and MCP server. The session list and the state badges never match denial text.",
            ]),
        ])

    // MARK: - 6. The dashboard

    static let dashboard = HelpTopic(
        id: .dashboard, title: "The dashboard", symbol: "rectangle.split.3x1",
        blocks: [
            .paragraph("The dashboard window has three columns: the state sidebar, the session list and the selected session's detail. Open it from the popover footer or with ⌃⌥⌘A."),
            .heading("Sidebar"),
            .bullets([
                "**All** and one entry per state (Needs you, Interrupted, Review, Running, Unconcluded, Snoozed, Done), each with a count of the sessions the filters keep. Select one to list only that state.",
                "**Updates** shows how many open updates the filters keep.",
                "**Denials**, below Done, counts the permission denials the filters keep (see below).",
                "A red warning with **Clear** appears when the filters hide something that needs you.",
                "At the bottom, the color key for the row dots, and under it the **plan usage** lines (the same as the popover footer's, one per source that has numbers).",
            ]),
            .heading("Toolbar"),
            .keyValue([
                HelpRow(key: "Search", value: "Filters the list (see Search and filters)."),
                HelpRow(key: "Tool", value: "All Tools, Claude or Codex."),
                HelpRow(key: "Project", value: "All Projects or one project."),
                HelpRow(key: "Show hidden", value: "Also list non-interactive runs and Done sessions older than 7 days."),
                HelpRow(key: "Refresh", value: "Reload the snapshot now."),
                HelpRow(key: "Gear", value: "Settings…, AgentBoard Help, About AgentBoard, Open Log, Quit AgentBoard."),
            ]),
            .heading("Session list"),
            .bullets([
                "Rows are sorted by state (most urgent first), then by last update. They show the same dot, badges, titles and PR buttons as the popover. The list column opens wide enough for real titles and branches; drag its divider to make it wider or narrower.",
                "**Double-click** (or press Return on) a live session to focus its terminal, switching to its desktop (verified with iTerm2; expected, not yet verified, for Apple Terminal); a failed jump shows why in the banner. **Right-click** for the full action menu.",
                "**Hover** for quick buttons at the row's right edge: Resume (once the process has exited), copy the resume command, mark done, snooze for a day, and open its first non-PR link (a ticket or URL). Every row keeps room for all five, so the title and time never shift when they appear.",
            ]),
            .heading("Detail"),
            .bullets([
                "**Header**: tool badge, title (and the session's own title under a status text), state, the waiting reason in orange, and the done reason.",
                "**Action bar**: **Focus** brings the terminal tab to the front, switching to its desktop (verified with iTerm2; expected, not yet verified, for Apple Terminal), or for a session in tmux the window attached to its tmux session, or a new iTerm window attached to it (for a Claude desktop app session the button is **Open in Claude App** and opens it in the desktop app; the detail view also shows an **App** row); **Resume** opens a new terminal tab running `claude --resume <id>` or `codex resume <id>` in the session's directory (shown once its process has exited); **Copy Resume Command** copies that command; **Mark Done** hides the session (**Reopen** brings a done one back); **Snooze 1d** hides it for 24 hours.",
                "**Metadata**: project, directory, branch, when it started, last updated and ended, whether its process is alive, and **Permissions** (the Claude Code permission mode as reported, such as `plan` or `acceptEdits`; a dash when none is known, as for Codex); then, once known, **Model** (the full model id) and **Context** (the tokens its latest request sent, and how long ago that was measured). Both refresh when a turn finishes.",
                "**Links**: every PR, ticket and URL with its state, including merged and closed PRs the row buttons hide, and **awaits you** on a PR waiting for your review. Click one to open it.",
                "**First prompt**, **Last prompt**, the session's **Updates** (each with Dismiss), its **Permission denials** (each with an x, and **Dismiss All** when there are several), and the **Last assistant message**.",
            ]),
            .heading("Permission denials"),
            .paragraph("When Claude Code's auto mode blocks a tool call, the hook records a permission denial. Select **Denials** in the sidebar to list the open ones, newest first, in place of the session list: each row shows the session's project and title, the blocked tool (an MCP tool as `server › tool`), the reason Claude Code gave (usually a category such as Irreversible Local Destruction), a **subagent** tag when a subagent made the call, and how long ago. The search box and the pickers narrow the list."),
            .bullets([
                "**Click** a denial to show its session in the detail column; **double-click** (or Return) focuses a live session's terminal; **right-click** gives the session's action menu.",
                "The **x** on a row (**Dismiss this denial**) clears it. The header's **Clear all** clears every open denial, including ones of hidden sessions; with a search or a picker set it reads **Clear matching** and clears only what the filters keep. A session's detail has **Dismiss All** for its own.",
                "Denials are kept for 7 days (`compact_days`), cleared or not. They never change a session's state, never add an update, and never show in the popover or the menu bar icon.",
                "From a script: `agentboard denials` lists them and `agentboard denials --dismiss ID` clears one.",
            ]),
        ])

    // MARK: - 7. PRs, links and integrations

    static let links = HelpTopic(
        id: .links, title: "PRs, links and integrations", symbol: "link",
        blocks: [
            .paragraph("AgentBoard has no built-in knowledge of any ticket system, team or host. Everything specific to your setup comes in through these generic mechanisms."),
            .heading("GitHub PRs"),
            .bullets([
                "If the GitHub CLI `gh` is installed and logged in, `agentboard refresh-links` (run by the app at launch and every 10 minutes) looks up the PR for each session's current branch with `gh pr list`. Main, master and develop are skipped.",
                "An open PR is re-checked after 15 minutes; merged and closed PRs are never fetched again; a branch change looks again.",
                "**Owned PRs**: a PR is the session's own when the session reported it (`agentboard link`, an inbox file, a provider) or `gh` found it on the session's branch and it was created while the session was running. A PR inherited from the branch is shown but never keeps the session on the board.",
                "**Awaits your review**: an owned, open PR awaits you until someone other than automation reviews or comments on it. Bots, the PR's author, the account `gh` is logged in as, and any login listed in `automation_logins` do not count. When the PR's author is the logged-in account (you and the session share one account), that account's responses count once they come while the session is not mid-turn, and the reason reads “PR #N open, no response yet”.",
                "**PR buttons** on rows open each PR directly. Merged and closed PRs get no button unless Settings → General → **Show closed and merged PRs** is on; the detail's Links section, the right-click menu and search still include them, and the session's state does not depend on the setting.",
            ]),
            .heading("Reporting links, status and titles"),
            .paragraph("Any script, skill or hook running inside a session can report to it. With no `--session TOOL:ID`, the session is found from the caller's environment, its process tree, or the current directory; if none matches, the command warns and still exits 0."),
            .code(#"""
            agentboard link --kind pr|ticket|url --ref REF [--url URL] [--state OPEN|MERGED|CLOSED|DONE] [--title T] [--branch B]
            agentboard status --text "phase/label" [--ttl MIN]
            agentboard status --model MODEL_ID [--context-tokens N]
            agentboard title --text "what this session is doing"
            """#),
            .bullets([
                "`link` records a PR, ticket or URL. A PR reported this way counts as the session's own; `--branch` is its head branch (default: the session's current branch).",
                "`status` sets what the session is doing right now; the row shows it as its first line until `--ttl` minutes pass. `--model` (any model id) and `--context-tokens` (the context size now) let any agent fill the row's model · context tag; a context size never replaces a newer measurement. Give any of `--text`, `--model` and `--context-tokens`.",
                "`title` names the session until its work moves on far enough for a generated retitle. A title you set yourself in Claude Code (`/rename`) is never replaced.",
            ]),
            .heading("Inbox drop directory"),
            .paragraph("A tool that cannot run the CLI can drop a JSON file in the `inbox/` folder of the data directory (`agentboard paths` shows it): `{\"session\": \"tool:id\" or null, \"cwd\": \"...\", \"links\": [...], \"status\": \"...\", \"notes\": [...], \"model\": \"...\", \"context_tokens\": 51200, \"context_at\": \"ISO time\"}` (every field optional; `context_at` defaults to when it is read, and a later time is clamped to it). It is read and deleted on the next snapshot. It cannot set the session's title; only `agentboard title` does."),
            .heading("Plan usage sources"),
            .paragraph("The plan usage lines in the popover footer and the dashboard sidebar come from local files only, read on every snapshot: Claude Code's own cache `~/.claude/rate-limits.json` (it exists only on plans with usage limits), Codex's newest rollout (AgentBoard copies its rate limits into `usage/codex.json` when a turn ends; nothing under an API key), and any file another agent or tool keeps in the `usage/` folder of the data directory: `{\"label\": \"My agent\", \"updated_at\": \"ISO time\", \"windows\": [{\"label\": \"5h\", \"used_percentage\": 57, \"resets_at\": \"ISO time\"}]}`. The file name is the source's name; replace the file (write a temporary file, then rename it) whenever the numbers change. A window may also carry `used_usd`, `limit_usd` and `period`. A source not updated for 7 days is hidden."),
            .heading("Providers"),
            .paragraph("List external integrations under `providers` in config.json. `refresh-links` runs each command (30 second timeout) with every session not marked done as JSON on stdin (its id, title, folder, branch and first prompt) and reads back `[{\"session\": \"tool:id\", \"links\": [...], \"notes\": [...]}]` from stdout. This is how a team-specific integration plugs in without any code in AgentBoard; `examples/providers/` in the AgentBoard checkout has a generic one that reads git trailers."),
            .heading("Ticket patterns"),
            .paragraph("`ticket_patterns` in config.json turns ticket references in a session's branch name or first prompt into links: each pattern is a regular expression and a URL with `{ref}` where the match goes. Nothing is matched until you add a pattern."),
            .heading("Titles that follow the work"),
            .paragraph("Claude Code names a session once, so a long-lived session keeps its opening summary. `refresh-links` retitles a session once it has `retitle_min_prompts` (default 5) new prompts since its last retitle, or changed branch, by running `retitle_command` (default: the local `claude` CLI with Haiku) on a short summary of its recent prompts and replies; at most `retitle_max_per_run` (default 5) sessions per run, and at most once an hour per session. Done, ended, user-named and week-idle sessions are left alone. Set `\"retitle_command\": null` to turn it off. If a hook sets Claude Code's session name, set `\"generated_session_names\": true` so a name the board already had for the session doesn't count as your own `/rename`; to pin a title then, rename to something new."),
        ])

    // MARK: - Machines (peer sync)

    static let machines = HelpTopic(
        id: .machines, title: "Machines (peer sync)", symbol: "desktopcomputer",
        blocks: [
            .paragraph("AgentBoard can show the sessions of your other Macs next to this Mac's own, marked with the Mac they run on and updated within a couple of seconds. There is no server: each Mac pulls the others' boards over ssh, which macOS ships with as Remote Login. Traffic is encrypted with a post-quantum key exchange, and both Macs check each other's keys. Each Mac needs OpenSSH 10 or later, which comes with macOS 26 and newer (`ssh -V` prints the version)."),
            .heading("Setting it up"),
            .bullets([
                "On each Mac, turn on **Remote Login** (System Settings → General → Sharing). Settings → Machines shows whether it is on and opens that pane for you.",
                "On one Mac, click **Copy pairing code** in Settings → Machines. On the other, click **Add machine…**, paste it, check that the name and fingerprint match what the first Mac shows, and click **Add**. **Allow … to open sessions on this Mac** is on by default and amounts to shell access as you: turn it off before **Add** if that Mac should only see the board and mark sessions.",
                "Do the same the other way round. Nothing syncs in either direction until both codes are added; then both Macs show each other as online. If macOS asks to let AgentBoard use the local network, allow it.",
                "To unpair, click **Remove** next to that Mac in Settings → Machines, on both Macs.",
            ]),
            .paragraph("The pairing code holds only public keys, names and the address other Macs reach this one at. The Macs need no shared network: each advertises one address, shown under **This Mac** as **Address others use to reach this Mac** (`peer_address` in config.json). **Automatic** picks a detected VPN name or address when there is one, else the `.local` name, which works on the same network only. **Choose…** lists the detected addresses (VPN, the `.local` name, this network's own IP addresses), or type any name or IP address and press Return."),
            .paragraph("Macs already paired keep the address they saved. While they can still reach this Mac they offer **Use new address** for the new one (nothing switches on its own; **Dismiss** hides it); otherwise change it under that Mac's **Address**, or paste the new code again. **Add machine…** shows the code's address and lets you change it before adding."),
            .heading("What the other Macs see"),
            .keyValue([
                HelpRow(key: "Everything", value: "The default: titles, prompts, replies, updates, denials, links, folder and branch."),
                HelpRow(key: "Titles only", value: "State, times, title, project, branch and links; no prompt, reply, update or folder text."),
                HelpRow(key: "State only", value: "State, times and the project name."),
            ]),
            .paragraph("Each Mac decides for itself under **Share with other machines**. Plan usage is never shared, and a Mac never passes on sessions it received. The level limits what is sent, not what can be opened: a Mac that may open sessions here has shell access and can read everything, so turn **Allow opening sessions on this Mac** off for it too if you want to hide prompts."),
            .heading("Remote rows"),
            .bullets([
                "**Names.** Each Mac shows the others under the name they give themselves (**This Mac's name** in their Settings → Machines), so renaming this Mac there renames it on the other Macs after their next sync. To call another Mac something else on this board only, type a name in **Name shown here** on its row in Settings → Machines and press Return; clear the field to go back to its own name. Sync never changes that name, and the popover's sub-headers, the name on rows, Updates and `machine:` search all use it.",
                "A remote row's state marker is a **diamond** instead of the round dot (same state color; an **outlined** diamond while that Mac is offline), and the row shows its Mac's name on the repo line and the Mac's **chip** under the tool badge: a rounded square with its initial (two letters, or the initial and a digit, when two Macs share one). The same chip marks that Mac's Updates rows, the detail header and Settings → Machines. The dashboard's color key adds the shape key (this Mac, another Mac, offline) while the board has remote rows. Search finds it by that name, or with `machine:<name>`.",
                "In the **menu bar** (by default) the icon, its counts and its flash are this Mac's, and a small **diamond** at the icon's top corner shows that a session on another Mac needs you (red) or was interrupted (orange). It pulses a few times when one newly needs you, then holds (under Reduce motion it just appears). Hover the icon for how many are on which Mac. Settings → Machines → **Other Macs in the menu bar icon** can merge them into the icon instead, or leave them out.",
                "Clicking a live session that runs in tmux opens a new terminal window here, attached to it over ssh. An ended session opens resumed on its Mac. A session served by Claude Code Remote Control (shared at **Everything**) opens in the Claude desktop app when it is installed, else its Remote Control link opens in the browser. Anything else (a plain terminal tab, the desktop app) opens Screen Sharing to that Mac, after asking it to bring the session forward; Screen Sharing must be on there (System Settings → General → Sharing).",
                "When a Screen Sharing connection with that Mac is open, a click on either kind asks it to bring the session forward and opens nothing else: Screen Sharing comes to the front when you are viewing that Mac, and when that Mac is viewing this one its own screen shows the session. It is noticed only when the connection uses the address the Mac is paired at. The context menu's **Open Screen Sharing to …** and **Open Remote Control in Browser** always do just that.",
                "**Mark Done**, **Reopen** and **Snooze** work on remote rows. Dismissing their updates and denials happens on their own Mac.",
                "**Allow opening sessions on this Mac** under each paired Mac lets that Mac attach to and resume your sessions here: that is shell access as you. Off, it can only read the board and mark sessions.",
            ]),
            .heading("When a Mac is asleep or away"),
            .paragraph("After 45 seconds without news a Mac counts as offline: its rows stay, dimmed, in their last-known state with an outlined diamond and a dashed chip, and the chip's tooltip says since when. They never colour the menu bar icon, flash, notify or play a sound, and clicking one says the Mac is offline. When it comes back the rows go live without a burst of notifications. A Mac not reached for 7 days (`peer_stale_days`) drops off the board."),
            .heading("Post-quantum keys"),
            .paragraph("Every connection uses the key exchange `mlkem768x25519-sha256` and no other. With OpenSSH 10.6 or later on both Macs, the keys become post-quantum too (`ssh-mldsa44-ed25519`). Update macOS and AgentBoard on both and leave them syncing: each Mac sends its new keys over the connection they already have, the other waits until it has seen them work, and then stops accepting the Ed25519 key (unless this Mac's own ssh later can't use the new one; its row then says so). It can take about 15 minutes to begin."),
            .keyValue([
                HelpRow(key: "Switched automatically / Paired with a code", value: "Done: only that Mac's post-quantum keys are accepted here."),
                HelpRow(key: "Switching to post-quantum keys", value: "A new key is stored and waits for that Mac's next connection, or for a check of its host key, which is repeated every 15 minutes. Syncing goes on meanwhile."),
                HelpRow(key: "Its old Ed25519 key is still accepted", value: "The old key could not be dropped yet and is tried again; the `pq` lines in the log (gear menu → **Open Log**) say why."),
                HelpRow(key: "This Mac's OpenSSH can't use them yet", value: "Update macOS on this Mac. When the row names the ssh server settings instead, `PubkeyAcceptedAlgorithms` there leaves out the key type."),
                HelpRow(key: "Sent a different key", value: "AgentBoard never replaces a stored post-quantum key by itself. If you replaced that Mac's keys, add its new pairing code here; if not, find out why first."),
                HelpRow(key: "Sent a key that is already in use", value: "Another paired Mac, this Mac, or another line of `~/.ssh/authorized_keys` already has it. Remove the Mac that wrongly holds it, or that line if you no longer need it. After copying an AgentBoard data folder between Macs, move `peer-keys` to the Trash on the copy and pair again."),
                HelpRow(key: "Ed25519 keys (not post-quantum)", value: "This Mac has received no post-quantum key from it: its macOS or AgentBoard is older, or **Show sessions from other machines** is off here, which stops syncing and with it the switch."),
                HelpRow(key: "No post-quantum ssh host key", value: "Run `sudo ssh-keygen -A` in Terminal on that Mac."),
            ]),
            .paragraph("The switch trusts the Ed25519 keys it replaces, so it protects against later attacks, not against someone who already held them. To check, compare the fingerprints the two Macs show in Settings → Machines, or remove the Mac and pair again with codes."),
            .paragraph("**Windows already open** on the other Mac keep running on the old key. One notification per Mac names them, and that Mac's row in Settings → Machines lists them until they are closed. Close them, or close and open them again; closing a resumed session ends what is running in it, so let it finish first. Removing the Mac or turning off **Allow opening sessions on this Mac** still ends them at once."),
            .heading("If it doesn't connect"),
            .keyValue([
                HelpRow(key: "Remote Login is off there", value: "Turn it on on that Mac."),
                HelpRow(key: "Not authorized there", value: "Add this Mac's pairing code on that Mac."),
                HelpRow(key: "Address can't be found / not reachable at this address", value: "The row says what to fix and has **Edit address**. A `.local` name works on the same network only: on the other Mac, pick an address under **This Mac** that works from anywhere (a VPN or DNS name, or an IP address), then enter it here."),
                HelpRow(key: "Host key does not match", value: "That Mac's ssh host key changed (a reinstall): remove it and pair again."),
                HelpRow(key: "Not reachable on the same network, but other apps reach it", value: "On macOS 15 or later macOS asks once whether AgentBoard may use the local network; a refusal looks like this. Allow it in System Settings → Privacy & Security → Local Network."),
                HelpRow(key: "Can't do post-quantum key exchange", value: "The OpenSSH on the Mac the message names is older than 10, or its sshd was set to other algorithms (macOS's `crypto/fips.conf`): update macOS there."),
                HelpRow(key: "No longer offers the pinned host key type", value: "That Mac lost its post-quantum host key: run `sudo ssh-keygen -A` there, then add its new pairing code here."),
                HelpRow(key: "The pairing code is too long / from an incompatible version", value: "The code has post-quantum keys and this AgentBoard is too old for it: update AgentBoard here."),
            ]),
            .paragraph("On either Mac, the sync's own lines in the log (gear menu → **Open Log**) contain `peer`. **Remove** deletes the Mac from config.json, its pinned key and its line in `~/.ssh/authorized_keys`, and nothing else; the other Mac still lists this one until you click **Remove** there too."),
        ])

    // MARK: - 8. Settings

    static let settings = HelpTopic(
        id: .settings, title: "Settings", symbol: "gearshape",
        blocks: [
            .paragraph("Open Settings from the gear menu in the popover or the dashboard (**Settings…**). Changes apply right away. Each setting below gives its default and the key it is stored under in the app's defaults (domain `io.github.agentboard`)."),
            .paragraph("Settings has five tabs: **General**, **Menu bar**, **Notifications**, **Machines** and **Advanced**. It opens on the tab that was open last (key `settingsLastTab`; General the first time). The search field next to the tabs finds any setting by its name, its tooltip, its section or tab, or its defaults key (every word you type must match, ignoring case and accents), and lists the matches in a popup under it, each with its tab and section. Click one, or use the arrow keys and press Return, to go to its tab with the setting highlighted. ⌘F puts the cursor in the search field; Escape, or a click outside the popup, clears it."),
            .paragraph("**General** tab: Appearance and General."),
            .heading("Appearance"),
            .keyValue([
                HelpRow(key: "Appearance", value: "**System** (default), **Dark** or **Light** for AgentBoard's windows. The menu bar icon follows the system setting either way. Key `appearance`."),
            ]),
            .heading("General"),
            .keyValue([
                HelpRow(key: "Launch at login", value: "Off by default. Starts AgentBoard when you log in. Stored by macOS (System Settings → General → Login Items), not in AgentBoard's defaults."),
                HelpRow(key: "Show plan usage", value: "On by default. Shows one plan-usage line per source (how much of each limit window is used, when it resets) in the popover footer and the dashboard sidebar. A line appears only when its source has numbers. Key `showPlanUsage`."),
                HelpRow(key: "Show closed and merged PRs", value: "Off by default. Session rows show buttons only for PRs that are not merged or closed; on, merged (purple) and closed (red) PRs get buttons too. The detail view's Links section, the right-click menu and search include every PR either way, and session states do not change. Key `showClosedAndMergedPRs`."),
            ]),
            .paragraph("**Menu bar** tab: Menu bar icon, Popover and Popover size."),
            .heading("Menu bar icon"),
            .keyValue([
                HelpRow(key: "Color the menu bar icon by session state", value: "On by default. Off shows the plain monochrome icon. Key `menuBarIconColored`."),
                HelpRow(key: "Flash when a session needs you", value: "On by default; needs coloring. The icon flashes when a session newly needs you. Key `menuBarIconFlash`."),
                HelpRow(key: "Stop flashing", value: "**When I open AgentBoard** (default): stops when you open the popover or the dashboard. **After 30 seconds** / **After 2 minutes**: also stops on its own after that long. **Never (until handled)**: ignores opening AgentBoard and stops only when every flashing session has left Needs you. Key `menuBarIconFlashStop` (`onOpen`, `after30Seconds`, `after2Minutes`, `never`)."),
            ]),
            .heading("Popover"),
            .keyValue([
                HelpRow(key: "Updates panel", value: "**Hidden until clicked** (default): the popover opens on the sessions, and the **Updates** button next to the search field shows the panel until the popover closes. **Remember last state**: the panel stays open or closed the way you last left it, across popover opens and restarts (kept under `updatesPanelLastShown`). **Always shown**: the panel always shows whenever there are updates, with no Updates button: needs_you and error updates above the sessions, the others after the last section, each part with its own header at the section headers' size. Key `updatesPanelMode` (`hiddenUntilClicked`, `rememberLast`, `alwaysShown`)."),
                HelpRow(key: "Updates text size", value: "**Small**, **Default** (default) or **Large** for the Updates panel's rows and header; rows get a little more room as the text grows. Key `updatesFontSize` (`small`, `default`, `large`)."),
                HelpRow(key: "Updates listed before Show all", value: "**3** (default), **5** or **10**: how many rows besides the needs_you ones the panel lists before **Show all N**. Key `updatesCompactLimit`."),
            ]),
            .heading("Popover size"),
            .keyValue([
                HelpRow(key: "Fit height to active sessions", value: "Off by default. On, the popover grows or shrinks to show every Needs you, Review and Running session (and the Updates panel when it is open; Always shown, only its upper part with needs_you and error updates, since the other updates come after every section), up to the height of the screen; while you search it fits everything that matches. The corner grip then changes only the width. Key `popoverAutoExpand`."),
                HelpRow(key: "Use the full width to the screen edge", value: "On by default: the popover reaches from the menu bar icon to the right edge of the screen. Dragging the corner grip sideways turns it off and keeps that width; turning it off here keeps the width you last dragged to, or the current width if you never dragged (key `popoverWidth`, in points; 0 until you drag). Key `popoverAutoWidth`."),
                HelpRow(key: "Reset size", value: "Goes back to the default height and the full width, the same as double-clicking the corner grip. The height you drag to is kept under `popoverHeight` (points of session list, default 388); it is a cap, so a popover with less to show is shorter. A size saved on a larger display is shrunk to fit a smaller one without being forgotten."),
            ]),
            .paragraph("**Notifications** tab: Notifications and Sounds."),
            .heading("Notifications"),
            .keyValue([
                HelpRow(key: "Notify when a session needs you", value: "Off by default. Posts a macOS notification when a session newly needs you; macOS asks for permission the first time you turn it on. Clicking it brings the session's terminal to the front (or opens the dashboard with the session selected when its terminal can't be focused). Key `notifyOnNeedsYou`."),
                HelpRow(key: "Notify when a session finishes a turn", value: "Off by default. Posts one macOS notification when a session you are working with finishes its turn and lands in Review: titled with the project, showing the first line of the reply. Clicking it focuses the session's terminal like the needs-you notification. A newer turn of the same session replaces the delivered notification, and replying removes it. Never for a loop session idling between ticks, a turn still waiting on background tasks (the turn that reports them back notifies instead), a message another agent sent the session, sessions already in Review when AgentBoard starts, or the session selected in the dashboard while the dashboard is in front. A turn that ends needing you (a needs_you update) is left to **Notify when a session needs you**, not this toggle. Key `notifyOnTurnFinished`."),
            ]),
            .paragraph("Notification banners are silent; the sound for each event is set under Sounds and plays whether or not notifications are on."),
            .heading("Sounds"),
            .paragraph("Each event below plays the sound you pick: **None**, **System default** (the macOS alert sound from System Settings → Sound, at the alert volume), any sound in the system sounds folder, or **Choose file…** for an `.aiff`, `.wav`, `.mp3` or `.m4a` file (shown by its name, or marked missing once the file is gone). System sounds and files play at the main output volume. The play button previews it. AgentBoard plays the sound itself, so it works with notifications off or not allowed, and Focus / Do Not Disturb does not silence it (a notification's own sound was silenced). Each stored value is `none`, `default`, `system:<name>` or `file:<path>`; once you pick a sound, including **None** or **System default**, that choice stays whatever the notification toggles say. Needs you and Turn finished also list **Follow notification toggle**, which names what it plays right now and is the unset state: pick it to go back to following the toggle. Nothing plays at launch, for older sessions a backfill or **Show hidden** brings in, or for the session selected in the dashboard while the dashboard is in front; several sessions at once play one sound per event, and each sound plays once."),
            .keyValue([
                HelpRow(key: "Needs you", value: "Until you pick one (shown as **Follow notification toggle**): **System default** while **Notify when a session needs you** is on, **None** while it is off. When a session newly needs you, the moment the icon starts flashing. Key `soundNeedsYou`."),
                HelpRow(key: "Turn finished", value: "Until you pick one (shown as **Follow notification toggle**): **System default** while **Notify when a session finishes a turn** is on, **None** while it is off. When a session you are working with finishes its turn, by the same rules as **Notify when a session finishes a turn**, toggle on or off. Key `soundTurnFinished`."),
                HelpRow(key: "Permission denied", value: "**None** by default. When a session records a new permission denial; dismissing denials never plays. Key `soundDenied`."),
                HelpRow(key: "Interrupted or awaiting review", value: "**None** by default. When a session you are working with is interrupted, or lands in Review because a PR it opened awaits you or it raised an update. Never for a plain finished turn (that is Turn finished), and only once per turn and reason, so a session flickering between Running and Review stays quiet. Key `soundReviewReady`."),
            ]),
            .paragraph("**Machines** tab: your other Macs."),
            .heading("Machines"),
            .paragraph("Syncs this board with your other Macs (see **Machines (peer sync)**). Everything here is stored in config.json and `~/.ssh/authorized_keys`, except the two toggles."),
            .keyValue([
                HelpRow(key: "This Mac", value: "Its name on the other boards (editable), **Address others use to reach this Mac** (the address in its pairing code: type one and press Return, or **Choose…** Automatic or a detected address; stored as `peer_address` in config.json, absent while Automatic), **Copy pairing code** (unavailable while the address field holds an unsaved edit), whether Remote Login is on, with a button to System Settings → General → Sharing, and the fingerprints of this Mac's post-quantum keys, or what is missing for them."),
                HelpRow(key: "Add machine…", value: "Paste the other Mac's pairing code and **Check code**, check that the name and the fingerprint (six groups of four characters) match what that Mac shows, check or change its **Address** (prefilled from the code), then **Add**. Do the same the other way round on the other Mac."),
                HelpRow(key: "Paired machines", value: "Each Mac's status (online, offline since when, or what went wrong, with **Edit address** when its address is the problem), which keys it uses (see **Post-quantum keys** under Machines) and their fingerprints, windows that still use an old key, **Name shown here** (a name for that Mac on this board only; leave it empty to use the name it gives itself), its **Address** (editable), **Use new address** / **Dismiss** when it advertises a different one, **Allow opening sessions on this Mac** (on by default: lets that Mac attach to or resume your sessions over ssh, which is shell access as you) and **Remove**."),
                HelpRow(key: "Share with other machines", value: "**Everything** (default), **Titles only** (no prompts, replies, updates or folders) or **State only** (state and project name). Stored as `peer_share` in config.json."),
                HelpRow(key: "Show sessions from other machines", value: "On by default. Off hides their rows and stops syncing. Key `showRemoteSessions`."),
                HelpRow(key: "Group the popover by machine", value: "On by default. Each popover section lists this Mac's sessions first, under \"<name> (local)\", then each other Mac's under its name, Macs in name order; other Macs' rows then leave out the name on the repo line. Off: one list per section, newest first, with the Mac's name on other Macs' rows. Only matters while the board has a session from another Mac. Key `groupPopoverByMachine`."),
                HelpRow(key: "Notify for sessions on other machines", value: "On by default. Off keeps their rows but never notifies, plays a sound or flashes the icon for them. A Mac that is offline never does either way. Key `notifyRemoteSessions`."),
                HelpRow(key: "Other Macs in the menu bar icon", value: "**Separate marker** (default): the icon, its counts and its flash are this Mac's, and a diamond at its top corner takes the color of the most urgent session on another Mac that needs you or was interrupted; it pulses a few times when one newly needs you. **Merged with this Mac**: other Macs' sessions color, count and flash the icon like this Mac's. **Not shown**: the icon ignores other Macs (their rows still show). Key `menuBarIconRemote` (`separate`, `merged`, `hidden`)."),
            ]),
            .paragraph("**Advanced** tab: CLI & Data and Diagnostics."),
            .heading("CLI & Data"),
            .keyValue([
                HelpRow(key: "agentboard path override", value: "Empty by default. AgentBoard looks for the `agentboard` CLI in its own app bundle, then on `$PATH`, then here. Key `agentboardPath`."),
                HelpRow(key: "Use fixture data (development)", value: "Off by default. Shows a saved sample snapshot instead of calling the CLI; actions are logged, not run. Key `agentboardUseFixture`."),
                HelpRow(key: "Fixture path", value: "Shown while fixture data is on. Empty uses the sample bundled in the app. Key `agentboardFixturePath`."),
            ]),
            .heading("Diagnostics"),
            .keyValue([
                HelpRow(key: "Verbose logging", value: "Off by default. Also logs every background snapshot and the CLI's debug detail (it passes `AGENTBOARD_LOG_LEVEL=debug` to every CLI call). Key `verboseLogging`."),
                HelpRow(key: "Open log", value: "Reveals `agentboard.log` in Finder (also in the gear menu as **Open Log**)."),
                HelpRow(key: "hook-errors.log", value: "Shown only when the hooks have recorded a failure: its size, when it was last written, and **Reveal** to show it in Finder."),
            ]),
            .paragraph("Settings that change what the CLI records or detects (update markers, PR automation accounts, retitling, the log level) live in config.json instead: see **config.json reference**."),
        ])

    // MARK: - 9. config.json reference

    static let config = HelpTopic(
        id: .config, title: "config.json reference", symbol: "curlybraces",
        blocks: [
            .paragraph("The command line tool reads optional settings from `config.json` in the data directory: `~/Library/Application Support/AgentBoard/config.json` by default, or `$AGENTBOARD_HOME/config.json`. If the file is already there (pairing a Mac or changing what is shared writes to it), add your keys to it rather than replacing it. It is one JSON object, and every key is optional. A missing or unreadable file means all defaults."),
            .paragraph("It is read fresh by every command, so an edit applies on the next snapshot (a few seconds), the next hook event, or the next `refresh-links` (every 10 minutes, or at app launch), depending on the key."),
            .keyValue([
                HelpRow(key: "`providers`", value: "List of objects, default none. External integrations `refresh-links` runs: `name` (a label for the log) and `command` (the argv list to run). See PRs, links and integrations."),
                HelpRow(key: "`ticket_patterns`", value: "List of objects, default none. `regex` (a regular expression) and `url` (a link template with `{ref}`), matched against each session's branch and first prompt."),
                HelpRow(key: "`automation_logins`", value: "List of GitHub logins, default none. Extra accounts (a reviewer bot, an author bot) whose reviews and comments are not a response from you when deciding whether a PR awaits your review."),
                HelpRow(key: "`note_markers`", value: "List of strings, default `[\"USER_ACTION:\"]`. A final-message line starting with one of these becomes a needs_you update. An empty list turns marker detection off."),
                HelpRow(key: "`note_unattended_prefixes`", value: "List of strings, default `[\"# Autonomous loop\"]`. A turn whose prompt starts with one of these is unattended: its errors and milestones become updates, and an idle loop session stays Running."),
                HelpRow(key: "`prompt_injected_prefixes`", value: "List of strings, default `[\"<task-notification>\", \"<agent-message\", \"<cross-session-message\"]`. A prompt starting with one of these was injected by Claude Code (a finished background task, another agent's or session's message): it keeps the session Running but never counts as you replying."),
                HelpRow(key: "`retitle_command`", value: "Argv list or shell-style string, or `null`. Default: the local `claude` CLI with Haiku, when installed. Reads a session's recent context on stdin and prints a new title. `null` turns retitling off."),
                HelpRow(key: "`retitle_min_prompts`", value: "Integer ≥ 1, default `5`. New prompts since the last retitle before a session is retitled again."),
                HelpRow(key: "`retitle_max_per_run`", value: "Integer ≥ 0, default `5`. At most this many sessions retitled per `refresh-links`; `0` turns it off."),
                HelpRow(key: "`generated_session_names`", value: "`true` or `false`, default `false`. `true`: a Claude Code session name that matches a title the session already had on the board (a hook can set the name) counts as generated, not as your own `/rename`, so retitling goes on."),
                HelpRow(key: "`prune_days`", value: "Integer ≥ 0, default `90`. The daily `prune` deletes sessions idle this many days, with their events, links and updates, and dismissed updates older than this. A session with an open needs_you update, a PR awaiting you, an active snooze or a live process is never deleted. `0` never deletes."),
                HelpRow(key: "`compact_days`", value: "Integer ≥ 0, default `7`. The daily `prune` deletes tool-use and subagent events, and permission denials, older than this many days (prompts, replies and session start and end are kept). `0` never compacts."),
                HelpRow(key: "`log_level`", value: "`debug`, `info`, `warn` or `error`, default `info`. The diagnostic log's level; the `AGENTBOARD_LOG_LEVEL` environment variable wins over it."),
                HelpRow(key: "`peers`", value: "Your other Macs, written by Settings → Machines when you add a pairing code: `id`, `name`, `host`, `user`, `allow_open`, `public_key`, `host_key`, `fingerprint`, `dismissed_address` (an advertised address you dismissed) and `alias` (the name this Mac shows for it, from **Name shown here**; sync never changes it) for each. `pq_public_key` and `pq_host_key` are its post-quantum keys, with `pq_key_pending`/`pq_host_pending` (not yet seen to work), `pq_key_source`/`pq_host_source` (`code` or `sync`) and `pq_key_at`/`pq_host_at`."),
                HelpRow(key: "`peer_address`", value: "String, default automatic. The address other Macs reach this one at, put in its pairing code: a VPN or DNS name, an IP address or the `.local` name. Absent, it is chosen automatically. Set under Settings → Machines → This Mac."),
                HelpRow(key: "`peer_share`", value: "`full`, `titles` or `state`, default `full`. How much of this Mac's sessions its peers receive."),
                HelpRow(key: "`peer_stale_days`", value: "Integer, default 7. A peer's last-known sessions stay on the board, dimmed, this many days after it was last reached."),
            ]),
            .heading("Example"),
            .code(#"""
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
            """#),
        ])

    // MARK: - 10. CLI reference

    static let cli = HelpTopic(
        id: .cli, title: "CLI reference", symbol: "terminal",
        blocks: [
            .paragraph("The app does everything through the `agentboard` command line tool, and you can too: the installed one is `~/.local/share/agentboard/core/bin/agentboard`, which is not on your `PATH`, so give that full path where this help says `agentboard`. `--session TOOL:ID` (for example `claude:<session id>`) picks a session; without it, commands run from inside a session find it on their own."),
            .heading("Looking at sessions"),
            .keyValue([
                HelpRow(key: "`agentboard snapshot`", value: "Every session and its state. `--json` prints the JSON the app reads; `--all` includes hidden sessions. Never touches the network."),
                HelpRow(key: "`agentboard paths`", value: "The data directory, database and installed core. `--json` for machine-readable output."),
                HelpRow(key: "`agentboard --version`", value: "The version, author, copyright and licence, as in gear menu → **About AgentBoard**."),
                HelpRow(key: "`agentboard logs`", value: "The diagnostic log. `--since 10m` (or `30s`, `2h`, `1d`, an ISO-8601 time), `--grep TEXT`, `--lines N` (default 200 without `--since`), `--app` to merge the app's own log lines."),
            ]),
            .heading("Acting on a session"),
            .keyValue([
                HelpRow(key: "`agentboard mark <tool> <id> done|open|snooze`", value: "Set your own triage. `--hours N` for how long to snooze; `--note TEXT` to attach a note. `done` and `snooze` also clear the session's needs_you updates."),
                HelpRow(key: "`agentboard focus <tool> <id>`", value: "Bring the session's terminal tab to the front, switching to its desktop (verified with iTerm2 on one display with the Desktop & Dock setting on; Apple Terminal, a second display and the setting off are expected to work but not verified). For a session running inside tmux: select its tmux window and pane, then focus the iTerm2 or Terminal tab with a client attached to that tmux session, or open a new iTerm window (Terminal when iTerm isn't installed) running `tmux attach-session` to it; the tmux path doesn't check that the window reached the screen. For a Claude desktop app session: open it in the desktop app with its `claude://code/continue` link (the id is looked up in the app's own session list at click time), or just bring the app forward when that fails. Exits 0 when the window is on screen (or that can't be checked), 1 when it failed (tab not found, timeout, no terminal), 4 when AgentBoard may not control the terminal (Automation), 5 when macOS stayed on this desktop."),
                HelpRow(key: "`agentboard resume <tool> <id>`", value: "Open a new terminal tab that resumes the session. `--print` only prints the command."),
                HelpRow(key: "`--machine <id>`", value: "On `focus`, `resume` and `mark`: act on a session of another Mac (see Machines). Focus opens a new local terminal window attached over ssh to its tmux session, resumes an ended session on that Mac, or, for anything else, uses an open Screen Sharing connection with that Mac, then the Claude desktop app (Remote Control sessions), then the browser, then Screen Sharing. Exits 6 when that Mac is offline or not paired."),
                HelpRow(key: "`--via screen|browser`", value: "With `focus --machine`: `screen` always opens Screen Sharing to that Mac, `browser` opens a Remote Control session's link in the browser, instead of the automatic order. Ignored for tmux and ended sessions."),
            ]),
            .heading("Machines (peer sync)"),
            .keyValue([
                HelpRow(key: "`agentboard peers`", value: "What Settings → Machines runs. `list --json` (this Mac, its pairing code and Remote Login status, and each paired Mac's status); `add --code CODE` (`--host`, `--name` (other than the code's, it is the alias), `--allow-open on|off`, default on for a new Mac and unchanged for one paired again, `--dry-run` to only check the code and name the Mac it replaces); `remove --id ID` or `--all` (`--dry-run` prints what would go); `set --id ID` with `--host`, `--name` (only the fallback name shown until its first sync; renaming is `--alias`), `--allow-open on|off`, `--dismiss-address A` (stop suggesting an address it advertises), `--alias A` (show it under this name on this Mac only) or `--clear-alias` (its own name again); `set-self` with `--name`, `--share full|titles|state`, `--address A` (the address in this Mac's pairing code) or `--auto-address` (choose it automatically again). `list --json` adds this Mac's `address`, `address_automatic` and `address_candidates`, its post-quantum state `pq`, and each Mac's `auth` (`pq`, `ed25519` or `mixed`), `pq`, `pair_again` and `old_windows`; `add --dry-run` adds `current_host` and `auth`."),
                HelpRow(key: "`agentboard peer-sync`", value: "The long-running process the app starts while machines are paired: one ssh connection per paired Mac, each update written to the data directory's `peers/` folder. `--once` stops after the first update from each peer."),
                HelpRow(key: "`agentboard peer-gate`", value: "The forced command another Mac's key runs on this one (in `~/.ssh/authorized_keys`). It accepts only `serve`, `mark`, `attach`, `resume` and `focus`, and checks every argument against this Mac's own database. A second argument `pq` on that line says the login used a post-quantum key."),
                HelpRow(key: "`agentboard peer-open`", value: "Runs inside the terminal window that focus `--machine` opens: ssh with a terminal to the other Mac's gate. `--machine ID --verb attach|resume <tool> <id>`."),
            ]),
            .heading("Reporting from inside a session"),
            .keyValue([
                HelpRow(key: "`agentboard link`", value: "Record a link: `--kind pr|ticket|url`, `--ref REF`, and optionally `--url`, `--state OPEN|MERGED|CLOSED|DONE`, `--title`, `--branch` (a PR's head branch), `--session`."),
                HelpRow(key: "`agentboard status`", value: "Set what the session is doing: `--text`, `--ttl MIN` (minutes until the text expires; needs `--text`), `--session`; or report its model and context size: `--model`, `--context-tokens`."),
                HelpRow(key: "`agentboard title`", value: "Name the session: `--text`, `--session`. A title you set with `/rename` is kept."),
                HelpRow(key: "`agentboard note`", value: "Add an update: `--kind needs_you|update|error`, `--text`, `--session`."),
            ]),
            .heading("Updates"),
            .keyValue([
                HelpRow(key: "`agentboard notes`", value: "List open updates. `--session`, `--kind K ...`, `--all` (include dismissed), `--json`."),
                HelpRow(key: "`agentboard notes --dismiss ID ...`", value: "Dismiss these updates."),
                HelpRow(key: "`agentboard notes --dismiss-all`", value: "Dismiss every open update; `--session` and `--kind` narrow it."),
                HelpRow(key: "`agentboard notes --rebuild`", value: "Classify recorded messages the hook has not seen. `--days N` limits it to recent ones; `--reset` drops the updates it made itself and re-applies the current rules (never reopens a dismissed one)."),
                HelpRow(key: "`agentboard denials`", value: "List open permission denials, newest first. `--session TOOL:ID`, `--all` (include dismissed), `--json`. `--dismiss ID ...` clears these; `--dismiss-all` clears every open one (`--session` narrows it). Clearing never changes a session's state."),
            ]),
            .heading("Data and links"),
            .keyValue([
                HelpRow(key: "`agentboard backfill`", value: "Import Claude Code transcripts and Codex rollouts from the last `--days N` (default 30). Never overwrites what the hooks recorded. The hooks also run it with `--session TOOL:ID` and `--transcript PATH` to re-read one session."),
                HelpRow(key: "`agentboard refresh-links`", value: "Read the inbox, run providers, look up GitHub PRs and their reviews, and retitle sessions. Uses the network, as do `peer-sync`, `peer-open`, and `focus`, `resume` and `mark` on another Mac's session; nothing else does."),
                HelpRow(key: "`agentboard prune`", value: "Delete sessions (and their events, links and updates) idle for `--days N` (config `prune_days`, default 90), except ones with an open needs_you update, a PR awaiting you, an active snooze or a live process; delete tool-use events older than `--compact-days N` (config `compact_days`, default 7) and dismissed updates older than `--days`. `0` means never for either (`--days 0` used to delete everything). `--dry-run` prints the counts only; `--auto` runs at most once a day (the app calls it) and vacuums when the file has grown sparse; `--vacuum` always vacuums afterwards."),
                HelpRow(key: "`agentboard map-codex`", value: "Internal: match a Codex session to its rollout file (`--session`, `--cwd`, `--at`). The Codex hook runs it."),
            ]),
            .heading("Hooks"),
            .keyValue([
                HelpRow(key: "`agentboard install-hooks`", value: "Register the hooks. `--claude` / `--codex` limit it to one tool; `--dry-run` shows the change. Backs up the file first and leaves other hooks alone. When `~/.claude/settings.json` is built from `settings.base.json` plus `settings.d/`, it writes `settings.d/60-agentboard.json` and rebuilds `settings.json`."),
                HelpRow(key: "`agentboard uninstall-hooks`", value: "Remove only AgentBoard's own hook entries. `--claude`, `--codex`, `--dry-run`."),
                HelpRow(key: "`agentboard enable-codex-hooks`", value: "Turn on `hooks = true` under `[features]` in `~/.codex/config.toml` (backed up first), for Codex older than 0.124 or to undo a `hooks = false`. On Codex 0.124 and newer, which run hooks by default, it changes nothing unless `hooks = false` is set. It refuses while the deprecated `codex_hooks = false` is set, since Codex does not document which key wins; remove that line by hand. `--dry-run` previews."),
            ]),
            .heading("Environment variables"),
            .keyValue([
                HelpRow(key: "`AGENTBOARD_HOME`", value: "The data directory (database, logs, config.json, inbox). Default `~/Library/Application Support/AgentBoard`. `install.sh` bakes a non-default value into the installed CLI."),
                HelpRow(key: "`AGENTBOARD_LOG_LEVEL`", value: "`debug`, `info`, `warn` or `error`; wins over config.json `log_level`."),
                HelpRow(key: "`AGENTBOARD_USE_FIXTURE=1`", value: "Start the app on its bundled sample snapshot instead of the CLI (development)."),
                HelpRow(key: "`AGENTBOARD_FIXTURE_PATH`", value: "Start the app on this snapshot JSON file instead of the CLI (development)."),
                HelpRow(key: "`AGENTBOARD_OPEN_AT_LAUNCH`", value: "Open a window when the app starts: `settings`, `settings:<tab>` (`general`, `menuBar`, `notifications`, `machines`, `advanced`), `dashboard`, `dashboard:<session key>` to also select that session, or `about` (development)."),
                HelpRow(key: "`AGENTBOARD_NO_HOTKEY=1`", value: "Start the app without registering the ⌃⌥⌘A hotkey, so a second copy does not claim it (development)."),
                HelpRow(key: "`AGENTBOARD_HOOK_SKIP=1`", value: "The hook ignores every event while it is set; the retitle command runs with it so its own session never shows up."),
                HelpRow(key: "`AGENTBOARD_CORE_DIR`, `AGENTBOARD_PYTHON3`", value: "For `install.sh`: where to install the CLI's core files, and which Python (3.11 or newer) to use."),
            ]),
        ])

    // MARK: - 11. Diagnostics and troubleshooting

    static let diagnostics = HelpTopic(
        id: .diagnostics, title: "Diagnostics and troubleshooting", symbol: "stethoscope",
        blocks: [
            .heading("Logs"),
            .bullets([
                "`agentboard.log` in the data directory records every CLI command, each focus attempt, refresh-links (each provider and `gh` call), backfill, and what the hook installers changed. One line per event with `key=value` fields. Text passed with `--note`, `--text` or `--title` is logged only as its length.",
                "It rotates at 2 MB to `agentboard.log.1`, so it never takes more than about 4 MB.",
                "`hook-errors.log`, next to it, records hook failures; hooks never surface errors in your session.",
                "The app logs every CLI call to the macOS unified log (subsystem `io.github.agentboard`).",
                "**Open Log** (gear menu, or Settings → Advanced → Diagnostics) reveals the log in Finder; `agentboard logs` prints it, and `agentboard logs --app` merges the app's lines in.",
                "**Verbose logging** in Settings → Advanced → Diagnostics turns on debug detail for both the app and the CLI. Without the app, set `AGENTBOARD_LOG_LEVEL=debug` or `\"log_level\": \"debug\"` in config.json.",
                "Settings → Advanced → Diagnostics shows a **hook-errors.log** row, with **Reveal**, only when that file is not empty.",
            ]),
            .heading("The status banner"),
            .paragraph("When the popover or dashboard shows **Snapshot failed: …**, the `agentboard` CLI or the database is unreadable (a missing CLI, a moved data directory, a full or failing disk); the sessions shown are the last good snapshot. **Waiting on the CLI for N s** or **No snapshot yet** means the CLI is hanging. Click **Open log** and look at the latest `cli.error` or `cli.end … exit=` lines, or run `~/.local/share/agentboard/core/bin/agentboard snapshot` in a terminal to see the error directly. The banner clears by itself on the next successful snapshot."),
            .heading("Common problems"),
            .keyValue([
                HelpRow(key: "No sessions shown", value: "The hooks are probably not installed: re-run `scripts/install.sh` (after installing Claude Code or Codex for the first time too). Sessions started before the hooks were installed appear after a backfill. Check **Show hidden** for non-interactive runs."),
                HelpRow(key: "Codex sessions missing", value: "Trust the hooks with `/hooks` inside Codex, and again after upgrading AgentBoard: Codex skips a changed hook until you re-trust it, so tool activity stops showing until you do. Codex older than 0.124 also needs `hooks = true` under `[features]` in `~/.codex/config.toml` (`agentboard enable-codex-hooks`); on any version, `hooks = false` there turns hooks off."),
                HelpRow(key: "“agentboard CLI not found”", value: "The app looks in its own bundle, then `$PATH`, then Settings → Advanced → CLI & Data → agentboard path override. Re-run `scripts/install.sh` or set the override."),
                HelpRow(key: "No PR buttons", value: "Rows show buttons only for PRs that are not merged or closed, unless Settings → General → **Show closed and merged PRs** is on; the detail view's Links section lists every PR either way. PR detection needs the GitHub CLI: install `gh` and run `gh auth login`. PRs appear after the next `refresh-links` (at launch and every 10 minutes). Each lookup is a `links.gh` line in the log (gear menu → **Open Log**)."),
                HelpRow(key: "A PR still “awaits your review”", value: "Only a review or comment by someone other than automation counts. If a bot account of yours is answering, it is ignored only when it is a GitHub bot or listed in `automation_logins`; if you share one account with the session, respond while the session is idle."),
                HelpRow(key: "Stale titles", value: "Titles are refreshed by `refresh-links` after 5 new prompts or a branch change, if the `claude` CLI is installed. Name a session yourself with `/rename` or `agentboard title --text`."),
                HelpRow(key: "Focus picks the wrong tab or stays on this desktop", value: "Click **Open Log** in the gear menu and read the `outcome` on the last `cli.focus` line. Focus works with iTerm2 and Apple Terminal and needs the Automation permission for them (System Settings → Privacy & Security → Automation; `needs_automation`). Reaching a window on another desktop, a fullscreen window or a minimized one needs nothing more: AgentBoard activates the terminal, then brings that exact window forward, and checks it really came on screen. That was verified with iTerm2 on one display with the Desktop & Dock setting below on; Apple Terminal, a second display and the setting off are expected to work but not verified. `space_not_reached` means macOS stayed on this desktop: turn on System Settings → Desktop & Dock → “When switching to an application, switch to a Space with open windows”, or open the window from Mission Control. A session in tmux is focused through tmux: `outcome=tmux_pane_gone` means its tmux pane or server no longer exists. No Accessibility or Screen Recording permission is used."),
                HelpRow(key: "Too many or too few updates", value: "Adjust `note_markers`, `note_unattended_prefixes` and `prompt_injected_prefixes` in config.json, then run `~/.local/share/agentboard/core/bin/agentboard notes --rebuild --reset`."),
                HelpRow(key: "Menu bar icon stays red", value: "A session still needs you, or an open needs_you update has not been answered by a newer prompt. Open the popover, then answer the session or dismiss the update."),
            ]),
        ])

    // MARK: - 12. Data and privacy

    static let privacy = HelpTopic(
        id: .privacy, title: "Data and privacy", symbol: "lock.shield",
        blocks: [
            .paragraph("There is no server, no account and no telemetry. What AgentBoard records stays in its data directory on your Mac, except what goes to Macs you pair (see **Machines**), to the model to title sessions, and to any provider commands you add (both under Network below)."),
            .heading("What is stored where"),
            .keyValue([
                HelpRow(key: "Data directory", value: "`~/Library/Application Support/AgentBoard` (or `$AGENTBOARD_HOME`; `agentboard paths` shows it): `agentboard.db` (sessions, events, triage, links, updates) with its transient `agentboard.db-wal` and `agentboard.db-shm`, `agentboard.log` and `agentboard.log.1`, `hook-errors.log`, `install-manifest.json` (what `install-hooks` created or backed up, so uninstalling can undo exactly that), the optional `config.json` (also written when you pair a Mac), the `inbox/` folder, the `usage/` folder (plan-usage files, one per source) and the `reparse-locks/` folder (one small marker per session, so the end-of-turn hooks start at most one transcript re-read every few seconds)."),
                HelpRow(key: "Installed CLI", value: "`~/.local/share/agentboard/core` (a copy of the core files; the hooks run it)."),
                HelpRow(key: "Hooks", value: "Entries in `~/.claude/settings.json` (or, when that file is built from `~/.claude/settings.base.json` plus `settings.d/`, `~/.claude/settings.d/60-agentboard.json`) and `~/.codex/hooks.json`, backed up before every change."),
                HelpRow(key: "App settings", value: "The macOS defaults domain `io.github.agentboard`."),
            ]),
            .paragraph("For a permission denial AgentBoard keeps the tool name, the MCP server and the reason Claude Code gives (its own wording, usually a category label, which can mention what was blocked). It never stores the tool's input."),
            .heading("How long it is kept"),
            .paragraph("Once a day the app runs `agentboard prune --auto`. It deletes sessions idle for 90 days (`prune_days`) together with their events, links and updates, but never one that still has an open needs_you update, a PR awaiting you, an active snooze or a live process. Tool-use and subagent events, most of the database, are deleted after 7 days (`compact_days`) from every session, and so are permission denials; prompts, replies and session start and end stay. Dismissed updates go after `prune_days`. When enough space is free the database is vacuumed, at most once a week. Set either value to `0` in config.json to keep everything."),
            .paragraph("Besides its own data directory, AgentBoard reads Claude Code's and Codex's files under `~/.claude` and `~/.codex` (transcripts and rollouts, the session registry, and Claude Code's plan-usage cache `rate-limits.json`), each session's git branch, and the Claude desktop app's session list when you open one of its sessions. For pairing it also reads `~/.ssh/authorized_keys` and this Mac's public ssh host keys."),
            .heading("Network"),
            .paragraph("With Machines (peer sync) set up, `agentboard peer-sync` (which the app runs) keeps an ssh connection to each paired Mac, and focusing, resuming or marking a remote session makes one ssh call; it all stays between your own Macs. Their files are `machine.json`, `peer-keys/`, `peers/`, `peers.stamp` and `peer-sync.lock` in the data directory, plus one marked line per paired Mac in `~/.ssh/authorized_keys` (two while it switches to post-quantum keys)."),
            .paragraph("Otherwise only `agentboard refresh-links` uses the network, and only through tools you set up: the GitHub CLI `gh` (PRs and their reviews), the provider commands in config.json (each gets the titles, folders, branches and first prompts of your open sessions as input), and the retitle command (by default the local `claude` CLI, which sends a short summary of a session's recent prompts and replies to the model). The snapshot the app polls never touches the network. Set `\"retitle_command\": null` to turn retitling off."),
            .heading("Removing AgentBoard"),
            .paragraph("`scripts/uninstall.sh` removes the app, the installed CLI and only AgentBoard's own hook entries; any other hooks in `~/.claude/settings.json` and `~/.codex/hooks.json` are left as they are, and a `~/.claude/settings.d/60-agentboard.json` layer is removed and `settings.json` rebuilt. When removing those entries leaves a file exactly as it was before the install, the original bytes are written back from the backup `install-hooks` made, so its formatting returns too; if the install created the file and nothing else is left in it, the file is deleted. A `hooks = true` that `enable-codex-hooks` added to an existing `~/.codex/config.toml` stays (its backup sits beside it); a `config.toml` that `enable-codex-hooks` created and that still holds nothing else is deleted. The data directory is kept unless you pass `--purge-data`. `--dry-run` previews; `--no-hooks` and `--no-app` skip parts. Pass the same `--prefix` you installed with, if any, or the app is not found. If you paired other Macs, their lines in `~/.ssh/authorized_keys` go too, but Remote Login stays on, and those Macs still list this one until you click **Remove** next to it there (its last-known sessions leave their boards then, or after a week). `agentboard prune --days N` deletes old sessions without uninstalling (`--days 0` deletes none)."),
        ])
}
