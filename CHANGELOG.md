# Changelog

What each AgentBoard release brings, for the people who use it. [LOG.md](LOG.md) is the developers'
log.

## 1.0.0

The first release. AgentBoard is a menu bar app and a command line tool that show the state of every
Claude Code and Codex CLI session on your Mac.

**What it does**

- The menu bar icon turns red when a session needs you. It counts the sessions that need you or were
  interrupted and, in a dimmer number, those in Review.
- The popover and the dashboard list every session as needs you, interrupted, review, running,
  unconcluded, snoozed or done. A click jumps to the session's iTerm2 or Terminal tab.
- Search, notifications and a sound per event, plan usage, model and context size.
- PR buttons (with the GitHub CLI), links from your own tools, and titles that follow the work.
- Updates: the few messages worth reading from sessions that run unattended.
- Pairing: several Macs show each other's sessions, synced directly over ssh.
- An app icon of its own in Finder, notifications and System Settings.
- No server, no account and no telemetry. [Privacy](README.md#privacy) lists what uses the network.

**Requirements**

macOS 14 or newer, Python 3.11 or newer, Xcode Command Line Tools 16 or newer, and Claude Code,
Codex CLI or both. Pairing Macs needs OpenSSH 10 or newer on each, which comes with macOS 26. More:
[Requirements](README.md#requirements).

**Install and upgrade**

AgentBoard comes as source. Run `scripts/install.sh` from a checkout; `--dry-run` shows every change
first. To upgrade, pull and run it again: it keeps your data and settings. If it warns that Codex's
hooks changed, trust them again with `/hooks` inside Codex. More: [Install](README.md#install).

**Known limits**

- There is no download of a built app. `install.sh` builds it on your Mac and signs it ad hoc, not
  with a Developer ID, so after an upgrade macOS may ask again for permissions you had granted.
- Jumping to the exact tab works in iTerm2 and Apple Terminal; for any other terminal, AgentBoard
  only brings the app to the front.
- The app does not check for new versions.
