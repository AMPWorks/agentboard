# AgentBoard

When several Claude Code or Codex CLI sessions run in different terminal tabs, it is easy to lose
track of which one is blocked on you. AgentBoard puts them all behind one menu bar icon that turns
red when a session needs you. It shows which sessions finished a turn and have something for you
to review, which are running, and which older work never wrapped up. Click a session to jump to
its iTerm2 or Terminal tab. It runs on your Mac, with no server, no account and no telemetry. If
you use several Macs, you can [pair them](#pair-your-other-macs) to see all their sessions on each
one, synced directly between them.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/popover-dark.png">
    <img src="docs/images/popover-light.png" width="430" alt="The AgentBoard popover: a count per section under the search field and the Updates button, then sessions grouped by state, each section under a sub-header naming the Mac they run on (shown only with other Macs paired)">
  </picture>
</p>

[Quick start](#quick-start) · [What you see](#what-you-see) · [Requirements](#requirements) ·
[Install](#install) · [Uninstall](#uninstall) · [Configure](#configure) ·
[Pair your other Macs](#pair-your-other-macs) · [Features](#features) ·
[Hooking in your own tools](#hooking-in-your-own-tools) · [Privacy](#privacy) ·
[Troubleshooting](#troubleshooting) ·
[Feature requests and bug reports](#feature-requests-and-bug-reports) ·
[More documentation](#more-documentation) · [License](#license)

## Quick start

You need macOS 14 or newer, Python 3.11 or newer and the Xcode Command Line Tools
([details](#requirements)).

```
git clone https://github.com/AMPWorks/agentboard.git && cd agentboard
scripts/install.sh --dry-run     # see exactly what would change
scripts/install.sh
```

Then start a Claude Code or Codex session as usual: it appears in the popover behind the new menu
bar icon. Codex users run `/hooks` inside Codex once to trust AgentBoard's hooks. When macOS asks
whether AgentBoard may control your terminal, allow it, so a click can bring a tab forward. To
have AgentBoard start with your Mac, turn on **Launch at login** (gear menu → **Settings…** →
General).

## What you see

Every session is in exactly one state. Marking it done (until you prompt it again) or
snoozing it wins over everything else. Otherwise a session that is blocked on you, working or
interrupted shows that first, whatever its PRs say.

| State | Color | When |
|---|---|---|
| Done | gray | You marked it done, or it finished on its own: a clean exit, its PRs merged or closed, or a link reported done. |
| Snoozed | gray | You snoozed it; it comes back when the snooze runs out. |
| Needs you | red | It is blocked on you: a permission prompt, a question, a failed turn, or a request it marked for you (`USER_ACTION:`). |
| Interrupted | orange | It was working, but its process died or went quiet. |
| Review | teal, amber once exited | It has something for you to act on, and the row says what: "Your turn", a PR that awaits your review, or an update. |
| Running | green | It is working right now. |
| Unconcluded | amber | Anything not finished and not waiting on you, such as todos left open or a session that ended mid-turn. |

The menu bar icon takes the color of the most urgent session, and it flashes red when a session
newly needs you until you have seen it. The number next to it counts the sessions that need you
or were interrupted, and a smaller, dimmer one counts those in Review. Each is left out when it
is 0.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/menu-bar-icon-dark.png">
  <img src="docs/images/menu-bar-icon-light.png" width="56" alt="The AgentBoard menu bar icon in red, then a white 5 for the sessions that need you or were interrupted and a smaller gray 3 for those in Review">
</picture>

With other Macs [paired](#pair-your-other-macs), the icon, the numbers and the flash are still this
Mac's. A small diamond at the icon's corner means a session on another Mac needs you (red) or was
interrupted (orange). Settings → Machines → **Other Macs in the menu bar icon** can merge the other
Macs into the icon or leave them out. Notifications and sounds, if you turn them on, cover the other
Macs' sessions too, unless you turn off **Notify for sessions on other machines** there.

The popover (click the icon) lists the sessions that matter now, with a count per section under
the search field (click one to jump to it). Interrupted sessions are listed under Needs you, and
snoozed and done ones show only when you search. The dashboard (⌃⌥⌘A, or **Open
Dashboard** in the popover) is a full window with every session, filters by state, tool and
project, and a detail pane for the selected session. Its **Denials** row lists the tool calls
Claude Code's auto mode blocked over the last 7 days.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/dashboard-dark.png">
  <img src="docs/images/dashboard-light.png" width="800" alt="The AgentBoard dashboard window with a state sidebar, the session list and the detail pane. The list mixes this Mac's sessions with one on a Mac mini and a dimmed one on a Studio that is offline">
</picture>

Each row shows the tool (C for Claude Code, X for Codex), the session's title, its project and
branch, and what it is waiting on. It can also have:

- a button per open PR (`#N`, green, outlined when it awaits you), and for merged and closed ones
  too, as pictured, with Settings → General → **Show closed and merged PRs**;
- a count of open updates (click it to read them in the dashboard);
- a permission mode icon (`plan`, `auto`, ...) under the tool badge while the session is live;
- the model and context size, such as `Opus 5.5 · 308k`.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/session-row-dark.png">
  <img src="docs/images/session-row-light.png" width="296" alt="One session row in Review with its PR buttons">
</picture>

Full rules: [State](docs/REFERENCE.md#state) and [Menu bar icon](docs/REFERENCE.md#menu-bar-icon).

## Requirements

- macOS 14 or newer.
- Python 3.11 or newer. A bare `python3` that is older is fine as long as a `python3.11` to
  `python3.14` is on `PATH` (for example `brew install python@3.12`).
- Xcode Command Line Tools 16 or newer, for the app (`xcode-select --install`; Software Update
  updates older ones). Without them you get the hooks only; re-run the install later. With older
  ones the install stops early, so update them first or pass `--no-app`. More:
  [Building the app](docs/REFERENCE.md#building-the-app).
- Claude Code, Codex CLI, or both.
- To [pair your other Macs](#pair-your-other-macs): OpenSSH 10 or newer on each (`ssh -V`), which
  comes with macOS 26 and newer.
- Optional: the GitHub CLI `gh`, signed in, for PR buttons and "awaits your review".

## Install

Run `scripts/install.sh` from a checkout, as in [Quick start](#quick-start). It:

- checks the prerequisites and picks a Python 3.11 or newer;
- copies the CLI into a stable location, so the hooks never run from your checkout;
- builds the menu bar app and installs it (quitting and relaunching a running copy);
- installs hooks for whichever of Claude Code and Codex are present, backing up each file;
- imports the last 30 days of session history, then launches the app.

| What | Where |
|---|---|
| The app | `~/Applications/AgentBoard.app` (`--prefix DIR` to change) |
| The `agentboard` CLI the hooks run | `~/.local/share/agentboard/core/bin/agentboard`, not on your `PATH` (`AGENTBOARD_CORE_DIR` moves `core`) |
| Hook entries | `~/.claude/settings.json` (when that file is built from `~/.claude/settings.base.json` plus `settings.d/`, `~/.claude/settings.d/60-agentboard.json`, then `settings.json` is rebuilt) and `~/.codex/hooks.json` |
| Data, config and logs | `~/Library/Application Support/AgentBoard` (`AGENTBOARD_HOME` to change) |
| Paired Macs' keys (only once you pair one) | one marked line per paired Mac in `~/.ssh/authorized_keys` (two for a while when its key changes) |

`install.sh` is idempotent. Re-run it to upgrade after pulling, and after installing Claude Code
or Codex for the first time, since a tool that was missing at install time gets no hooks. Codex
0.124 and newer run hooks by default; for an older Codex, `--enable-codex-hooks` adds
`hooks = true` to `~/.codex/config.toml`. Either way, trust the hooks with `/hooks` inside Codex,
and again when `install.sh` warns that an upgrade changed them.

| Flag | Effect |
|---|---|
| `--dry-run` | Show what would change, including a diff of each hooks file, and change nothing. |
| `--no-app` | Skip building and installing the app. |
| `--no-hooks` | Skip installing hooks. |
| `--enable-codex-hooks` | Turn on Codex hooks in `~/.codex/config.toml` (backed up first). |
| `--keep-build-cache` | Keep the checkout's `app/.build` (about 800 MB), which is otherwise removed once the app is installed. |

Details: [Install / uninstall](docs/REFERENCE.md#install--uninstall).

## Uninstall

```
scripts/uninstall.sh [--dry-run] [--purge-data] [--prefix DIR]
```

Pass the same `--prefix` you installed with, if any. It removes the app, the installed CLI and
only AgentBoard's own hook entries; other hooks in the same files stay. A hooks file nothing else
has touched since the install is restored byte for byte from its backup. The data directory stays
unless you pass `--purge-data`, and an edit made by `--enable-codex-hooks` is left in place, with
its backup beside it.

If you [paired other Macs](#pair-your-other-macs), their lines in `~/.ssh/authorized_keys` are
removed and every other key is left alone. Those Macs still list this one in Settings → Machines
until you click **Remove** next to it there; its last-known sessions leave their boards then, or
after a week. Remote Login stays on if you turned it on for pairing.

Details: [Install / uninstall](docs/REFERENCE.md#install--uninstall).

## Configure

Most people only need the Settings window: gear menu (in the popover footer or the dashboard
toolbar) → **Settings…**.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/settings-dark.png">
  <img src="docs/images/settings-light.png" width="580" alt="The AgentBoard Settings window">
</picture>

It has five tabs, and opens on the one you used last:

- **General**: light or dark appearance, launch at login, plan usage, and closed and merged PRs on
  rows.
- **Menu bar**: the icon's color and flashing, the Updates panel, and the popover's size (or drag
  the grip in its bottom-right corner).
- **Notifications**: macOS notifications when a session needs you or finishes a turn (both off by
  default), and a sound per event, which can play with notifications off.
- **Machines**: [pair your other Macs](#pair-your-other-macs) and choose what is shared and shown.
- **Advanced**: a path to the `agentboard` CLI, if the app cannot find it; verbose logging and
  **Open log**.

The search field at the top right finds any setting by name.

A few options live only in an optional `config.json` in
`~/Library/Application Support/AgentBoard`. Every key is optional. If the file is already there
(pairing a Mac writes to it), add your keys to it rather than replacing it.
The keys people change most:

| Key | Default | What it does |
|---|---|---|
| `automation_logins` | none | GitHub logins (a reviewer bot, an author bot) whose reviews and comments do not count as yours. |
| `ticket_patterns` | none | Regexes that turn ticket references in branch names and first prompts into links. |
| `providers` | none | External commands that report links for sessions. |
| `prune_days` | `90` | Delete sessions idle this many days; `0` never deletes. |
| `retitle_command` | the local `claude` CLI | Generates titles that follow the work; `null` turns retitling off. |
| `log_level` | `info` | The diagnostic log's level: `debug`, `info`, `warn` or `error`. |

Every key: [Configuration (config.json)](docs/REFERENCE.md#configuration-configjson).

## Pair your other Macs

Paired Macs show each other's sessions on their boards, within a couple of seconds. There is no
server in between: each Mac pulls the others' boards over ssh. Their rows are marked with a diamond
instead of a dot, and are dimmed while that Mac is offline. Each popover section lists this Mac's
sessions first, then each other Mac's under its name (Settings → Machines → **Group the popover by
machine** turns this off).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/machines-dark.png">
  <img src="docs/images/machines-light.png" width="430" alt="The popover on a MacBook Pro paired with a Mac mini and a Studio: Needs you lists a session on the MacBook Pro, then one on the Mac mini; Running lists one on each of them, then a dimmed row under Studio, which is offline">
</picture>

1. On each Mac, install AgentBoard and turn on **Remote Login** (System Settings → General →
   Sharing; **Open Sharing Settings** in AgentBoard's Settings → Machines goes there).
2. On Mac A, open Settings → Machines and click **Copy pairing code**. Send the code to Mac B any
   way you like; it holds no secrets.
3. On Mac B, open the same tab, click **Add machine…**, paste the code and click **Check code**.
   Check that the name and fingerprint match what Mac A shows; if they differ, the code was changed
   on the way, so don't add it. **Allow … to open sessions on this Mac** is on by default and
   amounts to shell access as you, so turn it off if Mac A should only see the board. Click **Add**.
4. Do the same the other way round, with Mac B's code on Mac A. Nothing syncs until both codes are
   added. From then on each Mac sends the other everything its board shows, prompts included; to send
   less, lower **Share with other machines** on that Mac first. If macOS asks to let AgentBoard use
   the local network, allow it.

**Macs on different networks.** The code carries the address the other Mac will connect to: a
detected VPN name or address, else the Mac's `.local` name, which works on the same network only.
If neither fits, set **Address others use to reach this Mac** before you copy the code: pick one
from **Choose…**, or type it and press Return.

**What a paired Mac may do here.** With **Allow opening sessions on this Mac** on, it has shell
access as you. With it off, it can only read the board and mark sessions done or snoozed. Change
it at any time under that Mac in Settings → Machines.

**What a paired Mac sees.** By default everything the board shows, prompts included;
[Privacy](#privacy) lists the lower levels.

**Opening a remote session.** Clicking it attaches a local terminal to it over ssh when it runs in
tmux, and resumes it over ssh when it has ended. Otherwise it opens through Claude's Remote Control
or Screen Sharing, which must be on there. The other Mac has to allow opening.

**To unpair,** click **Remove** next to that Mac in Settings → Machines, on both Macs.

More, including the security model: [Machines (peer sync)](docs/REFERENCE.md#machines-peer-sync).

## Features

**Jump to the terminal.** Clicking a row focuses its tab in iTerm2 or Apple Terminal, on whichever
desktop its window is. If that fails, the dashboard opens with the reason and, where a setting
fixes it, a button for that setting. A tmux session comes forward in the window attached to it, or
in a new one. A session started in the Claude desktop app opens there. For any other terminal,
AgentBoard brings the app to the front. [More](docs/REFERENCE.md#links--integrations)

**Notifications.** Clicking a notification brings the session's terminal tab to the front, and
your next prompt in that session clears its finished-turn notification.
[More](docs/REFERENCE.md#notifications)

**Sounds.** Pick a system sound, an audio file or none for each event that needs your attention.
[More](docs/REFERENCE.md#sounds)

**Search.** The popover and the dashboard share one search: every word must match, quotes keep
a phrase together, and qualifiers such as `branch:`, `state:`, `repo:`, `pr:` and `machine:` (a
paired Mac's name) narrow a word.
[More](docs/REFERENCE.md#search)

**PRs and links.** With `gh` installed, each session gets buttons for its PRs. A PR the session
opened keeps it in Review as "PR #N awaits your review" until someone other than automation
responds, or it is merged or closed. Titles follow the work: after a few new prompts the local
`claude` CLI renames a long-running session. [More](docs/REFERENCE.md#links--integrations)

**Updates.** Sessions that run unattended say a lot, and little of it needs you. AgentBoard keeps
the few messages worth reading, such as a PR opened or merged or CI going red, behind the
**Updates** button next to the popover's search field until you dismiss them. In any session, a
line starting with `USER_ACTION:` in the agent's final message becomes an open request: it turns
the session and the button red until you reply there or mark the session done or snoozed. Ask your
agent to use it, for example in `CLAUDE.md` or `AGENTS.md`.
[More](docs/REFERENCE.md#updates-retained-notes)

**Plan usage, model and context.** When Claude Code or Codex reports plan usage on this Mac, the
popover footer shows how much of each limit window is used and when it resets. Each row shows the
model the session last ran and its context size. [More](docs/REFERENCE.md#plan-usage-and-context)

**Retention.** Once a day the app deletes sessions idle for 90 days, except one with an open
request, a PR awaiting you, an active snooze or a live process, and it deletes tool-use events
older than a week. [More](docs/REFERENCE.md#data)

**Your other Macs.** [Pair them](#pair-your-other-macs) and each board shows the other Macs'
sessions next to its own.

## Hooking in your own tools

AgentBoard knows no ticket system, team or host; everything specific comes in through generic
hooks of its own:

- `agentboard link`, `agentboard status`, `agentboard note` and `agentboard title`, run from
  inside a session, report a PR or ticket, a status label, an update or a title for it (the CLI is
  at `~/.local/share/agentboard/core/bin/agentboard`);
- a JSON file dropped into the data directory's `inbox/` does the same, titles aside, for
  tools that cannot run the CLI;
- `providers` in `config.json` lists commands that `agentboard refresh-links` runs to report links
  for every open session;
- `usage/<source>.json` in the data directory adds a plan-usage line for any agent.

Details: [Links & integrations](docs/REFERENCE.md#links--integrations) and the
[CLI reference](docs/REFERENCE.md#cli-reference).

## Privacy

AgentBoard has no server, no account and no telemetry. What it records stays in its data directory
on your Mac, except what goes to Macs you pair, to the model to title sessions, and to any
provider commands you add (all described below). Besides that directory it reads Claude Code's and
Codex's own files (`~/.claude`, `~/.codex`, and the Claude desktop app's session list when you
open one of its sessions) and each session's git branch.

**Paired Macs.** Each Mac you [pair](#pair-your-other-macs) receives this Mac's session data
directly over ssh; nothing is relayed through another machine. Pairing puts your login name and
this Mac's address and public keys in the code, and adds a line to `~/.ssh/authorized_keys`.
Settings → Machines → **Share with other machines** sets how much, for all of them:

- **Everything** (the default): all the board shows, including each session's first and last
  prompts and last reply;
- **Titles only**: no prompts, replies or update text, but still the title, project, branch and
  links;
- **State only**: the state, times, tool and project name.

Plan usage is never shared. The level limits what is sent, not what can be opened: a Mac that may
open sessions here has shell access and can read everything, so turn that off too if you want to
hide prompts.

**Network use.** The board itself never touches the network. These do:

- Links and titles, which the app refreshes every 10 minutes (`agentboard refresh-links`): `gh`
  looks up PRs and their reviews, any provider commands you added run, with your open sessions'
  titles, folders, branches and first prompts as input, and the local `claude` CLI sends a
  short summary of a session's recent prompts and replies to the model to title it. Set
  `"retitle_command": null` in `config.json` to turn the titling off.
- `agentboard peer-sync`, which the app runs while a Mac is paired: one ssh connection to each
  paired Mac, and only to them.
- Opening, resuming or marking a remote session: one ssh connection to that Mac, plus Screen
  Sharing when the session opens that way. A session under Claude's Remote Control opens through
  claude.ai with your account.

Details: [Diagnostics](docs/REFERENCE.md#diagnostics), [Data](docs/REFERENCE.md#data) and
[What is shared](docs/REFERENCE.md#what-is-shared).

## Troubleshooting

- The app has a built-in guide: gear menu → **AgentBoard Help**. Its **Diagnostics and
  troubleshooting** topic covers the common problems (no sessions, missing Codex sessions, no PR
  buttons, the wrong tab focused, focus staying on this desktop).
- A banner under the popover's search field says when something is wrong, with **Open log**.
- Gear menu → **About AgentBoard** shows which version you run, with a link to report an issue.
- Gear menu → **Open Log** shows the diagnostic log in Finder. After a click that focused the wrong
  tab, look for its `cli.focus` lines.
- No sessions at all: re-run `scripts/install.sh`, especially after installing Claude Code or
  Codex. No Codex activity: trust the hooks with `/hooks` inside Codex.
- A paired Mac is offline: Settings → Machines gives the reason under it. If it is asleep, off or
  out of reach, its rows come back on their own. Otherwise, most often Remote Login is off there,
  this Mac's code was not added there, or its `.local` address is used from another network.
  [More](docs/REFERENCE.md#machines-peer-sync)

Details: [Diagnostics](docs/REFERENCE.md#diagnostics) and [Help](docs/REFERENCE.md#help).

## Feature requests and bug reports

Request a feature or report a bug by opening a
[GitHub issue](https://github.com/AMPWorks/agentboard/issues). Report a security problem privately
instead: see [SECURITY.md](SECURITY.md). To send a change yourself, see
[CONTRIBUTING.md](CONTRIBUTING.md).

## More documentation

- [docs/REFERENCE.md](docs/REFERENCE.md): the full reference, for maintainers and agents:
  [Hooks](docs/REFERENCE.md#hooks), [State](docs/REFERENCE.md#state),
  [Configuration](docs/REFERENCE.md#configuration-configjson),
  [CLI reference](docs/REFERENCE.md#cli-reference) and
  [Diagnostics](docs/REFERENCE.md#diagnostics).
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md): the components, running the tests, and
  regenerating the screenshots.
- [CHANGELOG.md](CHANGELOG.md): what each release brings, and its known limits.
- [CONTRIBUTING.md](CONTRIBUTING.md): running the tests and sending a change.
- [SECURITY.md](SECURITY.md): reporting a vulnerability privately.
- [LOG.md](LOG.md): the development log, a narrative of decisions and milestones.
- [SPEC.md](SPEC.md): the original design contract.
- [CLAUDE.md](CLAUDE.md): the guide for agents working on the code.

## License

Created by Adam Phelps.

Copyright 2026 AMP Works, LLC. Licensed under the Apache License, Version 2.0; see
[LICENSE](LICENSE) and [NOTICE](NOTICE). Copies obtained while the project was under the MIT
license stay under MIT. Each source file starts with `SPDX-FileCopyrightText` and
`SPDX-License-Identifier` lines, and the repository follows the [REUSE](https://reuse.software/)
specification (`REUSE.toml` covers the files that cannot carry a header).
