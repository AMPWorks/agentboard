# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""agentboard command-line entry point."""

import argparse
import functools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

from . import __version__
from . import backfill as backfill_mod
from . import codexmap
from . import db
from . import desktop
from . import diag
from . import hook as hook_mod
from . import links
from . import notes as notes_mod
from . import peers as peers_mod
from . import reconcile
from . import settings_layers
from . import titles
from . import usage as usage_mod

STATES = ["needs_you", "interrupted", "running", "review", "unconcluded", "snoozed", "done"]

CLAUDE_EVENTS = [
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
    "PostToolUseFailure", "PermissionRequest", "Notification", "Stop",
    "StopFailure", "SubagentStart", "SubagentStop", "SessionEnd",
    "PreCompact", "PostCompact", "CwdChanged", "Elicitation", "ElicitationResult",
    "PermissionDenied", "PostModelSwitch",
]
CODEX_EVENTS = [
    "SessionStart", "SessionEnd", "UserPromptSubmit", "PreToolUse",
    "PostToolUse", "PermissionRequest", "Stop", "Interrupt",
    "SubagentStart", "SubagentStop", "PreCompact", "PostCompact",
]

# Events whose hook install-hooks registers with `"async": true`, so a
# stalled hook (a busy sqlite lock) never holds up the tool call that fired
# it. AgentBoard's hook never returns a decision, so no event has to stay
# synchronous for its result; the rest stay synchronous for ordering,
# delivery and teardown. Rule: an event that any query orders or picks by
# events.id (ORDER BY id, MAX(id), id < ?) must stay synchronous. Today
# those readers are links.last_parent_prompt_at/_times,
# newest_parent_prompts, last_parent_stop_times,
# background_wait_before_newest_prompt, mid_turn_checker, the replay in
# notes.rebuild and titles.build_context, and they read only
# UserPromptSubmit, Stop, StopFailure, Interrupt and SessionEnd. Stop and
# SessionEnd also stay synchronous because `claude -p` and Codex cancel
# background hooks at teardown. The sets live in hook.py, whose stale
# guard reads the same ones.
CLAUDE_ASYNC_EVENTS = hook_mod.ASYNC_EVENTS["claude"]
CODEX_ASYNC_EVENTS = hook_mod.ASYNC_EVENTS["codex"]

DEFAULT_DONE_RETENTION_DAYS = links.SNAPSHOT_RETENTION_DAYS

# TERM_PROGRAM values AgentBoard knows how to turn into a real app name for
# `open -a`. Anything else: focus/resume can't do anything but fail.
TERM_PROGRAM_APP_NAMES = {
    "iTerm.app": "iTerm",
    "Apple_Terminal": "Terminal",
    "vscode": "Visual Studio Code",
    "ghostty": "Ghostty",
    "WezTerm": "WezTerm",
    "WarpTerminal": "Warp",
}


def _bin_path() -> Path:
    # Deliberately not .resolve()'d: --bin-path (install.sh's --dry-run
    # preview) is used as-is, with no symlink resolution. If this did
    # resolve, a HOME/AGENTBOARD_CORE_DIR that goes through a symlink
    # (e.g. macOS's /tmp -> /private/tmp) would make a real install
    # register a different command string than a dry-run preview of that
    # same install showed, and a dry-run run afterwards would show a
    # spurious diff rewriting every hook command.
    #
    # The shim puts realpath(bin)/.. on sys.path, so in an installed copy
    # __file__ is core.d/<version>/bin/../agentboard/cli.py: registering
    # that path would pin hooks to one version, which the next install
    # prunes. So prefer, in order: (a) the stable core/bin/agentboard
    # when it is this very shim, its parent dir resolved and the `core`
    # leaf kept, as install.sh's normalize_leaf_path() writes it; (b) the
    # symlink <x> next to a <x>.d store that points at this version (a
    # core dir the env no longer names); (c) the __file__ path with its
    # trailing bin/.. collapsed.
    here = Path(__file__).parent.parent
    shim = here / "bin" / "agentboard"
    shim_real = os.path.realpath(shim)
    env_core = os.environ.get("AGENTBOARD_CORE_DIR", "")
    core = Path(os.path.normpath(env_core)) if os.path.isabs(env_core) else (
        Path.home() / ".local" / "share" / "agentboard" / "core")
    stable = Path(os.path.realpath(core.parent)) / core.name / "bin" / "agentboard"
    if stable.exists() and os.path.realpath(stable) == shim_real:
        return stable
    real_core = Path(os.path.realpath(here))
    store = real_core.parent
    if store.name.endswith(".d") and len(store.name) > 2:
        link = store.with_name(store.name[:-2])
        if link.is_symlink() and os.path.realpath(link) == str(real_core):
            return link / "bin" / "agentboard"
    if here.name == ".." and here.parent.name == "bin":
        return here.parent / "agentboard"
    return shim


def _report(level, event, message, **fields):
    """Print `message` to stderr and log the same text, so stderr and
    agentboard.log always agree about what went wrong."""
    print(message, file=sys.stderr)
    diag.log(level, "cli", event, msg=message, **fields)


def _now_iso(now=None):
    now = now or datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# -- snapshot -----------------------------------------------------------------

def _first_line(text, limit=120):
    if not text:
        return None
    stripped = text.strip()
    if not stripped:
        return None
    return stripped.splitlines()[0][:limit]


def _resume_command(tool, cwd, session_id):
    if not cwd:
        return None
    quoted_cwd = shlex.quote(cwd)
    if tool == "claude":
        return f"cd {quoted_cwd} && claude --resume {session_id}"
    if tool == "codex":
        return f"cd {quoted_cwd} && codex resume {session_id}"
    return None


def _session_links(conn, session, config):
    by_key = {}
    for link in links.collect_offline_links(session, config):
        by_key[(link["kind"], link["ref"])] = link
    rows = conn.execute(
        "SELECT kind, ref, url, state, title, checked_at, branch, closed_at, source, "
        "created_at, responded_at, self_authored FROM links WHERE tool=? AND session_id=?",
        (session["tool"], session["session_id"]),
    ).fetchall()
    for row in rows:
        by_key[(row["kind"], row["ref"])] = dict(row)
    return list(by_key.values())


def _is_tmux_row(session):
    """True iff the row carries both halves of a tmux identity. _can_focus and
    the snapshot's tmux flag use this; cmd_focus and the snapshot's name lookup
    apply the same both-columns check inline on sqlite3.Row (no .get)."""
    return bool(session.get("tmux_pane") and session.get("tmux_socket"))


def _can_focus(session):
    """True iff cmd_focus has some way to act on this session's terminal.
    A session inside tmux always does: focus finds an attached client or
    opens a new window attached to its tmux session. So does a Claude
    desktop app session, alive or not: focus opens it in the desktop app,
    which owns the conversation."""
    if desktop.is_desktop(session.get("entrypoint")):
        return True
    if _is_tmux_row(session):
        return True
    return session.get("term_program") in TERM_PROGRAM_APP_NAMES


# -- tmux -----------------------------------------------------------------------

# Where Homebrew puts tmux; the app's PATH under launchd has neither.
TMUX_FALLBACK_PATHS = ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux")
# `snapshot` runs every few seconds: a tmux call that hangs must not stall it,
# and must stay well under SLOW_QUIET_MS so a wedged server doesn't make every
# poll log a slow snapshot at info.
TMUX_SNAPSHOT_TIMEOUT_SECS = 0.5


def _tmux_binary():
    """The tmux executable to run, or None if there isn't one."""
    found = shutil.which("tmux")
    if found:
        return found
    for candidate in TMUX_FALLBACK_PATHS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _run_tmux(run, binary, socket_path, tmux_args, timeout=None):
    """Run `tmux -S <socket> <args...>` bounded by `timeout` (the osascript
    bound by default). A timeout comes back as `_TimedOut`; a binary that
    can't be executed as a failed result, never an exception."""
    argv = [binary, "-S", socket_path, *tmux_args]
    try:
        if timeout is None:
            return _run_bounded(run, argv)
        return _run_bounded(run, argv, timeout=timeout)
    except OSError as exc:
        return subprocess.CompletedProcess(argv, 127, "", str(exc))


def _tmux_session_names(socket_path, run, binary):
    """{pane_id: session_name} for every pane on one tmux server, from one
    bounded `list-panes -a` call, or None if the server can't be asked."""
    result = _run_tmux(
        run, binary, socket_path,
        ["list-panes", "-a", "-F", "#{pane_id}\t#{session_name}"],
        timeout=TMUX_SNAPSHOT_TIMEOUT_SECS,
    )
    if isinstance(result, _TimedOut) or _returncode(result) != 0:
        diag.debug("cli", "tmux.names_failed", socket=socket_path,
                   rc=_returncode(result), stderr=diag.tail_text(_stderr_text(result), 200))
        return None
    names = {}
    for line in _stdout_text(result).splitlines():
        pane, sep, name = line.partition("\t")
        if sep and pane.startswith("%"):
            names[pane] = name
    return names


def _resolve_tmux_sessions(entries, tmux_rows, run):
    """Fill `tmux_session` for the alive, not-ended tmux entries: one
    `list-panes` call per distinct socket. Rows with no tmux pane, and
    ended or dead ones, cost nothing."""
    wanted = {}
    for entry in entries:
        identity = tmux_rows.get(entry["key"])
        if identity is None or not entry["alive"] or entry["ended_at"]:
            continue
        wanted.setdefault(identity[0], []).append((entry, identity[1]))
    if not wanted:
        return
    binary = _tmux_binary()
    if binary is None:
        diag.debug("cli", "tmux.names_failed", reason="no_binary")
        return
    for socket_path, items in wanted.items():
        names = _tmux_session_names(socket_path, run, binary)
        if not names:
            continue
        for entry, pane in items:
            entry["tmux_session"] = names.get(pane)


def _session_status_text(session, now):
    text = session.get("status_text")
    if not text:
        return None
    until = reconcile.parse_ts(session.get("status_until"))
    if until is not None and until <= now:
        return None
    return text


SNAPSHOT_NOTES_PER_SESSION = 20


def _listed_notes(session_notes):
    """The notes a snapshot lists for one session: the newest
    SNAPSHOT_NOTES_PER_SESSION, plus every older open needs_you note, so a
    request for the user is never capped out by a loop's updates (the app
    relies on this to count a session's unlisted notes as update/error
    ones). Keeps the newest-first order."""
    listed = session_notes[:SNAPSHOT_NOTES_PER_SESSION]
    listed += [n for n in session_notes[SNAPSHOT_NOTES_PER_SESSION:] if n["kind"] == "needs_you"]
    return listed


def _open_notes_by_session(conn) -> dict:
    """{(tool, session_id): [open note rows, newest last_ts first]}."""
    by_key = {}
    for row in conn.execute("SELECT * FROM notes WHERE dismissed_at IS NULL").fetchall():
        by_key.setdefault((row["tool"], row["session_id"]), []).append(dict(row))
    oldest = datetime.min.replace(tzinfo=timezone.utc)

    def newest_first(note):
        ts = reconcile.parse_ts(note["last_ts"])
        if ts is not None and ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (ts or oldest, note["id"])

    for rows in by_key.values():
        rows.sort(key=newest_first, reverse=True)
    return by_key


SNAPSHOT_DENIALS_PER_SESSION = 20
SNAPSHOT_DENIAL_REASON_CHARS = 300

# Open (not cleared) permission denials. The event name is a literal, never a
# bound parameter, so SQLite can match the partial index idx_events_denials
# on every version (with a bound value that depends on the version).
_OPEN_DENIALS_SQL = (
    "SELECT id, ts, tool, session_id, agent_id, tool_name, text, extra FROM events"
    " WHERE event = 'PermissionDenied' AND dismissed_at IS NULL"
)


