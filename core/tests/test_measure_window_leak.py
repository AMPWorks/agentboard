# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""scripts/measure-window-leak.sh: reading the counts out of `heap`, whose
class names may change with a macOS release. A run that finds none must
fail, never report "+0 ... PASS"."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "measure-window-leak.sh"
QUALIFIED = "Swift._DictionaryStorage<Swift.ObjectIdentifier, Observation.ObservationTracking.Id>"
PLAIN = "_DictionaryStorage<ObjectIdentifier, ObservationTracking.Id>"
OTHER = "Swift._DictionaryStorage<Swift.ObjectIdentifier, Observation.ObservationTracking.Entry>"


def function(name):
    text = subprocess.run(["sed", "-n", f"/^{name}() {{/,/^}}/p", str(SCRIPT)],
                          capture_output=True, text=True, check=True).stdout
    assert text.strip(), f"{name}() not found in {SCRIPT}"
    return text


class CountTrackingsTests(unittest.TestCase):
    def count(self, phase, *rows):
        """count_trackings `phase` with a stub `heap` printing `rows`."""
        with tempfile.TemporaryDirectory() as tmp:
            heap = Path(tmp) / "heap"
            lines = ["All zones: 9 nodes"] + [f"  {n}  9536  340.6   {name}  Swift" for n, name in rows]
            heap.write_text("#!/bin/bash\ncat <<'EOF'\n" + "\n".join(lines) + "\nEOF\n")
            heap.chmod(0o755)
            body = "\n".join(["set -euo pipefail", 'APP_PID=$$; VERBOSE=0; COUNT=0',
                              *map(function, ("log", "fail", "require_app", "count_trackings")),
                              'count_trackings "$1"; echo "$COUNT"'])
            env = {**os.environ, "HOME": tmp, "PATH": f"{tmp}:/usr/bin:/bin",
                   "WORK_DIR": tmp, "LOG": f"{tmp}/log"}
            return subprocess.run(["/bin/bash", "-c", body, "bash", phase],
                                  capture_output=True, text=True, env=env)

    def test_both_spellings_count_and_other_dictionaries_do_not(self):
        for name in (QUALIFIED, PLAIN):
            result = self.count("open", (28, name), (13, OTHER))
            self.assertEqual((result.returncode, result.stdout), (0, "28\n"), result.stderr)

    def test_no_registrations_in_an_open_window_fails_the_run(self):
        result = self.count("open", (13, OTHER))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("nothing can be measured", result.stderr)

    def test_a_closed_window_may_have_none(self):
        result = self.count("closed", (13, OTHER))
        self.assertEqual((result.returncode, result.stdout), (0, "0\n"), result.stderr)


if __name__ == "__main__":
    unittest.main()
