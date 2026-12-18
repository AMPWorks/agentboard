# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""Layered Claude settings: claude-skills' bin/build-settings.py.

On a layered machine ~/.claude/settings.json is generated from
settings.base.json, every settings.d/*.json in name order and the
claude-skills repo file; an edit to settings.json alone is drift there,
and the builder's --force drops it. AgentBoard's Claude hooks live in
the settings.d/60-agentboard.json layer instead, and settings.json is
rebuilt after the layer changes. This module finds and runs the builder;
cli.py's install-hooks / uninstall-hooks decide what goes in the layer.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

LAYER_NAME = "60-agentboard.json"
LAYERS_DIR_NAME = "settings.d"
BASE_NAME = "settings.base.json"
SETTINGS_NAME = "settings.json"
RECORD_NAME = ".settings.built.json"
FIXED_BUILDER_NAME = "build-settings.py"
BUILDER_ENV = "AGENTBOARD_SETTINGS_BUILDER"
BUILDER_TIMEOUT_SECS = 60

# build-settings.py's exit codes.
EXIT_OK, EXIT_CHANGED, EXIT_REFUSED, EXIT_DRIFT = 0, 1, 2, 3


def is_layered(claude_dir: Path) -> bool:
    """settings.base.json is a file and settings.json is not a symlink:
    the same test as claude-skills install.sh's settings_build_mode. A
    symlinked settings.json beside a base is not layered (edits go
    through the symlink, as without claude-skills)."""
    return (claude_dir / BASE_NAME).is_file() and not (claude_dir / SETTINGS_NAME).is_symlink()


def layers_dir(claude_dir: Path) -> Path:
    return claude_dir / LAYERS_DIR_NAME


def layer_path(claude_dir: Path) -> Path:
    return layers_dir(claude_dir) / LAYER_NAME


def read_record(claude_dir: Path):
    """The builder's last-build record, or None (missing, unreadable,
    or without the `output` string the builder itself requires)."""
    try:
        record = json.loads((claude_dir / RECORD_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or not isinstance(record.get("output"), str):
        return None
    return record


def _same_path(a, b) -> bool:
    return os.path.realpath(os.path.expanduser(str(a))) == os.path.realpath(str(b))


def find_builder(claude_dir: Path):
    """The first existing file of: $AGENTBOARD_SETTINGS_BUILDER; the
    record's builder.script, when the record's builder.out is this
    settings.json; <claude_dir>/build-settings.py. None otherwise."""
    env = os.environ.get(BUILDER_ENV)
    if env:
        path = Path(env).expanduser()
        if path.is_file():
            return path
    record = read_record(claude_dir)
    builder = record.get("builder") if record else None
    if isinstance(builder, dict):
        script, out = builder.get("script"), builder.get("out")
        if (isinstance(script, str) and isinstance(out, str)
                and _same_path(out, claude_dir / SETTINGS_NAME)):
            path = Path(script).expanduser()
            if path.is_file():
                return path
    fixed = claude_dir / FIXED_BUILDER_NAME
    if fixed.is_file():
        return fixed
    return None


class BuilderRun(NamedTuple):
    returncode: object  # int, or None when it never ran to completion
    stdout: str
    stderr: str
    reason: object = None  # why it did not run (timeout, OSError)

    @property
    def output(self) -> str:
        text = (self.stderr or "") + (self.stdout or "")
        if self.reason:
            text += ("" if not text or text.endswith("\n") else "\n") + self.reason + "\n"
        return text


def run_builder(script, *flags) -> BuilderRun:
    """Run the builder under this interpreter; never raises."""
    try:
        proc = subprocess.run(
            [sys.executable, str(script), *flags],
            capture_output=True, text=True, timeout=BUILDER_TIMEOUT_SECS,
        )
    except subprocess.TimeoutExpired:
        return BuilderRun(None, "", "", f"{script} timed out after {BUILDER_TIMEOUT_SECS}s")
    except OSError as exc:
        return BuilderRun(None, "", "", f"could not run {script}: {exc}")
    return BuilderRun(proc.returncode, proc.stdout, proc.stderr)


def _target_flags(claude_dir: Path):
    return ["--base", str(claude_dir / BASE_NAME), "--out", str(claude_dir / SETTINGS_NAME)]


def strip_hooks(data, is_ours):
    """`data` with every hook entry is_ours(entry) matches removed; a
    group, event or `hooks` key left empty by that goes too."""
    if not isinstance(data, dict):
        return data
    out = dict(data)
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return out
    kept_hooks = {}
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            kept_hooks[event] = groups
            continue
        kept_groups = []
        for group in groups:
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(entries, list):
                kept_groups.append(group)
                continue
            kept = [e for e in entries if not (isinstance(e, dict) and is_ours(e))]
            if kept:
                kept_groups.append({**group, "hooks": kept})
        if kept_groups:
            kept_hooks[event] = kept_groups
    if kept_hooks:
        out["hooks"] = kept_hooks
    else:
        out.pop("hooks", None)
    return out


def own_drift(claude_dir: Path, is_ours) -> bool:
    """True when settings.json differs from the last build only in
    AgentBoard's own hook entries (an install made before the layer,
    straight into settings.json): forcing the rebuild loses nothing."""
    record = read_record(claude_dir)
    if record is None:
        return False
    try:
        live = json.loads((claude_dir / SETTINGS_NAME).read_text(encoding="utf-8"))
        built = json.loads(record["output"])
    except (OSError, ValueError):
        return False
    return strip_hooks(live, is_ours) == strip_hooks(built, is_ours)


class Outcome(NamedTuple):
    # current | rebuilt | forced | drift | refused | failed | preview
    status: str
    output: str = ""

    @property
    def ok(self) -> bool:
        return self.status in ("current", "rebuilt", "forced", "preview")


def _classify(run: BuilderRun, success: str) -> Outcome:
    if run.returncode == EXIT_OK:
        return Outcome(success, run.output)
    if run.returncode == EXIT_DRIFT:
        return Outcome("drift", run.output)
    if run.returncode == EXIT_REFUSED:
        return Outcome("refused", run.output)
    return Outcome("failed", run.output or f"exit {run.returncode}\n")


def rebuild(claude_dir: Path, script, is_ours) -> Outcome:
    """--check first, so an unchanged setup writes nothing (a real build
    rewrites the record every time); drift that is only AgentBoard's own
    entries is rebuilt with --force (the builder backs the live file up);
    any other drift is left for the owner to settle."""
    target = _target_flags(claude_dir)
    check = run_builder(script, "--check", *target)
    if check.returncode == EXIT_OK:
        return Outcome("current", check.output)
    if check.returncode == EXIT_CHANGED:
        return _classify(run_builder(script, *target), "rebuilt")
    if check.returncode == EXIT_DRIFT and own_drift(claude_dir, is_ours):
        return _classify(run_builder(script, "--force", *target), "forced")
    return _classify(check, "current")


def preview(claude_dir: Path, script, layer_text, is_ours, base_text=None) -> Outcome:
    """What a rebuild would do to settings.json with the layer set to
    `layer_text` (None: no layer) and, when given, the base set to
    `base_text`, built from a copy of settings.d/ in a temp dir outside
    ~/.claude (always removed). Status `preview` carries the builder's
    diff (empty when nothing would change)."""
    tmp = Path(tempfile.mkdtemp(prefix="agentboard-settings-preview-"))
    try:
        tmp_layers = tmp / LAYERS_DIR_NAME
        tmp_layers.mkdir()
        src = layers_dir(claude_dir)
        if src.is_dir():
            for path in src.glob("*.json"):
                if path.is_file():
                    shutil.copy2(path, tmp_layers / path.name)
        target_layer = tmp_layers / LAYER_NAME
        if layer_text is None:
            target_layer.unlink(missing_ok=True)
        else:
            target_layer.write_text(layer_text, encoding="utf-8")
        flags = ["--dry-run", "--layers-dir", str(tmp_layers)] + _target_flags(claude_dir)
        if base_text is not None:
            tmp_base = tmp / BASE_NAME
            tmp_base.write_text(base_text, encoding="utf-8")
            flags[flags.index("--base") + 1] = str(tmp_base)
        run = run_builder(script, *flags)
        if run.returncode == EXIT_DRIFT and own_drift(claude_dir, is_ours):
            run = run_builder(script, "--force", *flags)
        if run.returncode == EXIT_OK:
            return Outcome("preview", run.stdout)
        return _classify(run, "preview")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
