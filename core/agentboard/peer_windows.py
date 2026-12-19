# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""Which windows opened on a paired Mac still use an old ssh key.

Retiring an Ed25519 key leaves windows already open running, so the user is
told to close them or open them again. Neither Mac knows enough alone: the
Mac a window runs on (`count_old_gates`) knows which key each login used, the
Mac that opened it (`ssh_windows`, `old_windows`) knows which windows it has.
Both read the process table with one bounded `ps`; nothing here ends a
process.
"""

import os
import re
import subprocess
from datetime import datetime, timezone

from . import peers

PS_BIN = "/bin/ps"
PS_TIMEOUT_SECS = 5
SCAN_SECS = 15
MAX_COUNT = 1000
MAX_WINDOWS = 50
OPEN_VERBS = ("attach", "resume")


def _ps(columns, run):
    """This user's processes as `columns`, full command lines; None when ps
    fails. C locale and UTC, so a start time reads the same on every scan."""
    argv = [PS_BIN, "-ww", "-U", str(os.getuid())]
    for column in columns:
        argv += ["-o", f"{column}="]
    try:
        result = run(argv, capture_output=True, text=True, errors="replace",
                     timeout=PS_TIMEOUT_SECS, env={**os.environ, "LC_ALL": "C", "TZ": "UTC"})
    except (OSError, subprocess.SubprocessError):
        return None
    if getattr(result, "returncode", 1) != 0:
        return None
    return (result.stdout or "").splitlines()


def _leads_session(pid) -> bool:
    try:
        return os.getsid(pid) == pid
    except OSError:
        return False


def count_old_gates(peer_id, run=subprocess.run, leads_session=_leads_session):
    """How many windows `peer_id` has open here that logged in without the
    post-quantum key: its gates whose command line lacks the `pq` word. A
    gate's argv doesn't name its verb, so a window is told from a `serve` by
    what only peer_gate.supervise has, a child leading its own session. None
    when ps fails."""
    lines = _ps(("pid", "ppid", "stat", "command"), run)
    if lines is None:
        return None
    gate = re.compile(r"(?:\A|\s)peer-gate " + re.escape(peer_id) + r"\s*\Z")
    gates, parents = set(), {}
    for line in lines:
        parts = line.split(None, 3)
        if len(parts) < 4 or not parts[0].isdigit() or not parts[1].isdigit() \
                or parts[2].startswith("Z"):
            continue
        pid = int(parts[0])
        parents.setdefault(int(parts[1]), []).append(pid)
        if gate.search(parts[3]):
            gates.add(pid)
    count = sum(any(leads_session(kid) for kid in parents.get(pid, ())) for pid in gates)
    return min(count, MAX_COUNT)


def ssh_windows(run=subprocess.run):
    """The windows this Mac has open on paired Macs, oldest first:
    [{peer_id, verb, tool, session_id, pid, started, pq_host}]. `pq_host` is
    whether its ssh accepts only the post-quantum host key. None when ps
    fails."""
    from . import peer_gate
    lines = _ps(("pid", "lstart", "command"), run)
    if lines is None:
        return None
    alias = re.compile(r" -o HostKeyAlias=agentboard-([0-9a-f-]{36}) ")
    out = []
    for line in lines:
        parts = line.split(None, 6)  # pid, the five words of lstart, command
        if len(parts) < 7 or not parts[0].isdigit() \
                or not parts[6].startswith(peers.SSH_BIN + " "):
            continue
        command = parts[6]
        match = alias.search(command)
        # `... -- <host> <verb> <tool> <id>`: peer_cli.ssh_argv's last words.
        _, dashes, tail = command.rpartition(" -- ")
        if match is None or not dashes:
            continue
        try:
            verb, parsed = peer_gate.parse_command(tail.strip().partition(" ")[2])
            started = datetime.strptime(" ".join(parts[1:6]), "%a %b %d %H:%M:%S %Y")
        except (peer_gate.Refused, ValueError):
            continue
        if verb in OPEN_VERBS:
            out.append({"peer_id": match[1], "verb": verb, "tool": parsed["tool"],
                        "session_id": parsed["session_id"], "pid": int(parts[0]),
                        "started": peers.now_iso(started.replace(tzinfo=timezone.utc)),
                        "pq_host": f" -o HostKeyAlgorithms={peers.PQ_KEY_TYPE} " in command})
    return sorted(out, key=lambda w: (w["started"], w["pid"]))


def old_windows(windows, peer, capable, count, since) -> list:
    """Those of `windows` on `peer` that use an old key: verified by the old
    host key although the new one is confirmed, or among the `count` oldest
    that started before `since`. `count` is the peer's own number; `since`
    is when the peer first said the old key is refused there, so a window
    started later logged in with the new one however stale the count is."""
    mine = [w for w in windows if w["peer_id"] == peer["id"]]
    host_confirmed = bool(peer.get("pq_host_key")) and not peer.get("pq_host_pending") \
        and capable is True
    cutoff = peers.parse_ts(since)
    before = [w for w in mine if cutoff and peers.parse_ts(w["started"]) < cutoff][:count or 0]
    return [{k: w[k] for k in ("verb", "tool", "session_id", "pid", "started")}
            for w in mine if (host_confirmed and not w["pq_host"]) or w in before][:MAX_WINDOWS]


def clean_windows(value) -> list:
    """A cache file's `old_windows`, keeping only well-formed entries."""
    out = []
    for item in value if isinstance(value, list) else []:
        if (isinstance(item, dict) and item.get("verb") in OPEN_VERBS
                and item.get("tool") in peers._TOOLS
                and isinstance(item.get("session_id"), str)
                and peers._SESSION_ID_RE.match(item["session_id"])
                and type(item.get("pid")) is int and peers.parse_ts(item.get("started"))):
            out.append({k: item[k] for k in ("verb", "tool", "session_id", "pid", "started")})
    return out[:MAX_WINDOWS]
