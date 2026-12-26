# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""Shared test setup: isolates every test behind a fake HOME/AGENTBOARD_HOME."""

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agentboard import db  # noqa: E402
from agentboard import hook  # noqa: E402
from agentboard import spaces  # noqa: E402
from tests import tmp_sweep  # noqa: E402

_REAL_SPAWN_DETACHED = hook._spawn_detached

# The process whose folders these are: a forked child must not clean them up.
_OWNER_PID = os.getpid()
_live_dirs: dict[Path, str] = {}  # created and not removed yet -> test id
_removed_dirs: list[tuple[Path, str]] = []  # removed after its test, with the test id
_swept = False


def _sweep_once() -> None:
    """Remove what interrupted earlier runs left, once per process."""
    global _swept
    if not _swept:
        _swept = True
        tmp_sweep.sweep_stale(Path(tempfile.gettempdir()))


def _make_test_dir(test_id: str, label: str = "") -> Path:
    path = Path(tempfile.mkdtemp(prefix=f"{tmp_sweep.PREFIX}{os.getpid()}-{label}"))
    _live_dirs[path] = test_id
    return path


def _remove_test_dir(path: Path) -> None:
    """Delete a test's folder; a delete that fails raises (the at-exit
    handler then tries again)."""
    shutil.rmtree(path)
    _removed_dirs.append((path, _live_dirs.pop(path)))


def came_back() -> list[tuple[Path, str]]:
    """The removed folders that exist again, with the test each belonged to:
    something the test started outlived it and wrote there."""
    return [(path, test_id) for path, test_id in _removed_dirs if os.path.lexists(path)]


def _clean_up_at_exit() -> None:
    """Report and remove folders that came back, and remove those of tests
    that never got to their cleanup (Ctrl-C). A folder that came back makes
    the process exit 1: neither an exception nor sys.exit() in an atexit
    callback changes the exit status, so that takes os._exit()."""
    if os.getpid() != _OWNER_PID:
        return
    back = came_back()
    for path, test_id in back:
        print(f"agentboard-test folder came back: {path} ({test_id})", file=sys.stderr)
    for path in [path for path, _ in back] + [p for p in _live_dirs if os.path.lexists(p)]:
        try:
            shutil.rmtree(path)
        except OSError as exc:
            print(f"agentboard-test folder not removed: {path} ({exc})", file=sys.stderr)
    if back:
        # Also skips every atexit handler registered before this module was
        # imported (logging.shutdown, say): don't rely on one of those here.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(1)


# At import, so it runs after every handler registered later (atexit is LIFO).
atexit.register(_clean_up_at_exit)


class AgentBoardTestCase(unittest.TestCase):
    # True: both homes have a space in their path, as the default data
    # directory (~/Library/Application Support/AgentBoard) does.
    home_with_space = False

    def setUp(self):
        _sweep_once()
        self.tmp_path = _make_test_dir(self.id())
        # The first cleanup registered runs last, after self.conn.close.
        self.addCleanup(_remove_test_dir, self.tmp_path)
        if self.home_with_space:
            self.agentboard_home = self.tmp_path / "Application Support" / "AgentBoard"
            self.fake_home = self.tmp_path / "fake home"
        else:
            self.agentboard_home = self.tmp_path / "agentboard-home"
            self.fake_home = self.tmp_path / "fake-home"
        self.agentboard_home.mkdir(parents=True)
        self.fake_home.mkdir()
        (self.fake_home / ".claude").mkdir()
        (self.fake_home / ".codex").mkdir()

        # Also strip any session-identifying env vars this very agent may have
        # inherited from its own real Claude Code / Codex invocation, so
        # session-resolution tests are deterministic rather than accidentally
        # falling through to real-world values.
        scrubbed_keys = [
            "AGENTBOARD_HOME", "HOME",
            # _bin_path() and the layered-settings builder lookup read
            # these; a developer's own values must not leak into a test.
            "AGENTBOARD_CORE_DIR", "AGENTBOARD_SETTINGS_BUILDER",
            "CLAUDE_CODE_SESSION_ID", "CODEX_SESSION_ID", "CODEX_THREAD_ID",
            # A suite run from inside tmux must not record its own pane.
            "TMUX", "TMUX_PANE",
            # Nor its own entrypoint (`cli` when run from Claude Code).
            "CLAUDE_CODE_ENTRYPOINT",
        ]
        self._old_env = {key: os.environ.get(key) for key in scrubbed_keys}
        for key in scrubbed_keys:
            os.environ.pop(key, None)
        os.environ["AGENTBOARD_HOME"] = str(self.agentboard_home)
        os.environ["HOME"] = str(self.fake_home)

        # No test may read the real window list, process list or Dock defaults:
        # `agentboard focus` tests inject fakes, and anything that forgets
        # to fails loudly here instead of probing this Mac.
        for name in ("window_states", "_run_defaults", "_run_ps"):
            patcher = mock.patch.object(spaces, name, side_effect=AssertionError(f"unmocked {name}"))
            patcher.start()
            self.addCleanup(patcher.stop)

        # No test may start a real detached child: it would outlive the test
        # and recreate the home deleted after it. The argv is recorded here
        # instead; a test that mocks subprocess.Popen itself gets the real
        # function, which then calls that mock.
        self.detached_spawns = []

        def spawn_detached(argv):
            if isinstance(subprocess.Popen, mock.NonCallableMock):
                _REAL_SPAWN_DETACHED(argv)
            else:
                self.detached_spawns.append(list(argv))

        patcher = mock.patch.object(hook, "_spawn_detached", spawn_detached)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.conn = db.connect()
        self.addCleanup(self.conn.close)

    def tearDown(self):
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
