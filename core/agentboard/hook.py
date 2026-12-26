# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""Hook entrypoint: records Claude Code / Codex lifecycle events.

Contract: read a JSON payload from stdin, print nothing to stdout, always
exit 0, and never let an exception escape to the caller.
"""

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import db

MAX_TEXT_CHARS = 4000
MAX_LOG_BYTES = 1024 * 1024
GIT_TIMEOUT_SECS = 1
PS_TIMEOUT_SECS = 1
AGENT_PID_WALK_LIMIT = 5

# Events after which a session's todos_open may have just become stale
# (TaskCreate/TaskUpdate deltas need the whole transcript to resolve
# correctly) -- worth a detached single-session re-parse so auto-done
# doesn't have to wait for the next full `agentboard backfill`.
REPARSE_TRIGGER_EVENTS = {"Stop", "SessionEnd"}
REPARSE_GUARD_SECONDS = 5

# Codex events worth a detached codexmap.py mapping attempt (see
# spawn_codex_map) -- re-run on every UserPromptSubmit too, since `codex
# resume` inside an existing TUI switches which session its pid/tty belongs
# to, not just at SessionStart.
CODEX_MAP_TRIGGER_EVENTS = {"SessionStart", "UserPromptSubmit"}

# Parent events after which the session's git branch is re-read: the turn
# boundaries. Stop and SessionEnd matter because a branch created mid-turn
# (a PR opened from a fresh feature branch) must be seen once the session
# goes idle or exits, or a merged PR on the old branch would still retire it.
# CwdChanged (a `cd` or EnterWorktree in the main conversation) moves the
# session to another directory, so its branch is read again at once.
BRANCH_REFRESH_EVENTS = {"SessionStart", "UserPromptSubmit", "Stop", "SessionEnd", "CwdChanged"}

# Event names that represent in-progress activity (not needing the user,
# not a finished turn).
ACTIVITY_EVENTS = {
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "SubagentStart",
    "SubagentStop",
    "PreCompact",
    "PostCompact",
    "CwdChanged",
    # The user answered an MCP server's question: the tool call goes on.
    "ElicitationResult",
    # Auto mode denied a tool call and Claude carries on (repeated denials
    # pause auto mode with a PermissionRequest, which is needs_you).
    "PermissionDenied",
}

# Event names whose own occurrence signals "running", even when tagged
# with an agent_id (i.e. fired by a subagent) -- unless the session's turn
# is already over (see FINISHED_TURN_EVENTS).
SUBAGENT_MARKER_EVENTS = {"SubagentStart", "SubagentStop"}

NEEDS_YOU_NOTIFICATION_TYPES = {
    "permission_prompt",
    "elicitation_dialog",
    "elicitation_url_dialog",
    "agent_needs_input",
    # A usage-limit pause (Claude Code >= 2.1.234): the limit reset while
    # the Mac slept and the wait needs Enter, or auto-resume is off.
    "quota_auto_resume_stale",
    "quota_auto_resume_disabled",
}

# The dialog notifications that follow an MCP server's Elicitation. While
# the row's last_event is that Elicitation (which names the server), the
# notification is recorded but keeps the state. elicitation_complete and
# elicitation_response are in no set: recorded, irrelevant.
ELICITATION_DIALOG_TYPES = {"elicitation_dialog", "elicitation_url_dialog"}

# The waiting_reason for a needs_you notification that carries no message.
NOTIFICATION_FALLBACK_REASONS = {
    "quota_auto_resume_stale": "Usage limit reset while asleep: press Enter to resume",
    "quota_auto_resume_disabled": "Paused at a usage limit; auto-resume is off",
}

# Notification types that mean the session is working again (a usage-limit
# pause that auto-resumed): activity, not a finished turn.
RESUME_NOTIFICATION_TYPES = {"quota_auto_resume_fired"}

# Notification types that are allowed to change last_event/waiting_reason.
# Anything else (agent_completed, auth_success, ...) is recorded in the
# events log but must not disturb the session's cached state.
RELEVANT_NOTIFICATION_TYPES = (
    NEEDS_YOU_NOTIFICATION_TYPES | RESUME_NOTIFICATION_TYPES | {"idle_prompt"}
)

# PreToolUse tool names that mean the agent is blocked on the user, mapped
# to the waiting_reason shown for them. Add more here as they come up.
NEEDS_YOU_TOOL_REASONS = {
    "AskUserQuestion": "question",
    "ExitPlanMode": "plan approval",
}

# Synthetic last_event value used when a PreToolUse call in
# NEEDS_YOU_TOOL_REASONS means the agent is waiting on the user. Never a
# real hook_event_name, so it can't collide with one.
NEEDS_YOU_TOOL_SENTINEL = "NeedsYouToolUse"

# A session's last_event values that mean its turn is over: it stopped, was
# interrupted, went idle or is waiting on the user. A Notification only
# ever becomes last_event when it is relevant (see
# _notification_is_relevant); of those only a RESUME_NOTIFICATION_TYPES one
# is not a finished turn (see _row_turn_finished). The
# needs_you members match reconcile.NEEDS_YOU_EVENTS (reconcile imports
# from here, not the reverse). A subagent-tagged SubagentStart/SubagentStop
# (a background agent finishing after the turn) never overwrites these, and
# whenever the hook keeps one of them it also keeps last_event_at, the time
# the turn ended.
FINISHED_TURN_EVENTS = {
    "Stop", "Interrupt", "Notification",
    "PermissionRequest", "StopFailure", NEEDS_YOU_TOOL_SENTINEL,
    "Elicitation",
}

# Events install-hooks registers with `"async": true`, per tool (cli.py's
# CLAUDE_ASYNC_EVENTS/CODEX_ASYNC_EVENTS read these, so the install side
# and the stale guard below can't drift). Only the high-frequency mid-turn
# events: an event that any query orders or picks by events.id (ORDER BY
# id, MAX(id), id < ?) must stay synchronous, since only a synchronous hook
# commits in firing order. Today those readers (links, notes.rebuild,
# titles.build_context) read only UserPromptSubmit, Stop, StopFailure,
# Interrupt and SessionEnd. Codex has no PostToolUseFailure.
ASYNC_EVENTS = {
    "claude": frozenset({"PreToolUse", "PostToolUse", "PostToolUseFailure",
                         "SubagentStart", "SubagentStop"}),
    "codex": frozenset({"PreToolUse", "PostToolUse", "SubagentStart", "SubagentStop"}),
}

# Settled last_event values an async event stamped before them must not
# replace: a finished turn, a needs-you state or an ended session. One
# activity event replacing another is never visibly wrong, so the stale
# guard protects only these.
STALE_GUARDED_EVENTS = FINISHED_TURN_EVENTS | {"SessionEnd"}

# A stale SubagentStop stamped less than this before the row's
# last_event_at still performs the background-subagent decrement; every
# other stale effect (state, todos, model, permission_mode) stays skipped.
# A background subagent that finishes within the ~5-7 ms start-stamp
# jitter after the parent Stop was listed in that Stop's background_tasks,
# but its SubagentStop can be stamped before the Stop. Without the
# decrement the finished row stays Running ("waiting on 1 background
# task") until the next Stop. The trade-off: a SubagentStop that really
# fired up to this long before the Stop and committed after it (a stall)
# was already left out of the Stop's count, so if another background
# subagent is still listed, the decrement under-counts it and the row can
# read as finished while that one runs. Under-counting shows "done" early;
# skipping the decrement sticks on Running, so the margin favors the
# former. Beyond it a stale SubagentStop stays fully stale.
STALE_JITTER_SECS = 1.0

# The needs-you last_event values (plus a Notification whose type is in
# NEEDS_YOU_NOTIFICATION_TYPES) that a parent async PreToolUse stamped less
# than NEEDS_YOU_PRECEDENCE_SECS after them does not replace: an async
# PreToolUse and its own synchronous PermissionRequest fire ~9 ms apart,
# inside the start-stamp jitter. A subset of reconcile.NEEDS_YOU_EVENTS
# (not imported: reconcile imports from here); StopFailure is a turn end,
# not a tool-adjacent prompt, so it is not in here.
NEEDS_YOU_PRECEDENCE_EVENTS = {"PermissionRequest", NEEDS_YOU_TOOL_SENTINEL, "Elicitation"}
NEEDS_YOU_PRECEDENCE_SECS = 1.0

# Compaction events. A parent one is activity mid-turn, but a /compact
# typed at an idle prompt (Stop -> PreCompact -> PostCompact ->
# SessionStart compact) must not erase the finished turn, so when the row's
# last_event is in FINISHED_TURN_EVENTS the hook keeps it (see
# process_payload).
COMPACTION_EVENTS = {"PreCompact", "PostCompact"}

# Parent events that are activity mid-turn but, after a finished turn, must
# not erase it: a /compact, an idle compaction or a `!cd` typed at an idle
# prompt. The kept turn keeps its waiting_reason and last_event_at.
KEEP_AFTER_TURN_EVENTS = COMPACTION_EVENTS | {"CwdChanged"}

# Parent events that never change a session's last_event: a model switch
# (/model, an automatic fallback, opusplan, the restore on resume) is
# neither a turn boundary nor the model working. Mid-turn it still
# refreshes last_event_at, like any kept activity event.
STATE_NEUTRAL_EVENTS = {"PostModelSwitch"}

# SessionStart sources that continue the same conversation rather than
# start a new one: they never change a session's state (resume only while
# the session has not ended; see process_payload).
SESSION_START_KEEP_SOURCES = {"compact", "resume"}

# Background task statuses (Stop's background_tasks[].status) that mean the
# task is no longer in flight. The docs describe status only as "Current
# task status" and list no values, so this set is defensive and an unknown
# status counts as in flight.
TERMINAL_TASK_STATUSES = {"completed", "failed", "killed", "stopped", "cancelled"}

# Stored per cron: its prompt with whitespace collapsed, cut to this many
# characters, and at most CRON_PROMPTS_MAX of them.
CRON_PROMPT_CHARS = 200
CRON_PROMPTS_MAX = 20

# Slash commands handled entirely client-side (change CLI state, no model
# turn, no response). Submitting one of these is not a real prompt.
LOCAL_ONLY_COMMANDS = {"model", "clear", "config", "mcp", "effort", "compact", "plan"}

# Plain text that just ends the session -- not a real prompt either.
EXIT_COMMANDS = {"exit", "quit", "/exit", "/quit"}

_COMMAND_NAME_RE = re.compile(r"<command-name>/(?P<name>[^<]+)</command-name>")
_COMMAND_ARGS_RE = re.compile(r"<command-args>(?P<args>.*?)</command-args>", re.DOTALL)


def _command_prompt(text):
    """A raw prompt's command form: "/name args" for a <command-name>
    invocation (args stripped, "" when absent), else the text unchanged,
    plus the bare command name (None when it is not a command)."""
    match = _COMMAND_NAME_RE.search(text)
    if not match:
        return text, None, ""
    name = match.group("name").strip()
    args_match = _COMMAND_ARGS_RE.search(text)
    args = args_match.group("args").strip() if args_match else ""
    return f"/{name} {args}".strip(), name, args


def clean_prompt_text(text):
    """Resolve raw prompt/content text to the real prompt.

    Skill/command invocations (<command-name>/foo</command-name><command-args>ARGS</command-args>)
    resolve to "/foo ARGS". A local-only prompt (is_local_only_prompt: a
    command with no model turn, or a bare exit/quit) is not a prompt at all
    and resolves to None; `/plan ARGS` starts a turn and resolves to
    "/plan ARGS". Anything else passes through unchanged.
    """
    if text is None or is_local_only_prompt(text):
        return None
    return _command_prompt(text)[0]


def is_local_only_prompt(text) -> bool:
    """True for a raw prompt that is a local-only command with no model
    turn: a bare exit/quit, or a <command-name> in LOCAL_ONLY_COMMANDS. A
    `/plan` with non-empty <command-args> is not one: it enters plan mode
    and submits its args as a prompt, so it starts a turn. clean_prompt_text
    maps exactly these prompts to None."""
    if not isinstance(text, str):
        return False
    resolved, name, args = _command_prompt(text)
    if name in LOCAL_ONLY_COMMANDS:
        return not (name == "plan" and args)
    return resolved.strip().lower() in EXIT_COMMANDS


def normalize_branch(branch):
    """HEAD means detached (or a transcript's own placeholder): no branch."""
    if not branch or branch == "HEAD":
        return None
    return branch


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _iso_from_epoch(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse_iso(value):
    """A stored timestamp as an aware datetime, or None. Always compare
    these, never the strings: backfill-origin values can carry millisecond
    precision, and "...00.123Z" > "...00.123456Z" as strings."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _later_iso(stored, own):
    """Whichever of two timestamp strings is later (own when stored is
    missing or unparseable), so last_event_at/updated_at never move
    backwards when events commit out of order."""
    stored_at = _parse_iso(stored)
    own_at = _parse_iso(own)
    if stored_at is None or own_at is None:
        return own
    return stored if stored_at > own_at else own


def _truncate(text):
    if text is None:
        return None
    text = str(text)
    if len(text) > MAX_TEXT_CHARS:
        return text[:MAX_TEXT_CHARS]
    return text


def _diag(level: str, name: str, /, **fields) -> None:
    """Write a `hook.<event>` line to agentboard.log. diag is imported here,
    lazily, never at module top, so the shim's hook fast path keeps its
    import graph; like everything else in a hook, this never raises."""
    try:
        from . import diag

        diag.log(level, "hook", name, **fields)
    except Exception:
        pass


def _log_error(message: str) -> None:
    try:
        home = db.home_dir()
        home.mkdir(parents=True, exist_ok=True)
        path = home / "hook-errors.log"
        line = f"{_now_iso()} {message}\n".encode("utf-8", "replace")
        data = b""
        if path.exists():
            data = path.read_bytes()
        data += line
        if len(data) > MAX_LOG_BYTES:
            data = data[-MAX_LOG_BYTES:]
        path.write_bytes(data)
    except Exception:
        pass


def _ps_lookup(pid: int):
    """Return (ppid, tty, comm) for pid via a single-pid `ps` call, or None."""
    try:
        out = subprocess.run(
            ["ps", "-o", "ppid=,tty=,comm=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=PS_TIMEOUT_SECS,
        )
    except Exception:
        return None
    line = out.stdout.strip()
    if not line:
        return None
    parts = line.split(None, 2)
    if len(parts) < 3:
        return None
    try:
        ppid = int(parts[0])
    except ValueError:
        return None
    return ppid, parts[1], parts[2]


def _clean_tty(tty):
    """ps reports "??" (and sometimes "") for no controlling terminal."""
    if not tty or tty == "??":
        return None
    return tty


_TMUX_PANE_RE = re.compile(r"%[0-9]+")
_ENTRYPOINT_RE = re.compile(r"[A-Za-z0-9._-]{1,40}")


def _entrypoint(tool: str) -> str | None:
    """Return how this Claude Code session was started, from its environment.

    Claude Code exports $CLAUDE_CODE_ENTRYPOINT to its hooks: `cli` in a
    terminal, `claude-desktop` when the Claude desktop app runs it, `sdk-cli`
    for SDK runs. Only Claude sessions record it (a Codex run started from a
    Claude Code shell inherits the variable but is not that entrypoint), and
    anything that is not a short plain token is ignored.
    """
    if tool != "claude":
        return None
    return clean_entrypoint(os.environ.get("CLAUDE_CODE_ENTRYPOINT"))


def clean_entrypoint(value) -> str | None:
    """`value` stripped when it is a short plain token (cli, claude-desktop,
    sdk-cli, ...), else None. Shared with backfill's transcript parse."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if _ENTRYPOINT_RE.fullmatch(value) else None


def _tmux_identity(environ=None):
    """Return (socket_path, pane_id) for a session inside tmux, else (None, None).

    $TMUX is "<socket>,<server-pid>,<session-index>" and $TMUX_PANE is "%N".
    The socket path can itself hold commas, so the last two fields are split
    off from the right. Anything malformed reads as "not in tmux": a pane id
    that doesn't parse would only send `focus` to the wrong place.
    """
    env = os.environ if environ is None else environ
    raw = env.get("TMUX") or ""
    pane = env.get("TMUX_PANE") or ""
    parts = raw.rsplit(",", 2)
    if len(parts) != 3:
        return None, None
    socket_path, server_pid, session_idx = parts
    if (
        not socket_path.startswith("/")
        or not server_pid.isdigit()
        or not session_idx.isdigit()
        or "\n" in socket_path
        or not _TMUX_PANE_RE.fullmatch(pane)
    ):
        return None, None
    return socket_path, pane


def is_untrusted_daemon(ppid, tty) -> bool:
    """True for a long-lived shared daemon rather than a per-session client.

    Codex 0.160+ spawns hooks from its shared app-server-daemon (ppid 1,
    no controlling terminal), which every session's hooks descend from --
    useless, and actively misleading, as a session-specific pid/liveness/
    terminal signal. The check is intentionally general (not Codex-named)
    since the same reparented-daemon shape could show up anywhere.
    """
    return ppid == 1 and _clean_tty(tty) is None


def is_untrusted_daemon_pid(pid) -> bool:
    """Like is_untrusted_daemon, but looked up fresh for an already-known pid."""
    if pid is None:
        return False
    entry = _ps_lookup(pid)
    if entry is None:
        return False
    ppid, tty, _comm = entry
    return is_untrusted_daemon(ppid, tty)


def _find_agent_pid(start_pid: int):
    """Walk up the process tree (<=5 levels) for a claude/codex process.

    Returns (pid, tty, is_daemon). pid is None if no claude/codex ancestor
    is found (never falls back to start_pid -- that's the hook's own
    short-lived shell wrapper, not the agent, and reads as dead almost
    immediately), OR if the matched ancestor is a shared daemon rather
    than a real per-session client (see is_untrusted_daemon) -- in that
    case is_daemon is True and tty is also suppressed, since both the pid
    and the hook's inherited terminal env belong to the daemon, not this
    session. tty is otherwise the resolved agent process's own tty when
    there is one; the first hop (which usually shares the hook's
    controlling terminal) is only a fallback -- hooks may be spawned
    detached (setsid), in which case the hook's own immediate parent has
    no controlling terminal even though the agent further up does.
    """
    pid = start_pid
    first_hop_tty = None
    for level in range(AGENT_PID_WALK_LIMIT):
        entry = _ps_lookup(pid)
        if entry is None:
            break
        ppid, hop_tty, comm = entry
        hop_tty = _clean_tty(hop_tty)
        if level == 0:
            first_hop_tty = hop_tty
        lowered = comm.lower()
        if "claude" in lowered or "codex" in lowered:
            if is_untrusted_daemon(ppid, hop_tty):
                return None, None, True
            return pid, hop_tty or first_hop_tty, False
        if ppid == pid or ppid <= 1:
            break
        pid = ppid
    return None, first_hop_tty, False


HEAD_REF_PREFIX = "ref: refs/heads/"
GIT_HEAD_MAX_BYTES = 4096


def _head_file_branch(cwd: str):
    """Read the branch straight from the repository's HEAD file, the way
    `git branch --show-current` resolves it, without starting a process
    (git costs tens of ms per call, the hook's whole budget). Returns
    (True, branch-or-None) when a HEAD was found and understood (None:
    detached), else (False, None) so the caller falls back to git: no
    `.git` found, a `.git` file that isn't `gitdir: ...`, or a HEAD in a
    form this does not know (e.g. reftable's placeholder)."""
    try:
        directory = Path(cwd)
        for candidate in (directory, *directory.parents):
            dot_git = candidate / ".git"
            if dot_git.is_dir():
                git_dir = dot_git
            elif dot_git.is_file():
                text = dot_git.read_text(errors="replace")[:GIT_HEAD_MAX_BYTES].strip()
                if not text.startswith("gitdir:"):
                    return False, None
                git_dir = Path(text[len("gitdir:"):].strip())
                if not git_dir.is_absolute():
                    git_dir = candidate / git_dir
            else:
                continue
            with open(git_dir / "HEAD", encoding="utf-8", errors="replace") as fh:
                head = fh.read(GIT_HEAD_MAX_BYTES).strip()
            if head.startswith(HEAD_REF_PREFIX):
                name = head[len(HEAD_REF_PREFIX):].strip()
                if not name or name == ".invalid":
                    return False, None
                return True, normalize_branch(name)
            if re.fullmatch(r"[0-9a-f]{40}([0-9a-f]{24})?", head):
                return True, None
            return False, None
    except (OSError, ValueError):
        return False, None
    return False, None


def _git_branch(cwd: str):
    if not cwd:
        return None
    found, branch = _head_file_branch(cwd)
    if found:
        return branch
    try:
        out = subprocess.run(
            ["git", "-C", cwd, "branch", "--show-current"],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECS,
        )
    except Exception:
        return None
    if out.returncode != 0:
        return None
    return normalize_branch(out.stdout.strip())


def _stop_failure_text(payload: dict):
    """A StopFailure's message: the documented last_assistant_message (the
    API error string itself), else error_details, else the error type;
    the pre-documentation error_message/reason keys are last fallbacks."""
    for key in ("last_assistant_message", "error_details", "error", "error_message", "reason"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def failure_reason(error, text):
    """The waiting_reason of a StopFailure: "<error>: <first line of its
    text>", or whichever of the two exists. It is the first line of
    notes.failure_note_text, the text of the error note it records."""
    error = error.strip() if isinstance(error, str) else ""
    line = ""
    for candidate in (text if isinstance(text, str) else "").strip().splitlines():
        if candidate.strip():
            line = candidate.strip()
            break
    if error and line and line != error:
        return f"{error}: {line}"
    return error or line or None


ELICITATION_REASON_CHARS = 160


def elicitation_reason(server, message):
    """The waiting_reason of an MCP server's Elicitation: "<server>: <first
    non-empty line of its message>", either part alone when the other is
    missing, capped at ELICITATION_REASON_CHARS (like note headlines)."""
    server = server.strip() if isinstance(server, str) else ""
    line = ""
    for candidate in (message if isinstance(message, str) else "").splitlines():
        if candidate.strip():
            line = candidate.strip()
            break
    reason = f"{server}: {line}" if server and line else (server or line)
    return reason[:ELICITATION_REASON_CHARS] or None


def _extract_waiting_reason(event: str, payload: dict):
    if event == "PermissionRequest":
        return payload.get("tool_name")
    if event == "Notification":
        notification_type = payload.get("notification_type")
        if notification_type in RESUME_NOTIFICATION_TYPES:
            return None
        return (
            payload.get("message")
            or NOTIFICATION_FALLBACK_REASONS.get(notification_type)
            or notification_type
        )
    if event == "StopFailure":
        return failure_reason(payload.get("error"), _stop_failure_text(payload))
    if event == "Elicitation":
        return elicitation_reason(payload.get("mcp_server_name"), payload.get("message"))
    return None


def _extract_extra(payload: dict) -> dict:
    extra = {}
    for key in ("source", "model", "turn_id", "reason", "error_message", "error",
                "error_details", "context_tokens", "trigger", "old_cwd", "new_cwd",
                "mcp_server_name", "mode", "action", "mcp_server", "from_model", "to_model"):
        if key in payload:
            extra[key] = payload[key]
    return extra


def _valid_model(value):
    """A model name: a non-empty string, stripped; else None."""
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def _valid_context_tokens(value):
    """A context size: a non-bool int in sqlite's integer range, >= 0;
    else None."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 2 ** 63:
        return None
    return value


def _session_start_usage(payload: dict):
    """(model, context_tokens) from a hook payload, each None when absent
    or malformed. Claude Code sends `model` only on SessionStart (not after
    /clear or on recovery) and `context_tokens` only on a resume/fork
    SessionStart; Codex sends `model` on every hook event (codex-rs
    hooks/src/schema.rs), so a `/model` switch shows up at once. Claude's
    PostModelSwitch names the new model `to_model` (read in process_payload)."""
    return _valid_model(payload.get("model")), _valid_context_tokens(payload.get("context_tokens"))


def _permission_mode(payload: dict):
    """The payload's permission_mode (default, plan, acceptEdits, auto,
    dontAsk, bypassPermissions, or a newer one) when it is a non-empty
    string, else None."""
    mode = payload.get("permission_mode")
    if not isinstance(mode, str) or not mode.strip():
        return None
    return mode.strip()


def _background_info(payload: dict):
    """(count, types, cron_count, cron_prompts) from a Stop payload's
    background_tasks / session_crons arrays. A missing (or malformed) array
    gives None for its pair: older Claude Code sends neither. The count and
    types cover only tasks whose status is not terminal; types keep one
    label per task, duplicates included, so a finished subagent can remove
    exactly one."""
    count = types = cron_count = cron_prompts = None
    tasks = payload.get("background_tasks")
    if isinstance(tasks, list):
        types = []
        for task in tasks:
            if not isinstance(task, dict):
                continue
            status = str(task.get("status") or "").strip().lower()
            if status in TERMINAL_TASK_STATUSES:
                continue
            types.append(str(task.get("type") or "task"))
        count = len(types)
    crons = payload.get("session_crons")
    if isinstance(crons, list):
        cron_count = len(crons)
        cron_prompts = []
        for cron in crons:
            prompt = cron.get("prompt") if isinstance(cron, dict) else None
            if isinstance(prompt, str) and prompt.strip():
                cron_prompts.append(" ".join(prompt.split())[:CRON_PROMPT_CHARS])
            if len(cron_prompts) >= CRON_PROMPTS_MAX:
                break
    return count, types, cron_count, cron_prompts


def _notification_is_relevant(payload: dict) -> bool:
    return payload.get("notification_type") in RELEVANT_NOTIFICATION_TYPES


def _needs_you_tool_reason(event: str, tool_name):
    if event == "PreToolUse":
        return NEEDS_YOU_TOOL_REASONS.get(tool_name)
    return None


# Todo/task tools whose PostToolUse payload is self-contained enough to
# read a fresh open count directly from (no state to accumulate). The
# newer TaskUpdate/TaskStop tools only carry a single task's delta, not
# the whole list, so a live count from them isn't reliable here --
# backfill reconstructs the full picture from the transcript instead.
TODO_TOOL_NAMES = {"TodoWrite", "TaskCreate"}


def _todos_open_from_tool_use(tool_name, tool_input):
    if not isinstance(tool_input, dict):
        return None
    if tool_name == "TodoWrite":
        todos = tool_input.get("todos")
        if not isinstance(todos, list):
            return None
        return sum(1 for t in todos if isinstance(t, dict) and t.get("status") != "completed")
    if tool_name == "TaskCreate":
        tasks = tool_input.get("tasks")
        if isinstance(tasks, str):
            try:
                tasks = json.loads(tasks)
            except ValueError:
                return None
        if not isinstance(tasks, list):
            return None
        return len(tasks)
    return None


def _bin_path() -> Path:
    return Path(__file__).resolve().parent.parent / "bin" / "agentboard"


def _reparse_marker_path(tool, session_id):
    return db.home_dir() / "reparse-locks" / f"{tool}-{session_id}.marker"


def _recently_spawned_reparse(tool, session_id) -> bool:
    try:
        mtime = _reparse_marker_path(tool, session_id).stat().st_mtime
    except OSError:
        return False
    return (time.time() - mtime) < REPARSE_GUARD_SECONDS


def _mark_reparse_spawned(tool, session_id) -> None:
    path = _reparse_marker_path(tool, session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def _spawn_detached(argv) -> None:
    """Start argv in its own session with stdio dropped, never waited on.

    The only place the hook starts a child that outlives it: the tests
    replace this one function (tests/helpers.py), so no test leaves a real
    child running behind it.
    """
    subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def spawn_todos_reparse(tool, session_id, transcript_path) -> None:
    """Fire-and-forget single-session re-parse right after Stop/SessionEnd.

    Fully detached (own session, stdio dropped) and never waited on, so
    this can't slow the hook down; a marker file skips spawning again for
    the same session within REPARSE_GUARD_SECONDS, in case Stop and
    SessionEnd both fire close together.
    """
    if not transcript_path:
        return
    if _recently_spawned_reparse(tool, session_id):
        _diag("debug", "spawn", what="backfill", session=f"{tool}:{session_id}", outcome="guarded")
        return
    try:
        _spawn_detached([
            str(_bin_path()), "backfill",
            "--session", f"{tool}:{session_id}",
            "--transcript", str(transcript_path),
        ])
    except Exception as exc:
        _diag("warn", "spawn", what="backfill", session=f"{tool}:{session_id}",
              outcome="error", exc=type(exc).__name__, msg=str(exc))
        return
    _diag("debug", "spawn", what="backfill", session=f"{tool}:{session_id}", outcome="spawned")
    _mark_reparse_spawned(tool, session_id)


def spawn_codex_map(session_id, cwd, at) -> None:
    """Fire-and-forget: map this Codex session to its real TUI process.

    The hook itself has no reliable pid/tty for a daemon-origin Codex
    session (see is_untrusted_daemon) -- codexmap.py's ps/lsof-based match
    against the live process list is too slow to run inline, so it's
    spawned detached exactly like spawn_todos_reparse above.
    """
    if not cwd:
        return
    try:
        _spawn_detached([
            str(_bin_path()), "map-codex",
            "--session", session_id,
            "--cwd", cwd,
            "--at", at,
        ])
    except Exception as exc:
        _diag("warn", "spawn", what="map-codex", session=f"codex:{session_id}",
              outcome="error", exc=type(exc).__name__, msg=str(exc))
        return
    _diag("debug", "spawn", what="map-codex", session=f"codex:{session_id}", outcome="spawned")


def _last_parent_prompt(conn, tool, session_id):
    """(text, prompt_kind) of the session's newest parent (not
    subagent-tagged), non-injected prompt, or (None, None).

    Read from events rather than sessions.last_prompt, so the hook decides
    "unattended" from the same prompt `notes --rebuild` tracks for the same
    Stop. An injected prompt (a task notification, another agent's message)
    is skipped: the turn it starts belongs to whoever drove the session
    before it. Walks the partial parent-events index backwards and stops at
    the first match.
    """
    found = conn.execute(
        "SELECT text, prompt_kind FROM events WHERE tool=? AND session_id=? "
        "AND agent_id IS NULL AND event='UserPromptSubmit' AND text IS NOT NULL "
        "AND text <> '' AND (prompt_kind IS NULL OR prompt_kind <> 'injected') "
        "ORDER BY ts DESC, id DESC LIMIT 1",
        (tool, session_id),
    ).fetchone()
    return (found[0], found[1]) if found else (None, None)


def _classify_prompt(text, row):
    """events.prompt_kind for a parent prompt (notes.prompt_kind with the
    configured prefixes and the session's stored cron prompts), or None
    when classifying fails: the event is still recorded, as legacy (human).
    `notes` is imported only for prompts and Stops."""
    try:
        from . import notes

        config = notes.load_config(db.home_dir())
        cron_prompts = ()
        if row is not None and row["cron_prompts"]:
            value = json.loads(row["cron_prompts"])
            if isinstance(value, list):
                cron_prompts = tuple(item for item in value if isinstance(item, str))
        return notes.prompt_kind(
            text,
            injected=notes.injected_prefixes(config),
            unattended=notes.unattended_prefixes(config),
            cron_prompts=cron_prompts,
        )
    except Exception as exc:
        _diag("warn", "prompt_kind", outcome="error", exc=type(exc).__name__, msg=str(exc))
        return None


def _record_stop_note(conn, tool, session_id, text, now, event_id) -> None:
    """Classify a parent Stop's final message and keep it as a note.

    Runs inside process_payload's transaction, under a savepoint, so a
    classifier or note-write failure is logged and rolled back on its own
    without losing the event. `notes` is imported here, only for parent
    Stop events (and, in _classify_prompt, parent prompts), so every other
    event adds no import or config read.
    """
    try:
        conn.execute("SAVEPOINT stop_note")
    except Exception as exc:
        _diag("warn", "notes", session=f"{tool}:{session_id}", outcome="error",
              exc=type(exc).__name__, msg=str(exc))
        return
    try:
        from . import notes

        config = notes.load_config(db.home_dir())
        prompt_text, kind_of_prompt = _last_parent_prompt(conn, tool, session_id)
        unattended = notes.kind_is_unattended(
            kind_of_prompt, prompt_text, notes.unattended_prefixes(config)
        )
        # The session's earlier notes are read only when this message names
        # a PR/issue reference, so most Stops add no query.
        seen_refs = notes.session_refs(conn, tool, session_id) if notes.refs(text) else None
        kind = notes.classify(
            text, markers=notes.markers(config), unattended=unattended, seen_refs=seen_refs
        )
        if kind:
            notes.record_note(conn, tool, session_id, kind, text, "stop", now, event_id=event_id)
            _diag("debug", "note", session=f"{tool}:{session_id}", kind=kind, event_id=event_id)
        conn.execute("RELEASE stop_note")
    except Exception as exc:
        try:
            conn.execute("ROLLBACK TO stop_note")
            conn.execute("RELEASE stop_note")
        except Exception:
            pass
        _diag("warn", "notes", session=f"{tool}:{session_id}", outcome="error",
              exc=type(exc).__name__, msg=str(exc))


def _clear_needs_you_notes(conn, tool, session_id, now, prompt_kind, text) -> None:
    """A parent prompt that `notes.prompt_clears_needs_you` calls the user
    answering (a human prompt, never a loop tick, cron or injected one, nor
    a local-only command, whose text is None) dismisses the session's open
    needs_you notes that came from its own Stop messages
    (notes.clear_needs_you); notes --rebuild replays the same predicate.
    Runs inside process_payload's transaction under a savepoint, like
    _record_stop_note, so a failure is logged and rolled back on its own
    without losing the event."""
    try:
        from . import notes

        if not notes.prompt_clears_needs_you(prompt_kind, text):
            return
        conn.execute("SAVEPOINT needs_you_clear")
    except Exception as exc:
        _diag("warn", "notes", session=f"{tool}:{session_id}", outcome="error",
              exc=type(exc).__name__, msg=str(exc))
        return
    try:
        cleared = notes.clear_needs_you(conn, now, tool, session_id)
        if cleared:
            _diag("debug", "notes_cleared", session=f"{tool}:{session_id}", count=cleared,
                  reason="prompt")
        conn.execute("RELEASE needs_you_clear")
    except Exception as exc:
        try:
            conn.execute("ROLLBACK TO needs_you_clear")
            conn.execute("RELEASE needs_you_clear")
        except Exception:
            pass
        _diag("warn", "notes", session=f"{tool}:{session_id}", outcome="error",
              exc=type(exc).__name__, msg=str(exc))


def _record_failure_note(conn, tool, session_id, error, text, now, event_id) -> None:
    """Keep a parent StopFailure (an API error that ended the turn) as an
    `error` note, attended or not, so Updates shows API failures. Same
    savepoint and fingerprint de-duplication as _record_stop_note: repeats
    of one error bump its count. The text comes from
    notes.failure_note_text, which `notes --rebuild` uses too."""
    try:
        conn.execute("SAVEPOINT failure_note")
    except Exception as exc:
        _diag("warn", "notes", session=f"{tool}:{session_id}", outcome="error",
              exc=type(exc).__name__, msg=str(exc))
        return
    try:
        from . import notes

        note_text = notes.failure_note_text(error, text)
        if note_text:
            notes.record_note(conn, tool, session_id, "error", note_text, "stop", now,
                              event_id=event_id)
            _diag("debug", "note", session=f"{tool}:{session_id}", kind="error",
                  event_id=event_id)
        conn.execute("RELEASE failure_note")
    except Exception as exc:
        try:
            conn.execute("ROLLBACK TO failure_note")
            conn.execute("RELEASE failure_note")
        except Exception:
            pass
        _diag("warn", "notes", session=f"{tool}:{session_id}", outcome="error",
              exc=type(exc).__name__, msg=str(exc))


def _row_turn_finished(conn, tool, session_id, row) -> bool:
    """True when the session row's last_event is a finished turn (see
    FINISHED_TURN_EVENTS). A Notification is one unless the newest parent
    notification was a usage-limit auto-resume, which is activity; that
    lookup runs only when last_event is a Notification."""
    if row is None or row["last_event"] not in FINISHED_TURN_EVENTS:
        return False
    if row["last_event"] != "Notification":
        return True
    found = conn.execute(
        "SELECT notification_type FROM events WHERE tool=? AND session_id=? "
        "AND event='Notification' AND agent_id IS NULL "
        "AND notification_type IN (" + ",".join("?" for _ in RELEVANT_NOTIFICATION_TYPES) + ") "
        "ORDER BY ts DESC, id DESC LIMIT 1",
        (tool, session_id, *sorted(RELEVANT_NOTIFICATION_TYPES)),
    ).fetchone()
    return not (found and found[0] in RESUME_NOTIFICATION_TYPES)


def _row_needs_you(conn, tool, session_id, row) -> bool:
    """True when the row's last_event is a tool-adjacent needs-you state
    (NEEDS_YOU_PRECEDENCE_EVENTS, or a Notification whose newest relevant
    parent type is in NEEDS_YOU_NOTIFICATION_TYPES). The events lookup runs
    only when last_event is a Notification."""
    if row is None:
        return False
    if row["last_event"] in NEEDS_YOU_PRECEDENCE_EVENTS:
        return True
    if row["last_event"] != "Notification":
        return False
    found = conn.execute(
        "SELECT notification_type FROM events WHERE tool=? AND session_id=? "
        "AND event='Notification' AND agent_id IS NULL "
        "AND notification_type IN (" + ",".join("?" for _ in RELEVANT_NOTIFICATION_TYPES) + ") "
        "ORDER BY ts DESC, id DESC LIMIT 1",
        (tool, session_id, *sorted(RELEVANT_NOTIFICATION_TYPES)),
    ).fetchone()
    return bool(found) and found[0] in NEEDS_YOU_NOTIFICATION_TYPES


def _is_stale(tool, event, row, now) -> bool:
    """True for an async event (ASYNC_EVENTS for its tool) that commits
    after a settled hook-written state stamped later than its own start.
    Synchronous events are never stale: Claude Code and Codex fire one only
    after every earlier event's hook finished, so the only later stamp it
    can meet is a concurrent subagent event's."""
    if event not in ASYNC_EVENTS.get(tool, frozenset()):
        return False
    if row is None or row["origin"] != "hook" or row["last_event"] not in STALE_GUARDED_EVENTS:
        return False
    stored_at = _parse_iso(row["last_event_at"])
    own_at = _parse_iso(now)
    return stored_at is not None and own_at is not None and own_at < stored_at


def _within_stale_jitter(row, now) -> bool:
    """True when `now` is less than STALE_JITTER_SECS before the row's
    last_event_at (called only for a stale event, so it is before it)."""
    stored_at = _parse_iso(row["last_event_at"]) if row is not None else None
    own_at = _parse_iso(now)
    return (
        stored_at is not None and own_at is not None
        and (stored_at - own_at).total_seconds() < STALE_JITTER_SECS
    )


def _drop_background_subagent(conn, tool, session_id, row) -> None:
    """Remove one "subagent" entry from the session's background_types and
    decrement background_tasks (floor 0), only if an entry was removed."""
    try:
        types = json.loads(row["background_types"] or "[]")
    except (TypeError, ValueError):
        return
    if not isinstance(types, list) or "subagent" not in types:
        return
    types.remove("subagent")
    count = max(0, (row["background_tasks"] or 0) - 1)
    conn.execute(
        "UPDATE sessions SET background_tasks=?, background_types=? "
        "WHERE tool=? AND session_id=?",
        (count, json.dumps(types), tool, session_id),
    )


def process_payload(conn, tool: str, payload: dict, now=None) -> None:
    """Record one hook event. Raises on error; caller must swallow it.

    `now` is the event's own time: the shim passes the hook process's start
    time (see run), so an async event that commits late still carries the
    time it fired. It defaults to the current time."""
    event = payload.get("hook_event_name") or payload.get("event") or ""
    session_id = payload.get("session_id")
    if not session_id:
        # A real drop: nothing is recorded for this event.
        _diag("info", "drop", tool=tool, event=event or None,
              reason="empty_payload" if not payload else "missing_session_id")
        return

    if now is None:
        now = _now_iso()
    cwd = payload.get("cwd")
    new_cwd = payload.get("new_cwd")
    if event == "CwdChanged" and not payload.get("agent_id") and isinstance(new_cwd, str) and new_cwd:
        # `cwd` is documented as the new directory already; new_cwd says so
        # explicitly, so it wins if the two ever disagree.
        cwd = new_cwd
    transcript_path = payload.get("transcript_path")
    agent_id = payload.get("agent_id")
    tool_name = payload.get("tool_name")
    notification_type = payload.get("notification_type")

    prompt_text = clean_prompt_text(payload.get("prompt")) if event == "UserPromptSubmit" else None

    text = None
    if event == "UserPromptSubmit":
        text = _truncate(prompt_text)
    elif event in ("Stop",):
        text = _truncate(payload.get("last_assistant_message"))
    elif event in ("Notification", "Elicitation"):
        text = _truncate(payload.get("message"))
    elif event == "StopFailure":
        text = _truncate(_stop_failure_text(payload))
    elif event == "PermissionDenied":
        text = _truncate(payload.get("reason"))

    extra = _extract_extra(payload)

    # A parent Stop lists what is still in flight (background tasks) and
    # scheduled (crons); both are stored on the session below.
    background = _background_info(payload) if event == "Stop" and not agent_id else None
    if background is not None:
        if background[0] is not None:
            extra["background_tasks"] = background[0]
        if background[2] is not None:
            extra["session_crons"] = background[2]

    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT * FROM sessions WHERE tool=? AND session_id=?",
            (tool, session_id),
        ).fetchone()

        is_subagent_tagged = bool(agent_id) and event not in SUBAGENT_MARKER_EVENTS

        # What kind of prompt a parent prompt is (human, loop, cron or
        # injected by Claude Code itself). An injected one still starts a
        # turn (last_event becomes UserPromptSubmit) but is not the user
        # replying: it neither reopens a done session nor replaces the
        # session's prompts.
        prompt_kind = None
        if event == "UserPromptSubmit" and not is_subagent_tagged:
            prompt_kind = _classify_prompt(text, row)
        injected = prompt_kind == "injected"

        cursor = conn.execute(
            "INSERT INTO events(ts, tool, session_id, event, agent_id, "
            "notification_type, tool_name, text, extra, prompt_kind) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                now,
                tool,
                session_id,
                event,
                agent_id,
                notification_type,
                tool_name,
                text,
                json.dumps(extra) if extra else None,
                prompt_kind,
            ),
        )

        if event == "Stop" and not is_subagent_tagged and text:
            _record_stop_note(conn, tool, session_id, text, now, cursor.lastrowid)

        if event == "StopFailure" and not is_subagent_tagged:
            _record_failure_note(conn, tool, session_id, payload.get("error"), text, now,
                                 cursor.lastrowid)

        # The user answering clears the session's open needs_you notes.
        if event == "UserPromptSubmit" and not is_subagent_tagged:
            _clear_needs_you_notes(conn, tool, session_id, now, prompt_kind, text)

        # A local-only command (/model, /compact, exit, ...) starts no turn, so
        # it is not the user returning: a done session stays done.
        if (event == "UserPromptSubmit" and not is_subagent_tagged and not injected
                and not is_local_only_prompt(payload.get("prompt"))):
            conn.execute(
                "UPDATE triage SET status='open', updated_at=? "
                "WHERE tool=? AND session_id=? AND status='done'",
                (now, tool, session_id),
            )

        branch = None
        if (event in BRANCH_REFRESH_EVENTS and not is_subagent_tagged) or (row and not row["branch"]):
            branch = _git_branch(cwd)
        # After a `cd` the branch is written as read, NULL included: keeping
        # the old one after a move into a non-git or detached-HEAD directory
        # would match that directory against the old branch's PRs.
        branch_as_read = event == "CwdChanged" and not is_subagent_tagged

        pid = None
        tty = None
        is_daemon = False
        if event in ("SessionStart", "UserPromptSubmit") or (row and not row["pid"]):
            pid, tty, is_daemon = _find_agent_pid(os.getppid())

        if is_daemon:
            # The resolved process is a shared daemon, not this session's
            # client -- its inherited terminal env isn't this session's
            # terminal either.
            iterm_session_id = None
            term_program = None
            tmux_socket = tmux_pane = None
            left_tmux = False
            entrypoint = None
        else:
            iterm_session_id = (
                os.environ.get("ITERM_SESSION_ID") or os.environ.get("TERM_SESSION_ID")
            )
            term_program = os.environ.get("TERM_PROGRAM")
            tmux_socket, tmux_pane = _tmux_identity()
            # A terminal other than tmux and no $TMUX: the session now runs
            # outside tmux (resumed in a plain tab), so a stored pane id is
            # stale and must not take over focus.
            left_tmux = (
                bool(term_program) and term_program != "tmux"
                and not os.environ.get("TMUX")
            )
            entrypoint = _entrypoint(tool)

        irrelevant_notification = event == "Notification" and not _notification_is_relevant(payload)
        needs_you_tool_reason = _needs_you_tool_reason(event, tool_name)

        row_last_event = row["last_event"] if row else None
        row_finished = _row_turn_finished(conn, tool, session_id, row)
        # A background subagent starting or finishing after the turn ended
        # does not make the session busy again.
        marker_after_turn = (
            bool(agent_id) and event in SUBAGENT_MARKER_EVENTS and row_finished
        )
        # Compaction (and resuming a live session) continues the same
        # conversation; resuming after a SessionEnd records SessionStart,
        # since keeping SessionEnd once `resumed` clears ended_at would
        # read as nothing at all. A row with no hook state yet (backfill
        # origin) records SessionStart too, so the registry can resolve it.
        source = payload.get("source") if event == "SessionStart" else None
        continued_start = (
            row is not None and not is_subagent_tagged
            and source in SESSION_START_KEEP_SOURCES
            and row_last_event is not None
            and (source == "compact" or row_last_event != "SessionEnd")
        )
        # A compaction or a `cd` at an idle prompt keeps the finished turn;
        # mid-turn it is activity as before. So does a local-only command
        # (/compact, /model, exit, ...) typed at an idle prompt: it starts no
        # turn, and recording it would lose the finished turn's time.
        # row_finished is true for every FINISHED_TURN_EVENTS member, so a
        # needs_you StopFailure is kept too: a /model after an API error
        # leaves the row needs_you until a real prompt, on purpose (nothing
        # has been retried, so the failure still needs the user).
        kept_after_turn = row_finished and not is_subagent_tagged and (
            event in KEEP_AFTER_TURN_EVENTS
            or (event == "UserPromptSubmit" and is_local_only_prompt(payload.get("prompt")))
        )
        # The dialog of an elicitation the row already shows (with the
        # server's name) must not replace that reason with its own message.
        elicitation_dialog = (
            event == "Notification" and not is_subagent_tagged
            and notification_type in ELICITATION_DIALOG_TYPES
            and row_last_event == "Elicitation"
        )
        state_neutral = event in STATE_NEUTRAL_EVENTS
        # An async event that commits after a settled state stamped later
        # than its own start is recorded but changes nothing that is
        # ordered (see _is_stale).
        stale = _is_stale(tool, event, row, now)
        # A parent async PreToolUse stamped just after a needs-you state is
        # its own tool call's jitter (the PermissionRequest that follows it
        # can be stamped first): the row keeps waiting on the user.
        # Assumption for Codex: like Claude Code, it fires a tool's
        # PreToolUse before that tool's PermissionRequest. The Codex hooks
        # docs (learn.chatgpt.com/docs/hooks, checked 2026-10-28) do not
        # state this; they only list PreToolUse before PermissionRequest
        # and say PreToolUse can block or rewrite the call before it runs.
        # If Codex instead fires PreToolUse after the user approves, an
        # approval within NEEDS_YOU_PRECEDENCE_SECS of the PermissionRequest
        # stamp leaves the row on Needs you for the whole tool run, until
        # its PostToolUse. A first report of a Codex row stuck on Needs you
        # while a tool runs points here.
        needs_you_precedence = False
        if (
            not stale and row is not None and event == "PreToolUse"
            and not is_subagent_tagged and event in ASYNC_EVENTS.get(tool, frozenset())
        ):
            stored_at = _parse_iso(row["last_event_at"])
            own_at = _parse_iso(now)
            needs_you_precedence = (
                stored_at is not None and own_at is not None
                and 0 <= (own_at - stored_at).total_seconds() < NEEDS_YOU_PRECEDENCE_SECS
                and _row_needs_you(conn, tool, session_id, row)
            )
        keep_state = (
            is_subagent_tagged or irrelevant_notification or marker_after_turn
            or continued_start or kept_after_turn or elicitation_dialog or state_neutral
            or stale or needs_you_precedence
        )

        # Neither time moves backwards when events commit out of order.
        new_last_event_at = _later_iso(row["last_event_at"], now) if row else now
        new_updated_at = _later_iso(row["updated_at"], now) if row else now
        if keep_state:
            new_last_event = row_last_event
            new_waiting_reason = row["waiting_reason"] if row else None
            # A kept finished turn keeps the time it finished, and so does a
            # stale event; a kept activity event (a subagent working
            # mid-turn, a mid-turn compaction) keeps advancing it, since it
            # is compute_state's freshness signal when liveness is unknown.
            if row_finished or stale or needs_you_precedence:
                new_last_event_at = row["last_event_at"] or now
        elif needs_you_tool_reason is not None:
            new_last_event = NEEDS_YOU_TOOL_SENTINEL
            new_waiting_reason = needs_you_tool_reason
        else:
            new_last_event = event
            new_waiting_reason = _extract_waiting_reason(event, payload)

        # A subagent's own prompt, or an injected one, is not the session's.
        sets_prompt = event == "UserPromptSubmit" and not is_subagent_tagged and not injected
        first_prompt = prompt_text if sets_prompt else None
        last_prompt = _truncate(prompt_text) if sets_prompt else None
        last_assistant = text if event == "Stop" else None
        ended_at = now if event == "SessionEnd" else None
        end_reason = payload.get("reason") if event == "SessionEnd" else None
        started_at = now if row is None else None
        # A subagent can run under its own mode: only parent events set it.
        # A stale event fills only what is not ordered (cwd, branch, pid,
        # tty, transcript_path): an older mode or todo estimate must not
        # overwrite a newer one, or the Stop re-parse's authoritative count.
        permission_mode = None if is_subagent_tagged or stale else _permission_mode(payload)
        todos_open = (
            _todos_open_from_tool_use(tool_name, payload.get("tool_input"))
            if event == "PostToolUse" and not stale else None
        )
        resumed = (
            row is not None and row["ended_at"]
            and event in ("SessionStart", "UserPromptSubmit")
            and not is_subagent_tagged
        )

        if row is None:
            conn.execute(
                "INSERT INTO sessions(tool, session_id, cwd, branch, title, "
                "first_prompt, last_prompt, last_assistant, started_at, "
                "updated_at, last_event, last_event_at, waiting_reason, pid, "
                "iterm_session_id, term_program, transcript_path, origin, "
                "interactive, ended_at, tty, end_reason, todos_open, permission_mode, "
                "tmux_socket, tmux_pane, entrypoint) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    tool,
                    session_id,
                    cwd,
                    branch,
                    None,
                    _truncate(first_prompt),
                    last_prompt,
                    last_assistant,
                    started_at,
                    now,
                    new_last_event,
                    now,
                    new_waiting_reason,
                    pid,
                    iterm_session_id,
                    term_program,
                    transcript_path,
                    "hook",
                    None,
                    ended_at,
                    tty,
                    end_reason,
                    todos_open,
                    permission_mode,
                    tmux_socket,
                    tmux_pane,
                    entrypoint,
                ),
            )
        else:
            conn.execute(
                "UPDATE sessions SET "
                "cwd = COALESCE(?, cwd), "
                "branch = CASE WHEN ? THEN ? ELSE COALESCE(?, branch) END, "
                "first_prompt = COALESCE(first_prompt, ?), "
                "last_prompt = COALESCE(?, last_prompt), "
                "last_assistant = COALESCE(?, last_assistant), "
                "updated_at = ?, "
                "last_event = ?, "
                "last_event_at = ?, "
                "waiting_reason = ?, "
                "pid = COALESCE(?, pid), "
                "iterm_session_id = COALESCE(?, iterm_session_id), "
                "term_program = COALESCE(?, term_program), "
                "transcript_path = COALESCE(?, transcript_path), "
                "origin = 'hook', "
                "ended_at = COALESCE(?, ended_at), "
                "tty = COALESCE(?, tty), "
                "end_reason = COALESCE(?, end_reason), "
                "todos_open = COALESCE(?, todos_open), "
                "permission_mode = COALESCE(?, permission_mode), "
                "tmux_socket = COALESCE(?, tmux_socket), "
                "tmux_pane = COALESCE(?, tmux_pane), "
                "entrypoint = COALESCE(?, entrypoint) "
                "WHERE tool=? AND session_id=?",
                (
                    cwd,
                    branch_as_read,
                    branch,
                    branch,
                    _truncate(first_prompt),
                    last_prompt,
                    last_assistant,
                    new_updated_at,
                    new_last_event,
                    new_last_event_at,
                    new_waiting_reason,
                    pid,
                    iterm_session_id,
                    term_program,
                    transcript_path,
                    ended_at,
                    tty,
                    end_reason,
                    todos_open,
                    permission_mode,
                    tmux_socket,
                    tmux_pane,
                    entrypoint,
                    tool,
                    session_id,
                ),
            )

        if background is not None:
            # Every parent Stop rewrites all four, so a missing array (older
            # Claude Code) reads as unknown rather than a stale count.
            count, types, cron_count, cron_prompts = background
            conn.execute(
                "UPDATE sessions SET background_tasks=?, background_types=?, "
                "session_crons=?, cron_prompts=? WHERE tool=? AND session_id=?",
                (
                    count,
                    json.dumps(types) if types is not None else None,
                    cron_count,
                    json.dumps(cron_prompts) if cron_prompts is not None else None,
                    tool,
                    session_id,
                ),
            )
        elif marker_after_turn and event == "SubagentStop" and (
            not stale or _within_stale_jitter(row, now)
        ):
            # A background subagent finished: one fewer in flight. A
            # SubagentStop of a workflow/teammate task changes neither
            # until the next parent Stop rewrites both. A stale one stamped
            # well before the Stop committed after the Stop that already
            # left it out; one within STALE_JITTER_SECS is taken as having
            # finished just after it (see the constant for the trade-off).
            # Only a parent Stop rewrites the count, so a stale one beyond
            # the margin that lands on another settled state (a mid-turn
            # PermissionRequest, say) leaves it one too high until the next
            # Stop corrects it; checking for a later Stop event instead
            # would add a query to every async SubagentStop.
            _drop_background_subagent(conn, tool, session_id, row)

        if not is_subagent_tagged and not stale and not event.startswith("Subagent"):
            # Any parent event that names the model (every Codex event,
            # Claude's SessionStart) records it; one without keeps the
            # stored model. The transcript re-parse also refreshes it at
            # every Stop.
            if event == "PostModelSwitch":
                event_model = _valid_model(payload.get("to_model"))
            else:
                event_model, _ = _session_start_usage(payload)
            if event_model is not None:
                conn.execute(
                    "UPDATE sessions SET model=? WHERE tool=? AND session_id=? "
                    "AND model IS NOT ?",
                    (event_model, tool, session_id, event_model),
                )

        if event == "PostModelSwitch" and not is_subagent_tagged:
            # The context size the next request sends to the new model.
            switch_tokens = _valid_context_tokens(payload.get("context_tokens"))
            if switch_tokens is not None:
                conn.execute(
                    "UPDATE sessions SET context_tokens=?, context_at=? "
                    "WHERE tool=? AND session_id=?",
                    (switch_tokens, now, tool, session_id),
                )

        if event == "SessionStart" and not is_subagent_tagged:
            # On a resume/fork, the context size the first request re-sends.
            _, start_tokens = _session_start_usage(payload)
            # After a compact without a size, the pre-compact size is several
            # times too large: store it as unknown as of now. The transcript's
            # newest assistant line predates the compact, so the freshest-wins
            # upsert keeps the NULL until the next real reply measures it.
            if start_tokens is not None or payload.get("source") == "compact":
                conn.execute(
                    "UPDATE sessions SET context_tokens=?, context_at=? "
                    "WHERE tool=? AND session_id=?",
                    (start_tokens, now, tool, session_id),
                )

        if (
            event == "SessionEnd" and not is_subagent_tagged
            and (row is None or row["first_prompt"] is None)
        ):
            # A session that ends without ever being prompted is a helper
            # (an SDK or tool-spawned run), not something to show.
            conn.execute(
                "UPDATE sessions SET interactive=0 WHERE tool=? AND session_id=? "
                "AND first_prompt IS NULL AND NOT EXISTS ("
                "  SELECT 1 FROM events WHERE tool=? AND session_id=? "
                "  AND agent_id IS NULL AND event='UserPromptSubmit')",
                (tool, session_id, tool, session_id),
            )

        if is_daemon:
            # COALESCE above only avoids writing a *new* bad value; this
            # clears out any daemon pid/terminal fields a previous event
            # (or a pre-fix hook run) already stored.
            conn.execute(
                "UPDATE sessions SET pid=NULL, iterm_session_id=NULL, "
                "term_program=NULL, tty=NULL, tmux_socket=NULL, tmux_pane=NULL "
                "WHERE tool=? AND session_id=?",
                (tool, session_id),
            )
        elif left_tmux and row is not None:
            conn.execute(
                "UPDATE sessions SET tmux_socket=NULL, tmux_pane=NULL "
                "WHERE tool=? AND session_id=? "
                "AND (tmux_socket IS NOT NULL OR tmux_pane IS NOT NULL)",
                (tool, session_id),
            )

        if resumed:
            # New activity after a SessionEnd means the session is live
            # again -- clear the ended marker so auto-done (which requires
            # ended_at) stops applying until it genuinely ends once more.
            conn.execute(
                "UPDATE sessions SET ended_at=NULL, end_reason=NULL "
                "WHERE tool=? AND session_id=?",
                (tool, session_id),
            )

        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    # Routine, including the downgrades (subagent-tagged events keep
    # last_event, daemon-origin events drop pid/terminal, irrelevant
    # notifications are ignored): debug only, so a normal session adds
    # nothing to the log at the default info level.
    _diag(
        "debug", "event", tool=tool, event=event, session=session_id, pid=pid,
        tty=tty, daemon=is_daemon, subagent=is_subagent_tagged,
        ignored=(
            "stale" if stale
            else "needs_you_precedence" if needs_you_precedence
            else "subagent" if is_subagent_tagged
            else "irrelevant_notification" if irrelevant_notification
            else "after_turn" if marker_after_turn or kept_after_turn
            else "elicitation_dialog" if elicitation_dialog
            else "state_neutral" if state_neutral
            else f"session_start_{source}" if continued_start else None
        ),
        term=term_program, tmux_pane=tmux_pane,
    )

    if event in REPARSE_TRIGGER_EVENTS and not is_subagent_tagged:
        try:
            spawn_todos_reparse(tool, session_id, transcript_path)
        except Exception:
            pass

    if (
        tool == "codex"
        and event in CODEX_MAP_TRIGGER_EVENTS
        and not is_subagent_tagged
        and is_daemon
    ):
        try:
            spawn_codex_map(session_id, cwd, now)
        except Exception:
            pass


# Set by AgentBoard around commands it runs itself (the retitle command's
# `claude -p`), so their sessions are not recorded. Matches
# titles.HOOK_SKIP_ENV (not imported: this module stays light).
HOOK_SKIP_ENV = "AGENTBOARD_HOOK_SKIP"


def run(tool: str, stdin_stream=None, started_at=None) -> None:
    """Entry point used by the CLI. Never raises, never prints.

    `started_at` is the hook process's start time (epoch seconds, stamped
    by the shim before any import), recorded as the event's time so events
    are ordered by when they fired, not by when they commit."""
    if os.environ.get(HOOK_SKIP_ENV):
        return
    if stdin_stream is None:
        stdin_stream = sys.stdin
    try:
        now = _iso_from_epoch(started_at) if started_at is not None else None
        raw = stdin_stream.read()
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            _diag("info", "drop", tool=tool, reason="unparseable_payload", bytes=len(raw))
            raise
        conn = db.connect()
        try:
            process_payload(conn, tool, payload, now=now)
        finally:
            conn.close()
    except Exception as exc:
        _log_error(f"[{tool}] {type(exc).__name__}: {exc}")