def _denial_mcp_server(extra):
    """The MCP server a denial's `extra` JSON names: a non-empty string or
    None. Malformed JSON gives None, never an exception."""
    try:
        value = json.loads(extra) if extra else None
    except (TypeError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    server = value.get("mcp_server")
    return server if isinstance(server, str) and server else None


def _denial_fields(row) -> dict:
    """The fields a snapshot and `agentboard denials` show for one denial.
    The reason is the row's `text` (the hook caps it), never `extra["reason"]`,
    which holds the payload value uncapped; only the MCP server comes from
    `extra`."""
    return {
        "id": row["id"],
        "ts": row["ts"],
        "tool_name": row["tool_name"],
        "reason": row["text"],
        "mcp_server": _denial_mcp_server(row["extra"]),
        "subagent": row["agent_id"] is not None,
    }


def _open_denials_by_session(conn) -> dict:
    """{(tool, session_id): [open denial rows, newest ts first, then id]}."""
    by_key = {}
    for row in conn.execute(_OPEN_DENIALS_SQL).fetchall():
        by_key.setdefault((row["tool"], row["session_id"]), []).append(dict(row))
    oldest = datetime.min.replace(tzinfo=timezone.utc)

    def newest_first(denial):
        ts = reconcile.parse_ts(denial["ts"])
        if ts is not None and ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (ts or oldest, denial["id"])

    for rows in by_key.values():
        rows.sort(key=newest_first, reverse=True)
    return by_key


def _snapshot_denial(row) -> dict:
    fields = _denial_fields(row)
    reason = fields["reason"]
    if isinstance(reason, str):
        fields["reason"] = reason[:SNAPSHOT_DENIAL_REASON_CHARS]
    return fields


def _registry_entry_for(session, claude_registry):
    """The ~/.claude/sessions/<pid>.json entry for a Claude session, or
    None. Consulted even when the hook knows the pid (it breaks ties, see
    reconcile.registry_signal), but never one written by a different
    process than the session's known pid: a file a crashed earlier process
    left behind says nothing about the current one."""
    if session.get("tool") != "claude":
        return None
    entry = claude_registry.get(session.get("session_id"))
    if not entry:
        return None
    pid = session.get("pid")
    if pid is not None and entry.get("pid") is not None and entry.get("pid") != pid:
        return None
    return entry


# Claude Code Remote Control: a session it serves names its bridge session
# in its ~/.claude/sessions/<pid>.json registry entry (`bridgeSessionId`),
# and its transcript records the same session's web URL
# (https://claude.ai/code/<bridge id>, a `remote_session_change` attachment).
_BRIDGE_SESSION_RE = re.compile(r"\Asession_[A-Za-z0-9]{10,64}\Z")
REMOTE_CONTROL_URL_PREFIX = "https://claude.ai/code/"


def _remote_control_url(registry_entry, alive):
    """The Remote Control URL of a live session it serves, else None. Read
    from the local registry only; never touches the network."""
    if not alive or not isinstance(registry_entry, dict):
        return None
    bridge = registry_entry.get("bridgeSessionId")
    if isinstance(bridge, str) and _BRIDGE_SESSION_RE.match(bridge):
        return REMOTE_CONTROL_URL_PREFIX + bridge
    return None


def _cron_prompts(session):
    try:
        value = json.loads(session.get("cron_prompts") or "[]")
    except (TypeError, ValueError):
        return ()
    return tuple(item for item in value if isinstance(item, str)) if isinstance(value, list) else ()


def _turn_maps(conn, newest_prompts):
    """The per-session maps the turn fields read: newest parent Stop (ts,
    its own background count; one grouped query), newest parent prompt
    kind, and whether an injected newest prompt follows a Stop that still
    listed background tasks. The last two reuse `newest_prompts`
    (links.newest_parent_prompts), so the newest-prompt scan runs once."""
    return {
        "stops": links.last_parent_stop_times(conn),
        "prompt_kinds": links.last_parent_prompt_kinds(conn, newest_prompts),
        "background_waits": links.background_wait_before_newest_prompt(conn, newest_prompts),
    }


def _turn_fields(session, key, last_turn_start_at, turn_maps):
    """turn_finished_at / turn_prompt_kind / background_tasks /
    turn_ends_background_wait for one session (see SPEC.md).

    turn_finished_at is the ts of the newest parent Stop while nothing has
    happened since that matters: no newer parent prompt of any kind, the
    session has not ended, and neither the session nor that Stop event
    still lists background tasks. It ignores last_event, so an idle_prompt
    Notification, a kept marker event or a registry flap never changes
    it: the Stop's ts is a stable identity for "this finished turn"."""
    stop_ts, stop_background = turn_maps["stops"].get(key, (None, None))
    finished_at = stop_ts
    if finished_at is not None:
        stop_when = links._ts(stop_ts)
        start_when = links._ts(last_turn_start_at) if last_turn_start_at else None
        if (
            session.get("ended_at")
            or stop_when is None
            or (start_when is not None and stop_when <= start_when)
            or reconcile.background_wait_reason(session) is not None
            or (stop_background is not None and stop_background > 0)
        ):
            finished_at = None
    count = session.get("background_tasks")
    return {
        "turn_finished_at": finished_at,
        "turn_prompt_kind": turn_maps["prompt_kinds"].get(key),
        "background_tasks": count if isinstance(count, int) else None,
        "turn_ends_background_wait": bool(turn_maps["background_waits"].get(key, False)),
    }


def _build_session_entry(conn, session, triage_by_key, claude_registry, config, now,
                         notes_by_key=None, prompt_times=None, turn_start_times=None,
                         turn_maps=None, denials_by_key=None):
    session = dict(session)
    tool = session["tool"]
    session_id = session["session_id"]
    session_notes = (notes_by_key or {}).get((tool, session_id), [])
    # Like notes_by_key: the caller passes the map from one grouped query
    # (build_snapshot does); omitted means none, never a query per session.
    session_denials = (denials_by_key or {}).get((tool, session_id), [])
    triage = triage_by_key.get((tool, session_id))
    session_link_rows = _session_links(conn, session, config)

    notification_type = None
    if session.get("last_event") == "Notification":
        notification_type = reconcile.get_last_notification_type(conn, tool, session_id)

    registry_entry = _registry_entry_for(session, claude_registry)

    alive, resolved_pid = reconcile.effective_liveness(
        tool, session.get("pid"), session_id, claude_registry,
        transcript_path=session.get("transcript_path"), now=now,
    )

    # Only a Codex clean exit asks whether the last turn finished (a clean
    # Claude exit is /exit at the prompt), so skip the full event scan for
    # everything else; this runs for every ended session on every poll.
    turn_finished = None
    if session.get("ended_at") and tool != "claude" and session.get("end_reason"):
        turn_finished = reconcile.last_turn_finished(conn, tool, session_id)

    marker_list = notes_mod.markers(config)

    def with_headline(note):
        if note is None:
            return None
        return dict(note, headline=notes_mod.headline(note["text"], marker_list))

    open_needs_you_note = with_headline(
        next((n for n in session_notes if n["kind"] == "needs_you"), None)
    )
    open_update_note = with_headline(
        next((n for n in session_notes if n["kind"] == "update"), None)
    )
    # One value for every rule that asks "has the user (or the next tick)
    # prompted since?": note release and the done-by-link new-work check.
    if prompt_times is None:
        last_prompt_at = links.last_parent_prompt_at(conn, tool, session_id)
    else:
        last_prompt_at = prompt_times.get((tool, session_id))
    if turn_start_times is None:
        last_turn_start_at = links.last_parent_prompt_at(conn, tool, session_id, any_kind=True)
    else:
        last_turn_start_at = turn_start_times.get((tool, session_id))
    unattended = notes_mod.is_unattended(
        session.get("last_prompt"), notes_mod.unattended_prefixes(config),
        cron_prompts=_cron_prompts(session),
    )

    state, waiting_reason, auto_done, done_reason = reconcile.compute_state(
        session, triage, session_link_rows, now=now, alive=alive,
        registry_entry=registry_entry, notification_type=notification_type,
        turn_finished=turn_finished, open_needs_you_note=open_needs_you_note,
        last_prompt_at=last_prompt_at, open_update_note=open_update_note,
        unattended=unattended, last_turn_start_at=last_turn_start_at,
    )

    cwd = session.get("cwd")
    title = session.get("title") or _first_line(session.get("first_prompt")) or session_id
    turn = _turn_fields(session, (tool, session_id), last_turn_start_at,
                        turn_maps if turn_maps is not None
                        else _turn_maps(conn, links.newest_parent_prompts(conn)))

    return {
        "key": f"{tool}:{session_id}",
        "tool": tool,
        "session_id": session_id,
        "state": state,
        "waiting_reason": waiting_reason,
        "auto_done": auto_done,
        "done_reason": done_reason,
        "title": title,
        "title_source": session.get("title_source") if session.get("title") else (
            "fallback" if session.get("first_prompt") else None
        ),
        "cwd": cwd,
        "project": os.path.basename(cwd) if cwd else None,
        "branch": session.get("branch"),
        "first_prompt": session.get("first_prompt"),
        "last_prompt": session.get("last_prompt"),
        "last_assistant": session.get("last_assistant"),
        "started_at": session.get("started_at"),
        "updated_at": session.get("updated_at"),
        "ended_at": session.get("ended_at"),
        "alive": bool(alive),
        "interactive": True if session.get("interactive") is None else bool(session.get("interactive")),
        "can_focus": _can_focus(session),
        "entrypoint": session.get("entrypoint"),
        "desktop": desktop.is_desktop(session.get("entrypoint")),
        "tmux": _is_tmux_row(session),
        # Filled in by build_snapshot from the live tmux server.
        "tmux_session": None,
        "resume_command": _resume_command(tool, cwd, session_id),
        "status_text": _session_status_text(session, now),
        "model": session.get("model"),
        "context_tokens": session.get("context_tokens"),
        "context_at": session.get("context_at"),
        "permission_mode": session.get("permission_mode"),
        "remote_control_url": _remote_control_url(registry_entry, alive),
        "links": [
            {
                "kind": link["kind"],
                "ref": link["ref"],
                "url": link.get("url"),
                "state": link.get("state"),
                "title": link.get("title"),
                "branch": link.get("branch"),
                "owned": links.pr_is_owned(link, session, now),
                "awaits_you": links.pr_awaits_you(link, session, now),
            }
            for link in session_link_rows
        ],
        "triage": {
            "status": (triage["status"] if triage else "open"),
            "until": (triage["until"] if triage else None),
            "note": (triage["note"] if triage else None),
        },
        "notes": [
            {
                "id": note["id"],
                "kind": note["kind"],
                "text": note["text"],
                "headline": notes_mod.headline(note["text"], marker_list),
                "ts": note["ts"],
                "last_ts": note["last_ts"],
                "count": note["count"],
                "source": note["source"],
            }
            for note in _listed_notes(session_notes)
        ],
        "notes_count": len(session_notes),
        "denials": [
            _snapshot_denial(denial)
            for denial in session_denials[:SNAPSHOT_DENIALS_PER_SESSION]
        ],
        "denials_count": len(session_denials),
        **turn,
    }


def build_snapshot(conn, include_all=False, now=None, run_tmux=None, include_peers=True):
    """The board. `include_peers` merges the sessions cached from paired
    Macs (peers.remote_entries; local files only); the peer export turns it
    off so a Mac only ever sends its own sessions."""
    now = now or datetime.now(timezone.utc)
    home = db.home_dir()
    now_iso = _now_iso(now)
    links.ingest_inbox(conn, home, now_iso)

    sessions = conn.execute("SELECT * FROM sessions").fetchall()
    triage_rows = conn.execute("SELECT * FROM triage").fetchall()
    triage_by_key = {(row["tool"], row["session_id"]): dict(row) for row in triage_rows}
    claude_registry = reconcile.load_claude_session_registry(
        Path.home() / ".claude" / "sessions"
    )
    config = links.load_config(home)
    notes_by_key = _open_notes_by_session(conn)
    denials_by_key = _open_denials_by_session(conn)
    # One grouped query, not one per session on every 3 s poll.
    prompt_times = links.last_parent_prompt_times(conn)
    newest_prompts = links.newest_parent_prompts(conn)
    turn_start_times = links.last_parent_prompt_times_any(conn, newest_prompts)
    turn_maps = _turn_maps(conn, newest_prompts)

    entries = [
        _build_session_entry(conn, session, triage_by_key, claude_registry, config, now,
                             notes_by_key, prompt_times, turn_start_times, turn_maps,
                             denials_by_key)
        for session in sessions
    ]

    if not include_all:
        cutoff = now - timedelta(days=DEFAULT_DONE_RETENTION_DAYS)
        filtered = []
        for entry in entries:
            if not entry["interactive"]:
                continue
            if (
                entry["first_prompt"] is None
                and entry["last_prompt"] is None
                and entry["state"] != "needs_you"
            ):
                continue
            if entry["state"] == "done":
                updated = reconcile.parse_ts(entry["updated_at"])
                if updated is not None and updated < cutoff:
                    continue
            filtered.append(entry)
        entries = filtered

    tmux_rows = {
        f"{row['tool']}:{row['session_id']}": (row["tmux_socket"], row["tmux_pane"])
        for row in sessions
        if row["tmux_socket"] and row["tmux_pane"]
    }
    if tmux_rows:
        _resolve_tmux_sessions(entries, tmux_rows, run_tmux or subprocess.run)

    for entry in entries:
        entry["machine"] = None
        entry["stale"] = False
        entry["remote_open"] = None
    peer_list = []
    if include_peers:
        remote, peer_list = peers_mod.remote_entries(config, now, home)
        entries.extend(remote)

    state_rank = {name: i for i, name in enumerate(STATES)}

    def sort_key(entry):
        rank = state_rank.get(entry["state"], len(STATES))
        updated = reconcile.parse_ts(entry["updated_at"]) or datetime.min.replace(
            tzinfo=timezone.utc
        )
        return (rank, -updated.timestamp())

    entries.sort(key=sort_key)

    # A stale remote session (its Mac is offline) is shown but not counted;
    # peers[].session_count reports it instead.
    counted = [entry for entry in entries if not entry["stale"]]
    counts = {name: 0 for name in STATES}
    for entry in counted:
        if entry["state"] in counts:
            counts[entry["state"]] += 1
    # Only the notes of sessions this snapshot emits, so the total matches
    # what the app can show.
    counts["notes"] = sum(entry["notes_count"] for entry in counted)
    counts["denials"] = sum(entry["denials_count"] for entry in counted)

    return {
        "generated_at": _now_iso(now),
        "counts": counts,
        "sessions": entries,
        # Plan usage sources (local files only); empty when there is none.
        "usage": _usage_sources(home, now),
        # This Mac's peer identity (null until it is first paired) and the
        # paired Macs' connection state, from local files only.
        "machine": peers_mod.read_machine(home),
        "peers": peer_list,
    }


def _usage_sources(home, now):
    """The snapshot's usage list. The gauge is optional and its files come
    from other tools, so no failure in reading them may take down the
    snapshot the whole board depends on: anything unexpected yields []."""
    try:
        return usage_mod.read_usage_sources(
            home, Path.home() / ".claude" / "rate-limits.json", now=now
        )
    except Exception as exc:
        diag.debug("usage", "sources_failed", exc=type(exc).__name__)
        return []


def cmd_snapshot(args):
    conn = db.connect()
    try:
        snapshot = build_snapshot(conn, include_all=args.all)
    finally:
        conn.close()
    if args.json:
        print(json.dumps(snapshot))
    else:
        _print_snapshot_table(snapshot)
    return 0


def _print_snapshot_table(snapshot, now=None):
    header = f"{'STATE':<12} {'TOOL':<7} {'PROJECT':<24} {'BRANCH':<24} {'TITLE'}"
    print(header)
    for entry in snapshot["sessions"]:
        print(
            f"{entry['state']:<12} {entry['tool']:<7} "
            f"{(entry['project'] or ''):<24} {(entry['branch'] or ''):<24} "
            f"{entry['title']}"
        )
    line = _usage_table_line(snapshot.get("usage"), now=now)
    if line:
        print(line)


def _usage_table_line(usage, now=None):
    """`usage: Claude 5h 57% · 7d 70%; Codex 5h 12%` for the table output,
    or None. Like the app's line (UsageLine): each source by its label, its
    windows in the source's order, and a window whose resets_at has passed
    left out, since its percentage belongs to a window that already reset."""
    if not isinstance(usage, list):
        return None
    now = now or datetime.now(timezone.utc)
    groups = []
    for source in usage:
        parts = []
        for window in source.get("windows") or []:
            resets_at = reconcile.parse_ts(window.get("resets_at"))
            if resets_at is not None and resets_at <= now:
                continue
            parts.append(f"{window['label']} {window['used_percentage']:g}%")
        if parts:
            groups.append(f"{source.get('label') or source.get('source')} "
                          + " \u00b7 ".join(parts))
    if not groups:
        return None
    return "usage: " + "; ".join(groups)


# -- mark ---------------------------------------------------------------------

def _clear_needs_you_on_mark(conn, tool, session_id, now):
    """Marking a session done or snoozed closes out its requests: dismiss
    its open needs_you notes from its own Stop messages
    (notes.clear_needs_you), under a savepoint so a failure is logged and
    rolled back on its own and the mark still lands. Returns the number
    dismissed (0 on failure)."""
    conn.execute("SAVEPOINT needs_you_clear")
    try:
        cleared = notes_mod.clear_needs_you(conn, now, tool, session_id)
        conn.execute("RELEASE needs_you_clear")
        return cleared
    except Exception as exc:
        try:
            conn.execute("ROLLBACK TO needs_you_clear")
            conn.execute("RELEASE needs_you_clear")
        except Exception:
            pass
        diag.warn("cli", "notes_clear", key=f"{tool}:{session_id}", outcome="error",
                  exc=type(exc).__name__, msg=str(exc))
        return 0


def cmd_mark(args, run=subprocess.run):
    if getattr(args, "machine", None):
        if args.note is not None:
            _report("error", "mark", "error: --note is not sent to other machines")
            return 2
        from . import peer_cli
        return peer_cli.remote_mark(args, run=run)
    conn = db.connect()
    try:
        now = _now_iso()
        if args.action == "done":
            status, until = "done", None
        elif args.action == "open":
            status, until = "open", None
        elif args.action == "snooze":
            hours = args.hours if args.hours is not None else 24
            until_dt = datetime.now(timezone.utc) + timedelta(hours=hours)
            status, until = "snoozed", _now_iso(until_dt)
        else:
            raise ValueError(f"unknown action {args.action}")

        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO triage(tool, session_id, status, until, note, updated_at) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(tool, session_id) DO UPDATE SET "
            "status=excluded.status, until=excluded.until, "
            "note=COALESCE(excluded.note, triage.note), updated_at=excluded.updated_at",
            (args.tool, args.session_id, status, until, args.note, now),
        )
        cleared = 0
        if status in ("done", "snoozed"):
            cleared = _clear_needs_you_on_mark(conn, args.tool, args.session_id, now)
        conn.execute("COMMIT")
    finally:
        conn.close()
    diag.info(
        "cli", "mark", key=f"{args.tool}:{args.session_id}", action=args.action,
        status=status, until=until, cleared=cleared,
        note=None if args.note is None else f"<redacted:{len(args.note)} chars>",
    )
    return 0


# -- backfill / refresh-links --------------------------------------------------

def cmd_backfill(args):
    conn = db.connect()
    try:
        if args.session:
            tool, _, session_id = args.session.partition(":")
            if not tool or not session_id:
                _report("error", "backfill", f"error: --session must be TOOL:ID, got {args.session!r}")
                return 1
            result = backfill_mod.backfill_single_session(
                conn, tool, session_id, transcript_path=args.transcript
            )
            diag.log(
                "debug" if result == "updated" else "info", "backfill", "session",
                key=args.session, transcript=args.transcript, result=result,
            )
            print(f"session={args.session} result={result}")
            return 0
        stats = backfill_mod.run_backfill(conn, days=args.days)
    finally:
        conn.close()
    print(
        f"claude={stats['claude']} codex={stats['codex']} errors={stats['errors']} "
        f"daemon_pid_corrected={stats['daemon_pid_corrected']}"
    )
    return 0


def cmd_refresh_links(args):
    conn = db.connect()
    try:
        checked = links.refresh_links(conn, home=db.home_dir())
    finally:
        conn.close()
    print(f"refreshed {checked} link(s)")
    return 0


def cmd_link(args):
    conn = db.connect()
    try:
        resolved = links.resolve_session(conn, explicit=args.session)
        if not resolved:
            _report("warn", "link", "agentboard link: could not resolve a session",
                    explicit=args.session)
            return 0
        tool, session_id = resolved
        link = {
            "kind": args.kind,
            "ref": args.ref,
            "url": args.url,
            "state": args.state,
            "title": args.title,
            "branch": args.branch,
        }
        now_iso = _now_iso()
        conn.execute("BEGIN IMMEDIATE")
        links.upsert_link(conn, tool, session_id, link, now_iso,
                          branch=links.session_branch(conn, tool, session_id), source="cli")
        conn.execute("COMMIT")
    finally:
        conn.close()
    return 0


def cmd_status(args):
    if args.text is None and args.model is None and args.context_tokens is None:
        _report("error", "status",
                "agentboard status: give --text, --model or --context-tokens")
        return 2
    if args.model is not None and not args.model.strip():
        _report("error", "status", "agentboard status: --model must not be empty")
        return 2
    if args.ttl is not None and args.text is None:
        _report("error", "status", "agentboard status: --ttl applies to --text; give both")
        return 2
    conn = db.connect()
    try:
        resolved = links.resolve_session(conn, explicit=args.session)
        if not resolved:
            _report("warn", "status", "agentboard status: could not resolve a session",
                    explicit=args.session)
            return 0
        tool, session_id = resolved
        until = None
        if args.ttl is not None:
            until = _now_iso(datetime.now(timezone.utc) + timedelta(minutes=args.ttl))
        conn.execute("BEGIN IMMEDIATE")
        if args.text is not None:
            conn.execute(
                "UPDATE sessions SET status_text=?, status_until=? "
                "WHERE tool=? AND session_id=?",
                (args.text, until, tool, session_id),
            )
        links.record_model_context(conn, tool, session_id, model=args.model,
                                   context_tokens=args.context_tokens, now_iso=_now_iso())
        conn.execute("COMMIT")
    finally:
        conn.close()
    return 0


def cmd_title(args):
    text = " ".join((args.text or "").split())
    if not text:
        _report("error", "title", "agentboard title: --text is empty")
        return 1
    conn = db.connect()
    try:
        resolved = links.resolve_session(conn, explicit=args.session)
        if not resolved:
            _report("warn", "title", "agentboard title: could not resolve a session",
                    explicit=args.session)
            return 0
        tool, session_id = resolved
        conn.execute("BEGIN IMMEDIATE")
        try:
            applied = titles.set_cli_title(conn, tool, session_id, text)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    if not applied:
        _report("info", "title",
                "agentboard title: kept the session's own title (set by the user, or no such session)",
                key=f"{tool}:{session_id}")
        return 0
    diag.info("cli", "title", key=f"{tool}:{session_id}", text=f"<redacted:{len(text)} chars>")
    return 0


# -- notes ---------------------------------------------------------------------

def _note_dict(row, marker_list=notes_mod.DEFAULT_MARKERS) -> dict:
    return {
        "id": row["id"],
        "key": f"{row['tool']}:{row['session_id']}",
        "tool": row["tool"],
        "session_id": row["session_id"],
        "kind": row["kind"],
        "text": row["text"],
        "headline": notes_mod.headline(row["text"], marker_list),
        "ts": row["ts"],
        "last_ts": row["last_ts"],
        "count": row["count"],
        "source": row["source"],
        "dismissed_at": row["dismissed_at"],
    }


def _explicit_session(value):
    """TOOL:ID -> (tool, session_id), or None when malformed."""
    tool, _, session_id = (value or "").partition(":")
    if not tool or not session_id:
        return None
    return tool, session_id


