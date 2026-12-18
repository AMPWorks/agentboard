# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agentboard import settings_layers as sl  # noqa: E402
from tests.helpers import AgentBoardTestCase  # noqa: E402

FAKE_BUILDER = Path(__file__).resolve().parent / "fixtures" / "fake-build-settings.py"
OURS = "/opt/agentboard/core/bin/agentboard hook --tool claude"


def _is_ours(entry):
    return entry.get("command", "").endswith("bin/agentboard hook --tool claude")


def _hooks(command, events=("Stop", "SessionStart")):
    return {ev: [{"hooks": [{"type": "command", "command": command, "timeout": 5}]}] for ev in events}


class _Home(AgentBoardTestCase):
    def setUp(self):
        super().setUp()
        self.claude = self.fake_home / ".claude"
        self.base = self.claude / "settings.base.json"
        self.settings = self.claude / "settings.json"
        self.record = self.claude / ".settings.built.json"
        self.layer = sl.layer_path(self.claude)

    def layered_home(self, base=None):
        self.base.write_text(json.dumps(base or {"model": "opus"}, indent=2) + "\n")
        self.build()

    def build(self, *flags):
        return subprocess.run([sys.executable, str(FAKE_BUILDER), *flags],
                              capture_output=True, text=True, env=dict(os.environ))

    def write_layer(self, data):
        self.layer.parent.mkdir(exist_ok=True)
        self.layer.write_text(json.dumps(data, indent=2) + "\n")


class IsLayeredTests(_Home):
    def test_base_and_real_settings_file_is_layered(self):
        self.base.write_text("{}\n")
        self.settings.write_text("{}\n")
        self.assertTrue(sl.is_layered(self.claude))

    def test_base_without_settings_file_is_layered(self):
        self.base.write_text("{}\n")
        self.assertTrue(sl.is_layered(self.claude))

    def test_symlinked_settings_is_not_layered(self):
        self.base.write_text("{}\n")
        target = self.tmp_path / "shared-settings.json"
        target.write_text("{}\n")
        self.settings.symlink_to(target)
        self.assertFalse(sl.is_layered(self.claude))

    def test_no_base_is_not_layered(self):
        self.settings.write_text("{}\n")
        self.assertFalse(sl.is_layered(self.claude))


class FindBuilderTests(_Home):
    def test_none_without_env_record_or_fixed_path(self):
        self.assertIsNone(sl.find_builder(self.claude))

    def test_env_wins(self):
        self.layered_home()
        other = self.tmp_path / "other-builder.py"
        other.write_text("")
        with mock.patch.dict(os.environ, {sl.BUILDER_ENV: str(other)}):
            self.assertEqual(sl.find_builder(self.claude), other)

    def test_env_naming_a_missing_file_falls_through_to_the_record(self):
        self.layered_home()
        with mock.patch.dict(os.environ, {sl.BUILDER_ENV: str(self.tmp_path / "gone.py")}):
            self.assertEqual(sl.find_builder(self.claude), FAKE_BUILDER.resolve())

    def test_record_names_the_builder(self):
        self.layered_home()
        self.assertEqual(sl.find_builder(self.claude), FAKE_BUILDER.resolve())

    def test_record_for_another_output_is_ignored(self):
        self.layered_home()
        record = json.loads(self.record.read_text())
        record["builder"]["out"] = str(self.tmp_path / "elsewhere.json")
        self.record.write_text(json.dumps(record))
        self.assertIsNone(sl.find_builder(self.claude))

    def test_record_whose_script_is_gone_is_ignored(self):
        self.layered_home()
        record = json.loads(self.record.read_text())
        record["builder"]["script"] = str(self.tmp_path / "deleted.py")
        self.record.write_text(json.dumps(record))
        self.assertIsNone(sl.find_builder(self.claude))

    def test_fixed_path_last(self):
        fixed = self.claude / "build-settings.py"
        fixed.write_text("")
        self.assertEqual(sl.find_builder(self.claude), fixed)


class RunBuilderTests(_Home):
    def test_timeout_is_a_failed_run(self):
        script = self.tmp_path / "slow.py"
        script.write_text("import time; time.sleep(5)\n")
        with mock.patch.object(sl, "BUILDER_TIMEOUT_SECS", 0.2):
            run = sl.run_builder(script)
        self.assertIsNone(run.returncode)
        self.assertIn("timed out", run.output)

    def test_oserror_is_a_failed_run(self):
        with mock.patch.object(sl.sys, "executable", str(self.tmp_path / "no-python")):
            run = sl.run_builder(FAKE_BUILDER)
        self.assertIsNone(run.returncode)
        self.assertIn("could not run", run.output)


