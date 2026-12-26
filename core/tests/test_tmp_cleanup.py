# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""A test run leaves no agentboard-test-* folder in $TMPDIR: the sweep of
what an interrupted run left (tmp_sweep.py), and helpers.py's guard against
detached children, its folder removal and its at-exit check."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

CORE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_DIR))

from agentboard import hook  # noqa: E402
from tests import helpers, tmp_sweep  # noqa: E402

NOW = 1_800_000_000.0
HOUR = 3600
DAY = 86400
LIVE_PID = 4242
DEAD_PID = 4243


class SweepTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="agentboard-sweep-"))
        self.addCleanup(shutil.rmtree, self.root)

    def _dir(self, name, age=0.0):
        path = self.root / name
        (path / "agentboard-home").mkdir(parents=True)
        (path / "agentboard-home" / "agentboard.db").write_text("x")
        os.utime(path, (NOW - age, NOW - age))
        return path

    def _sweep(self, **kwargs):
        kwargs.setdefault("pid_alive", lambda pid: pid == LIVE_PID)
        return tmp_sweep.sweep_stale(self.root, now=NOW, **kwargs)

    def test_owner_pid(self):
        for name, pid in (
            ("agentboard-test-123-ab_c9", 123),
            ("agentboard-test-abcd1234", None),
            ("agentboard-test-12345678", None),
            ("agentboard-test-12a-xyz", None),
            ("agentboard-test-123-", None),
            ("agentboard-test-", None),
            ("agentboard-install-test-123-abc", None),
            ("x-agentboard-test-123-abc", None),
        ):
            with self.subTest(name=name):
                self.assertEqual(tmp_sweep.owner_pid(name), pid)

    def test_dead_owner_is_removed_whatever_its_age(self):
        path = self._dir(f"agentboard-test-{DEAD_PID}-new")
        self.assertEqual(self._sweep(), [path])
        self.assertFalse(path.exists())

    def test_live_owner_is_kept_for_a_day(self):
        kept = self._dir(f"agentboard-test-{LIVE_PID}-young", age=DAY)
        old = self._dir(f"agentboard-test-{LIVE_PID}-old", age=DAY + 1)
        self.assertEqual(self._sweep(), [old])
        self.assertTrue(kept.exists())

    def test_old_name_shape_is_kept_for_an_hour(self):
        kept = self._dir("agentboard-test-young", age=HOUR)
        old = self._dir("agentboard-test-old", age=HOUR + 1)
        self.assertEqual(self._sweep(), [old])
        self.assertTrue(kept.exists())

    def test_own_folder_is_never_removed(self):
        mine = self._dir(f"agentboard-test-{os.getpid()}-mine", age=10 * DAY)
        self.assertEqual(self._sweep(pid_alive=lambda pid: False), [])
        self.assertTrue(mine.exists())

    def test_only_direct_child_directories_with_the_prefix(self):
        other = self._dir("agentboard-install-test-x", age=10 * DAY)
        nested = self._dir(f"elsewhere/agentboard-test-{DEAD_PID}-nested", age=10 * DAY)
        file = self.root / f"agentboard-test-{DEAD_PID}-file"
        file.write_text("x")
        link = self.root / f"agentboard-test-{DEAD_PID}-link"
        link.symlink_to(other)
        self.assertEqual(self._sweep(), [])
        for path in (other, nested, file, link):
            self.assertTrue(path.exists(), path)

    def test_another_users_folder_is_kept(self):
        path = self._dir(f"agentboard-test-{DEAD_PID}-theirs", age=10 * DAY)
        with mock.patch("os.getuid", return_value=os.getuid() + 1):
            self.assertEqual(self._sweep(), [])
        self.assertTrue(path.exists())

    def test_removal_error_skips_only_that_entry(self):
        bad = self._dir(f"agentboard-test-{DEAD_PID}-a")
        good = self._dir(f"agentboard-test-{DEAD_PID}-b")
        real = shutil.rmtree

        def rmtree(path, *args, **kwargs):
            if Path(path) == bad:
                raise OSError("busy")
            return real(path, *args, **kwargs)

        with mock.patch("shutil.rmtree", side_effect=rmtree):
            self.assertEqual(self._sweep(), [good])
        self.assertTrue(bad.exists())

    def test_returns_sorted_paths(self):
        paths = [self._dir(f"agentboard-test-{DEAD_PID}-{s}") for s in ("c", "a", "b")]
        self.assertEqual(self._sweep(), sorted(paths))

    def test_missing_root_is_empty(self):
        self.assertEqual(tmp_sweep.sweep_stale(self.root / "gone"), [])

    def test_default_liveness_probe(self):
        path = self._dir(f"agentboard-test-{DEAD_PID}-x")
        for error, removed in ((None, []), (PermissionError(), []),
                               (ProcessLookupError(), [path])):
            with self.subTest(error=error), mock.patch("os.kill", side_effect=error) as kill:
                self.assertEqual(tmp_sweep.sweep_stale(self.root, now=NOW), removed)
                kill.assert_called_once_with(DEAD_PID, 0)


