#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""A stand-in for claude-skills' bin/build-settings.py (behaviour as of
claude-skills commit fa06353), with only the interface AgentBoard uses:

    fake-build-settings.py [--base P] [--repo P] [--out P] [--layers-dir D]
                           [--check | --force] [--dry-run]

Defaults: base ~/.claude/settings.base.json, out ~/.claude/settings.json,
layers <out-dir>/settings.d, repo none ({}; the real one reads its repo's
settings.json). Output = base, then every layer in name order, then the
repo: objects deep-merge, `hooks.<Event>` lists earlier groups then later
ones, a hook identified by (event, matcher, type, command) appearing once
(the later entry wins); other lists are an ordered union.
The record <out-dir>/.settings.built.json holds builder.script/out and
the output text.

Exit: 0 written/current; --check 1 = a build would change the output or
the layers; 2 refused (symlinked out, no base, bad JSON); 3 drift (the
live file no longer matches the record), nothing written. --force backs
the live file up and overwrites; --dry-run prints the diff. A test can
make it refuse with FAKE_BUILDER_REFUSE=1.
"""

import argparse
import copy
import difflib
import hashlib
import json
import os
import sys
from pathlib import Path


class Refused(Exception):
    pass


def load(path: Path, what: str) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"cannot read {what} {path}: {exc}")
    if not isinstance(data, dict):
        raise Refused(f"{what} {path} is not a JSON object")
    return data


def hook_id(event, matcher, hook):
    target = hook.get("command") or hook.get("prompt") or hook.get("url") or ""
    return (event, matcher or "", hook.get("type") or "", target)


def merge_event(event, lower, upper):
    upper_ids = {hook_id(event, g.get("matcher"), h) for g in upper for h in g.get("hooks", [])}
    out = []
    for g in lower:
        kept = [h for h in g.get("hooks", []) if hook_id(event, g.get("matcher"), h) not in upper_ids]
        if kept:
            out.append(dict(g, hooks=kept))
    return out + copy.deepcopy(upper)


def merge(lower, upper, top=True):
    if isinstance(lower, dict) and isinstance(upper, dict):
        out = {}
        for k in list(lower) + [k for k in upper if k not in lower]:
            if k not in upper:
                out[k] = copy.deepcopy(lower[k])
            elif k not in lower:
                out[k] = copy.deepcopy(upper[k])
            elif top and k == "hooks" and isinstance(lower[k], dict) and isinstance(upper[k], dict):
                hooks = {}
                for ev in list(lower[k]) + [e for e in upper[k] if e not in lower[k]]:
                    if ev in lower[k] and ev in upper[k]:
                        hooks[ev] = merge_event(ev, lower[k][ev], upper[k][ev])
                    else:
                        hooks[ev] = copy.deepcopy(upper[k].get(ev, lower[k].get(ev)))
                out[k] = hooks
            else:
                out[k] = merge(lower[k], upper[k], False)
        return out
    if isinstance(lower, list) and isinstance(upper, list):
        seen, out = set(), []
        for item in lower + upper:
            key = json.dumps(item, sort_keys=True)
            if key not in seen:
                seen.add(key)
                out.append(copy.deepcopy(item))
        return out
    return copy.deepcopy(upper)


def dumps(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def run(args) -> int:
    if os.environ.get("FAKE_BUILDER_REFUSE"):
        raise Refused("refused on request (FAKE_BUILDER_REFUSE)")
    home = Path.home() / ".claude"
    base_p = Path(args.base or home / "settings.base.json")
    out_p = Path(args.out or home / "settings.json")
    layers_p = Path(args.layers_dir) if args.layers_dir else out_p.parent / "settings.d"
    record_p = out_p.parent / ".settings.built.json"
    if out_p.is_symlink():
        raise Refused(f"{out_p} is a symlink")
    if not base_p.exists():
        raise Refused(f"{base_p} not found")
    merged = load(base_p, "base settings")
    listing = []
    if layers_p.is_dir():
        for p in sorted(layers_p.glob("*.json")):
            merged = merge(merged, load(p, "settings layer"))
            listing.append({"path": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
    if args.repo:
        merged = merge(merged, load(Path(args.repo), "repo settings"))
    text = dumps(merged)
    live = out_p.read_text(encoding="utf-8") if out_p.exists() else None
    try:
        record = json.loads(record_p.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or not isinstance(record.get("output"), str):
            record = None
    except (OSError, ValueError):
        record = None

    if live is not None:
        drifted = live != record["output"] if record else live != text
        if drifted and not args.force:
            print(f"build-settings: DRIFT — {out_p} no longer matches the last build. "
                  "Nothing written.", file=sys.stderr)
            sys.stdout.write("".join(difflib.unified_diff(
                (record["output"] if record else text).splitlines(True), live.splitlines(True),
                "last-build", str(out_p))))
            return 3

    changed = live != text
    layers_changed = record is not None and record.get("layers", []) != listing
    if args.check:
        return 1 if changed or layers_changed else 0
    if args.dry_run:
        if changed:
            sys.stdout.write("".join(difflib.unified_diff(
                (live or "").splitlines(True), text.splitlines(True),
                str(out_p), f"{out_p} (new)")))
        else:
            print(f"build-settings: {out_p} already current", file=sys.stderr)
        return 0
    if live is not None and changed and args.force:
        n = 0
        backup = out_p.with_name(out_p.name + ".backup.fake")
        while backup.exists():
            n += 1
            backup = out_p.with_name(f"{out_p.name}.backup.fake.{n}")
        backup.write_text(live, encoding="utf-8")
    if changed:
        out_p.write_text(text, encoding="utf-8")
    record_p.write_text(dumps({
        "builder": {"script": str(Path(__file__).resolve()), "out": str(out_p),
                    "base": str(base_p), "layers_dir": str(layers_p)},
        "layers": listing,
        "output": text,
    }), encoding="utf-8")
    print(f"build-settings: {'wrote' if changed else 'unchanged'} {out_p}", file=sys.stderr)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base")
    ap.add_argument("--repo")
    ap.add_argument("--out")
    ap.add_argument("--layers-dir")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    try:
        return run(args)
    except Refused as exc:
        print(f"build-settings: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