class StripHooksTests(_Home):
    def test_strips_only_ours_and_prunes_empties(self):
        data = {"model": "x", "hooks": _hooks(OURS)}
        data["hooks"]["Stop"][0]["hooks"].append({"type": "command", "command": "notify"})
        stripped = sl.strip_hooks(data, _is_ours)
        self.assertEqual(stripped, {"model": "x", "hooks": {
            "Stop": [{"hooks": [{"type": "command", "command": "notify"}]}]}})
        self.assertEqual(sl.strip_hooks({"hooks": _hooks(OURS)}, _is_ours), {})


class RebuildTests(_Home):
    def test_current_writes_nothing(self):
        self.layered_home()
        before = (self.settings.read_bytes(), self.record.read_bytes())
        self.assertEqual(sl.rebuild(self.claude, FAKE_BUILDER, _is_ours).status, "current")
        self.assertEqual((self.settings.read_bytes(), self.record.read_bytes()), before)

    def test_changed_layer_rebuilds(self):
        self.layered_home()
        self.write_layer({"hooks": _hooks(OURS)})
        self.assertEqual(sl.rebuild(self.claude, FAKE_BUILDER, _is_ours).status, "rebuilt")
        self.assertIn(OURS, self.settings.read_text())

    def test_own_drift_is_forced(self):
        self.layered_home()
        live = json.loads(self.settings.read_text())
        live["hooks"] = _hooks("/old/bin/agentboard hook --tool claude")
        self.settings.write_text(json.dumps(live, indent=2) + "\n")
        self.write_layer({"hooks": _hooks(OURS)})
        outcome = sl.rebuild(self.claude, FAKE_BUILDER, _is_ours)
        self.assertEqual(outcome.status, "forced")
        self.assertNotIn("/old/bin", self.settings.read_text())

    def test_foreign_drift_is_left_alone(self):
        self.layered_home()
        self.settings.write_text('{"model": "sonnet"}\n')
        self.write_layer({"hooks": _hooks(OURS)})
        outcome = sl.rebuild(self.claude, FAKE_BUILDER, _is_ours)
        self.assertEqual(outcome.status, "drift")
        self.assertIn("DRIFT", outcome.output)
        self.assertEqual(self.settings.read_text(), '{"model": "sonnet"}\n')

    def test_refused(self):
        self.layered_home()
        with mock.patch.dict(os.environ, {"FAKE_BUILDER_REFUSE": "1"}):
            outcome = sl.rebuild(self.claude, FAKE_BUILDER, _is_ours)
        self.assertEqual(outcome.status, "refused")
        self.assertFalse(outcome.ok)


class PreviewTests(_Home):
    def test_preview_shows_the_diff_writes_nothing_and_cleans_up(self):
        self.layered_home()
        before = sorted((p, p.read_bytes()) for p in self.claude.rglob("*") if p.is_file())
        made = []
        real_mkdtemp = tempfile.mkdtemp

        def tracking_mkdtemp(*a, **kw):
            made.append(real_mkdtemp(*a, **kw))
            return made[-1]

        layer_text = json.dumps({"hooks": _hooks(OURS)}, indent=2) + "\n"
        with mock.patch.object(sl.tempfile, "mkdtemp", tracking_mkdtemp):
            outcome = sl.preview(self.claude, FAKE_BUILDER, layer_text, _is_ours)
        self.assertEqual(outcome.status, "preview")
        self.assertIn(OURS, outcome.output)
        after = sorted((p, p.read_bytes()) for p in self.claude.rglob("*") if p.is_file())
        self.assertEqual(before, after)
        self.assertEqual(len(made), 1)
        self.assertFalse(Path(made[0]).exists())
        self.assertFalse(Path(made[0]).is_relative_to(self.claude))

    def test_preview_of_own_drift_shows_the_forced_build(self):
        self.layered_home()
        live = json.loads(self.settings.read_text())
        live["hooks"] = _hooks("/old/bin/agentboard hook --tool claude")
        self.settings.write_text(json.dumps(live, indent=2) + "\n")
        outcome = sl.preview(self.claude, FAKE_BUILDER, None, _is_ours)
        self.assertEqual(outcome.status, "preview")
        self.assertIn("-", outcome.output)
        self.assertIn("/old/bin", outcome.output)

    def test_preview_of_foreign_drift(self):
        self.layered_home()
        self.settings.write_text('{"model": "sonnet"}\n')
        outcome = sl.preview(self.claude, FAKE_BUILDER, None, _is_ours)
        self.assertEqual(outcome.status, "drift")


if __name__ == "__main__":
    import unittest
    unittest.main()
