# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""The guards in the capture and measuring scripts, run without the app."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
DASHBOARD = (SCRIPTS / "capture-dashboard.sh").read_text()
# More than a pipe holds, with the name first: what a writer needs to die of
# SIGPIPE when its reader stops at the match.
DOMAINS = [f"com.example.domain{i}" for i in range(6000)]


def bash(body, **env):
    return subprocess.run(["/bin/bash", "-c", "set -euo pipefail\n" + body], capture_output=True,
                          text=True, env={"PATH": "/usr/bin:/bin", **env})


class DomainGuardTests(unittest.TestCase):
    def test_no_domain_check_pipes_into_a_quiet_grep(self):
        for name in ("capture-dashboard.sh", "capture-popover.sh", "measure-window-leak.sh"):
            with self.subTest(script=name):
                piped = re.findall(r".*\|\s*grep\s+-\w*q.*", (SCRIPTS / name).read_text())
                self.assertEqual(piped, [])

    def dashboard_guard(self, domains):
        """capture-dashboard.sh's guard, with `defaults` printing `domains`."""
        guard = re.search(r'^DOMAINS_BEFORE=.*?^fi$', DASHBOARD, re.M | re.S).group(0)
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "domains").write_text(", ".join(domains) + "\n")
            return bash('defaults() { cat "$TMP/domains"; }\nfail() { echo "$*"; exit 1; }\n'
                        f'NAME=AgentBoardDashboard1\n{guard}\necho free', TMP=tmp)

    def test_an_existing_domain_is_found_in_a_long_list(self):
        result = self.dashboard_guard(["AgentBoardDashboard1", *DOMAINS])
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("already exists", result.stdout)

    def test_a_new_name_passes(self):
        result = self.dashboard_guard(["AgentBoardDashboard12", *DOMAINS])
        self.assertEqual((result.returncode, result.stdout), (0, "free\n"), result.stderr)


class FlatCaptureTests(unittest.TestCase):
    def check(self, tool_exit):
        function = re.search(r"^require_not_flat\(\) \{\n.*?^\}", DASHBOARD, re.M | re.S).group(0)
        return bash(f'tool() {{ return {tool_exit}; }}\nTOOL=tool; LOG={os.devnull}\n'
                    'fail() { echo "$*"; exit 1; }\n'
                    f'{function}\nrequire_not_flat shot.png\necho ok')

    def test_only_a_checked_picture_passes(self):
        self.assertEqual(self.check(1).stdout, "ok\n")
        self.assertIn("single flat color", self.check(0).stdout)
        unreadable = self.check(2)
        self.assertEqual(unreadable.returncode, 1)
        self.assertIn("could not check", unreadable.stdout)


class CleanupIsArmedFirstTests(unittest.TestCase):
    def test_the_exit_trap_comes_before_the_first_temp_file(self):
        for name in ("capture-dashboard.sh", "capture-popover.sh", "measure-window-leak.sh"):
            with self.subTest(script=name):
                text = (SCRIPTS / name).read_text()
                self.assertLess(text.index("\ntrap cleanup EXIT\n"), text.index("$(mktemp"))

    def test_a_failed_copy_of_the_app_leaves_nothing(self):
        # capture-popover.sh from NAME= to the copy, which writes part of the
        # file and fails.
        text = (SCRIPTS / "capture-popover.sh").read_text()
        body = re.search(r'^NAME=.*?^cp "\$BINARY" "\$APP"$', text, re.M | re.S).group(0)
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("work", "tmpdir", "home"):
                Path(tmp, name).mkdir()
            result = bash('cp() { echo part > "$2"; ls "$WORK_DIR/bin"; return 1; }\n'
                          'defaults() { :; }\nDOMAINS_BEFORE=""\nBINARY=/bin/ls\n'
                          f'WORK_DIR="{tmp}/work"\n{body}\necho not reached',
                          TMPDIR=f"{tmp}/tmpdir", HOME=f"{tmp}/home")
            self.assertEqual((result.returncode, result.stderr), (1, ""))
            self.assertRegex(result.stdout, r"^AgentBoardCapture\d+\n$")
            self.assertEqual(list(Path(tmp, "work", "bin").iterdir()), [])
            self.assertEqual(list(Path(tmp, "tmpdir").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