def cmd_note(args):
    text = (args.text or "").strip()
    if not text:
        _report("error", "note", "agentboard note: --text is empty")
        return 1
    conn = db.connect()
    try:
        resolved = links.resolve_session(conn, explicit=args.session)
        if not resolved:
            _report("warn", "note", "agentboard note: could not resolve a session",
                    explicit=args.session)
            return 0
        tool, session_id = resolved
        conn.execute("BEGIN IMMEDIATE")
        try:
            note_id = notes_mod.record_note(
                conn, tool, session_id, args.kind, text, "cli", _now_iso()
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    diag.info("cli", "note", key=f"{tool}:{session_id}", kind=args.kind, id=note_id,
              text=f"<redacted:{len(text)} chars>")
    return 0


def cmd_notes(args):
    if (args.days is not None or args.reset) and not args.rebuild:
        _report("error", "notes", "agentboard notes: --days and --reset need --rebuild")
        return 2
    if args.kind is not None and (args.dismiss is not None or args.rebuild):
        _report("error", "notes",
                "agentboard notes: --kind works with --dismiss-all or a listing only")
        return 2
    session = None
    if args.session:
        session = _explicit_session(args.session)
        if session is None:
            _report("error", "notes", f"agentboard notes: --session must be TOOL:ID, got {args.session!r}")
            return 2

    conn = db.connect()
    try:
        if args.rebuild:
            stats = notes_mod.rebuild(
                conn, notes_mod.load_config(db.home_dir()), days=args.days, reset=args.reset,
            )
            diag.info("cli", "notes_rebuild", days=args.days, reset=args.reset, **stats)
            if args.json:
                print(json.dumps(stats))
            else:
                print(
                    f"rebuilt notes: scanned={stats['scanned']} recorded={stats['recorded']} "
                    f"skipped_dismissed={stats['skipped_dismissed']} deleted={stats['deleted']} "
                    f"cleared={stats['cleared']}"
                )
            return 0

        if args.dismiss is not None or args.dismiss_all:
            now_iso = _now_iso()
            conn.execute("BEGIN IMMEDIATE")
            try:
                if args.dismiss is not None:
                    count = notes_mod.dismiss(conn, now_iso, ids=args.dismiss)
                else:
                    count = notes_mod.dismiss(conn, now_iso, session=session, kinds=args.kind)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            diag.info("cli", "notes_dismiss", ids=args.dismiss, all=args.dismiss_all,
                      session=args.session, kinds=args.kind, dismissed=count)
            if args.json:
                print(json.dumps({"dismissed": count}))
            else:
                print(f"dismissed {count} note(s)")
            return 0

        query = "SELECT * FROM notes"
        clauses, params = [], []
        if not args.all:
            clauses.append("dismissed_at IS NULL")
        if session is not None:
            clauses.append("tool=? AND session_id=?")
            params.extend(session)
        if args.kind is not None:
            clauses.append(f"kind IN ({','.join('?' for _ in args.kind)})")
            params.extend(args.kind)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY last_ts DESC, id DESC"
        rows = conn.execute(query, params).fetchall()
    finally:
        conn.close()

    marker_list = notes_mod.markers(notes_mod.load_config(db.home_dir()))
    items = [_note_dict(row, marker_list) for row in rows]
    if args.json:
        print(json.dumps({"notes": items}))
        return 0
    for item in items:
        times = f" x{item['count']}" if item["count"] > 1 else ""
        dismissed = " (dismissed)" if item["dismissed_at"] else ""
        print(
            f"{item['id']:>5} {item['kind']:<9} {item['key']:<44} {item['last_ts']}"
            f"{times}{dismissed}  {notes_mod.first_line(item['text'])[:120]}"
        )
    return 0


# -- denials -------------------------------------------------------------------

def _denial_dict(row) -> dict:
    return {
        "id": row["id"],
        "key": f"{row['tool']}:{row['session_id']}",
        "tool": row["tool"],
        "session_id": row["session_id"],
        **{k: v for k, v in _denial_fields(row).items() if k != "id"},
        "dismissed_at": row["dismissed_at"],
    }


def _dismiss_denials(conn, now_iso, ids=None, session=None) -> int:
    """Set dismissed_at on open denials: the given ids, else every one (only
    `session`'s with a session). Touches only events.dismissed_at, and only
    PermissionDenied rows, so an id of another event changes nothing."""
    query = ("UPDATE events SET dismissed_at=?"
             " WHERE event = 'PermissionDenied' AND dismissed_at IS NULL")
    params = [now_iso]
    if ids is not None:
        query += f" AND id IN ({','.join('?' for _ in ids)})"
        params.extend(ids)
    elif session is not None:
        query += " AND tool=? AND session_id=?"
        params.extend(session)
    return conn.execute(query, params).rowcount


def cmd_denials(args):
    session = None
    if args.session:
        session = _explicit_session(args.session)
        if session is None:
            _report("error", "denials",
                    f"agentboard denials: --session must be TOOL:ID, got {args.session!r}")
            return 2

    conn = db.connect()
    try:
        if args.dismiss is not None or args.dismiss_all:
            now_iso = _now_iso()
            conn.execute("BEGIN IMMEDIATE")
            try:
                if args.dismiss is not None:
                    count = _dismiss_denials(conn, now_iso, ids=args.dismiss)
                else:
                    count = _dismiss_denials(conn, now_iso, session=session)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            diag.info("cli", "denials_dismiss", ids=args.dismiss, all=args.dismiss_all,
                      session=args.session, dismissed=count)
            if args.json:
                print(json.dumps({"dismissed": count}))
            else:
                print(f"dismissed {count} denial(s)")
            return 0

        query = ("SELECT id, ts, tool, session_id, agent_id, tool_name, text, extra, dismissed_at"
                 " FROM events WHERE event = 'PermissionDenied'")
        params = []
        if not args.all:
            query += " AND dismissed_at IS NULL"
        if session is not None:
            query += " AND tool=? AND session_id=?"
            params.extend(session)
        query += " ORDER BY ts DESC, id DESC"
        rows = conn.execute(query, params).fetchall()
    finally:
        conn.close()

    items = [_denial_dict(row) for row in rows]
    if args.json:
        print(json.dumps({"denials": items}))
        return 0
    for item in items:
        dismissed = " (dismissed)" if item["dismissed_at"] else ""
        reason = (item["reason"] or "").strip().splitlines()
        print(
            f"{item['id']:>6} {item['key']:<44} {item['ts']} {item['tool_name'] or '?'}"
            f"{dismissed}  {(reason[0] if reason else '')[:120]}"
        )
    return 0


# -- install / uninstall hooks -------------------------------------------------

def _agentboard_hook_suffix(command: str) -> str:
    """The path- and quoting-independent tail of an agentboard hook command.

    Matching on this instead of the full command lets install-hooks
    recognize (and migrate) an entry registered from a different install
    location -- e.g. an old repo-checkout path, a shell-quoted path with
    spaces, or (the bug this guards against) an unquoted path that happens
    to contain a space -- as the same hook.

    Finding "bin/agentboard" directly in the raw string (rather than
    shlex.split-ing the whole command first) is what makes this safe even
    for an unquoted path containing a space: that space is always before
    the marker, inside the path, so it never lands in `rest` below.
    """
    marker = "bin/agentboard"
    idx = command.rfind(marker)
    if idx == -1:
        return command
    rest = command[idx + len(marker):]
    if rest[:1] in ("'", '"'):
        rest = rest[1:]
    try:
        args = shlex.split(rest)
    except ValueError:
        args = rest.split()
    return " ".join([marker] + args)


def _is_agentboard_hook_entry(entry, command) -> bool:
    if entry.get("type") != "command":
        return False
    entry_command = entry.get("command")
    if not isinstance(entry_command, str):
        return False
    return _agentboard_hook_suffix(entry_command) == _agentboard_hook_suffix(command)


def _has_agentboard_hook(groups, command):
    for group in groups:
        for entry in group.get("hooks", []):
            if _is_agentboard_hook_entry(entry, command):
                return True
    return False


def _merge_hooks(existing_hooks, events, command, timeout, async_events=frozenset()):
    """Add/update the agentboard hook for each event.

    An existing agentboard entry for this tool (any install path) is
    rewritten in place to the current command/timeout/async rather than
    duplicated -- this is how an old repo-checkout path gets migrated to
    the installed copy's path on a later `install-hooks` run, and how an
    entry gains (or loses) `"async": true`. Returns (hooks, changed,
    rewritten), rewritten being the events whose existing entry changed
    (as opposed to newly added ones): Codex skips those until re-trusted.
    """
    hooks = dict(existing_hooks or {})
    changed = False
    rewritten = []
    for event in events:
        desired = {"type": "command", "command": command, "timeout": timeout}
        if event in async_events:
            desired["async"] = True
        groups = list(hooks.get(event, []))
        new_groups = []
        found = False
        for group in groups:
            group_hooks = group.get("hooks", [])
            idx = next(
                (i for i, entry in enumerate(group_hooks) if _is_agentboard_hook_entry(entry, command)),
                None,
            )
            if idx is None:
                new_groups.append(group)
                continue
            found = True
            if group_hooks[idx] == desired:
                new_groups.append(group)
                continue
            new_group_hooks = list(group_hooks)
            new_group_hooks[idx] = dict(desired)
            new_groups.append({**group, "hooks": new_group_hooks})
            changed = True
            if event not in rewritten:
                rewritten.append(event)
        if not found:
            new_groups.append({"hooks": [dict(desired)]})
            changed = True
        hooks[event] = new_groups
    return hooks, changed, rewritten


def _strip_agentboard_hook(existing_hooks, command):
    """Remove only this agentboard entry from each hook group.

    Any other hook sharing a group (e.g. one a user added via Claude's
    /hooks UI) is kept. A group is dropped only once its own hooks list is
    empty, and an event key only once its groups list is empty -- this
    never leaves behind an empty "Event": [] placeholder.
    """
    hooks = dict(existing_hooks or {})
    changed = False
    result = {}
    for event, groups in hooks.items():
        new_groups = []
        for group in groups:
            group_hooks = group.get("hooks", [])
            kept = [h for h in group_hooks if not _is_agentboard_hook_entry(h, command)]
            if len(kept) != len(group_hooks):
                changed = True
            if kept:
                new_groups.append({**group, "hooks": kept})
        if new_groups:
            result[event] = new_groups
        elif groups:
            changed = True
    return result, changed


class MalformedConfigError(Exception):
    """A hooks config file could not be parsed as JSON."""

    def __init__(self, path: Path, original: Exception):
        self.path = path
        self.original = original
        super().__init__(f"{path} is not valid JSON ({original}); not modified")


def _load_json(path: Path):
    if not path.is_file():
        return {}
    text = path.read_text()
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise MalformedConfigError(path, exc) from exc


def _unique_backup_path(path: Path) -> Path:
    """A `<path>.agentboard-bak-<...>` path guaranteed not to already
    exist, claimed atomically (O_CREAT|O_EXCL) so two backups made within
    the same microsecond -- or by two processes racing -- can never
    collide onto one filename. A UTC timestamp with microseconds makes a
    same-second collision rare in the first place; falling back to -1,
    -2, ... on top of that makes it impossible.
    """
    ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    suffix = 0
    while True:
        name = f"{path.name}.agentboard-bak-{ts}" + (f"-{suffix}" if suffix else "")
        candidate = path.with_name(name)
        try:
            fd = os.open(str(candidate), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            suffix += 1
            continue
        os.close(fd)
        return candidate


def _backup_file(path: Path) -> Path:
    """Copy `path` to a uniquely-named backup. Never overwrites an
    existing backup -- a backup is exactly the thing a later uninstall
    may need to restore from, and clobbering one silently would be a
    real data-loss bug (e.g. the one `original_backups` points at)."""
    backup_path = _unique_backup_path(path)
    shutil.copy2(path, backup_path)
    return backup_path


def _write_json_with_backup(path: Path, data, dry_run: bool, old_text: str):
    new_text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if dry_run:
        return new_text
    if path.is_file():
        backup_path = _backup_file(path)
        _record_original_backup(path, backup_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new_text)
    return new_text


# -- install manifest -----------------------------------------------------------
#
# Tracks which config files/dirs install-hooks itself created (as opposed
# to ones that already existed with other content), and where the very
# first backup of a pre-existing file is, so uninstall-hooks can remove
# only what it added and restore the rest byte-for-byte.

_MANIFEST_LIST_KEYS = ("created_files", "created_dirs")
_MANIFEST_DICT_KEYS = ("original_backups",)


def _manifest_path() -> Path:
    return db.home_dir() / "install-manifest.json"


def _empty_manifest() -> dict:
    data = {key: [] for key in _MANIFEST_LIST_KEYS}
    data.update({key: {} for key in _MANIFEST_DICT_KEYS})
    return data


def _load_manifest() -> dict:
    path = _manifest_path()
    if not path.is_file():
        return _empty_manifest()
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return _empty_manifest()
    if not isinstance(data, dict):
        return _empty_manifest()
    for key in _MANIFEST_LIST_KEYS:
        if not isinstance(data.get(key), list):
            data[key] = []
    for key in _MANIFEST_DICT_KEYS:
        if not isinstance(data.get(key), dict):
            data[key] = {}
    return data


def _save_manifest(data: dict) -> None:
    path = _manifest_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _record_created_file(path: Path) -> None:
    data = _load_manifest()
    key = str(path)
    if key not in data["created_files"]:
        data["created_files"].append(key)
        _save_manifest(data)


def _forget_created_file(path: Path) -> None:
    data = _load_manifest()
    key = str(path)
    if key in data["created_files"]:
        data["created_files"].remove(key)
        _save_manifest(data)


def _file_was_created_by_install(path: Path) -> bool:
    return str(path) in _load_manifest().get("created_files", [])


def _record_created_dir(path: Path) -> None:
    data = _load_manifest()
    key = str(path)
    if key not in data["created_dirs"]:
        data["created_dirs"].append(key)
        _save_manifest(data)


def _forget_created_dir(path: Path) -> None:
    data = _load_manifest()
    key = str(path)
    if key in data["created_dirs"]:
        data["created_dirs"].remove(key)
        _save_manifest(data)


def _dir_was_created_by_install(path: Path) -> bool:
    return str(path) in _load_manifest().get("created_dirs", [])


def _maybe_remove_created_dir(path: Path) -> None:
    """Remove a ~/.claude or ~/.codex dir install-hooks created, but only
    if it's still empty -- any other content (session files, other config
    the real tool wrote) means it predates-in-spirit the empty dir and
    must be left alone."""
    if not _dir_was_created_by_install(path):
        return
    try:
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
            _forget_created_dir(path)
    except OSError:
        pass


def _record_original_backup(path: Path, backup_path: Path) -> None:
    """Remember the *first* backup made of a pre-existing file, so a later
    uninstall can restore those exact original bytes instead of
    re-serializing. Never overwritten by a later backup."""
    data = _load_manifest()
    key = str(path)
    if key not in data["original_backups"]:
        data["original_backups"][key] = str(backup_path)
        _save_manifest(data)


def _forget_original_backup(path: Path) -> None:
    data = _load_manifest()
    key = str(path)
    if key in data["original_backups"]:
        del data["original_backups"][key]
        _save_manifest(data)


def _original_backup_path(path: Path):
    value = _load_manifest()["original_backups"].get(str(path))
    return Path(value) if value else None


def _original_had_hooks_key(path: Path) -> bool:
    """Whether the file's pre-install backup (install's first backup of
    it, if there is one) had a "hooks" key at all, even an empty one.
    Needed so stripping agentboard's own entries back out reproduces the
    exact pre-install shape: a file that started as {"hooks": {}} must
    stay {"hooks": {}}, not collapse to {} -- otherwise the byte-for-byte
    restore below never matches and a re-serialized copy gets written
    instead. False (not an error) for no backup, or one that's missing or
    unparseable -- the uninstall still proceeds, just without the
    byte-for-byte shortcut.
    """
    backup_path = _original_backup_path(path)
    if backup_path is None or not backup_path.is_file():
        return False
    try:
        data = json.loads(backup_path.read_bytes())
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and "hooks" in data


def _record_codex_config_action(path: Path, action: str) -> None:
    data = _load_manifest()
    data["codex_config_toml"] = {"path": str(path), "action": action}
    _save_manifest(data)


def _forget_codex_config_action() -> None:
    data = _load_manifest()
    if "codex_config_toml" in data:
        del data["codex_config_toml"]
        _save_manifest(data)


def _codex_config_action():
    return _load_manifest().get("codex_config_toml")


def _install_hooks_file(path: Path, old: dict, old_text: str, new_hooks, changed: bool, dry_run: bool):
    new = dict(old)
    new["hooks"] = new_hooks
    if not changed:
        return old_text, old_text, changed
    created = old_text == ""
    created_dir = created and not path.parent.is_dir()
    new_text = _write_json_with_backup(path, new, dry_run, old_text)
    if created and not dry_run:
        _record_created_file(path)
        if created_dir:
            _record_created_dir(path.parent)
    return old_text, new_text, changed


def install_claude_hooks(settings_path: Path, command: str, dry_run: bool):
    """Returns (old_text, new_text, changed, rewritten); see _merge_hooks."""
    old = _load_json(settings_path)
    old_text = json.dumps(old, indent=2, ensure_ascii=False) + "\n" if settings_path.is_file() else ""
    new_hooks, changed, rewritten = _merge_hooks(
        old.get("hooks", {}), CLAUDE_EVENTS, command, 5, CLAUDE_ASYNC_EVENTS)
    return (*_install_hooks_file(settings_path, old, old_text, new_hooks, changed, dry_run),
            rewritten)


def install_codex_hooks(hooks_path: Path, command: str, dry_run: bool):
    """Returns (old_text, new_text, changed, rewritten); see _merge_hooks."""
    old = _load_json(hooks_path)
    old_text = json.dumps(old, indent=2, ensure_ascii=False) + "\n" if hooks_path.is_file() else ""
    new_hooks, changed, rewritten = _merge_hooks(
        old.get("hooks", {}), CODEX_EVENTS, command, 5, CODEX_ASYNC_EVENTS)
    return (*_install_hooks_file(hooks_path, old, old_text, new_hooks, changed, dry_run),
            rewritten)


def _codex_retrust_warning(hooks_path: Path, rewritten, dry_run: bool) -> str:
    """The warning for existing Codex hook entries install-hooks rewrote:
    Codex records trust against a hook's hash and skips a changed one until
    the user trusts it again in /hooks."""
    count = len(rewritten)
    noun = "hook" if count == 1 else "hooks"
    names = ", ".join(rewritten)
    if all(event in CODEX_ASYNC_EVENTS for event in rewritten):
        names += (" now run" if count > 1 else " now runs") + " in the background"
    verb = "would update" if dry_run else "updated"
    return (
        f"warning: {verb} {count} existing AgentBoard {noun} in {hooks_path} ({names}). "
        "Codex skips changed hooks until you trust them again in /hooks: run /hooks in "
        "Codex and trust them, or AgentBoard shows no Codex tool activity until you do."
    )


def _restore_original_bytes(path: Path, new: dict, dry_run: bool):
    """If install's first backup of this file, parsed, equals the result
    of stripping our hooks out, return (text, True) to signal that the
    exact original bytes should be written back verbatim instead of
    re-serializing (which would re-flow formatting, escape non-ASCII
    characters, add a trailing newline, etc. for no reason). Returns
    (None, False) when there's no usable backup or it doesn't match.
    """
    backup_path = _original_backup_path(path)
    if backup_path is None or not backup_path.is_file():
        return None, False
    try:
        original_bytes = backup_path.read_bytes()
        original_parsed = json.loads(original_bytes)
    except (OSError, json.JSONDecodeError):
        return None, False
    if original_parsed != new:
        return None, False
    try:
        original_text = original_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None, False
    if not dry_run:
        _backup_file(path)
        path.write_bytes(original_bytes)
        _forget_original_backup(path)
    return original_text, True


def _uninstall_hooks(path: Path, command: str, dry_run: bool):
    """Shared uninstall path for both tools' config files.

    Restores the file to its pre-install state exactly when install-hooks
    is the one that created it and the result of stripping agentboard's
    own entries is now empty -- deleting it rather than writing back a
    bare "{}" that never existed before. When the file pre-existed and
    the stripped result matches install's first backup of it, the exact
    original bytes are written back instead of a re-serialized copy.
    """
    old = _load_json(path)
    old_text = json.dumps(old, indent=2, ensure_ascii=False) + "\n" if path.is_file() else ""
    new = dict(old)
    new_hooks, changed = _strip_agentboard_hook(old.get("hooks", {}), command)
    if new_hooks or _original_had_hooks_key(path):
        new["hooks"] = new_hooks
    else:
        new.pop("hooks", None)
    if not changed:
        return old_text, old_text, changed

    if not new and path.is_file() and _file_was_created_by_install(path):
        new_text = ""
        if not dry_run:
            path.unlink()
            _forget_created_file(path)
            _maybe_remove_created_dir(path.parent)
        return old_text, new_text, changed

    restored_text, restored = _restore_original_bytes(path, new, dry_run)
    if restored:
        return old_text, restored_text, changed

    new_text = _write_json_with_backup(path, new, dry_run, old_text)
    return old_text, new_text, changed


def uninstall_claude_hooks(settings_path: Path, command: str, dry_run: bool):
    return _uninstall_hooks(settings_path, command, dry_run)


def uninstall_codex_hooks(hooks_path: Path, command: str, dry_run: bool):
    return _uninstall_hooks(hooks_path, command, dry_run)


def _diff(old_text, new_text, label):
    import difflib

    lines = list(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"{label} (before)",
            tofile=f"{label} (after)",
        )
    )
    return "".join(lines)


# -- Codex [features] hooks flag -------------------------------------------------
#
# Codex older than 0.124 silently ignores hooks.json unless
# `[features]\nhooks = true` is set in config.toml; 0.124 and newer run hooks
# by default, and only `hooks = false` turns them off. install-hooks never
# edits that file by default (that's user config, same as
# settings.json/hooks.json themselves aren't touched beyond the hooks key) --
# it only reads it to warn when the flag matters. `enable-codex-hooks` below
# is the opt-in that actually sets it.

# The first Codex release that runs hooks without `[features] hooks = true`.
# The rust-v0.124.0 release notes say "Mark codex_hooks stable" (#19012) and
# "Hooks are now stable"; the Codex hooks docs say "Hooks are enabled by
# default". The exact release the default flipped in is secondhand, so it
# lives in this one constant.
CODEX_HOOKS_DEFAULT_ON_VERSION = (0, 124, 0)
CODEX_VERSION_TIMEOUT_SECS = 2
_CODEX_VERSION_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")


def _codex_config_path() -> Path:
    return Path.home() / ".codex" / "config.toml"


def _codex_version(run=subprocess.run):
    """The installed Codex CLI's version as a tuple (`codex-cli 0.124.0` ->
    (0, 124, 0)), or None when codex is missing, fails, hangs past
    CODEX_VERSION_TIMEOUT_SECS or prints no version."""
    try:
        result = run(
            ["codex", "--version"], capture_output=True, text=True,
            timeout=CODEX_VERSION_TIMEOUT_SECS, check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if getattr(result, "returncode", 1) != 0:
        return None
    match = _CODEX_VERSION_RE.search(result.stdout or "")
    if not match:
        return None
    return tuple(int(part or 0) for part in match.groups())


def _format_version(version) -> str:
    return ".".join(str(part) for part in version)


def _codex_hooks_on_by_default(version) -> bool:
    return version is not None and tuple(version) >= CODEX_HOOKS_DEFAULT_ON_VERSION


def _read_text_no_newline_translation(path: Path) -> str:
    """Like path.read_text(), but without universal-newline translation,
    so a CRLF file's \\r\\n survives into `text` -- Path.read_text() opens
    in text mode with newline=None, which collapses every \\r\\n (and
    bare \\r) to \\n, so a patcher that branches on "does this file use
    CRLF" never sees a CRLF to begin with."""
    with path.open("r", encoding="utf-8", newline="") as fh:
        return fh.read()


def _write_text_no_newline_translation(path: Path, text: str) -> None:
    """The write-side counterpart of _read_text_no_newline_translation:
    writes `text` verbatim, including any embedded \\r\\n, instead of
    letting text-mode writing reinterpret newlines."""
    with path.open("w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def _codex_features(config_path: Path):
    """The `[features]` table of config.toml, or None when it is missing or
    can't be read (missing file, no tomllib, unparseable TOML, or not valid
    UTF-8 -- tomllib.load() raises UnicodeDecodeError, not TOMLDecodeError,
    for that last one)."""
    if not config_path.is_file():
        return None
    try:
        import tomllib
    except ImportError:
        return None
    try:
        with config_path.open("rb") as fh:
            data = tomllib.load(fh)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError):
        return None
    features = data.get("features")
    return features if isinstance(features, dict) else None


def _codex_alias_disables_hooks(config_path: Path) -> bool:
    """`codex_hooks = false` under `[features]`, whatever `hooks` says. The
    Codex docs say only that the deprecated alias "still works", not which
    key wins when both are set, so a false alias may keep hooks off even
    beside `hooks = true`."""
    features = _codex_features(config_path)
    return features is not None and features.get("codex_hooks") is False


def _codex_hooks_feature_setting(config_path: Path):
    """(value, key) of the hooks flag under `[features]` in config.toml:
    True/False when `hooks`, or else its deprecated alias `codex_hooks`, is
    set to a boolean (`hooks` wins when both are), and (None, None) when
    neither is set or that can't be determined (see _codex_features)."""
    features = _codex_features(config_path)
    if features is None:
        return None, None
    for key in ("hooks", "codex_hooks"):
        if isinstance(features.get(key), bool):
            return features[key], key
    return None, None


def _codex_hooks_feature_enabled(config_path: Path):
    """True/False when config.toml sets the hooks flag (or its deprecated
    `codex_hooks` alias), None when it is unset or unreadable."""
    return _codex_hooks_feature_setting(config_path)[0]


def _any_agentboard_hook(hooks, command) -> bool:
    return any(_has_agentboard_hook(groups, command) for groups in (hooks or {}).values())


def _print_codex_hooks_reminder(hooks_path: Path, command: str) -> None:
    """Printed on every run where this tool's Codex hook entry is present,
    not just when it was just added -- a user who missed /hooks the first
    time should still see the reminder on a later re-run."""
    try:
        data = _load_json(hooks_path)
    except MalformedConfigError:
        return
    if not _any_agentboard_hook(data.get("hooks", {}), command):
        return
    print("Run /hooks in Codex to trust the new hooks.")
    config_path = _codex_config_path()
    if _codex_alias_disables_hooks(config_path):
        print(
            f"warning: codex_hooks = false under [features] in {config_path} may keep hooks off; "
            "remove that line (enable-codex-hooks does not edit the deprecated alias)"
        )
        return
    enabled, key = _codex_hooks_feature_setting(config_path)
    if enabled is True:
        return
    if enabled is False:
        print(
            f"warning: {key} = false under [features] in {config_path} disables hooks; "
            "remove it or run install.sh --enable-codex-hooks"
        )
        return
    version = _codex_version()
    if _codex_hooks_on_by_default(version):
        return
    if version is None:
        print(
            "Codex 0.124 and newer enable hooks by default; an older Codex needs "
            f"hooks = true under [features] in {config_path} (install.sh --enable-codex-hooks)"
        )
        return
    print(
        f"warning: Codex {_format_version(version)} will ignore {hooks_path} until "
        f"hooks = true is set under [features] in {config_path}"
    )
    try:
        config_text = (
            _read_text_no_newline_translation(config_path) if config_path.is_file() else ""
        )
    except (OSError, UnicodeDecodeError):
        print(f"    could not read {config_path} as UTF-8; skipping feature check")
    else:
        print("    or run install.sh --enable-codex-hooks, which does this safely:")
        for line in _codex_features_manual_hint_lines(config_text):
            print(f"        {line}")


class CodexTomlPatchError(Exception):
    """config.toml's `features` can't be safely patched in place."""


# A bare or quoted TOML key, as used in a dotted key or an inline table.
_TOML_KEY_ALT = r'[A-Za-z0-9_-]+|"[^"\\]*"|\'[^\']*\''

_TOML_ARRAY_SECTION_RE = re.compile(r"^\s*\[\[(?P<name>[^\[\]]+)\]\]\s*(#.*)?$")
_TOML_TABLE_SECTION_RE = re.compile(r"^\s*\[(?P<name>[^\[\]]+)\]\s*(#.*)?$")
_TOML_HOOKS_KEY_RE = re.compile(
    r"^(?P<prefix>\s*(?:hooks|\"hooks\"|'hooks')\s*=\s*)(?P<value>\S+)(?P<suffix>.*)$"
)
_TOML_DOTTED_FEATURES_HOOKS_RE = re.compile(
    r"^(?P<prefix>\s*(?:features|\"features\"|'features')\s*\.\s*"
    r"(?:hooks|\"hooks\"|'hooks')\s*=\s*)(?P<value>\S+)(?P<suffix>.*)$"
)
_TOML_DOTTED_FEATURES_RE = re.compile(r"^\s*(?:features|\"features\"|'features')\s*\.")
_TOML_INLINE_FEATURES_RE = re.compile(
    r"^(?P<indent>\s*)(?:features|\"features\"|'features')\s*=\s*"
    r"\{(?P<body>[^{}]*)\}\s*(?P<comment>#.*)?$"
)
_TOML_INLINE_PIECE_RE = re.compile(rf"^(?P<key>{_TOML_KEY_ALT})\s*=\s*(?P<value>.+)$")


def _toml_bare_name(raw: str) -> str:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        return raw[1:-1]
    return raw


def _iter_toml_section_headers(lines):
    """Yield (line_index, kind, bare_name) for every top-level [table] or
    [[array-of-tables]] header line. kind is "table" or "array"."""
    for i, line in enumerate(lines):
        if line.strip().startswith("#"):
            continue
        match = _TOML_ARRAY_SECTION_RE.match(line)
        if match:
            yield i, "array", _toml_bare_name(match.group("name").strip())
            continue
        match = _TOML_TABLE_SECTION_RE.match(line)
        if match:
            yield i, "table", _toml_bare_name(match.group("name").strip())


def _find_features_table_section(lines):
    """(start, end) line-index range of a bare `[features]` header's body
    (end is exclusive, the next header or EOF), or None if there isn't
    one. A `[[...]]` array-of-tables header always ends the range, even
    though it's never itself treated as the `[features]` table."""
    headers = list(_iter_toml_section_headers(lines))
    for i, (line_no, kind, name) in enumerate(headers):
        if kind == "table" and name == "features":
            end = headers[i + 1][0] if i + 1 < len(headers) else len(lines)
            return line_no, end
    return None


def _patch_features_section(lines, bounds):
    start, end = bounds
    out = list(lines[: start + 1])
    hooks_set = False
    for line in lines[start + 1 : end]:
        stripped = line.strip()
        key_match = None if stripped.startswith("#") else _TOML_HOOKS_KEY_RE.match(line)
        if key_match:
            hooks_set = True
            if key_match.group("value") != "true":
                out.append(f"{key_match.group('prefix')}true{key_match.group('suffix')}")
                continue
        out.append(line)
    if not hooks_set:
        out.append("hooks = true")
    out.extend(lines[end:])
    return out


def _toplevel_scope_limit(lines):
    """Line count before the first [table]/[[array]] header -- the region
    where a dotted or inline `features` assignment belongs to the root
    table, not some other section."""
    headers = list(_iter_toml_section_headers(lines))
    return headers[0][0] if headers else len(lines)


def _find_top_level_dotted_features(lines):
    """("exact", idx) for a `features.hooks = ...` line, or ("after", idx)
    for the last `features.<anything> = ...` line to insert after, or
    None if there's no top-level dotted `features.` key at all."""
    limit = _toplevel_scope_limit(lines)
    exact_idx = None
    last_idx = None
    for i in range(limit):
        line = lines[i]
        if line.strip().startswith("#"):
            continue
        if _TOML_DOTTED_FEATURES_HOOKS_RE.match(line):
            exact_idx = i
            last_idx = i
        elif _TOML_DOTTED_FEATURES_RE.match(line):
            last_idx = i
    if exact_idx is not None:
        return "exact", exact_idx
    if last_idx is not None:
        return "after", last_idx
    return None


def _patch_dotted_features(lines, found):
    kind, idx = found
    out = list(lines)
    if kind == "exact":
        key_match = _TOML_DOTTED_FEATURES_HOOKS_RE.match(out[idx])
        if key_match.group("value") != "true":
            out[idx] = f"{key_match.group('prefix')}true{key_match.group('suffix')}"
        return out
    out.insert(idx + 1, "features.hooks = true")
    return out


def _find_top_level_inline_features(lines):
    limit = _toplevel_scope_limit(lines)
    for i in range(limit):
        line = lines[i]
        if line.strip().startswith("#"):
            continue
        if _TOML_INLINE_FEATURES_RE.match(line):
            return i
    return None


def _patch_inline_features(lines, idx):
    match = _TOML_INLINE_FEATURES_RE.match(lines[idx])
    indent = match.group("indent")
    comment = match.group("comment")
    body = match.group("body").strip()
    raw_pieces = [p.strip() for p in body.split(",") if p.strip() != ""]

    pieces = []
    found_hooks = False
    for piece in raw_pieces:
        piece_match = _TOML_INLINE_PIECE_RE.match(piece)
        if piece_match is None:
            raise CodexTomlPatchError(
                "features is an inline table with a value AgentBoard can't safely "
                "rewrite (it contains '{', '[', a quote, or a comma)"
            )
        if _toml_bare_name(piece_match.group("key")) == "hooks":
            piece = f"{piece_match.group('key')} = true"
            found_hooks = True
        pieces.append(piece)
    if not found_hooks:
        pieces.append("hooks = true")

    new_line = f"{indent}features = {{ {', '.join(pieces)} }}"
    if comment:
        new_line += f"  {comment}"
    out = list(lines)
    out[idx] = new_line
    return out


def _append_features_section(lines):
    out = list(lines)
    if out and out[-1] != "":
        out.append("")
    out.append("[features]")
    out.append("hooks = true")
    return out


def _patch_toml_features_hooks(text: str, old_data: dict) -> str:
    features_val = old_data.get("features")
    if features_val is not None and not isinstance(features_val, dict):
        raise CodexTomlPatchError(
            "features is already defined as something other than a table "
            f"({type(features_val).__name__})"
        )

    had_trailing_newline = text.endswith("\n")
    lines = text.split("\n") if text else []
    if had_trailing_newline:
        lines = lines[:-1]

    section_bounds = _find_features_table_section(lines)
    if section_bounds is not None:
        new_lines = _patch_features_section(lines, section_bounds)
    else:
        dotted_found = _find_top_level_dotted_features(lines)
        if dotted_found is not None:
            new_lines = _patch_dotted_features(lines, dotted_found)
        else:
            inline_idx = _find_top_level_inline_features(lines)
            if inline_idx is not None:
                new_lines = _patch_inline_features(lines, inline_idx)
            elif features_val is None:
                new_lines = _append_features_section(lines)
            else:
                raise CodexTomlPatchError(
                    "features is defined in a form AgentBoard doesn't recognize "
                    "well enough to edit safely"
                )

    new_text = "\n".join(new_lines)
    if had_trailing_newline or len(new_lines) != len(lines):
        new_text += "\n"
    return new_text


def _codex_features_manual_hint_lines(text: str) -> list:
    """Advice for manually setting features.hooks = true in `text` (a
    Codex config.toml's current content).

    This is deliberately *not* its own independent detector. It runs the
    real patcher (_patch_codex_hooks_feature) and shows the lines that
    patcher's own tomllib round-trip verification already proved are
    safe -- the only forms this can ever produce a concrete snippet for
    are the ones the patcher itself can positively verify: features
    absent, a [features] table where hooks is absent or a bool, a dotted
    features.hooks bool, or a simple inline table. An independent regex
    scan of the raw text (the previous approach here) can be fooled by
    text that merely *looks* like "[features]" or "features.x = ..."
    inside an unrelated string value; delegating to the same
    tomllib-verified result the real edit would produce can't be.

    Returns [] if hooks is already true (nothing to suggest), or a
    single plain sentence with no snippet if the patcher can't safely
    determine where this goes at all.
    """
    try:
        new_text, changed = _patch_codex_hooks_feature(text)
    except CodexTomlPatchError:
        return [
            "Couldn't safely determine where to add it; set `hooks = true` "
            f"under `[features]` in {_codex_config_path()} by hand."
        ]
    if not changed:
        return []

    import difflib

    added_or_changed = [
        line[1:]
        for line in difflib.unified_diff(text.splitlines(), new_text.splitlines(), n=0, lineterm="")
        if line.startswith("+") and not line.startswith("+++")
    ]
    if not added_or_changed:
        return []
    return ["add this (or change the existing line to match):"] + [
        f"    {line}" for line in added_or_changed
    ]


def _patch_codex_hooks_feature(text: str):
    """Set features.hooks = true in a Codex config.toml, in place.

    Parses with tomllib first to see what `features` already is: a
    `[features]` table, a dotted key (`features.hooks = ...` /
    `features.x = ...`), or a one-line inline table (`features = {...}`).
    Edits that exact form -- never emits a second `[features]`. Raises
    CodexTomlPatchError, without changing `text` at all, when the
    existing form can't be edited safely, or when the result doesn't
    verify (re-parses to features.hooks = true with everything else
    unchanged). Returns (new_text, changed).
    """
    try:
        import tomllib
    except ImportError as exc:
        raise CodexTomlPatchError("tomllib is unavailable (Python >= 3.11 required)") from exc

    uses_crlf = "\r\n" in text and "\n" not in text.replace("\r\n", "")
    normalized = text.replace("\r\n", "\n") if uses_crlf else text

    try:
        old_data = tomllib.loads(normalized)
    except tomllib.TOMLDecodeError as exc:
        raise CodexTomlPatchError(f"existing file is not valid TOML ({exc})") from exc

    features_val = old_data.get("features")
    if isinstance(features_val, dict) and features_val.get("hooks") is True:
        return text, False

    new_normalized = _patch_toml_features_hooks(normalized, old_data)

    try:
        new_data = tomllib.loads(new_normalized)
    except tomllib.TOMLDecodeError as exc:
        raise CodexTomlPatchError(f"patch produced invalid TOML ({exc})") from exc

    new_features = new_data.get("features")
    if not isinstance(new_features, dict) or new_features.get("hooks") is not True:
        raise CodexTomlPatchError("patch did not result in features.hooks = true")

    expected = dict(old_data)
    expected_features = dict(expected.get("features") or {})
    expected_features["hooks"] = True
    expected["features"] = expected_features
    if new_data != expected:
        raise CodexTomlPatchError("patch changed values other than features.hooks")

    new_text = new_normalized.replace("\n", "\r\n") if uses_crlf else new_normalized
    return new_text, new_text != text


def _print_codex_manual_hint(old_text: str, file=None) -> None:
    # file=None, resolved to sys.stderr here rather than as the default
    # argument value, so this still honors a caller's
    # contextlib.redirect_stderr (a default is bound once, at def time).
    file = sys.stderr if file is None else file
    print("manual fix:", file=file)
    for line in _codex_features_manual_hint_lines(old_text):
        print(f"    {line}", file=file)


def cmd_enable_codex_hooks(args):
    config_path = _codex_config_path()
    if _codex_alias_disables_hooks(config_path):
        # Adding hooks = true beside it would leave two contradicting keys,
        # and the docs do not say which one Codex honours; removing a line
        # is outside what the minimal-edit patcher may do, so refuse.
        diag.info("cli", "enable_codex_hooks", file=config_path, outcome="alias_false",
                  dry_run=bool(args.dry_run))
        _report(
            "error", "enable_codex_hooks",
            f"error: codex_hooks = false under [features] in {config_path} may keep hooks off; "
            "remove that line by hand (it is the deprecated alias of hooks), then re-run",
        )
        return 1
    enabled, key = _codex_hooks_feature_setting(config_path)
    if enabled is True and key != "hooks":
        diag.info("cli", "enable_codex_hooks", file=config_path, outcome="alias_set")
        print(f"{config_path}: {key} = true already set under [features]; left unchanged")
        return 0
    if enabled is not False:
        version = _codex_version()
        if _codex_hooks_on_by_default(version):
            diag.info("cli", "enable_codex_hooks", file=config_path, outcome="default_on",
                      codex_version=_format_version(version), dry_run=bool(args.dry_run))
            print(f"Codex {_format_version(version)} enables hooks by default; "
                  f"{config_path} left unchanged")
            return 0
    # is_file() captured before any write below: a 0-byte config.toml
    # that already existed is "patched" (an empty file is still a file
    # the user created/owns), not "created" -- old_text == "" alone can't
    # tell the two apart.
    existed_before = config_path.is_file()
    try:
        old_text = _read_text_no_newline_translation(config_path) if existed_before else ""
    except (OSError, UnicodeDecodeError):
        _report(
            "error", "enable_codex_hooks",
            f"error: could not read {config_path} as UTF-8; skipping feature check",
        )
        return 1
    try:
        new_text, changed = _patch_codex_hooks_feature(old_text)
    except CodexTomlPatchError as exc:
        _report("error", "enable_codex_hooks", f"error: {config_path}: {exc}")
        _print_codex_manual_hint(old_text)
        return 1
    if not changed:
        diag.info("cli", "enable_codex_hooks", file=config_path, outcome="already_set")
        print(f"{config_path}: hooks = true already set under [features]")
        return 0
    if args.dry_run:
        diag.info("cli", "enable_codex_hooks", file=config_path, outcome="dry_run")
        print(_diff(old_text, new_text, str(config_path)))
        return 0
    if existed_before:
        _backup_file(config_path)
    created_dir = not config_path.parent.is_dir()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    _write_text_no_newline_translation(config_path, new_text)
    _record_codex_config_action(config_path, "created" if not existed_before else "patched")
    if created_dir:
        _record_created_dir(config_path.parent)
    diag.info(
        "cli", "enable_codex_hooks", file=config_path,
        outcome="patched" if existed_before else "created",
    )
    print(f"Set hooks = true under [features] in {config_path}")
    return 0


# -- layered Claude settings (claude-skills build-settings.py) --------------------
#
# On a machine whose ~/.claude/settings.json is generated (settings.base.json
# + settings.d/*.json + the claude-skills repo file; see settings_layers.py),
# AgentBoard's Claude hooks live in the settings.d/60-agentboard.json layer
# and settings.json is rebuilt from it: an edit to settings.json alone is
# drift there, and the builder's --force drops it.

def _dump_settings(data) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _file_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _without_agentboard_hooks(data: dict, command):
    """(data with this tool's AgentBoard entries stripped, changed); a
    `hooks` key the strip empties goes too."""
    stripped, changed = _strip_agentboard_hook(data.get("hooks", {}), command)
    new = dict(data)
    if stripped:
        new["hooks"] = stripped
    elif changed:
        new.pop("hooks", None)
    return new, changed


def _agentboard_hook_commands(data, command) -> dict:
    """{event: [command, ...]} of every AgentBoard entry (any path)."""
    found = {}
    hooks = data.get("hooks") if isinstance(data, dict) else None
    if not isinstance(hooks, dict):
        return found
    for event, groups in hooks.items():
        for group in groups if isinstance(groups, list) else []:
            entries = group.get("hooks") if isinstance(group, dict) else None
            for entry in entries if isinstance(entries, list) else []:
                if isinstance(entry, dict) and _is_agentboard_hook_entry(entry, command):
                    found.setdefault(event, []).append(entry.get("command"))
    return found


def _generated_settings(settings_path: Path):
    try:
        return _load_json(settings_path)
    except MalformedConfigError:
        return None


def _print_layered_preview(claude_dir: Path, builder, layer_text, base_text, command):
    """The dry-run's settings.json part: the builder's would-be diff."""
    settings_path = claude_dir / settings_layers.SETTINGS_NAME
    outcome = settings_layers.preview(
        claude_dir, builder, layer_text,
        lambda entry: _is_agentboard_hook_entry(entry, command), base_text)
    if outcome.status == "preview":
        print(outcome.output if outcome.output else f"{settings_path}: no changes (rebuild)")
    else:
        print(f"{settings_path}: {builder} reports {outcome.status}; the rebuild would stop here:")
        print(outcome.output, end="")
    return outcome


def _report_rebuild_failure(event, builder, outcome, layer: Path, settings_path: Path):
    message = (
        f"error: {builder} {outcome.status}: {settings_path} was not rebuilt "
        f"({layer} is up to date). Settle it with build-settings.py --adopt or --force, "
        f"then rerun:\n{outcome.output}"
    ).rstrip("\n")
    _report("error", event, message, file=settings_path, rebuild=outcome.status)


def _install_claude_layered(claude_dir: Path, command: str, dry_run: bool) -> int:
    """install-hooks --claude on a layered machine. 0 or 1; a malformed
    layer or base raises MalformedConfigError before anything is written."""
    settings_path = claude_dir / settings_layers.SETTINGS_NAME
    layer = settings_layers.layer_path(claude_dir)
    base = claude_dir / settings_layers.BASE_NAME
    layer_old = _load_json(layer)
    base_old = _load_json(base)
    layer_text = _file_text(layer)
    base_text = _file_text(base)
    # The layer's own hooks merge like settings.json's: a hand-made layer's
    # entries (any path) are rewritten in place, nothing is duplicated, and
    # the layer's other keys stay.
    new_hooks, layer_changed, _ = _merge_hooks(
        layer_old.get("hooks", {}), CLAUDE_EVENTS, command, 5, CLAUDE_ASYNC_EVENTS)
    new_layer_text = _dump_settings({**layer_old, "hooks": new_hooks}) if layer_changed else layer_text
    # Entries an earlier `build-settings.py --adopt` folded into the base
    # would fire twice beside the layer's (another path, another hook id).
    base_new, base_changed = _without_agentboard_hooks(base_old, command)
    new_base_text = _dump_settings(base_new) if base_changed else base_text
    builder = settings_layers.find_builder(claude_dir)

    if dry_run:
        diff = _diff(layer_text, new_layer_text, str(layer))
        print(diff if diff else f"{layer}: no changes (already installed)")
        if base_changed:
            print(_diff(base_text, new_base_text, str(base)), end="")
        if builder is None:
            print(f"{settings_path}: no settings builder found (build-settings.py); "
                  "it would be edited directly:")
            old_text, new_text, _, _ = install_claude_hooks(settings_path, command, True)
            diff = _diff(old_text, new_text, str(settings_path))
            print(diff if diff else f"{settings_path}: no changes (already installed)")
            rebuild = "no_builder"
        else:
            rebuild = _print_layered_preview(
                claude_dir, builder, new_layer_text, new_base_text if base_changed else None,
                command).status
        diag.info("cli", "install_hooks", tool="claude", mode="layered", file=layer,
                  outcome="dry_run", would_change=layer_changed or base_changed, rebuild=rebuild)
        return 0

    if layer_changed:
        created_dir = not layer.parent.is_dir()
        created_file = not layer.exists()
        if not created_file:
            # Never recorded in original_backups: uninstall removes the
            # layer, it does not restore it.
            _backup_file(layer)
        layer.parent.mkdir(parents=True, exist_ok=True)
        layer.write_text(new_layer_text, encoding="utf-8")
        if created_dir:
            _record_created_dir(layer.parent)
        if created_file:
            _record_created_file(layer)
    if base_changed:
        _backup_file(base)
        base.write_text(new_base_text, encoding="utf-8")
        print(f"Moved AgentBoard hooks out of {base}: {layer} holds them now")

    if builder is None:
        # The installer must work without claude-skills: hooks go live now,
        # straight into settings.json, as on a machine without layers.
        _, _, changed, _ = install_claude_hooks(settings_path, command, False)
        any_change = layer_changed or base_changed or changed
        diag.info("cli", "install_hooks", tool="claude", mode="layered", file=layer,
                  outcome="changed" if any_change else "unchanged",
                  rebuild="no_builder")
        print(f"Installed Claude hooks in {layer} and {settings_path}"
              if any_change else f"Claude hooks already installed in {layer}")
        if changed:
            print(f"warning: no settings builder (build-settings.py) found, so {settings_path} "
                  "was edited directly; the next claude-skills build reports that edit as drift, "
                  f"and its --force is safe ({layer} carries the same hooks)")
        return 0

    outcome = settings_layers.rebuild(
        claude_dir, builder, lambda entry: _is_agentboard_hook_entry(entry, command))
    diag.info("cli", "install_hooks", tool="claude", mode="layered", file=layer,
              outcome="changed" if layer_changed or base_changed else "unchanged",
              rebuild=outcome.status)
    if not outcome.ok:
        _report_rebuild_failure("install_hooks", builder, outcome, layer, settings_path)
        return 1
    found = _agentboard_hook_commands(_generated_settings(settings_path), command)
    wrong = [event for event in CLAUDE_EVENTS if found.get(event) != [command]]
    if wrong:
        _report(
            "warn", "install_hooks",
            f"warning: rebuilt {settings_path} does not hold exactly one AgentBoard hook "
            f"({command}) for {', '.join(wrong)}; look for a copy in another "
            "settings.d layer or the claude-skills repo settings.json",
            file=settings_path,
        )
        return 1
    rebuilt = outcome.status in ("rebuilt", "forced")
    if layer_changed or base_changed:
        print(f"Installed Claude hooks in {layer}; rebuilt {settings_path}")
    elif rebuilt:
        print(f"Claude hooks already installed in {layer}; rebuilt {settings_path}")
    else:
        print(f"Claude hooks already installed in {layer}")
    return 0


def _uninstall_claude_layer(claude_dir: Path, command: str, dry_run: bool):
    """Strip AgentBoard's entries from the layer, layered mode or not (a
    later switch to layered mode would otherwise restore dead hooks).
    Nothing left: the file goes, whoever made it, even one that held no
    AgentBoard entry (`{}`): the layer's name is AgentBoard's, so an empty
    one is only a leftover of ours. Returns (the layer's
    text afterwards or None when gone, changed)."""
    layer = settings_layers.layer_path(claude_dir)
    if not layer.is_file():
        return None, False
    old = _load_json(layer)
    old_text = _file_text(layer)
    new, changed = _without_agentboard_hooks(old, command)
    if not new or new == {"hooks": {}}:
        new_text = ""
    else:
        new_text = _dump_settings(new) if changed else old_text
    if dry_run:
        diff = _diff(old_text, new_text, str(layer))
        if new_text == "":
            print(f"would remove: {layer}")
        print(diff if diff else f"{layer}: no changes (no agentboard hooks installed)")
    elif new_text == "":
        layer.unlink()
        _forget_created_file(layer)
        _maybe_remove_created_dir(layer.parent)
        print(f"Removed {layer}")
    elif changed:
        _backup_file(layer)
        layer.write_text(new_text, encoding="utf-8")
        print(f"Removed Claude hooks from {layer}; kept its other content")
    return (new_text or None), (changed or new_text == "")


def _uninstall_claude_layered(claude_dir: Path, command: str, dry_run: bool,
                              layer_text, layer_changed: bool) -> int:
    """uninstall-hooks --claude on a layered machine, after the layer step."""
    settings_path = claude_dir / settings_layers.SETTINGS_NAME
    layer = settings_layers.layer_path(claude_dir)
    base = claude_dir / settings_layers.BASE_NAME
    base_old = _load_json(base)
    base_text = _file_text(base)
    base_new, base_changed = _without_agentboard_hooks(base_old, command)
    new_base_text = _dump_settings(base_new) if base_changed else base_text
    if dry_run and base_changed:
        print(_diff(base_text, new_base_text, str(base)), end="")
    elif base_changed:
        _backup_file(base)
        base.write_text(new_base_text, encoding="utf-8")
        print(f"Removed Claude hooks from {base}")
    builder = settings_layers.find_builder(claude_dir)

    if builder is None:
        # Nothing rebuilds settings.json: strip it directly, so no hook is
        # left pointing at a binary uninstall.sh is about to delete.
        old_text, new_text, changed = uninstall_claude_hooks(settings_path, command, dry_run)
        diag.info("cli", "uninstall_hooks", tool="claude", mode="layered", file=layer,
                  outcome="dry_run" if dry_run else ("changed" if changed else "unchanged"),
                  rebuild="no_builder")
        if dry_run:
            diff = _diff(old_text, new_text, str(settings_path))
            print(diff if diff else f"{settings_path}: no changes (no agentboard hooks installed)")
        elif changed:
            print(f"Removed Claude hooks from {settings_path}")
            print(f"warning: no settings builder (build-settings.py) found, so {settings_path} "
                  "was edited directly; the next claude-skills build reports that edit as drift, "
                  "and its --force is safe (the layer is gone, the result is the same)")
        elif not (layer_changed or base_changed):
            print("No Claude hooks to remove")
        return 0

    if dry_run:
        status = _print_layered_preview(
            claude_dir, builder, layer_text, new_base_text if base_changed else None,
            command).status
        diag.info("cli", "uninstall_hooks", tool="claude", mode="layered", file=layer,
                  outcome="dry_run", rebuild=status)
        return 0

    outcome = settings_layers.rebuild(
        claude_dir, builder, lambda entry: _is_agentboard_hook_entry(entry, command))
    diag.info("cli", "uninstall_hooks", tool="claude", mode="layered", file=layer,
              outcome="changed" if layer_changed or base_changed else "unchanged",
              rebuild=outcome.status)
    if not outcome.ok:
        _report_rebuild_failure("uninstall_hooks", builder, outcome, layer, settings_path)
        # uninstall.sh deletes the binary next: strip the live file now, so
        # no hook is left pointing at it. Only AgentBoard entries go, so
        # this adds nothing a later --force would lose.
        _, _, changed = uninstall_claude_hooks(settings_path, command, False)
        if changed:
            print(f"Removed Claude hooks from {settings_path} directly; the builder will "
                  "report that edit as drift until it is settled")
        return 1
    left = _agentboard_hook_commands(_generated_settings(settings_path), command)
    if left:
        _report(
            "warn", "uninstall_hooks",
            f"warning: rebuilt {settings_path} still holds AgentBoard hooks for "
            f"{', '.join(left)}; look for them in another settings.d layer or the "
            "claude-skills repo settings.json",
            file=settings_path,
        )
        return 1
    if outcome.status in ("rebuilt", "forced"):
        print(f"Removed Claude hooks; rebuilt {settings_path}")
    elif not (layer_changed or base_changed):
        print("No Claude hooks to remove")
    return 0


def _install_claude_settings(settings_path: Path, command: str, dry_run: bool) -> None:
    """install-hooks --claude straight into settings.json (no layers)."""
    old_text, new_text, changed, _ = install_claude_hooks(settings_path, command, dry_run)
    diag.info(
        "cli", "install_hooks", tool="claude", file=settings_path,
        outcome="dry_run" if dry_run else ("changed" if changed else "unchanged"),
        would_change=changed if dry_run else None,
    )
    if dry_run:
        diff = _diff(old_text, new_text, str(settings_path))
        print(diff if diff else f"{settings_path}: no changes (already installed)")
    elif changed:
        print(f"Installed Claude hooks in {settings_path}")
    else:
        print(f"Claude hooks already installed in {settings_path}")


def cmd_install_hooks(args):
    do_claude = args.claude or (not args.claude and not args.codex)
    do_codex = args.codex or (not args.claude and not args.codex)
    # Quoted so a hook command still runs correctly from an install path
    # containing spaces (both tools run hook commands through a shell).
    # --bin-path overrides this with the path the command would be
    # installed at, for install.sh --dry-run previews run via the repo
    # checkout's own copy (whose __file__-derived path would otherwise be
    # the checkout, not the installed location).
    bin_path = shlex.quote(args.bin_path) if getattr(args, "bin_path", None) else shlex.quote(str(_bin_path()))
    failed_paths = []
    layered_failed = False

    if do_claude:
        claude_dir = Path.home() / ".claude"
        settings_path = claude_dir / "settings.json"
        command = f"{bin_path} hook --tool claude"
        try:
            if settings_layers.is_layered(claude_dir):
                layered_failed = _install_claude_layered(claude_dir, command, args.dry_run) != 0
            else:
                _install_claude_settings(settings_path, command, args.dry_run)
        except MalformedConfigError as exc:
            _report("error", "install_hooks", f"error: {exc}", file=exc.path)
            failed_paths.append(str(exc.path))

    if do_codex:
        hooks_path = Path.home() / ".codex" / "hooks.json"
        command = f"{bin_path} hook --tool codex"
        try:
            old_text, new_text, changed, rewritten = install_codex_hooks(
                hooks_path, command, args.dry_run)
        except MalformedConfigError as exc:
            _report("error", "install_hooks", f"error: {exc}", file=exc.path)
            failed_paths.append(str(hooks_path))
        else:
            diag.info(
                "cli", "install_hooks", tool="codex", file=hooks_path,
                outcome="dry_run" if args.dry_run else ("changed" if changed else "unchanged"),
                would_change=changed if args.dry_run else None,
                retrust_needed=len(rewritten),
            )
            if args.dry_run:
                diff = _diff(old_text, new_text, str(hooks_path))
                print(diff if diff else f"{hooks_path}: no changes (already installed)")
            elif changed:
                print(f"Installed Codex hooks in {hooks_path}")
            else:
                print(f"Codex hooks already installed in {hooks_path}")
            if rewritten:
                print(_codex_retrust_warning(hooks_path, rewritten, args.dry_run))
            _print_codex_hooks_reminder(hooks_path, command)

    if failed_paths:
        _report(
            "error", "install_hooks",
            f"error: {len(failed_paths)} file(s) skipped due to invalid JSON: "
            + ", ".join(failed_paths),
        )
        return 1
    return 1 if layered_failed else 0


def _uninstall_codex_config_feature(dry_run: bool) -> None:
    """Report on (and, for a file install created, possibly remove) the
    config.toml edit --enable-codex-hooks made, per the manifest entry
    cmd_enable_codex_hooks recorded. Never auto-reverts a user-modified
    file -- a `patched` file is left with hooks = true still enabled,
    and a `created` file is only deleted if it still parses to exactly
    {"features": {"hooks": True}}.
    """
    action_info = _codex_config_action()
    if not action_info:
        return
    config_path_str = action_info.get("path")
    action = action_info.get("action")
    if not config_path_str or action not in ("created", "patched"):
        return
    config_path = Path(config_path_str)

    if action == "patched":
        print(
            f"note: hooks = true was left enabled under [features] in {config_path} "
            "(set by --enable-codex-hooks; not reverted)"
        )
        if not dry_run:
            _forget_codex_config_action()
        return

    if not config_path.is_file():
        if not dry_run:
            _forget_codex_config_action()
        return

    try:
        import tomllib

        with config_path.open("rb") as fh:
            data = tomllib.load(fh)
    except Exception:
        data = None

    if data == {"features": {"hooks": True}}:
        if dry_run:
            print(f"would remove: {config_path} (created by --enable-codex-hooks)")
        else:
            config_path.unlink()
            _forget_codex_config_action()
            print(f"Removed {config_path} (created by --enable-codex-hooks)")
    else:
        print(f"note: leaving {config_path} in place (modified since --enable-codex-hooks created it)")
        if not dry_run:
            _forget_codex_config_action()


def _uninstall_claude_settings(settings_path: Path, command: str, dry_run: bool) -> None:
    """uninstall-hooks --claude straight from settings.json (no layers)."""
    old_text, new_text, changed = uninstall_claude_hooks(settings_path, command, dry_run)
    diag.info(
        "cli", "uninstall_hooks", tool="claude", file=settings_path,
        outcome="dry_run" if dry_run else ("changed" if changed else "unchanged"),
        would_change=changed if dry_run else None,
        removed_file=(not dry_run and changed and not settings_path.exists()) or None,
    )
    if dry_run:
        diff = _diff(old_text, new_text, str(settings_path))
        print(diff if diff else f"{settings_path}: no changes (no agentboard hooks installed)")
    else:
        print(f"Removed Claude hooks from {settings_path}" if changed else "No Claude hooks to remove")


def cmd_uninstall_hooks(args):
    do_claude = args.claude or (not args.claude and not args.codex)
    do_codex = args.codex or (not args.claude and not args.codex)
    bin_path = shlex.quote(str(_bin_path()))
    dry_run = args.dry_run
    failed_paths = []

    layered_failed = False

    if do_claude:
        claude_dir = Path.home() / ".claude"
        settings_path = claude_dir / "settings.json"
        command = f"{bin_path} hook --tool claude"
        try:
            layer_text, layer_changed = _uninstall_claude_layer(claude_dir, command, dry_run)
            if settings_layers.is_layered(claude_dir):
                layered_failed = _uninstall_claude_layered(
                    claude_dir, command, dry_run, layer_text, layer_changed) != 0
            else:
                _uninstall_claude_settings(settings_path, command, dry_run)
        except MalformedConfigError as exc:
            _report("error", "uninstall_hooks", f"error: {exc}", file=exc.path)
            failed_paths.append(str(exc.path))

    if do_codex:
        hooks_path = Path.home() / ".codex" / "hooks.json"
        command = f"{bin_path} hook --tool codex"
        try:
            old_text, new_text, changed = uninstall_codex_hooks(hooks_path, command, dry_run)
        except MalformedConfigError as exc:
            _report("error", "uninstall_hooks", f"error: {exc}", file=exc.path)
            failed_paths.append(str(hooks_path))
        else:
            diag.info(
                "cli", "uninstall_hooks", tool="codex", file=hooks_path,
                outcome="dry_run" if dry_run else ("changed" if changed else "unchanged"),
                would_change=changed if dry_run else None,
                removed_file=(not dry_run and changed and not hooks_path.exists()) or None,
            )
            if dry_run:
                diff = _diff(old_text, new_text, str(hooks_path))
                print(diff if diff else f"{hooks_path}: no changes (no agentboard hooks installed)")
            else:
                print(f"Removed Codex hooks from {hooks_path}" if changed else "No Codex hooks to remove")
        _uninstall_codex_config_feature(dry_run)
        # Re-check after config.toml is possibly gone too: hooks.json's own
        # uninstall (above) only tried this right after removing hooks.json
        # itself, when config.toml (if --enable-codex-hooks created ~/.codex
        # instead) could still be sitting in the dir.
        if not dry_run:
            _maybe_remove_created_dir(hooks_path.parent)

    if failed_paths:
        _report(
            "error", "uninstall_hooks",
            f"error: {len(failed_paths)} file(s) skipped due to invalid JSON: "
            + ", ".join(failed_paths),
        )
        return 1
    return 1 if layered_failed else 0


# -- hook -----------------------------------------------------------------------

def cmd_hook(args):
    hook_mod.run(args.tool)
    return 0


# -- map-codex ------------------------------------------------------------------

def cmd_map_codex(args):
    conn = db.connect()
    try:
        mapped = codexmap.map_codex_session(conn, args.session, args.cwd, at=args.at)
    finally:
        conn.close()
    diag.debug("cli", "map_codex", session=args.session, mapped=bool(mapped))
    print("mapped" if mapped else "unmapped")
    return 0


# -- focus / resume -------------------------------------------------------------

# Both focus scripts follow one order, which is what makes a window on
# another desktop (Space) come forward when `agentboard focus` runs outside
# the terminal's own process tree (the app, a notification click): find the
# session and remember its window by id, `activate` the app, wait until it is
# frontmost, and only then select that window, its tab and its session. A
# window selected before `activate` stays on its desktop. Windows are always
# addressed as `window id N`, never by position: the window list is ordered
# front to back, so a positional reference points at another window once
# `activate` reorders it. The reply is `found:<how> <window id>`, plus `min`
# when the window was minimized, or `found:<how> hotkey` for an iTerm2 hotkey
# window (it floats over every desktop, so there is nothing to check).
# Tabs and sessions are still addressed by position, and up to about a
# second passes between the scan and the selects (the frontmost wait), so
# each select first checks that the position still holds the matched
# session (its unique id; Terminal: its tty) and is skipped if a tab was
# closed or moved meanwhile, rather than selecting a neighbour; the reply
# then ends in `moved`, so the log shows the tab may not be selected.
_ITERM_FOCUS_APPLESCRIPT = """
on run argv
  set targetId to item 1 of argv
  set targetTty to item 2 of argv
  tell application "iTerm2"
    set how to ""
    set wid to 0
    set kk to 0
    set jj to 0
    set sid to ""
    set skipped to false
    if targetId is not "" then
      repeat with w in windows
        set k to 0
        repeat with t in tabs of w
          set k to k + 1
          set j to 0
          repeat with s in sessions of t
            set j to j + 1
            if how is "" and (unique id of s) is equal to targetId then
              set how to "uuid"
              set wid to id of w
              set kk to k
              set jj to j
              set sid to unique id of s
            end if
          end repeat
        end repeat
        if how is not "" then exit repeat
      end repeat
    end if
    if how is "" and targetTty is not "" then
      repeat with w in windows
        set k to 0
        repeat with t in tabs of w
          set k to k + 1
          set j to 0
          repeat with s in sessions of t
            set j to j + 1
            try
              if how is "" and (tty of s) is equal to targetTty then
                set how to "tty"
                set wid to id of w
                set kk to k
                set jj to j
                set sid to unique id of s
              end if
            end try
          end repeat
        end repeat
        if how is not "" then exit repeat
      end repeat
    end if
    if how is "" then return "not_found"
    set w to window id wid
    set wasMin to false
    try
      set wasMin to miniaturized of w
    end try
    set isHotkey to false
    try
      set isHotkey to is hotkey window of w
    end try
    activate
    set waited to 0
    repeat while frontmost is false and waited < 20
      delay 0.05
      set waited to waited + 1
    end repeat
    tell w to select
    set stillThere to false
    try
      set stillThere to (unique id of session jj of tab kk of w) is sid
    end try
    if stillThere then
      tell tab kk of w to select
      tell session jj of tab kk of w to select
    else
      set skipped to true
    end if
    if wasMin then
      try
        if miniaturized of w then set miniaturized of w to false
      end try
    end if
    delay 0.15
    set stillThere to false
    try
      set stillThere to (unique id of session jj of tab kk of w) is sid
    end try
    if stillThere then
      tell tab kk of w to select
      tell session jj of tab kk of w to select
    else
      set skipped to true
    end if
  end tell
  if isHotkey then
    set reply to "found:" & how & " hotkey"
  else
    set reply to "found:" & how & " " & (wid as text)
    if wasMin then set reply to reply & " min"
  end if
  if skipped then set reply to reply & " moved"
  return reply
end run
"""

_ITERM_RESUME_APPLESCRIPT = """
on run argv
  set cmd to item 1 of argv
  tell application "iTerm2"
    activate
    if (count of windows) = 0 then
      set w to (create window with default profile)
    else
      set w to current window
      tell w to create tab with default profile
    end if
    tell current session of w
      write text cmd
    end tell
  end tell
end run
"""

# Opens a new iTerm window (never a tab in someone's current window) and
# types the command into it: used to attach to a tmux session.
_ITERM_NEW_WINDOW_APPLESCRIPT = """
on run argv
  set cmd to item 1 of argv
  tell application "iTerm2"
    activate
    set w to (create window with default profile)
    tell current session of w
      write text cmd
    end tell
  end tell
end run
"""

# Probes for an attached tmux client's tty. Side-effect free unless it
# matches: they never launch the app (an app that isn't running answers
# "not_running") and never call `activate` on a miss.
_ITERM_TMUX_CLIENT_APPLESCRIPT = """
on run argv
  set targetTty to item 1 of argv
  if targetTty is "" then return "not_found"
  if application "iTerm2" is running then
    tell application "iTerm2"
      repeat with w in windows
        repeat with t in tabs of w
          repeat with s in sessions of t
            try
              if (tty of s) is equal to targetTty then
                tell t to select
                tell s to select
                tell w to select
                activate
                delay 0.15
                tell t to select
                tell s to select
                return "found"
              end if
            end try
          end repeat
        end repeat
      end repeat
    end tell
    return "not_found"
  end if
  return "not_running"
end run
"""

_TERMINAL_TMUX_CLIENT_APPLESCRIPT = """
on run argv
  set targetTty to item 1 of argv
  if targetTty is "" then return "not_found"
  if application "Terminal" is running then
    tell application "Terminal"
      repeat with w in windows
        repeat with t in tabs of w
          try
            if (tty of t) is equal to targetTty then
              set selected of t to true
              set frontmost of w to true
              activate
              set selected of t to true
              return "found"
            end if
          end try
        end repeat
      end repeat
    end tell
    return "not_found"
  end if
  return "not_running"
end run
"""

_TERMINAL_FOCUS_APPLESCRIPT = """
on run argv
  set targetTty to item 1 of argv
  tell application "Terminal"
    set wid to 0
    set kk to 0
    set skipped to false
    if targetTty is not "" then
      repeat with w in windows
        set k to 0
        repeat with t in tabs of w
          set k to k + 1
          try
            if wid is 0 and (tty of t) is equal to targetTty then
              set wid to id of w
              set kk to k
            end if
          end try
        end repeat
        if wid is not 0 then exit repeat
      end repeat
    end if
    if wid is 0 then
      activate
      return "activated"
    end if
    set w to window id wid
    set wasMin to false
    try
      set wasMin to miniaturized of w
    end try
    activate
    set waited to 0
    repeat while frontmost is false and waited < 20
      delay 0.05
      set waited to waited + 1
    end repeat
    set index of w to 1
    set frontmost of w to true
    set stillThere to false
    try
      set stillThere to (tty of tab kk of w) is targetTty
    end try
    if stillThere then
      set selected of tab kk of w to true
    else
      set skipped to true
    end if
    if wasMin then
      try
        if miniaturized of w then set miniaturized of w to false
      end try
    end if
  end tell
  set reply to "found " & (wid as text)
  if wasMin then set reply to reply & " min"
  if skipped then set reply to reply & " moved"
  return reply
end run
"""

_TERMINAL_RESUME_APPLESCRIPT = """
on run argv
  set cmd to item 1 of argv
  tell application "Terminal"
    activate
    do script cmd
  end tell
end run
"""


def _iterm_unique_id(iterm_session_id):
    if not iterm_session_id:
        return None
    if ":" in iterm_session_id:
        return iterm_session_id.split(":", 1)[1]
    return iterm_session_id


def _tty_path(tty):
    if not tty:
        return None
    return tty if tty.startswith("/dev/") else f"/dev/{tty}"


def _returncode(result):
    """A subprocess result's exit code, or None if it doesn't have a real one."""
    code = getattr(result, "returncode", None)
    return code if isinstance(code, int) and not isinstance(code, bool) else None


def _stdout_text(result):
    out = getattr(result, "stdout", None)
    if isinstance(out, bytes):
        out = out.decode("utf-8", "replace")
    return out.strip() if isinstance(out, str) else ""


def _stderr_text(result):
    err = getattr(result, "stderr", None)
    if isinstance(err, bytes):
        err = err.decode("utf-8", "replace")
    return err.strip() if isinstance(err, str) else ""


# A focus/resume AppleScript can block indefinitely (a first-run Automation
# permission prompt, a hung terminal). Bounding it means the click still
# ends in a logged outcome instead of a process that never reports back.
OSASCRIPT_TIMEOUT_SECS = 10


class _TimedOut:
    """Stands in for the result of a command killed by its timeout."""

    returncode = None
    stdout = ""

    def __init__(self, seconds):
        self.stderr = f"timed out after {seconds}s"


def _run_bounded(run, argv, timeout=OSASCRIPT_TIMEOUT_SECS):
    """`run(argv)` capturing text output, bounded by `timeout` seconds
    (OSASCRIPT_TIMEOUT_SECS by default). A timeout comes back as a
    `_TimedOut` result instead of raising."""
    try:
        return run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return _TimedOut(timeout)


def _activate_app(term_program, run_osascript):
    """Last resort: bring a mapped terminal app to front, no tab match.

    Returns the `open -a` result, or None if `term_program` has no app.
    """
    app_name = TERM_PROGRAM_APP_NAMES.get(term_program)
    if not app_name:
        return None
    return _run_bounded(run_osascript, ["open", "-a", app_name])


# What the focus AppleScripts print first, mapped to the logged `outcome`. A
# bare "found" is what the iTerm script returned before it said which
# strategy matched; an older script can't misreport which one ran.
_ITERM_FOCUS_RESULTS = {
    "found:uuid": "matched_uuid",
    "found:tty": "matched_tty",
    "found": "matched_unknown",
}
_TERMINAL_FOCUS_RESULTS = {
    "found": "matched_tty",
    "activated": "activated_only",
}

# How long a matched window gets to show up on screen after the focus script
# returns (a desktop switch animates for a few hundred ms). Separate from,
# and never added to, OSASCRIPT_TIMEOUT_SECS.
FOCUS_ONSCREEN_WAIT_SECS = 1.5
# The pre-probe behind `space_before` runs on a thread while the focus
# script does (the script takes a few hundred ms; a cold probe about 100).
# Once the script has matched, its answer is waited for at most this long;
# a probe still running by then gives `space_before=unknown`.
FOCUS_PRE_PROBE_JOIN_SECS = 0.5


class _PreProbe:
    """What the onscreen check needs, read on daemon threads while the focus
    script runs: the terminal app's pids (`ps`) and the window list (for
    space_before). `join` waits for both at most FOCUS_PRE_PROBE_JOIN_SECS
    in all; whatever hasn't answered by then is None (unknown)."""

    def __init__(self, app_name, probe, find_app_pids, thread_factory):
        from . import spaces

        self.pids = spaces.Background(lambda: find_app_pids(app_name), thread_factory)
        self.windows = spaces.Background(probe, thread_factory)

    def join(self, clock):
        deadline = clock() + FOCUS_PRE_PROBE_JOIN_SECS
        pids = self.pids.result(deadline - clock())
        before = self.windows.result(deadline - clock())
        return pids, before

# Exit codes of `agentboard focus` beyond 0 (reached, or can't tell) and 1
# (any other failure). 2 is argparse's.
FOCUS_EXIT_NEEDS_AUTOMATION = 4
FOCUS_EXIT_SPACE_NOT_REACHED = 5


class _FocusReply(NamedTuple):
    outcome: str
    window_id: int | None = None
    minimized: bool = False
    hotkey: bool = False
    reselect_skipped: bool = False


def _parse_focus_reply(out, table):
    """A focus script's reply (`found:uuid 12345 min`, `found:tty hotkey`,
    `found 678 moved`, `activated`, a legacy bare `found`/`found:uuid`) as a
    `_FocusReply`, or None when the first word isn't in `table`."""
    words = out.split() if isinstance(out, str) else []
    outcome = table.get(words[0]) if words else None
    if not outcome:
        return None
    window_id = next((int(word) for word in words[1:] if word.isdigit()), None)
    flags = words[1:]
    return _FocusReply(outcome, window_id, "min" in flags, "hotkey" in flags, "moved" in flags)


def _space_before(reply, before, pids):
    """Where the matched window was before the script ran: `minimized` (the
    script said so), `current` (on screen), `other` (listed, off screen:
    another desktop, a fullscreen Space, or hidden), or `unknown`, which
    includes a window number that one of the terminal's `pids` doesn't own."""
    if reply.minimized:
        return "minimized"
    state = before.get(reply.window_id) if before is not None else None
    if state is None or not pids or state.pid not in pids:
        return "unknown"
    return "current" if state.onscreen else "other"


def _space_not_reached_message(swoosh):
    if swoosh is False:
        return ("Found the session's tab, but macOS stayed on this desktop. Turn on "
                "System Settings > Desktop & Dock > 'When switching to an application, "
                "switch to a Space with open windows'.")
    return ("Found the session's tab, but macOS didn't switch to the desktop holding it; "
            "open it from Mission Control.")


def _automation_message(app_name):
    return (f"AgentBoard isn't allowed to control {app_name}: "
            "System Settings > Privacy & Security > Automation")


def _tab_missed_message(app_name, outcome, script_failed):
    if outcome == "activate_failed":
        return f"Couldn't find this session's tab in {app_name}, and couldn't bring {app_name} to the front."
    if script_failed:
        return f"Couldn't select this session's tab in {app_name} (its AppleScript failed). Brought {app_name} to the front."
    return f"Couldn't find this session's tab in {app_name}; it may have been closed. Brought {app_name} to the front."


class _FocusTrace:
    """Collects one focus attempt into a single `cli.focus` info line: the
    recorded identity, each strategy tried, the AppleScript's exit code and
    output, and the final outcome. Each step is also logged at debug."""

    def __init__(self, key):
        self.key = key
        self.started = time.monotonic()
        self.fields = {"key": key}
        self.strategies = []

    def identity(self, row):
        self.fields.update(
            term=row["term_program"] if row else None,
            tty=row["tty"] if row else None,
            iterm_id=row["iterm_session_id"] if row else None,
            tmux_pane=row["tmux_pane"] if row else None,
            tmux_socket=row["tmux_socket"] if row else None,
            entrypoint=row["entrypoint"] if row else None,
        )

    def tried(self, strategy, result, **extra):
        self.strategies.append(strategy)
        rc = _returncode(result)
        out = _stdout_text(result)
        err = _stderr_text(result)
        diag.debug(
            "cli", "focus.try", key=self.key, strategy=strategy, rc=rc,
            stdout=diag.tail_text(out), stderr=diag.tail_text(err), **extra,
        )
        if strategy in ("open_a", "open_ra", "open_url", "open_b"):
            self.fields["open_rc"] = rc
        elif strategy.startswith("tmux_"):
            self.fields.update(tmux_rc=rc, tmux_err=diag.tail_text(err, 300))
        else:
            self.fields.update(
                osa_rc=rc, osa_out=diag.tail_text(out, 200), osa_err=diag.tail_text(err, 300),
            )
        return rc, out

    def finish(self, outcome, level="info", message=None):
        """Write the one `cli.focus` line. With `message` (a failure), the
        same text goes to stderr and into the line's `msg=` (`_report`)."""
        summary = dict(
            self.fields, strategy=",".join(self.strategies) or None, outcome=outcome,
            ms=diag.ms_since(self.started),
        )
        if message:
            _report(level, "focus", message, **summary)
        else:
            diag.log(level, "cli", "focus", **summary)

    def failed(self, outcome, code, message):
        """Finish a failed attempt at warn and return its exit code."""
        self.finish(outcome, level="warn", message=message)
        return code


def _open_a_outcome(result):
    if isinstance(result, _TimedOut):
        return "timeout"
    rc = _returncode(result)
    return "activate_failed" if rc not in (None, 0) else "activated_only"


def _focus_timed_out(trace, key):
    return trace.failed(
        "timeout", 1,
        f"focusing the terminal for {key} timed out after {OSASCRIPT_TIMEOUT_SECS}s",
    )


def _focus_matched(trace, reply, pre_probe, probe, run_defaults, sleep, clock, thread_factory):
    """The script matched the tab: check its window really came on screen.
    0 when it did or when that can't be told, 5 (`space_not_reached`) when
    it is still off screen after FOCUS_ONSCREEN_WAIT_SECS. `pre_probe` is
    the `_PreProbe` read while the script ran. A window is only judged when
    the window list says the terminal app owns it; otherwise, or when its
    pid can't be found, the check reports unknown (0)."""
    from . import spaces

    if reply.reselect_skipped:  # the tab moved or closed before it was selected
        trace.fields["reselect_skipped"] = 1
    if reply.hotkey:
        trace.fields["window_id"] = "hotkey"
        trace.finish(reply.outcome)
        return 0
    if reply.window_id is None:  # an older script: nothing to check
        trace.finish(reply.outcome)
        return 0
    pids, before = pre_probe.join(clock or time.monotonic)
    trace.fields.update(
        window_id=reply.window_id, app_pid=",".join(map(str, sorted(pids))) if pids else None,
        space_before=_space_before(reply, before, pids),
    )
    if not pids:  # nothing to tell whose window that id is
        trace.fields.update(onscreen_after=None, onscreen_ms=None)
        trace.finish(reply.outcome)
        return 0
    onscreen, waited_ms = spaces.wait_onscreen(
        reply.window_id, lambda: probe(pids=pids), FOCUS_ONSCREEN_WAIT_SECS,
        sleep=sleep, clock=clock,
        bounded=lambda fn, secs: spaces.bounded_call(fn, secs, thread_factory),
    )
    trace.fields.update(onscreen_after=onscreen, onscreen_ms=waited_ms)
    if onscreen is not False:
        trace.finish(reply.outcome)
        return 0
    swoosh = spaces.auto_swoosh(run_defaults)
    trace.fields["swoosh"] = {True: "on", False: "off"}.get(swoosh, "unknown")
    return trace.failed(
        "space_not_reached", FOCUS_EXIT_SPACE_NOT_REACHED, _space_not_reached_message(swoosh),
    )


# What focus and the peer gate ask tmux about a pane before selecting it.
TMUX_DISPLAY_FORMAT = "#{session_id}\t#{session_name}\t#{window_id}"


def _parse_tmux_display(result):
    """(session_id, session_name, window_id) from a TMUX_DISPLAY_FORMAT
    display-message result, or None when the pane is gone."""
    if _returncode(result) != 0:
        return None
    parts = _stdout_text(result).split("\t")
    if len(parts) < 3 or not parts[0].startswith("$"):
        return None
    return parts[0], "\t".join(parts[1:-1]), parts[-1]


def _focus_tmux(row, key, trace, run_osascript, run_tmux):
    """Focus a session that runs inside tmux. The inherited iTerm/Terminal
    ids are the tmux server's, not this pane's, so they are never used:
    find the pane's tmux session, select its window and pane, then focus
    a terminal tab that has a client attached to it, or open a new window
    attached to it. An Automation denial (-1743) from any of those scripts
    exits 4 `needs_automation`, like the iTerm/Terminal paths."""
    from . import spaces

    def denied(result):
        return spaces.classify_osa_error(_stderr_text(result)) == "automation"

    socket_path, pane = row["tmux_socket"], row["tmux_pane"]
    diag.info("cli", "focus.begin", **trace.fields)
    binary = _tmux_binary()
    if binary is None:
        return trace.failed("tmux_missing", 1, f"tmux not found to focus {key}")

    # Looked up at click time: the session may have been renamed or the
    # pane moved to another window since the hook recorded it.
    result = _run_tmux(run_tmux, binary, socket_path, [
        "display-message", "-p", "-t", pane, TMUX_DISPLAY_FORMAT,
    ])
    trace.tried("tmux_display", result, pane=pane)
    if isinstance(result, _TimedOut):
        return _focus_timed_out(trace, key)
    target = _parse_tmux_display(result)
    if target is None:
        return trace.failed("tmux_pane_gone", 1, f"tmux pane {pane} for {key} is gone")
    session_id, session_name, window_id = target
    trace.fields.update(tmux_session_id=session_id, tmux_session=session_name)

    for tmux_args in (["select-window", "-t", window_id], ["select-pane", "-t", pane]):
        result = _run_tmux(run_tmux, binary, socket_path, tmux_args)
        trace.tried(f"tmux_{tmux_args[0].replace('-', '_')}", result)
        if isinstance(result, _TimedOut):
            return _focus_timed_out(trace, key)

    installed = _run_bounded(run_osascript, ["open", "-Ra", "iTerm"])
    trace.tried("open_ra", installed, app="iTerm")
    if isinstance(installed, _TimedOut):
        return _focus_timed_out(trace, key)
    iterm_installed = _returncode(installed) == 0
    trace.fields["iterm_installed"] = iterm_installed

    # Session ids ($N) are unambiguous; a name can be a prefix of another
    # session's name or hold `:`/`.`, which tmux reads as target syntax.
    result = _run_tmux(run_tmux, binary, socket_path, [
        "list-clients", "-t", session_id, "-F", "#{client_tty}\t#{client_termname}",
    ])
    rc, out = trace.tried("tmux_list_clients", result)
    if isinstance(result, _TimedOut):
        return _focus_timed_out(trace, key)
    client_ttys = []
    if rc == 0:
        for line in out.splitlines():
            client_tty = line.split("\t", 1)[0].strip()
            if client_tty and client_tty not in client_ttys:
                client_ttys.append(client_tty)
    trace.fields["tmux_clients"] = len(client_ttys)

    probes = []
    if iterm_installed:
        probes.append(("iterm_tmux_client", _ITERM_TMUX_CLIENT_APPLESCRIPT, "iTerm"))
    probes.append(("terminal_tmux_client", _TERMINAL_TMUX_CLIENT_APPLESCRIPT, "Terminal"))
    for client_tty in client_ttys:
        for strategy, script, app_name in probes:
            result = _run_bounded(run_osascript, ["osascript", "-e", script, client_tty])
            rc, out = trace.tried(strategy, result, tty=client_tty)
            if isinstance(result, _TimedOut):
                return _focus_timed_out(trace, key)
            # A refused iTerm probe means the iTerm attach would be refused
            # too. A refused Terminal probe with iTerm installed could still
            # attach in iTerm, but that would open a second window while a
            # Terminal client may already be attached, so stop here with
            # the remedy instead of falling through.
            if rc not in (None, 0) and denied(result):
                return trace.failed(
                    "needs_automation", FOCUS_EXIT_NEEDS_AUTOMATION, _automation_message(app_name),
                )
            # Only an exact "found" is a match; "not_found", "not_running"
            # and anything unexpected move on.
            if rc in (None, 0) and out == "found":
                trace.fields["client_tty"] = client_tty
                trace.finish("tmux_client_focused")
                return 0

    command = (
        f"{shlex.quote(binary)} -S {shlex.quote(socket_path)} "
        f"attach-session -t {shlex.quote(session_id)}"
    )
    if iterm_installed:
        strategy, script, outcome, app_name = (
            "iterm_new_window", _ITERM_NEW_WINDOW_APPLESCRIPT, "tmux_attached_new_window", "iTerm"
        )
    else:
        strategy, script, outcome, app_name = (
            "terminal_script", _TERMINAL_RESUME_APPLESCRIPT, "tmux_attached_terminal", "Terminal"
        )
    result = _run_bounded(run_osascript, ["osascript", "-e", script, command])
    rc, _out = trace.tried(strategy, result, command=command)
    if isinstance(result, _TimedOut):
        return _focus_timed_out(trace, key)
    if rc not in (None, 0):
        if denied(result):
            return trace.failed(
                "needs_automation", FOCUS_EXIT_NEEDS_AUTOMATION, _automation_message(app_name),
            )
        return trace.failed("tmux_attach_failed", 1, f"opening a window attached to tmux for {key} failed")
    trace.finish(outcome)
    return 0


def _focus_desktop(session_id, key, trace, run):
    """Open a Claude desktop app session in the desktop app: its own
    `claude://` link to the session when the app's session store names it,
    else just bring the app forward. Never touches the network."""
    local_id, lookup = desktop.find_local_session(session_id)
    trace.fields.update(desktop_lookup=lookup, desktop_id=local_id)
    diag.info("cli", "focus.begin", **trace.fields)
    if local_id:
        result = _run_bounded(run, ["open", desktop.deep_link(local_id)])
        rc, _out = trace.tried("open_url", result)
        if isinstance(result, _TimedOut):
            return _focus_timed_out(trace, key)
        if rc in (None, 0):
            trace.finish("desktop_session")
            return 0
    result = _run_bounded(run, ["open", "-b", desktop.DESKTOP_BUNDLE_ID])
    rc, _out = trace.tried("open_b", result)
    if isinstance(result, _TimedOut):
        return _focus_timed_out(trace, key)
    if rc not in (None, 0):
        return trace.failed(
            "desktop_app_missing", 1,
            "Couldn't open the Claude desktop app: is it installed?",
        )
    trace.finish("desktop_app_only")
    return 0


def cmd_focus(args, run_osascript=subprocess.run, window_probe=None, run_defaults=None,
              sleep=None, clock=None, thread_factory=None, find_app_pids=None,
              run_tmux=None):
    """Exit codes: 0 reached (or the window check couldn't tell), 1 failed
    (tab not found, timeout, no terminal), 4 `needs_automation`, 5
    `space_not_reached`. `window_probe`, `run_defaults`, `sleep`, `clock`,
    `thread_factory`, `find_app_pids` and `run_tmux` replace spaces.window_states,
    the `defaults` runner, time, threading.Thread, spaces.app_pids and the tmux
    runner (default: `run_osascript`) in tests."""
    from . import spaces

    if getattr(args, "machine", None):
        from . import peer_cli
        return peer_cli.remote_focus(args, run=run_osascript)
    key = f"{args.tool}:{args.session_id}"
    trace = _FocusTrace(key)
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT iterm_session_id, term_program, tty, tmux_socket, tmux_pane, entrypoint "
            "FROM sessions WHERE tool=? AND session_id=?",
            (args.tool, args.session_id),
        ).fetchone()
    finally:
        conn.close()
    trace.identity(row)
    # Before the terminal branches: a desktop session can inherit the
    # TERM_PROGRAM of the shell that launched the desktop app, which is not
    # where the session runs.
    if row and desktop.is_desktop(row["entrypoint"]):
        return _focus_desktop(args.session_id, key, trace, run_osascript)
    if row and row["tmux_socket"] and row["tmux_pane"]:
        return _focus_tmux(row, key, trace, run_osascript,
                           run_tmux if run_tmux is not None else run_osascript)
    if not row or row["term_program"] not in TERM_PROGRAM_APP_NAMES:
        outcome = "unsupported_terminal" if row and row["term_program"] else "no_terminal"
        return trace.failed(outcome, 1, f"no terminal recorded for {key}")

    term_program = row["term_program"]
    app_name = TERM_PROGRAM_APP_NAMES[term_program]
    tty = _tty_path(row["tty"])
    probe = window_probe if window_probe is not None else spaces.window_states
    # Logged before the first osascript/open call, so a click whose
    # AppleScript hangs still leaves a line at the default level.
    diag.info("cli", "focus.begin", **trace.fields)

    def matched(reply, pre_probe):
        return _focus_matched(
            trace, reply, pre_probe, probe, run_defaults, sleep, clock, thread_factory,
        )

    def start_pre_probe():
        # Read alongside the script, so a click never waits for it up front.
        return _PreProbe(app_name, probe, find_app_pids or spaces.app_pids, thread_factory)

    if term_program == "iTerm.app":
        unique_id = _iterm_unique_id(row["iterm_session_id"]) or ""
        pre_probe = start_pre_probe()
        result = _run_bounded(
            run_osascript, ["osascript", "-e", _ITERM_FOCUS_APPLESCRIPT, unique_id, tty or ""],
        )
        rc, out = trace.tried("iterm_script", result, unique_id=unique_id or None, tty=tty)
        if isinstance(result, _TimedOut):
            return _focus_timed_out(trace, key)
        reply = _parse_focus_reply(out, _ITERM_FOCUS_RESULTS) if rc in (None, 0) else None
        if reply:
            return matched(reply, pre_probe)
        script_failed = rc not in (None, 0)
        denied = script_failed and spaces.classify_osa_error(_stderr_text(result)) == "automation"
        # Still bring the app forward, so the click visibly did something.
        fallback = _activate_app(term_program, run_osascript)
        trace.tried("open_a", fallback, app=app_name)
        if isinstance(fallback, _TimedOut):
            return _focus_timed_out(trace, key)
        if denied:
            return trace.failed(
                "needs_automation", FOCUS_EXIT_NEEDS_AUTOMATION, _automation_message(app_name),
            )
        outcome = _open_a_outcome(fallback)
        return trace.failed(outcome, 1, _tab_missed_message(app_name, outcome, script_failed))

    if term_program == "Apple_Terminal":
        pre_probe = start_pre_probe()
        result = _run_bounded(
            run_osascript, ["osascript", "-e", _TERMINAL_FOCUS_APPLESCRIPT, tty or ""],
        )
        rc, out = trace.tried("terminal_script", result, tty=tty)
        if isinstance(result, _TimedOut):
            return _focus_timed_out(trace, key)
        if rc not in (None, 0):
            if spaces.classify_osa_error(_stderr_text(result)) == "automation":
                return trace.failed(
                    "needs_automation", FOCUS_EXIT_NEEDS_AUTOMATION, _automation_message(app_name),
                )
            return trace.failed(
                "not_found", 1,
                f"Couldn't focus this session's tab in {app_name}: its AppleScript failed.",
            )
        reply = _parse_focus_reply(out, _TERMINAL_FOCUS_RESULTS)
        if reply is None:
            # rc 0 with an answer the CLI does not recognise is not a failure.
            trace.finish("matched_unknown")
            return 0
        if reply.outcome == "activated_only":
            return trace.failed("activated_only", 1, _tab_missed_message(app_name, "activated_only", False))
        return matched(reply, pre_probe)

    # Any other terminal: `open -a` is all there is, and it can't miss a tab.
    fallback = _activate_app(term_program, run_osascript)
    trace.tried("open_a", fallback, app=app_name)
    if isinstance(fallback, _TimedOut):
        return _focus_timed_out(trace, key)
    trace.finish(_open_a_outcome(fallback))
    return 0


def cmd_resume(args, run_osascript=subprocess.run):
    if getattr(args, "machine", None):
        from . import peer_cli
        return peer_cli.remote_focus(args, run=run_osascript)
    key = f"{args.tool}:{args.session_id}"
    started = time.monotonic()
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT cwd, term_program FROM sessions WHERE tool=? AND session_id=?",
            (args.tool, args.session_id),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        _report("error", "resume", f"unknown session {key}", key=key)
        return 1
    command = _resume_command(args.tool, row["cwd"], args.session_id)
    if args.print:
        diag.debug("cli", "resume", key=key, strategy="print", command=command)
        print(command)
        return 0

    term_program = row["term_program"]
    if term_program == "Apple_Terminal":
        strategy = "terminal_script"
        result = _run_bounded(
            run_osascript, ["osascript", "-e", _TERMINAL_RESUME_APPLESCRIPT, command],
        )
    elif term_program == "iTerm.app" or not term_program:
        strategy = "iterm_script"
        result = _run_bounded(
            run_osascript, ["osascript", "-e", _ITERM_RESUME_APPLESCRIPT, command],
        )
    else:
        strategy = "open_a"
        result = _activate_app(term_program, run_osascript)
    timed_out = isinstance(result, _TimedOut)
    diag.log(
        "warn" if timed_out else "info", "cli", "resume", key=key, term=term_program, strategy=strategy, command=command,
        rc=_returncode(result), stderr=diag.tail_text(_stderr_text(result), 300) or None,
        outcome="timeout" if timed_out else None,
        ms=diag.ms_since(started),
    )
    if timed_out:
        print(f"resuming {key} timed out after {OSASCRIPT_TIMEOUT_SECS}s", file=sys.stderr)
        return 1
    return 0


# -- prune ----------------------------------------------------------------------

DEFAULT_PRUNE_DAYS = 90
DEFAULT_COMPACT_DAYS = 7
# `prune --auto` runs at most this often; the app calls it every 6 h.
PRUNE_AUTO_INTERVAL_SECS = 24 * 3600
# `prune --auto` vacuums at most this often, and only when the free pages
# exceed max(VACUUM_MIN_FREE_BYTES, VACUUM_MIN_FREE_FRACTION of the file):
# VACUUM holds the write lock for the whole copy.
VACUUM_AUTO_INTERVAL_SECS = 7 * 24 * 3600
VACUUM_MIN_FREE_BYTES = 8 * 1024 * 1024
VACUUM_MIN_FREE_FRACTION = 0.25
# Tool-use and subagent rows: they are not read for state once the turn is
# over (the session row carries `last_event`), and they are most of the table.
# PermissionDenied rows also back the dashboard's Denials list; this
# compaction is its retention.
COMPACTED_EVENTS = (
    "PreToolUse", "PostToolUse", "PostToolUseFailure", "SubagentStart",
    "SubagentStop", "PreCompact", "PostCompact", "CwdChanged", "ElicitationResult",
    "PermissionDenied",
)
PRUNE_META_LAST_PRUNE = "last_prune_at"
PRUNE_META_LAST_VACUUM = "last_vacuum_at"


def _retention_days(config, key, default):
    """A non-negative integer config value, else `default`. 0 means never."""
    value = config.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return default
    return value


def _meta_value(conn, key):
    row = conn.execute("SELECT value FROM notes_meta WHERE key=?", (key,)).fetchone()
    if row is None or row["value"] is None:
        return None
    try:
        return int(row["value"])
    except (TypeError, ValueError):
        return None


def _set_meta_value(conn, key, value):
    conn.execute(
        "INSERT INTO notes_meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, int(value)),
    )


def _prune_pid_is_live(session, claude_registry) -> bool:
    """Whether an un-ended session's pid still belongs to it. A live Claude
    session writes `updated_at` on every hook event, so one idle for the
    whole prune window with a live pid is far more often a crashed session
    whose pid was reused; for Claude the pid only counts when
    ~/.claude/sessions/<pid>.json names this session."""
    if session.get("ended_at"):
        return False
    pid = session.get("pid")
    if reconcile.is_pid_alive(pid) is not True:
        return False
    if session["tool"] != "claude":
        return True
    entry = claude_registry.get(session["session_id"])
    return entry is not None and entry.get("pid") == pid


def _prune_keep_reason(conn, session, config, now, claude_registry=None):
    """Why an old session must survive the prune, or None."""
    tool, session_id = session["tool"], session["session_id"]
    if conn.execute(
        "SELECT 1 FROM notes WHERE tool=? AND session_id=? AND kind='needs_you' "
        "AND dismissed_at IS NULL LIMIT 1",
        (tool, session_id),
    ).fetchone():
        return "needs_you_note"
    for row in conn.execute(
        "SELECT * FROM links WHERE tool=? AND session_id=? AND kind='pr'", (tool, session_id)
    ):
        if links.pr_awaits_you(dict(row), session, now):
            return "awaiting_pr"
    triage = conn.execute(
        "SELECT status, until FROM triage WHERE tool=? AND session_id=?", (tool, session_id)
    ).fetchone()
    if triage and triage["status"] == "snoozed":
        until = reconcile.parse_ts(triage["until"])
        if until is not None and until > now:
            return "snoozed"
    if _prune_pid_is_live(session, claude_registry or {}):
        return "alive"
    return None


def _vacuum_wanted(conn, db_file, now_epoch):
    """`--auto`'s own vacuum rule: enough free pages, and not done this week."""
    last = _meta_value(conn, PRUNE_META_LAST_VACUUM)
    if last is not None and now_epoch - last < VACUUM_AUTO_INTERVAL_SECS:
        return False
    page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    free_bytes = conn.execute("PRAGMA freelist_count").fetchone()[0] * page_size
    try:
        file_bytes = db_file.stat().st_size
    except OSError:
        file_bytes = 0
    return free_bytes > max(VACUUM_MIN_FREE_BYTES, VACUUM_MIN_FREE_FRACTION * file_bytes)


def cmd_prune(args):
    now = datetime.now(timezone.utc)
    now_epoch = int(now.timestamp())
    config = links.load_config(db.home_dir())
    days = args.days if args.days is not None else _retention_days(
        config, "prune_days", DEFAULT_PRUNE_DAYS)
    compact_days = args.compact_days if args.compact_days is not None else _retention_days(
        config, "compact_days", DEFAULT_COMPACT_DAYS)
    if days < 0 or compact_days < 0:
        _report("error", "prune_bad_args", "prune: --days and --compact-days must be 0 or more")
        return 2

    conn = db.connect()
    try:
        # A dry run writes nothing, so it previews the next real run even
        # while the daily --auto gate is closed.
        if args.auto and not args.dry_run:
            last = _meta_value(conn, PRUNE_META_LAST_PRUNE)
            if last is not None and 0 <= now_epoch - last < PRUNE_AUTO_INTERVAL_SECS:
                diag.debug("cli", "prune_skipped", reason="recent", last_prune_at=last)
                print("prune skipped: it ran less than 24 h ago")
                return 0

        # 0 means never, for sessions and dismissed notes alike.
        cutoff = _now_iso(now - timedelta(days=days)) if days else None
        compact_cutoff = _now_iso(now - timedelta(days=compact_days)) if compact_days else None

        doomed, skipped = [], {}
        if cutoff:
            claude_registry = reconcile.load_claude_session_registry(
                Path.home() / ".claude" / "sessions"
            )
            rows = conn.execute(
                "SELECT * FROM sessions WHERE updated_at IS NOT NULL AND updated_at < ?",
                (cutoff,),
            ).fetchall()
            for row in rows:
                session = dict(row)
                reason = _prune_keep_reason(conn, session, config, now, claude_registry)
                if reason:
                    skipped[reason] = skipped.get(reason, 0) + 1
                else:
                    doomed.append((session["tool"], session["session_id"]))
        skipped_total = sum(skipped.values())

        placeholders = ",".join("?" for _ in COMPACTED_EVENTS)
        compact_sql = f"FROM events WHERE event IN ({placeholders}) AND ts < ?"

        if args.dry_run:
            compacted = 0
            if compact_cutoff:
                compacted = conn.execute(
                    f"SELECT COUNT(*) {compact_sql}", (*COMPACTED_EVENTS, compact_cutoff)
                ).fetchone()[0]
            dismissed = 0
            if cutoff:
                dismissed = conn.execute(
                    "SELECT COUNT(*) FROM notes WHERE dismissed_at IS NOT NULL AND dismissed_at < ?",
                    (cutoff,),
                ).fetchone()[0]
            print(f"would prune {len(doomed)} session(s) ({skipped_total} skipped), "
                  f"compact {compacted} event(s), {dismissed} dismissed note(s)")
            return 0

        conn.execute("BEGIN IMMEDIATE")
        try:
            for tool, session_id in doomed:
                for table in ("events", "sessions", "triage", "links", "notes"):
                    conn.execute(
                        f"DELETE FROM {table} WHERE tool=? AND session_id=?", (tool, session_id),
                    )
            compacted = 0
            if compact_cutoff:
                compacted = conn.execute(
                    f"DELETE {compact_sql}", (*COMPACTED_EVENTS, compact_cutoff)
                ).rowcount
            # The only retention for dismissed notes: they are kept (so a
            # `notes --rebuild --reset` does not resurrect them) until they
            # are older than the prune window.
            dismissed = 0
            if cutoff:
                dismissed = conn.execute(
                    "DELETE FROM notes WHERE dismissed_at IS NOT NULL AND dismissed_at < ?",
                    (cutoff,),
                ).rowcount
            if args.auto:
                _set_meta_value(conn, PRUNE_META_LAST_PRUNE, now_epoch)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

        vacuumed = False
        if args.vacuum or (args.auto and _vacuum_wanted(conn, db.db_path(), now_epoch)):
            conn.execute("VACUUM")
            _set_meta_value(conn, PRUNE_META_LAST_VACUUM, now_epoch)
            vacuumed = True
    finally:
        conn.close()

    diag.info("cli", "prune", days=days, compact_days=compact_days, cutoff=cutoff,
              sessions=len(doomed), skipped=skipped_total,
              skipped_reasons=",".join(f"{k}:{v}" for k, v in sorted(skipped.items())) or None,
              compacted=compacted, dismissed_notes=dismissed, vacuumed=vacuumed,
              auto=bool(args.auto))
    print(f"pruned {len(doomed)} session(s) ({skipped_total} skipped), "
          f"compacted {compacted} event(s), {dismissed} dismissed note(s)"
          + (", vacuumed" if vacuumed else ""))
    return 0


# -- paths ----------------------------------------------------------------------
#
# The app (watching AGENTBOARD_HOME for changes) and anything else that
# needs to find AgentBoard's own files without duplicating this logic
# shells out to `agentboard paths --json` instead.

def _paths_dict() -> dict:
    return {
        "home": str(db.home_dir()),
        "db": str(db.db_path()),
        "core": str(_bin_path().parent.parent),
    }


def cmd_paths(args):
    paths = _paths_dict()
    if args.json:
        print(json.dumps(paths))
    else:
        for key in ("home", "db", "core"):
            print(f"{key}: {paths[key]}")
    return 0


# -- peers ------------------------------------------------------------------------

def cmd_peers(args):
    from . import peer_cli
    return peer_cli.cmd_peers(args)


def cmd_peer_open(args):
    from . import peer_cli
    return peer_cli.cmd_peer_open(args)


def cmd_peer_sync(args):
    from . import peer_sync
    return peer_sync.run(once=args.once)


def cmd_peer_gate(args):
    from . import peer_gate
    return peer_gate.run(args.peer_id, via=args.via)


# -- logs -------------------------------------------------------------------------
#
# Reads agentboard.log back (the rotated .1 first, so a --since window right
# after a rotation is complete) and, only with --app, merges the app's own
# OSLog lines from `log show`. Never called by snapshot or the app's polling.

DEFAULT_LOG_LINES = 200
APP_LOG_SUBSYSTEM = "io.github.agentboard"
APP_LOG_DEFAULT_WINDOW = timedelta(hours=1)
APP_LOG_TIMEOUT_SECS = 60
_SINCE_RELATIVE_RE = re.compile(r"^(\d+)([smhd])$")
_SINCE_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
_APP_LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+(.*)$")


def _parse_since(value: str, now: datetime) -> datetime:
    """`<n>s|m|h|d` before `now`, or an ISO-8601 timestamp (naive = local
    time). Returns an aware UTC datetime; raises ValueError otherwise."""
    text = value.strip()
    match = _SINCE_RELATIVE_RE.match(text)
    if match:
        delta = timedelta(**{_SINCE_UNITS[match.group(2)]: int(match.group(1))})
        return now - delta
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.astimezone(timezone.utc)


def _log_line_timestamp(line: str):
    head = line.split(" ", 1)[0]
    if len(head) < 20 or "T" not in head:
        return None
    try:
        parsed = datetime.fromisoformat(head)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _read_log_lines(home: Path) -> list:
    lines = []
    for name in (diag.ROTATED_FILENAME, diag.LOG_FILENAME):
        path = home / name
        try:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                lines.extend(line.rstrip("\n") for line in fh)
        except FileNotFoundError:
            continue
        except OSError as exc:
            print(f"warning: could not read {path}: {exc}", file=sys.stderr)
    return lines


def _format_utc(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond // 1000:03d}Z"


def _app_log_show_argv(start: datetime) -> list:
    """`log show` for the app's OSLog lines since `start`. `--start` takes
    an absolute local time, which works for both a relative and an ISO
    --since (`--last` takes only m/h/d durations)."""
    return [
        "log", "show", "--style", "compact", "--info", "--debug",
        "--start", start.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
        "--predicate", f'subsystem == "{APP_LOG_SUBSYSTEM}"',
    ]


def _read_app_log_lines(start: datetime, run) -> list:
    """[(utc datetime, rendered line)] from `log show`, or [] with a
    one-line warning on stderr if it is missing or fails."""
    argv = _app_log_show_argv(start)
    try:
        result = run(argv, capture_output=True, text=True, timeout=APP_LOG_TIMEOUT_SECS)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"warning: could not read app logs ({type(exc).__name__}: {exc}); "
              "showing agentboard.log only", file=sys.stderr)
        return []
    rc = _returncode(result)
    if rc not in (None, 0):
        detail = _first_line(_stderr_text(result), 200) or f"exit {rc}"
        print(f"warning: `log show` failed ({detail}); showing agentboard.log only",
              file=sys.stderr)
        return []
    entries = []
    for raw in _stdout_text(result).splitlines():
        match = _APP_LINE_RE.match(raw)
        if not match:
            continue  # header row, or a continuation without a timestamp
        try:
            local = datetime.fromisoformat(match.group(1))
        except ValueError:
            continue
        ts = local.astimezone().astimezone(timezone.utc)
        entries.append((ts, f"{_format_utc(ts)} APP {match.group(2)}"))
    return entries


def cmd_logs(args, run=subprocess.run, now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = None
    if args.since:
        try:
            cutoff = _parse_since(args.since, now)
        except ValueError:
            print(
                f"error: --since must be <n>s, <n>m, <n>h, <n>d or an ISO-8601 time, got {args.since!r}",
                file=sys.stderr,
            )
            return 2

    lines = _read_log_lines(db.home_dir())
    stamped = []
    previous = None
    for line in lines:
        ts = _log_line_timestamp(line)
        if cutoff is not None and ts is not None and ts < cutoff:
            previous = ts
            continue
        if args.grep and args.grep not in line:
            previous = ts or previous
            continue
        stamped.append((ts or previous, line))
        previous = ts or previous

    limit = args.lines if args.lines is not None else (None if args.since else DEFAULT_LOG_LINES)
    if limit is not None:
        stamped = stamped[-limit:] if limit > 0 else []

    output = stamped
    if args.app:
        start = cutoff
        if start is None:
            known = [ts for ts, _ in stamped if ts is not None]
            start = min(known) if known else now - APP_LOG_DEFAULT_WINDOW
        app_entries = [
            entry for entry in _read_app_log_lines(start, run)
            if not args.grep or args.grep in entry[1]
        ]
        floor = datetime.min.replace(tzinfo=timezone.utc)
        output = sorted(stamped + app_entries, key=lambda entry: entry[0] or floor)

    text = "".join(f"{line}\n" for _, line in output)
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except BrokenPipeError:
        # `agentboard logs | head`: stop quietly instead of a traceback.
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except (OSError, ValueError, AttributeError):
            pass
    return 0


# -- argparse wiring --------------------------------------------------------------

def _non_negative_int(value):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {value!r}") from None
    if not 0 <= number < 2 ** 63:
        raise argparse.ArgumentTypeError(f"must be 0 or more and below 2**63: {value!r}")
    return number


# `agentboard --version`: the author, copyright and licence as in the app's About window
# (AboutInfo.swift); core/tests/test_about.py keeps the two in step.
VERSION_TEXT = f"""\
AgentBoard {__version__}
Created by Adam Phelps
Copyright 2026 AMP Works, LLC
Licensed under the Apache License, Version 2.0
https://www.apache.org/licenses/LICENSE-2.0"""


def build_parser():
    # allow_abbrev=False on the parser and every subparser (add_parser does
    # not inherit it): an abbreviated flag (`--not` for `--note`) would
    # otherwise be accepted and slip past diag.redact's exact-flag match.
    # The raw formatter keeps VERSION_TEXT's line breaks.
    parser = argparse.ArgumentParser(prog="agentboard", allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=VERSION_TEXT)
    sub = parser.add_subparsers(
        dest="command", required=True,
        parser_class=functools.partial(argparse.ArgumentParser, allow_abbrev=False),
    )

    p = sub.add_parser("hook")
    p.add_argument("--tool", choices=["claude", "codex"], required=True)
    p.set_defaults(func=cmd_hook)

    p = sub.add_parser("snapshot")
    p.add_argument("--json", action="store_true")
    p.add_argument("--all", action="store_true")
    p.set_defaults(func=cmd_snapshot)

    p = sub.add_parser("mark")
    p.add_argument("tool", choices=["claude", "codex"])
    p.add_argument("session_id")
    p.add_argument("action", choices=["done", "open", "snooze"])
    p.add_argument("--hours", type=float, default=None)
    p.add_argument("--note", default=None)
    p.add_argument("--machine", default=None, help="the paired Mac the session runs on")
    p.set_defaults(func=cmd_mark)

    p = sub.add_parser("backfill")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--session", default=None, help="TOOL:ID -- re-parse just this one session")
    p.add_argument("--transcript", default=None, help="transcript/rollout path (with --session)")
    p.set_defaults(func=cmd_backfill)

    p = sub.add_parser("refresh-links")
    p.set_defaults(func=cmd_refresh_links)

    p = sub.add_parser("link")
    p.add_argument("--kind", choices=["pr", "ticket", "url"], required=True)
    p.add_argument("--ref", required=True)
    p.add_argument("--url", default=None)
    p.add_argument("--state", choices=["OPEN", "MERGED", "CLOSED", "DONE"], default=None)
    p.add_argument("--title", default=None)
    p.add_argument("--branch", default=None,
                   help="the PR's head branch (default: the session's current branch)")
    p.add_argument("--session", default=None, help="TOOL:ID, auto-resolved if omitted")
    p.set_defaults(func=cmd_link)

    p = sub.add_parser("status", help="set a session's status text, model or context size")
    p.add_argument("--text", default=None, help="current-activity label shown as the row's title")
    p.add_argument("--ttl", type=float, default=None, help="minutes until the --text status expires (needs --text)")
    p.add_argument("--model", default=None,
                   help="the model the session runs (any id; shown on its row)")
    p.add_argument("--context-tokens", dest="context_tokens", type=_non_negative_int,
                   default=None, help="the session's current context size in tokens")
    p.add_argument("--session", default=None, help="TOOL:ID, auto-resolved if omitted")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("title", help="name a session (a title you set yourself is kept)")
    p.add_argument("--text", required=True)
    p.add_argument("--session", default=None, help="TOOL:ID, auto-resolved if omitted")
    p.set_defaults(func=cmd_title)

    p = sub.add_parser("note", help="add a retained note to a session")
    p.add_argument("--kind", choices=list(notes_mod.KINDS), required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--session", default=None, help="TOOL:ID, auto-resolved if omitted")
    p.set_defaults(func=cmd_note)

    p = sub.add_parser("notes", help="list, dismiss or rebuild retained notes")
    p.add_argument("--session", default=None, help="TOOL:ID: only this session's notes")
    p.add_argument("--all", action="store_true", help="include dismissed notes")
    p.add_argument("--kind", nargs="+", choices=list(notes_mod.KINDS), default=None,
                   help="only notes of these kinds (a listing or --dismiss-all)")
    p.add_argument("--json", action="store_true")
    action = p.add_mutually_exclusive_group()
    action.add_argument("--dismiss", nargs="+", type=int, metavar="ID", default=None)
    action.add_argument("--dismiss-all", action="store_true",
                        help="dismiss every open note (only --session's with --session, "
                             "only --kind's with --kind)")
    action.add_argument("--rebuild", action="store_true",
                        help="classify recorded Stop events the hook has not seen")
    p.add_argument("--days", type=int, default=None,
                   help="with --rebuild: only the last N days (older events are then marked "
                        "replayed; use --reset to revisit them)")
    p.add_argument("--reset", action="store_true",
                   help="with --rebuild: drop open stop/backfill notes and replay every event")
    p.set_defaults(func=cmd_notes)

    p = sub.add_parser("denials", help="list or dismiss recorded permission denials")
    p.add_argument("--session", default=None, help="TOOL:ID: only this session's denials")
    p.add_argument("--all", action="store_true", help="include dismissed denials")
    p.add_argument("--json", action="store_true")
    action = p.add_mutually_exclusive_group()
    action.add_argument("--dismiss", nargs="+", type=int, metavar="ID", default=None,
                        help="dismiss these denials")
    action.add_argument("--dismiss-all", action="store_true",
                        help="dismiss every open denial (only --session's with --session)")
    p.set_defaults(func=cmd_denials)

    p = sub.add_parser("install-hooks")
    p.add_argument("--claude", action="store_true")
    p.add_argument("--codex", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument(
        "--bin-path", default=None,
        help="override the path baked into the hook command (install.sh --dry-run previews)",
    )
    p.set_defaults(func=cmd_install_hooks)

    p = sub.add_parser("uninstall-hooks")
    p.add_argument("--claude", action="store_true")
    p.add_argument("--codex", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_uninstall_hooks)

    p = sub.add_parser("enable-codex-hooks")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_enable_codex_hooks)

    p = sub.add_parser("focus")
    p.add_argument("tool", choices=["claude", "codex"])
    p.add_argument("session_id")
    p.add_argument("--machine", default=None, help="the paired Mac the session runs on")
    p.add_argument("--via", choices=["screen", "browser"], default=None,
                   help="with --machine: always open Screen Sharing, or the Remote Control "
                        "link in the browser, instead of the automatic order")
    p.set_defaults(func=cmd_focus)

    p = sub.add_parser("resume")
    p.add_argument("tool", choices=["claude", "codex"])
    p.add_argument("session_id")
    p.add_argument("--print", action="store_true")
    p.add_argument("--machine", default=None, help="the paired Mac the session runs on")
    p.set_defaults(func=cmd_resume)

    p = sub.add_parser("peer-open", help="ssh to a paired Mac's session (runs in a terminal window)")
    p.add_argument("--machine", required=True)
    p.add_argument("--verb", choices=["attach", "resume"], required=True)
    p.add_argument("tool", choices=["claude", "codex"])
    p.add_argument("session_id")
    p.set_defaults(func=cmd_peer_open)

    p = sub.add_parser("map-codex")
    p.add_argument("--session", required=True)
    p.add_argument("--cwd", required=True)
    p.add_argument("--at", default=None)
    p.set_defaults(func=cmd_map_codex)

    p = sub.add_parser("prune")
    p.add_argument("--days", type=int, default=None,
                   help="delete sessions idle this long (config prune_days, default 90; 0 never)")
    p.add_argument("--compact-days", type=int, default=None,
                   help="delete tool-use events older than this (config compact_days, default 7; "
                        "0 never)")
    p.add_argument("--dry-run", action="store_true", help="print the counts, change nothing")
    p.add_argument("--auto", action="store_true",
                   help="run only if the last auto run was 24 h ago or more")
    p.add_argument("--vacuum", action="store_true", help="VACUUM the database afterwards")
    p.set_defaults(func=cmd_prune)

    p = sub.add_parser("paths")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_paths)

    p = sub.add_parser("peers", help="pair, list and configure the other Macs this board syncs with")
    peers_sub = p.add_subparsers(
        dest="peers_command", required=True,
        parser_class=functools.partial(argparse.ArgumentParser, allow_abbrev=False),
    )
    q = peers_sub.add_parser("list")
    q.add_argument("--json", action="store_true")
    q = peers_sub.add_parser("add")
    q.add_argument("--code", required=True, help="the other Mac's pairing code")
    q.add_argument("--host", default=None, help="reach the peer by this name instead")
    q.add_argument("--name", default=None,
                   help="show the peer under this name (its alias, unless it is the code's name)")
    q.add_argument("--allow-open", dest="allow_open", choices=["on", "off"], default=None,
                   help="whether the peer may open sessions on this Mac (default: on for a "
                        "new Mac, unchanged when pairing again)")
    q.add_argument("--dry-run", action="store_true", help="only parse the code and print it")
    q = peers_sub.add_parser("remove")
    q.add_argument("--id", default=None)
    q.add_argument("--all", action="store_true")
    q.add_argument("--dry-run", action="store_true")
    q = peers_sub.add_parser("set")
    q.add_argument("--id", required=True)
    q.add_argument("--host", default=None)
    q.add_argument("--name", default=None,
                   help="the name shown until the peer's first sync tells its own")
    alias = q.add_mutually_exclusive_group()
    alias.add_argument("--alias", default=None,
                       help="show the peer under this name on this Mac only; sync never changes it")
    alias.add_argument("--clear-alias", dest="clear_alias", action="store_true",
                       help="show the peer's own name again")
    q.add_argument("--allow-open", dest="allow_open", choices=["on", "off"], default=None)
    q.add_argument("--dismiss-address", dest="dismiss_address", default=None,
                   help="stop suggesting this address the peer advertises")
    q = peers_sub.add_parser("set-self")
    q.add_argument("--name", default=None, help="this Mac's name on other boards")
    q.add_argument("--share", choices=["full", "titles", "state"], default=None)
    group = q.add_mutually_exclusive_group()
    group.add_argument("--address", default=None,
                       help="the address other Macs reach this one at (put in its pairing code)")
    group.add_argument("--auto-address", dest="auto_address", action="store_true",
                       help="choose that address automatically again")
    p.set_defaults(func=cmd_peers)

    p = sub.add_parser("peer-sync", help="keep pulling every paired Mac's sessions over ssh")
    p.add_argument("--once", action="store_true", help="stop after the first update from each peer")
    p.set_defaults(func=cmd_peer_sync)

    p = sub.add_parser("peer-gate", help="the forced command a paired Mac's key runs (reads SSH_ORIGINAL_COMMAND)")
    p.add_argument("peer_id")
    # No metavar: peers.gate_takes_pq looks for `{pq}` in this command's --help.
    p.add_argument("via", nargs="?", choices=("pq",),
                   help="written by AgentBoard on the line of a post-quantum key")
    p.set_defaults(func=cmd_peer_gate)

    p = sub.add_parser("logs", help="print the diagnostic log (agentboard.log.1 + agentboard.log)")
    p.add_argument("--since", default=None, help="<n>s|m|h|d, or an ISO-8601 time")
    p.add_argument("--grep", default=None, help="plain substring filter")
    p.add_argument("--lines", "-n", type=int, default=None,
                   help=f"show only the last N matching lines (default {DEFAULT_LOG_LINES} without --since)")
    p.add_argument("--app", action="store_true",
                   help="also merge the app's OSLog lines from `log show`")
    p.set_defaults(func=cmd_logs)

    return parser


# Subcommands the app calls every few seconds (or that only read state):
# their start/end lines are debug, so a quiet `info` log isn't one line per
# poll. A failure or a slow run (SLOW_QUIET_MS) is still logged at info.
# peer-gate and peer-sync are long-running or once per ssh connection and
# log their own lines.
QUIET_COMMANDS = {"snapshot", "paths", "hook", "logs", "peer-gate", "peer-sync"}
SLOW_QUIET_MS = 1000
# The polled subset: a slow run of one of these is worth an info line.
SLOW_WATCHED_COMMANDS = {"snapshot", "paths", "hook"}


def _hook_spawned(command, args):
    """The children hook.py spawns once per assistant turn or Codex prompt
    (`backfill --session`, `map-codex`): routine successes stay at debug,
    like the polled commands, so `info` keeps meaning real problems."""
    return command == "map-codex" or (command == "backfill" and bool(getattr(args, "session", None)))


def main(argv=None):
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(raw_argv)
    command = args.command
    spawned = _hook_spawned(command, args)
    quiet = command in QUIET_COMMANDS or spawned
    # `logs` stays side-effect free on success: neither a start line (which
    # would be the last line it prints at debug level) nor an end line, so
    # repeated `logs` runs while debugging do not fill the file with their
    # own footprints. A failing `logs` still records its end line.
    self_silent = command == "logs"
    if not self_silent:
        diag.debug("cli", "start", cmd=command, argv=diag.redact(raw_argv))
    started = time.monotonic()
    try:
        rc = args.func(args)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        if not (self_silent and code == 0):
            diag.log("debug" if quiet and code == 0 else "info", "cli", "end",
                     cmd=command, exit=code, ms=diag.ms_since(started))
        raise
    except BaseException as exc:
        diag.error("cli", "error", cmd=command, exc=type(exc).__name__,
                   msg=str(exc), ms=diag.ms_since(started))
        raise
    elapsed = diag.ms_since(started)
    exit_code = rc if isinstance(rc, int) else (0 if rc is None else 1)
    level = "info"
    slow = (
        (command in SLOW_WATCHED_COMMANDS or spawned)
        and elapsed is not None and elapsed > SLOW_QUIET_MS
    )
    if quiet and exit_code == 0 and not slow:
        level = "debug"
    if not (self_silent and exit_code == 0):
        diag.log(level, "cli", "end", cmd=command, exit=exit_code, ms=elapsed)
    return rc


if __name__ == "__main__":
    sys.exit(main())
