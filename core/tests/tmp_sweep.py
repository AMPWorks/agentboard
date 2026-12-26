# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""Removes the agentboard-test-* folders an interrupted test run left.

A folder is named agentboard-test-<pid>-<random> after the process that made
it, so a run going on at the same time in another process keeps its own."""

import os
import re
import shutil
import stat
import time
from pathlib import Path

PREFIX = "agentboard-test-"
_OWNED = re.compile(re.escape(PREFIX) + r"([0-9]+)-.+")
# Folders named without a pid, from before the name carried one.
_UNOWNED_MAX_AGE = 3600
# Any folder: the pid may have been reused by an unrelated process.
_MAX_AGE = 86400


def owner_pid(name: str) -> int | None:
    match = _OWNED.fullmatch(name)
    return int(match[1]) if match else None


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        return True
    return True


def sweep_stale(root: Path, now: float | None = None, pid_alive=None) -> list[Path]:
    """Remove the stale test folders directly in root; returns them, sorted.
    An entry that can't be removed is skipped."""
    now = time.time() if now is None else now
    pid_alive = pid_alive or _pid_alive
    try:
        names = os.listdir(root)
    except OSError:
        return []
    removed = []
    for name in sorted(names):
        if not name.startswith(PREFIX):
            continue
        path, pid = Path(root) / name, owner_pid(name)
        if pid == os.getpid():
            continue
        try:
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                continue
            age = now - info.st_mtime
            if (age > _MAX_AGE
                    or (pid is None and age > _UNOWNED_MAX_AGE)
                    or (pid is not None and not pid_alive(pid))):
                shutil.rmtree(path)
                removed.append(path)
        except OSError:
            continue
    return removed