def _daemon_run(cmd, **kwargs):
    """`git` finds nothing; `ps` shows hook -> sh -> a shared codex daemon."""
    table = {"1000": "40007 ttys003 sh\n", "40007": "1 ?? codex\n"}
    return mock.Mock(returncode=0, stdout=table.get(cmd[-1], ""))


class GuardTests(helpers.AgentBoardTestCase):
    """Without a Popen mock of its own, a test that reaches a detached spawn
    starts no process; the argv lands in detached_spawns."""

    def _process(self, tool, payload):
        started = []

        # A plain function, not a mock: the guard must not pass through to it.
        def popen(*args, **kwargs):
            started.append(args)
            raise AssertionError("a test started a real process")

        with mock.patch("agentboard.hook.subprocess.run", side_effect=_daemon_run), \
             mock.patch("agentboard.hook.os.getppid", return_value=1000), \
             mock.patch("agentboard.hook.subprocess.Popen", new=popen):
            hook.process_payload(self.conn, tool, {"session_id": "s1", "cwd": "/tmp/proj", **payload})
        self.assertEqual(started, [])

    def test_codex_daemon_session_start_is_recorded_not_started(self):
        self._process("codex", {"hook_event_name": "SessionStart"})
        [argv] = self.detached_spawns
        self.assertEqual(argv[1:6], ["map-codex", "--session", "s1", "--cwd", "/tmp/proj"])

    def test_stop_with_a_transcript_is_recorded_not_started(self):
        self._process("claude", {"hook_event_name": "Stop", "transcript_path": "/tmp/t.jsonl"})
        [argv] = self.detached_spawns
        self.assertEqual(argv[1:], ["backfill", "--session", "claude:s1", "--transcript", "/tmp/t.jsonl"])

    def test_a_test_that_mocks_popen_gets_the_real_call(self):
        with mock.patch("agentboard.hook.subprocess.Popen") as popen:
            hook.spawn_codex_map("s1", "/tmp/proj", "2026-06-15T12:00:00Z")
        popen.assert_called_once()
        self.assertTrue(popen.call_args[1]["start_new_session"])
        self.assertEqual(self.detached_spawns, [])


def _inner_case():
    """A passing AgentBoardTestCase for DeleteTests to run itself; made in a
    function so the loader doesn't collect it."""
    class Inner(helpers.AgentBoardTestCase):
        def test_ok(self):
            pass

    return Inner("test_ok")


class DeleteTests(unittest.TestCase):
    def _run_inner(self):
        case, result = _inner_case(), unittest.TestResult()
        case.run(result)
        return case, result

    def test_folder_name_carries_the_pid_and_is_removed(self):
        case, result = self._run_inner()
        self.assertTrue(result.wasSuccessful(), result.errors)
        self.assertEqual(tmp_sweep.owner_pid(case.tmp_path.name), os.getpid())
        self.assertFalse(case.tmp_path.exists())

    def test_a_delete_that_fails_fails_the_test(self):
        with mock.patch("tests.helpers.shutil.rmtree", side_effect=OSError("busy")):
            case, result = self._run_inner()
        # Still tracked, so the at-exit handler tries again (AtExitTests).
        self.assertIn(case.tmp_path, helpers._live_dirs)
        helpers._remove_test_dir(case.tmp_path)
        [(_, trace)] = result.errors
        self.assertIn("OSError: busy", trace)

    def test_a_folder_that_comes_back_is_reported_with_its_test(self):
        case, _ = self._run_inner()
        self.assertNotIn(case.tmp_path, dict(helpers.came_back()))
        case.agentboard_home.mkdir(parents=True)
        try:
            self.assertIn((case.tmp_path, case.id()), helpers.came_back())
        finally:
            shutil.rmtree(case.tmp_path)


class _SuiteRunner(unittest.TestCase):
    """Runs a one-test suite in its own process, with its own $TMPDIR."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="agentboard-cleanup-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.tmpdir = self.root / "tmpdir"
        self.tmpdir.mkdir()
        (self.root / "home").mkdir()
        stub = self.root / "bin" / "python3"
        stub.parent.mkdir()
        stub.write_text(f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')
        stub.chmod(0o755)

    def _run(self, body, prelude=""):
        """`body` is the test's body, `prelude` runs after the imports."""
        script = self.root / "suite.py"
        script.write_text(
            "import atexit, os, shutil, signal, sys, unittest\n"
            f"sys.path.insert(0, {str(CORE_DIR)!r})\n"
            "from tests import helpers\n"
            "paths = []\n"
            + textwrap.dedent(prelude)
            + "\nclass One(helpers.AgentBoardTestCase):\n"
              "    def test_one(self):\n"
              "        paths.append(self.tmp_path)\n"
            + textwrap.indent(textwrap.dedent(body), " " * 8)
            + "\nunittest.main()\n")
        env = dict(os.environ)
        env.update(TMPDIR=str(self.tmpdir), HOME=str(self.root / "home"),
                   AGENTBOARD_HOME=str(self.root / "agentboard-home"),
                   PATH=f"{self.root / 'bin'}:{env.get('PATH', '')}")
        return subprocess.run([sys.executable, str(script)], env=env, cwd=self.root,
                              capture_output=True, text=True, timeout=60)

    def _left(self):
        return sorted(p.name for p in self.tmpdir.glob("agentboard-test-*"))


class InterruptedRunTests(_SuiteRunner):
    def test_the_next_run_removes_what_a_killed_run_left(self):
        killed = self._run("os.kill(os.getpid(), signal.SIGKILL)")
        self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stderr)
        self.assertEqual(len(self._left()), 1)
        clean = self._run("pass")
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertEqual(self._left(), [])


class AtExitTests(_SuiteRunner):
    # Registered after helpers' own handler, so it runs before it: the folder
    # is there again, as when a detached child outlived the test.
    RECREATE = """
        def recreate():
            os.makedirs(paths[0] / "agentboard-home")
        atexit.register(recreate)
        """

    def test_a_folder_that_came_back_is_reported_removed_and_fails_the_run(self):
        r = self._run("pass", self.RECREATE)
        self.assertNotEqual(r.returncode, 0)
        self.assertRegex(
            r.stderr, r"(?m)^agentboard-test folder came back: \S+/agentboard-test-\d+-\S+ "
                      r"\(__main__\.One\.test_one\)$")
        self.assertIn("OK", r.stderr)
        self.assertEqual(self._left(), [])

    def test_a_clean_run_exits_0_and_says_nothing(self):
        r = self._run("pass")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("agentboard-test folder", r.stderr)
        self.assertEqual(self._left(), [])

    def test_ctrl_c_leaves_no_folder(self):
        r = self._run("raise KeyboardInterrupt")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("agentboard-test folder", r.stderr)
        self.assertEqual(self._left(), [])

    def test_a_folder_whose_delete_failed_is_removed_at_exit(self):
        r = self._run("""
            def broken(path, *args, **kwargs):
                raise OSError("busy")
            shutil.rmtree = broken
            """, """
            def restore(real=shutil.rmtree):
                assert paths[0].is_dir()  # the failed delete left it
                shutil.rmtree = real
                print("restored")
            atexit.register(restore)
            """)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("OSError: busy", r.stderr)
        self.assertEqual(r.stdout, "restored\n")
        self.assertNotIn("agentboard-test folder", r.stderr)
        self.assertEqual(self._left(), [])

    def test_a_failed_removal_at_exit_keeps_the_report_and_the_exit_status(self):
        r = self._run("pass", self.RECREATE + """
        def broken(path, *args, **kwargs):
            raise OSError("busy")
        def break_rmtree():
            shutil.rmtree = broken
        atexit.register(break_rmtree)
        """)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("agentboard-test folder came back: ", r.stderr)
        self.assertRegex(r.stderr, r"(?m)^agentboard-test folder not removed: \S+ \(busy\)$")


if __name__ == "__main__":
    unittest.main()
